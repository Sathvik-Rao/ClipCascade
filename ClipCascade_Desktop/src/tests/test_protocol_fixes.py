"""
Protocol v2 behaviour that the earlier suites did not pin.

Replay-cache eviction order, the send-counter floor, failing closed when the
cipher is missing, strict checks on the unauthenticated ciphertext fields, the
legacy opt-in on the relay path, the receive timestamp used for clock skew,
and wire compatibility with the previous release.
"""

import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils import protocol_v2  # noqa: E402
from utils.cipher_manager import CipherManager  # noqa: E402
from utils.protocol_v2 import (  # noqa: E402
    MAX_CLOCK_SKEW_MS,
    MAX_COUNTER,
    REPLAY_CACHE_MAX,
    ReplayCache,
    build_transport_frame,
    decrypt_legacy_blob,
    extract_transport_envelope,
    next_counter,
    unwrap_inbound,
    wrap_outbound,
)

# The protocol code this build must stay wire-compatible with: this branch
# before the protocol fixes, the version that earlier builds run.
PREVIOUS_RELEASE = "3ead2bb"


def _cipher(key=None):
    config = MagicMock()
    config.data = {"hashed_password": key or os.urandom(32)}
    return CipherManager(config)


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _blob(cipher, text, **overrides):
    encrypted = cipher.encrypt(text)
    blob = {name: _b64(encrypted[name]) for name in ("nonce", "ciphertext", "tag")}
    blob.update(overrides)
    return blob


class ReplayCacheEvictionTests(unittest.TestCase):
    def test_out_of_order_arrival_cannot_reopen_a_counter(self):
        cache = ReplayCache(max_entries=REPLAY_CACHE_MAX)
        self.assertEqual(REPLAY_CACHE_MAX, 2048)
        self.assertTrue(cache.accept("dev", 2))
        self.assertTrue(cache.accept("dev", 1))
        for counter in range(3, 2050):
            self.assertTrue(cache.accept("dev", counter))
        # Evicting by arrival order would have dropped 2 here while it is
        # still inside the window, and accepted its replay.
        self.assertFalse(cache.accept("dev", 2))
        self.assertFalse(cache.accept("dev", 1))

    def test_seen_set_stays_bounded_and_window_still_applies(self):
        cache = ReplayCache(max_entries=4)
        for counter in (10, 12, 11, 14, 13, 16, 15):
            self.assertTrue(cache.accept("dev", counter))
        entry = cache._senders["dev"]
        self.assertEqual(entry["seen"], {13, 14, 15, 16})
        self.assertEqual(len(entry["heap"]), 4)
        for counter in range(10, 17):
            self.assertFalse(cache.accept("dev", counter))
        self.assertTrue(cache.accept("dev", 17))

    def test_large_jump_then_dense_counters(self):
        cache = ReplayCache()
        self.assertTrue(cache.accept("dev", 5))
        floor = 1_780_000_000_000_000
        self.assertTrue(cache.accept("dev", floor + 1))
        self.assertFalse(cache.accept("dev", 6))
        self.assertTrue(cache.accept("dev", floor + 3))
        self.assertTrue(cache.accept("dev", floor + 2))
        self.assertFalse(cache.accept("dev", floor + 2))


