"""Generate the cipher-on section of the shared protocol v2 corpus.

Usage (from ClipCascade_Desktop/src):
    python tests/make_cipher_corpus.py tests/protocol_corpus.json

Rewrites the file in place, replacing its "cipher" section. The output is
deterministic: the key is fixed and each nonce is derived from its case name,
so regenerating without changes produces no diff. Both test suites read the
result (tests/test_protocol_v2.py and mobile __tests__/protocolV2.test.js).
"""
import base64
import hashlib
import json
import sys

from Crypto.Cipher import AES

KEY = hashlib.sha256(b"clipcascade shared corpus key").digest()
OTHER_KEY = hashlib.sha256(b"clipcascade shared corpus other key").digest()
NOW_MS = 1_780_000_000_000  # 2026-05-28T20:26:40Z; runners pin the clock here
SENDER = "corpus-sender"


def b64(b):
    return base64.b64encode(b).decode("ascii")


def nonce_for(name, size=12):
    return hashlib.sha256(("nonce:" + name).encode()).digest()[:size]


def encrypt(name, plaintext, key=KEY, nonce_size=12, mac_len=16):
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce_for(name, nonce_size), mac_len=mac_len)
    ct, tag = cipher.encrypt_and_digest(plaintext.encode("utf-8"))
    return cipher.nonce, ct, tag


def inner_json(t, d, c, ts, p, drop=None, extra=None):
    inner = {"t": t, "d": d, "c": c, "ts": ts, "p": p}
    if drop:
        inner.pop(drop)
    if extra:
        inner.update(extra)
    return json.dumps(inner, separators=(",", ":"))


def blob(nonce, ct, tag, bound=True):
    out = {"nonce": nonce, "ciphertext": ct, "tag": tag}
    if bound is not None:
        out["bound"] = bound
    return json.dumps(out, separators=(",", ":"))


def env(payload, type_="text", sender=SENDER, counter=7, ts=NOW_MS):
    return {
        "v": 2,
        "type": type_,
        "senderDeviceId": sender,
        "counter": counter,
        "ts": ts,
        "payload": payload,
    }


def good(name, text="hello", type_="text", counter=7, ts=NOW_MS, **kw):
    n, ct, tag = encrypt(name, inner_json(type_, SENDER, counter, ts, text), **kw)
    return env(blob(b64(n), b64(ct), b64(tag)), type_=type_, counter=counter, ts=ts)


cases = []


def add(name, expect, why, envelope, expect_payload=None, expect_type=None):
    case = {"name": name, "expect": expect, "why": why, "envelope": envelope}
    if expect == "accept":
        case["expect_payload"] = expect_payload
        case["expect_type"] = expect_type
    cases.append(case)


# --- accept -----------------------------------------------------------------
text = "Grüße — 你好 \U0001f30d"
add("cipher_text_unicode", "accept", "baseline: bound v2, non-ASCII text",
    good("cipher_text_unicode", text=text), text, "text")

big = NOW_MS * 1000  # a counter floored at unix-ms x 1000, still a safe integer
add("cipher_counter_time_based", "accept",
    "counters floored at unix milliseconds x 1000 must stay acceptable",
    good("cipher_counter_time_based", counter=big), "hello", "text")

n, ct, tag = encrypt("cipher_nonce_16_bytes", inner_json("text", SENDER, 7, NOW_MS, "hello"), nonce_size=16)
add("cipher_nonce_16_bytes", "accept",
    "older desktop builds used 16-byte nonces; 12 to 16 bytes stay accepted",
    env(blob(b64(n), b64(ct), b64(tag))), "hello", "text")

n, ct, tag = encrypt("cipher_bound_string_true", inner_json("text", SENDER, 7, NOW_MS, "hello"))
add("cipher_bound_string_true", "accept",
    "both runtimes treat bound \"true\" like true; the metadata check still applies",
    env(blob(b64(n), b64(ct), b64(tag), bound="true")), "hello", "text")

# --- reject: inner object ---------------------------------------------------
for name, kw, why in [
    ("cipher_inner_p_number", {"p": 123}, "decrypted payload must be a string"),
    ("cipher_inner_p_null", {"p": None}, "decrypted payload must be a string"),
]:
    n, ct, tag = encrypt(name, inner_json("text", SENDER, 7, NOW_MS, kw["p"]))
    add(name, "reject", why, env(blob(b64(n), b64(ct), b64(tag))))

n, ct, tag = encrypt("cipher_inner_p_missing", inner_json("text", SENDER, 7, NOW_MS, "x", drop="p"))
add("cipher_inner_p_missing", "reject", "decrypted payload must be present",
    env(blob(b64(n), b64(ct), b64(tag))))