class SendCounterFloorTests(unittest.TestCase):
    def setUp(self):
        saved = set(protocol_v2._floored_device_ids)
        protocol_v2._floored_device_ids.clear()
        self.addCleanup(protocol_v2._floored_device_ids.update, saved)

    def test_first_counter_is_above_the_clock_floor_then_dense(self):
        store = {"device_id": "dev-floor", "send_counter": 0}
        with patch("time.time", return_value=1_780_000_000.0):
            first = next_counter(store)
        self.assertEqual(first, 1_780_000_000_000 * 1000 + 1)
        # Later counters do not follow the clock, even when it jumps.
        with patch("time.time", return_value=1_790_000_000.0):
            self.assertEqual(next_counter(store), first + 1)
            self.assertEqual(next_counter(store), first + 2)
        self.assertEqual(store["send_counter"], first + 2)
        self.assertLess(first, MAX_COUNTER)

    def test_lost_data_file_does_not_reuse_counters(self):
        # A device ran, then its DATA file was lost or restored from backup
        # and the process restarted with the same device id.
        with patch("time.time", return_value=1_780_000_000.0):
            before = [next_counter({"device_id": "dev", "send_counter": 0}) for _ in range(1)]
            store = {"device_id": "dev", "send_counter": before[-1]}
            for _ in range(500):
                next_counter(store)
        highest_seen_by_peers = store["send_counter"]
        protocol_v2._floored_device_ids.clear()  # new process
        restored = {"device_id": "dev", "send_counter": 3}
        with patch("time.time", return_value=1_780_000_060.0):
            self.assertGreater(next_counter(restored), highest_seen_by_peers)

    def test_stored_counter_ahead_of_the_clock_wins(self):
        ahead = 1_780_000_000_000 * 1000 + 10 ** 9
        store = {"device_id": "dev", "send_counter": ahead}
        with patch("time.time", return_value=1_780_000_000.0):
            self.assertEqual(next_counter(store), ahead + 1)

    def test_floor_applies_again_for_another_device_id(self):
        with patch("time.time", return_value=1_780_000_000.0):
            next_counter({"device_id": "dev-1", "send_counter": 0})
            # In P2P mode the device id is realigned with the signing
            # identity; the counter stored under the old id means nothing.
            second = next_counter({"device_id": "dev-2", "send_counter": 7})
        self.assertEqual(second, 1_780_000_000_000 * 1000 + 1)

    def test_unreadable_stored_counter_is_treated_as_missing(self):
        store = {"device_id": "dev", "send_counter": "not a number"}
        with patch("time.time", return_value=1_780_000_000.0):
            self.assertEqual(next_counter(store), 1_780_000_000_000 * 1000 + 1)

    def test_floored_counters_survive_a_receivers_replay_window(self):
        sender = {"device_id": "dev", "send_counter": 0}
        cache = ReplayCache()
        envelopes = [
            wrap_outbound(payload=str(i), payload_type="text", config_data=sender)
            for i in range(5)
        ]
        # Delivered out of order, every one is still accepted exactly once.
        for index in (1, 0, 4, 2, 3):
            unwrap_inbound(envelopes[index], replay_cache=cache)
        with self.assertRaises(ValueError):
            unwrap_inbound(envelopes[0], replay_cache=cache)


class WrapFailsClosedTests(unittest.TestCase):
    def test_cipher_enabled_without_a_cipher_raises(self):
        store = {"device_id": "dev", "send_counter": 41}
        with self.assertRaises(ValueError):
            wrap_outbound(
                payload="secret", payload_type="text", config_data=store,
                cipher_manager=None, cipher_enabled=True,
            )
        # Nothing was issued for the message that was never built.
        self.assertEqual(store["send_counter"], 41)

    def test_cipher_disabled_still_wraps_plaintext(self):
        envelope = wrap_outbound(
            payload="plain", payload_type="text",
            config_data={"device_id": "dev", "send_counter": 0},
        )
        self.assertEqual(envelope["payload"], "plain")


class CipherBlobFieldTests(unittest.TestCase):
    def setUp(self):
        self.cipher = _cipher()
        self.good = _blob(self.cipher, "hello")

    def test_well_formed_blob_decodes(self):
        fields = protocol_v2.decode_cipher_blob(self.good)
        self.assertEqual(len(fields["nonce"]), 12)
        self.assertEqual(len(fields["tag"]), 16)
        self.assertEqual(self.cipher.decrypt(**fields), "hello")

    def test_nonce_length_window(self):
        for size, accepted in ((11, False), (12, True), (13, True), (16, True), (17, False)):
            with self.subTest(size=size):
                blob = dict(self.good, nonce=_b64(os.urandom(size)))
                if accepted:
                    protocol_v2.decode_cipher_blob(blob)
                else:
                    with self.assertRaises(ValueError):
                        protocol_v2.decode_cipher_blob(blob)

    def test_tag_must_be_exactly_16_bytes(self):
        for size in (0, 12, 15, 17, 32):
            with self.subTest(size=size):
                with self.assertRaises(ValueError):
                    protocol_v2.decode_cipher_blob(dict(self.good, tag=_b64(os.urandom(size))))

    def test_only_strict_base64_is_accepted(self):
        tag = self.good["tag"]
        ciphertext = self.good["ciphertext"]
        bad_fields = [
            {"tag": tag.rstrip("=")},                      # missing padding
            {"tag": tag + "===="},                         # too much padding
            {"tag": tag[:-2] + "=A"},                      # padding inside
            {"ciphertext": ciphertext[:4] + " " + ciphertext[4:]},
            {"ciphertext": ciphertext[:4] + "\n" + ciphertext[4:]},
            {"nonce": self.good["nonce"] + "\n"},          # passes a "$" anchor
            {"ciphertext": ciphertext[:4] + "$" + ciphertext[4:]},
            {"ciphertext": "-_-_"},                        # URL-safe alphabet
            {"ciphertext": "!!!"},
            {"ciphertext": ""},
            {"nonce": ""},
            {"tag": ""},
            {"nonce": None},
            {"nonce": 12},
            {"nonce": {"length": 10 ** 9}},
            {"ciphertext": ["QUJD"]},
            {"tag": b"QUJDQUJDQUJDQUJDQUJDQQ=="},
        ]
        for fields in bad_fields:
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError):
                    protocol_v2.decode_cipher_blob(dict(self.good, **fields))
        for missing in ("nonce", "ciphertext", "tag"):
            blob = dict(self.good)
            del blob[missing]
            with self.subTest(missing=missing):
                with self.assertRaises(ValueError):
                    protocol_v2.decode_cipher_blob(blob)
        for not_an_object in (None, [], "x", 3):
            with self.assertRaises(ValueError):
                protocol_v2.decode_cipher_blob(not_an_object)

    def test_malformed_field_never_reaches_the_cipher(self):
        cipher = MagicMock(wraps=self.cipher)
        envelope = {
            "v": 2, "type": "text", "senderDeviceId": "dev", "counter": 1,
            "ts": int(time.time() * 1000),
            "payload": json.dumps(dict(self.good, bound=True, tag=self.good["tag"] + "\n")),
        }
        with self.assertRaises(ValueError):
            unwrap_inbound(envelope, cipher_manager=cipher, cipher_enabled=True)
        self.assertEqual(cipher.mock_calls, [])

    def test_legacy_paths_apply_the_same_checks(self):
        good = json.dumps(self.good)
        self.assertEqual(
            decrypt_legacy_blob(good, cipher_manager=self.cipher, allow_legacy_v1=True), "hello"
        )
        self.assertEqual(
            unwrap_inbound(
                {"payload": good, "type": "text"},
                cipher_manager=self.cipher, cipher_enabled=True, allow_legacy_v1=True,
            ),
            ("hello", "text"),
        )
        encrypted_17 = self.cipher.encrypt("hello")
        bad_blobs = [
            dict(self.good, nonce=_b64(os.urandom(11))),
            dict(self.good, nonce=_b64(os.urandom(17))),
            dict(self.good, tag=_b64(encrypted_17["tag"][:15])),
            dict(self.good, tag=_b64(encrypted_17["tag"] + b"\0")),
            dict(self.good, ciphertext=self.good["ciphertext"] + "\n"),
            dict(self.good, ciphertext=self.good["ciphertext"][:4] + "$" + self.good["ciphertext"][4:]),
            dict(self.good, tag=self.good["tag"].rstrip("=")),
            dict(self.good, nonce=7),
        ]
        for blob in bad_blobs:
            cipher = MagicMock(wraps=self.cipher)
            payload = json.dumps(blob)
            with self.subTest(blob=blob):
                with self.assertRaises(ValueError):
                    decrypt_legacy_blob(payload, cipher_manager=cipher, allow_legacy_v1=True)
                with self.assertRaises(ValueError):
                    unwrap_inbound(
                        {"payload": payload, "type": "text"},
                        cipher_manager=cipher, cipher_enabled=True, allow_legacy_v1=True,
                    )
                self.assertEqual(cipher.mock_calls, [])
        for payload in ("not json", "[1]", "7", 7, None, {"nonce": "x"}):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    decrypt_legacy_blob(payload, cipher_manager=self.cipher, allow_legacy_v1=True)
                with self.assertRaises(ValueError):
                    unwrap_inbound(
                        {"payload": payload, "type": "text"},
                        cipher_manager=self.cipher, cipher_enabled=True, allow_legacy_v1=True,
                    )

    def test_legacy_v1_with_cipher_enabled_needs_a_cipher(self):
        with self.assertRaises(ValueError):
            unwrap_inbound(
                {"payload": json.dumps(self.good), "type": "text"},
                cipher_manager=None, cipher_enabled=True, allow_legacy_v1=True,
            )