for name, inner, why in [
    ("cipher_mismatch_type", inner_json("text", SENDER, 7, NOW_MS, "x"), "outer type differs from bound type"),
    ("cipher_mismatch_sender", inner_json("text", "someone-else", 7, NOW_MS, "x"), "outer sender differs from bound sender"),
    ("cipher_mismatch_counter", inner_json("text", SENDER, 6, NOW_MS, "x"), "outer counter differs from bound counter"),
    ("cipher_mismatch_ts", inner_json("text", SENDER, 7, NOW_MS + 1, "x"), "outer ts differs from bound ts"),
    ("cipher_inner_ts_string", inner_json("text", SENDER, 7, str(NOW_MS), "x"), "bound ts must be the same JSON number"),
]:
    n, ct, tag = encrypt(name, inner)
    outer_type = "image" if name == "cipher_mismatch_type" else "text"
    add(name, "reject", why, env(blob(b64(n), b64(ct), b64(tag)), type_=outer_type))

n, ct, tag = encrypt("cipher_inner_not_json", "hello")
add("cipher_inner_not_json", "reject", "decrypted bound plaintext must be JSON",
    env(blob(b64(n), b64(ct), b64(tag))))

n, ct, tag = encrypt("cipher_inner_not_object", "[1,2]")
add("cipher_inner_not_object", "reject",
    "decrypted bound plaintext must be a JSON object (and fail as a protocol error, not a crash)",
    env(blob(b64(n), b64(ct), b64(tag))))

# --- reject: AEAD ------------------------------------------------------------
n, ct, tag = encrypt("cipher_tag_tampered", inner_json("text", SENDER, 7, NOW_MS, "x"))
add("cipher_tag_tampered", "reject", "authentication tag altered",
    env(blob(b64(n), b64(ct), b64(bytes([tag[0] ^ 1]) + tag[1:]))))

n, ct, tag = encrypt("cipher_ciphertext_tampered", inner_json("text", SENDER, 7, NOW_MS, "x"))
add("cipher_ciphertext_tampered", "reject", "ciphertext altered",
    env(blob(b64(n), b64(bytes([ct[0] ^ 1]) + ct[1:]), b64(tag))))

n, ct, tag = encrypt("cipher_tag_truncated", inner_json("text", SENDER, 7, NOW_MS, "x"))
add("cipher_tag_truncated", "reject",
    "a 12-byte prefix of the real tag; node's GCM verifies truncated tags, devices do not",
    env(blob(b64(n), b64(ct), b64(tag[:12]))))

n, ct, tag = encrypt("cipher_wrong_key", inner_json("text", SENDER, 7, NOW_MS, "x"), key=OTHER_KEY)
add("cipher_wrong_key", "reject", "encrypted under a different account key",
    env(blob(b64(n), b64(ct), b64(tag))))

# --- reject: blob shape (unauthenticated fields) -----------------------------
n, ct, tag = encrypt("cipher_fields", inner_json("text", SENDER, 7, NOW_MS, "x"))
shape_cases = [
    ("cipher_nonce_not_string", {"nonce": {"length": 1000000}, "ciphertext": b64(ct), "tag": b64(tag), "bound": True},
     "nonce must be a string; an object makes Buffer.from allocate its length"),
    ("cipher_tag_not_string", {"nonce": b64(n), "ciphertext": b64(ct), "tag": 16, "bound": True},
     "tag must be a string"),
    ("cipher_ciphertext_not_string", {"nonce": b64(n), "ciphertext": [1, 2, 3], "tag": b64(tag), "bound": True},
     "ciphertext must be a string"),
    ("cipher_ciphertext_not_base64", {"nonce": b64(n), "ciphertext": "!!!", "tag": b64(tag), "bound": True},
     "ciphertext must be strict base64 (iOS force-unwraps the decode)"),
    ("cipher_nonce_empty", {"nonce": "", "ciphertext": b64(ct), "tag": b64(tag), "bound": True},
     "empty nonce"),
    ("cipher_bound_false", {"nonce": b64(n), "ciphertext": b64(ct), "tag": b64(tag), "bound": False},
     "un-bound ciphertext is refused without the legacy opt-in"),
    ("cipher_bound_missing", {"nonce": b64(n), "ciphertext": b64(ct), "tag": b64(tag)},
     "un-bound ciphertext is refused without the legacy opt-in"),
]
for name, b, why in shape_cases:
    add(name, "reject", why, env(json.dumps(b, separators=(",", ":"))))