class LegacyRelayFrameTests(unittest.TestCase):
    """A frame from a pre-3.2.0 device on the relay: {"payload", "type"} only."""

    def setUp(self):
        self.cipher = _cipher()

    def test_refused_by_default_with_a_recognisable_error(self):
        frames = [
            {"payload": json.dumps(_blob(self.cipher, "old")), "type": "text"},
            {"payload": "plain old text", "type": "text"},
            {"payload": '{"payload": "looks nested but has no version"}', "type": "text"},
            {"payload": "[1, 2]", "type": "text"},
        ]
        for frame in frames:
            with self.subTest(frame=frame):
                with self.assertRaises(protocol_v2.LegacyMessageRejected) as raised:
                    extract_transport_envelope(frame)
                self.assertIn("legacy v1", str(raised.exception))

    def test_opt_in_delivers_an_encrypted_v1_frame(self):
        frame = {"payload": json.dumps(_blob(self.cipher, "old device")), "type": "text"}
        envelope = extract_transport_envelope(frame, allow_legacy_v1=True)
        self.assertEqual(
            unwrap_inbound(
                envelope, cipher_manager=self.cipher, cipher_enabled=True,
                replay_cache=ReplayCache(), allow_legacy_v1=True,
            ),
            ("old device", "text"),
        )

    def test_opt_in_delivers_plain_v1_text_verbatim(self):
        for text in ("plain old text", '{"payload": "copied JSON"}', "[1, 2]", "7"):
            with self.subTest(text=text):
                envelope = extract_transport_envelope(
                    {"payload": text, "type": "text"}, allow_legacy_v1=True
                )
                self.assertEqual(
                    unwrap_inbound(envelope, cipher_enabled=False, allow_legacy_v1=True),
                    (text, "text"),
                )

    def test_opt_in_at_extraction_alone_is_not_enough(self):
        envelope = extract_transport_envelope(
            {"payload": "plain old text", "type": "text"}, allow_legacy_v1=True
        )
        with self.assertRaises(protocol_v2.LegacyMessageRejected):
            unwrap_inbound(envelope, cipher_enabled=False)

    def test_opt_in_does_not_change_v2_handling(self):
        sender = {"device_id": "dev-a", "send_counter": 0}
        frame = build_transport_frame(
            wrap_outbound(
                payload="new", payload_type="text", config_data=sender,
                cipher_manager=self.cipher, cipher_enabled=True,
            ),
            payload_type="text",
        )
        cache = ReplayCache()
        for _ in range(2):
            envelope = extract_transport_envelope(frame, allow_legacy_v1=True)
            self.assertEqual(envelope["v"], 2)
        self.assertEqual(
            unwrap_inbound(
                envelope, cipher_manager=self.cipher, cipher_enabled=True,
                replay_cache=cache, allow_legacy_v1=True,
            ),
            ("new", "text"),
        )
        with self.assertRaises(ValueError):
            unwrap_inbound(
                envelope, cipher_manager=self.cipher, cipher_enabled=True,
                replay_cache=cache, allow_legacy_v1=True,
            )

    def test_unbound_and_v1_refusals_share_the_legacy_error_type(self):
        now = int(time.time() * 1000)
        unbound = {
            "v": 2, "type": "text", "senderDeviceId": "dev", "counter": 1, "ts": now,
            "payload": json.dumps(_blob(self.cipher, "x")),
        }
        with self.assertRaises(protocol_v2.LegacyMessageRejected):
            unwrap_inbound(unbound, cipher_manager=self.cipher, cipher_enabled=True)
        with self.assertRaises(protocol_v2.LegacyMessageRejected):
            unwrap_inbound({"payload": "x", "type": "text"})
        with self.assertRaises(protocol_v2.LegacyMessageRejected):
            decrypt_legacy_blob("{}", cipher_manager=self.cipher)


class ClockSkewTests(unittest.TestCase):
    def _envelope(self, ts):
        return {
            "v": 2, "type": "text", "senderDeviceId": "dev", "counter": 1,
            "ts": ts, "payload": "x",
        }

    def test_skew_is_measured_at_the_receive_timestamp(self):
        now = int(time.time() * 1000)
        sent = now - 30 * 60 * 1000
        # Sent half an hour ago, started arriving a second later: accepted,
        # however long the transfer then took.
        self.assertEqual(
            unwrap_inbound(self._envelope(sent), received_at_ms=sent + 1000), ("x", "text")
        )
        with self.assertRaises(protocol_v2.ClockSkewRejected):
            unwrap_inbound(self._envelope(sent))

    def _encrypted(self, cipher, counter):
        config = MagicMock()
        config.data = {"device_id": "dev", "send_counter": counter - 1}
        return wrap_outbound(
            payload="x", payload_type="text", config_data=config.data,
            cipher_manager=cipher, cipher_enabled=True,
        )

    def _skew_of(self, envelope, cipher, cache, received_at_ms):
        try:
            unwrap_inbound(
                dict(envelope), cipher_manager=cipher, cipher_enabled=True,
                replay_cache=cache, received_at_ms=received_at_ms,
            )
        except protocol_v2.ClockSkewRejected:
            return "skew"
        except ValueError:
            return "refused"
        return "accepted"

    def test_with_encryption_only_a_genuine_new_message_reports_skew(self):
        cipher, cache = _cipher(), ReplayCache()
        envelope = self._encrypted(cipher, 5)
        late = envelope["ts"] + 11 * 60 * 1000
        # Sent by a device whose clock is wrong: the user is told.
        self.assertEqual(self._skew_of(envelope, cipher, cache, late), "skew")
        # Refused without being recorded, so it does not count as seen.
        self.assertTrue(cache.would_accept("dev", envelope["counter"]))
        # The relay replays a frame that was delivered earlier: refused, but
        # not reported as a clock problem.
        self.assertEqual(self._skew_of(envelope, cipher, cache, envelope["ts"]), "accepted")
        self.assertEqual(self._skew_of(envelope, cipher, cache, late), "refused")
        # An old timestamp on a frame that does not authenticate: the same.
        forged = dict(self._encrypted(cipher, 6), ts=envelope["ts"] - 11 * 60 * 1000)
        self.assertEqual(self._skew_of(forged, cipher, cache, envelope["ts"]), "refused")
        other_key = self._encrypted(_cipher(), 7)
        self.assertEqual(
            self._skew_of(other_key, cipher, cache, other_key["ts"] + 11 * 60 * 1000), "refused"
        )

    def test_window_is_ten_minutes_either_way(self):
        self.assertEqual(MAX_CLOCK_SKEW_MS, 600_000)
        base = 1_780_000_000_000
        for offset, accepted in ((599_000, True), (601_000, False), (-599_000, True), (-601_000, False)):
            with self.subTest(offset=offset):
                call = lambda: unwrap_inbound(  # noqa: E731
                    self._envelope(base + offset), received_at_ms=base
                )
                if accepted:
                    call()
                else:
                    with self.assertRaises(protocol_v2.ClockSkewRejected):
                        call()

    def test_skew_notice_is_claimed_once_per_process(self):
        with patch.object(protocol_v2, "_skew_notice_claimed", False):
            self.assertTrue(protocol_v2.claim_clock_skew_notice())
            self.assertFalse(protocol_v2.claim_clock_skew_notice())
            self.assertFalse(protocol_v2.claim_clock_skew_notice())