# --- reject: strict base64 and field lengths, checked before any decoding -----
# Every case here is a correctly encrypted, correctly bound message with one
# unauthenticated field out of shape, so only the field check can refuse it:
# a lenient base64 decoder would recover the original bytes and decrypt it.
inner = inner_json("text", SENDER, 7, NOW_MS, "hello")
for name, size, why in [
    ("cipher_nonce_11_bytes", 11, "nonce must decode to 12-16 bytes; this one is a valid 11-byte GCM nonce"),
    ("cipher_nonce_17_bytes", 17, "nonce must decode to 12-16 bytes; this one is a valid 17-byte GCM nonce"),
]:
    n, ct, tag = encrypt(name, inner, nonce_size=size)
    add(name, "reject", why, env(blob(b64(n), b64(ct), b64(tag))))

n, ct, tag = encrypt("cipher_tag_15_bytes", inner, mac_len=15)
add("cipher_tag_15_bytes", "reject",
    "tag must decode to exactly 16 bytes; this one is a genuine 15-byte GCM tag",
    env(blob(b64(n), b64(ct), b64(tag))))

n, ct, tag = encrypt("cipher_tag_17_bytes", inner)
add("cipher_tag_17_bytes", "reject",
    "tag must decode to exactly 16 bytes; this one is the real tag plus one byte",
    env(blob(b64(n), b64(ct), b64(tag + b"\x00"))))

n, ct, tag = encrypt("cipher_strict_base64", inner)
assert b64(tag).endswith("=="), "a 16-byte tag always ends in two padding characters"
# The ciphertext of this fixed message has '+' or '/' in its base64 form,
# which the URL-safe case needs; fail loudly if the inputs ever change that.
assert "+" in b64(ct) or "/" in b64(ct)
for name, fields, why in [
    ("cipher_tag_missing_padding", {"tag": b64(tag).rstrip("=")},
     "base64 length must be a multiple of 4; lenient decoders accept missing padding"),
    ("cipher_tag_excess_padding", {"tag": b64(tag) + "===="},
     "at most two padding characters"),
    ("cipher_ciphertext_inner_space", {"ciphertext": b64(ct)[:4] + " " + b64(ct)[4:]},
     "whitespace is not base64; lenient decoders skip it"),
    ("cipher_nonce_trailing_newline", {"nonce": b64(n) + "\n"},
     "a trailing newline is not base64 (and must not slip past an end-of-line anchor)"),
    ("cipher_ciphertext_dollar", {"ciphertext": b64(ct)[:4] + "$" + b64(ct)[4:]},
     "characters outside the alphabet are refused, not skipped"),
    ("cipher_ciphertext_url_safe", {"ciphertext": b64(ct).replace("+", "-").replace("/", "_")},
     "the URL-safe alphabet is not accepted"),
    ("cipher_ciphertext_empty", {"ciphertext": ""},
     "empty ciphertext"),
    ("cipher_tag_empty", {"tag": ""},
     "empty tag"),
]:
    b = {"nonce": b64(n), "ciphertext": b64(ct), "tag": b64(tag), "bound": True}
    b.update(fields)
    add(name, "reject", why, env(json.dumps(b, separators=(",", ":"))))

e = good("cipher_payload_object")
e["payload"] = json.loads(e["payload"])
add("cipher_payload_object", "reject", "with the cipher on, payload must be a JSON string", e)

add("cipher_payload_not_json", "reject", "payload string is not JSON", env("not json"))
add("cipher_blob_not_object", "reject",
    "payload JSON must be an object (and fail as a protocol error, not a crash)", env("123"))

add("cipher_skew_old", "reject", "timestamp 11 minutes before the receiver's clock",
    good("cipher_skew_old", ts=NOW_MS - 11 * 60 * 1000, counter=9))

path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    corpus = json.load(fh)
# Keep the shared header up to its blank separator line, then describe both
# sections; slicing at the separator keeps regeneration idempotent.
head = corpus["_comment"][: corpus["_comment"].index("") + 1]
corpus["_comment"] = head + [
    "Envelopes under 'cases' are cipher-off, so both suites can read them",
    "directly; 'expect' is 'accept' or 'reject'. Cipher-on cases are under",
    "'cipher', with the key and the clock value they need.",
]
corpus["cipher"] = {
    "_comment": [
        "Cipher-on cases. Every envelope was encrypted with key_b64 (the",
        "32-byte AES-256-GCM account key, base64) and stamped at now_ms.",
        "Runners must pin their clock to now_ms (the bound ts inside the",
        "ciphertext cannot be rewritten to 'now' the way the cipher-off cases",
        "are), decrypt with key_b64, use a fresh replay cache per case and no",
        "legacy opt-in. 'accept' cases also give the expected payload and type.",
        "Generated by tests/make_cipher_corpus.py; edit that script, not",
        "this section.",
    ],
    "key_b64": b64(KEY),
    "now_ms": NOW_MS,
    "cases": cases,
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(corpus, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
print(f"{len(cases)} cipher cases written ({sum(c['expect']=='accept' for c in cases)} accept)")