def _load_previous_release():
    """utils/protocol_v2.py as shipped in the previous release, or None."""
    repo_path = "ClipCascade_Desktop/src/utils/protocol_v2.py"
    try:
        source = subprocess.run(
            ["git", "show", f"{PREVIOUS_RELEASE}:{repo_path}"],
            cwd=SRC_ROOT, capture_output=True, check=True, timeout=30,
        ).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError):
        return None
    spec = importlib.util.spec_from_loader("previous_release_protocol_v2", loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, f"{PREVIOUS_RELEASE}:{repo_path}", "exec"), module.__dict__)
    return module


class PreviousReleaseInteropTests(unittest.TestCase):
    """Messages must cross between this build and the previous release."""

    @classmethod
    def setUpClass(cls):
        cls.previous = _load_previous_release()
        if cls.previous is None:
            raise unittest.SkipTest(
                f"commit {PREVIOUS_RELEASE} is not available (shallow clone or no git)"
            )

    def setUp(self):
        self.cipher = _cipher()
        self.texts = ["hello", "Grüße — 你好 \U0001f30d", "", "x" * 100_000, '{"payload": "json"}']

    def _crossing(self, wrap_module, unwrap_module, cipher_enabled):
        sender = {"device_id": "sender-device", "send_counter": 0}
        cache = unwrap_module.ReplayCache()
        for text in self.texts:
            envelope = wrap_module.wrap_outbound(
                payload=text, payload_type="text", config_data=sender,
                cipher_manager=self.cipher, cipher_enabled=cipher_enabled,
            )
            # Through the relay frame and a JSON round trip, as on the wire.
            frame = json.loads(json.dumps(
                wrap_module.build_transport_frame(envelope, payload_type="text")
            ))
            received = unwrap_module.extract_transport_envelope(frame)
            self.assertEqual(
                unwrap_module.unwrap_inbound(
                    received, cipher_manager=self.cipher, cipher_enabled=cipher_enabled,
                    replay_cache=cache, local_device_id="receiver-device",
                ),
                (text, "text"),
            )
            with self.assertRaises(ValueError):
                unwrap_module.unwrap_inbound(
                    received, cipher_manager=self.cipher, cipher_enabled=cipher_enabled,
                    replay_cache=cache, local_device_id="receiver-device",
                )

    def test_previous_release_to_this_build(self):
        for cipher_enabled in (True, False):
            with self.subTest(cipher_enabled=cipher_enabled):
                self._crossing(self.previous, protocol_v2, cipher_enabled)

    def test_this_build_to_previous_release(self):
        for cipher_enabled in (True, False):
            with self.subTest(cipher_enabled=cipher_enabled):
                self._crossing(protocol_v2, self.previous, cipher_enabled)

    def test_previous_release_accepts_the_floored_counter_after_small_ones(self):
        # A peer still holds this device's small pre-upgrade counters.
        cache = self.previous.ReplayCache()
        now = int(time.time() * 1000)
        for counter in (1, 2, 3):
            self.assertTrue(cache.accept("sender-device", counter))
        saved = set(protocol_v2._floored_device_ids)
        protocol_v2._floored_device_ids.clear()
        self.addCleanup(protocol_v2._floored_device_ids.update, saved)
        sender = {"device_id": "sender-device", "send_counter": 3}
        envelope = wrap_outbound(payload="after upgrade", payload_type="text", config_data=sender)
        self.assertGreater(envelope["counter"], now * 1000)
        self.assertEqual(
            self.previous.unwrap_inbound(envelope, replay_cache=cache),
            ("after upgrade", "text"),
        )

    def test_this_build_refuses_what_the_previous_release_refused(self):
        legacy = {"payload": json.dumps(_blob(self.cipher, "old")), "type": "text"}
        for module in (self.previous, protocol_v2):
            with self.subTest(module=module.__name__):
                with self.assertRaises(ValueError):
                    module.unwrap_inbound(
                        module.extract_transport_envelope(legacy),
                        cipher_manager=self.cipher, cipher_enabled=True,
                    )


if __name__ == "__main__":
    unittest.main()
