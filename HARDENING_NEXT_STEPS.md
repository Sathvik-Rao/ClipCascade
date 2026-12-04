# ClipCascade hardening handoff

Branch `hardening/security-baseline`. Independent audit (2026-07-16) found over-claiming; blockers below were fixed in a follow-up patch. Remaining items are honestly **not** "fully done."

## Upstream 3.5.1 merge (2026-12-04)

Branch `hardening/merge-upstream-3.5.1` merges upstream `v3.5.1` (`2f027d8`) into
this fork. Every hardening rule above was kept: protocol v2 inside `payload`, v1
and unbound ciphertext refused, CCB1 never advertised, `_cc_control` frames
dropped, secrets in the OS keyring under the same service and account names,
cleartext only to loopback / RFC1918 / `100.64.0.0/10` / `*.ts.net`, CSP
`script-src 'self'`, and fail-closed startup on missing secrets.

**Wire changes a deployment will notice.** New clients send
`x-clipcascade-no-self-echo: true` and `x-clipcascade-receive-limit` on CONNECT
and put `metadata.contentSizeBytes` in each frame. An older server ignores all
three and keeps echoing a client's own message back to it; the new client drops
that echo as self-originated. New server: P2S now enforces
`CC_MAX_WS_CONNECTIONS_PER_USER` (P2P already did), refuses a second
SUBSCRIBE on the same STOMP session, and rejects a socket whose login session
has ended. A refused CONNECT gets no STOMP ERROR frame; the client times out
and retries, as it already did for other refused frames.

**Interop, checked by hand on 2026-12-04** (scratch harness driving the real
`STOMPManager`, not in CI):

| Case | Result |
|------|--------|
| Desktop `v3.2.0-hardened.4` ↔ merged desktop, through the old server and through the merged server | Text, Unicode, image and files delivered both ways; a replayed frame and a v1 frame refused |
| Old desktop ↔ old desktop through the merged server | Same |
| Desktop ↔ mobile ciphertext | Frames from each runtime decrypted and validated by the other (text, Unicode, image, files); replay refused |
| Live Mac ↔ Windows clients through the production server | Marker text arrived both ways |
| Merged server, `CC_MAX_WS_CONNECTIONS_PER_USER=3` | Fourth CONNECT refused; a duplicate SUBSCRIBE adds no second delivery |

**Fixed after review of the merge.**

| Was | Now |
|-----|-----|
| Spring's `ForwardedHeaderFilter` rewrote `getRemoteAddr()` from the left-most `X-Forwarded-For`, so a client behind the reverse proxy chose its own brute-force key | The resolver unwraps to the container request and applies the right-most-untrusted-hop rule; `reverse-proxy/compose.yml` sets `CC_TRUSTED_PROXY_CIDRS` |
| `SessionCreationPolicy.ALWAYS` set a session cookie on `/health` and every static asset | `IF_REQUIRED` |
| The JDBC session cookie ignored `server.servlet.session.cookie.*` | Built from `ServerProperties`; `SameSite=Lax` by default, `Secure` when configured |
| P2S ignored the per-user connection cap and allowed duplicate subscriptions | Both enforced in the STOMP inbound interceptor |
| A websocket outlived the login session it was opened with | Checked on connect against the JDBC or in-memory session registry |
| Recipient updates were sent while holding the delivery lock | Snapshots taken under the lock, sent after it |
| A large frame could hit the fixed send time limit | Time limit scales with `CC_MAX_MESSAGE_SIZE_IN_MiB` |
| `/latest-server-version` fetched GitHub on every call | One-hour cache, five-minute back-off after a failure |
| API calls answered 500 for bad input or a missing entity | 400 for invalid input, 404 for a missing entity, 500 otherwise |
| P2P signaling had no rate limit by default (`-1`) | 50 messages per second per session |
| The login form needed `FormDataEvent` | Falls back to hashing on submit |
| CI checked published compose ports by text match and never rendered the reverse-proxy overlays | `docker compose config --format json` checked with `jq`; every overlay rendered and checked for loopback-only ports |
| The npm audit exception for Metro's dependency matched by name only | Fails if that package becomes reachable outside `metro` |
| Android build broke after the merge (`sendToReactNative` does not exist here) | Event emitted directly |
| Mobile: size checked after decoding; fetch followed cross-origin redirects; `file://` and own-provider attachment URIs read; tile crashed on Android 14+; P2P cleared local state before authenticating; unchecked file names, peer IDs and donation links; 40 MP+ images decoded in full; update check ran with notifications off | Each fixed with a test where the code is JavaScript; Kotlin changes compile but were not run on a device |
| Desktop: Pillow could hand a received EPS to Ghostscript; images decoded before the size check; WebSocket handshake and login followed redirects (cookie and password could leave the configured origin); P2P skipped envelope checks with the cipher off; no file-count cap, file sizes read before checking; quadratic renaming of colliding names; Windows-unsafe names accepted; oversized STOMP frames parsed; a forged P2P message cancelled the current transfer; unbounded peer lists, IDs, keys and trust file; control characters printed by the CLI; update check ran with notifications off | Each fixed with a unit test; old and new desktop clients still interoperate through both servers |
| macOS one-file app extracted to `$TMPDIR`, which macOS purges after a few days; a long-running client then lost its CA bundle and stopped reconnecting (seen 2026-11-17) | One-folder app bundle |

**Upstream code audit (2026-12-04).** Every upstream change merged here
(`fd2cbbc..2f027d8`, 16 commits, 191 files) was read for malicious or
data-stealing code: server, CI and release scripts, desktop, mobile, dependency
changes, and the added binaries (Glyphicons and Roboto Mono fonts, three PNG
icons). None found. Clipboard data, credentials, keys and cookies go only to the
configured server and its peers. The risky upstream pieces are not in this
tree: the Shizuku shell helper and log reader, the CCB1 binary path, and the
release workflow that put a commit message into a shell step. Still worth
doing: pin the third-party actions in this fork's workflows to commit hashes;
`CC_UPDATE_CHECK_ENABLED` defaults to true, so a default server still fetches
`version.json` from GitHub; upstream's Windows MSI installs into `C:\ClipCascade`,
where any local account can replace the executable unless the folder's
permissions are tightened.

The desktop Donate menu now opens only `https` links on the same allowlist as
mobile.

**Left open from that review:** replay windows are not persisted across restarts;
inbound sharing has no per-type toggles; received files get no quarantine or
Mark-of-the-Web; `169.254.0.0/16` is not treated as private; mobile has dead
code and unused provider paths; a refused CONNECT gets no ERROR frame; a revoked
session is not re-checked after the transaction that revoked it commits; the
desktop trust file keeps 64 devices and drops the oldest, so a peer in the same
account can push trusted devices back to first-use trust by announcing many new
ones; login no longer follows an `http://` to `https://` redirect, so the server
URL must be the final address.

## Verified done

| Area | Status |
|------|--------|
| Baseline self-host secrets / docker / XSS / cookie | Done |
| Desktop OS keyring + migration tests | Done |
| Mobile Keystore/Keychain secrets + fail-closed logout | Done |
| Password modal + server current-password check | Done |
| Protocol v2 envelope + replay + bound metadata | Done (desktop↔mobile wire unified on bound inner JSON) |
| Desktop P2P signed signaling + trust store (TOFU) | Done (pinned PEM verify after announce) |
| READ_LOGS logcat path removed | Done |
| Share + QS tile + notification action + in-app capture button | Done |
| CSP `script-src 'self'` (no script unsafe-inline) | Done (after unlock-form fix) |
| Version 3.2.0 app surfaces + `check-versions.py` | Done |
| CI: versions, server, mobile jest, desktop tests, android assemble job, SBOM artifact, trivy | Present |

## Tailscale / private mesh (supported)

- Desktop + mobile allow HTTP to Tailscale CGNAT / `*.ts.net` / RFC1918
- Android network security config permits cleartext app-wide (it can only
  scope by domain, and a Tailscale server is normally a literal 100.x), so
  `networkPolicy.js` is the actual gate — see the partial table below
- Docs: `docs/TAILSCALE.md`, compose overlay `docker-compose.tailscale.yml`

## Still partial / not done (do not claim otherwise)

| Area | Reality |
|------|---------|
| **Desktop → iOS encrypted sync** | **Fix applied, not yet confirmed on a device.** Desktop emitted a 16-byte GCM nonce (PyCryptodome's default when none is passed); Apple's CryptoKit `AES.GCM.Nonce(data:)` accepts only 12, so every encrypted message was undecryptable on iOS. `cipher_manager.py` now emits 12 bytes, which Android and desktop also accept, and decryption stays length-agnostic so older 16-byte messages still open. Still needs a real iOS device to confirm end to end — nobody here could execute CryptoKit. |
| Desktop↔mobile interop test | `ClipCascade_Desktop/src/tests/protocol_corpus.json` is one accept/reject corpus driven through both `protocol_v2.py` and `protocolV2.js`, cipher-off. Real ciphertext between the two runtimes was checked by hand on 2026-12-04 (see the 3.5.1 section) but is **still not in CI**. |
| Interactive P2P pairing UI | **TOFU** only — first validly self-signed `DEVICE_ANNOUNCE` is auto-trusted; no pin/dialog. Blast radius is limited by the server scoping each signaling room to one authenticated account (`P2PWebSocketHandler.java:84,266,279`), so joining needs that account's credentials — but a malicious *server* can still inject a device. The `p2p_require_pairing` config flag was **removed**: it was never read, so it implied a control that did not exist. |
| Mobile P2P **signed** signaling | **Not implemented** — mobile still sends unsigned OFFER/ANSWER/ICE; desktop rejects them. |
| Desktop↔mobile P2P mesh | Broken until mobile signs; **use P2S over Tailscale** (recommended). `server_mode` is fetched from the server, so a server can push clients into P2P where this silently cannot work. |
| Cipher-off mode | v2 metadata (sender/counter/ts) is **unauthenticated** when `cipher_enabled=false`; replay protection there is not meaningful. Documented, not fixed. |
| Android cleartext scope | `network_security_config.xml` permits cleartext at the **base config**, because Android can only scope by domain and a Tailscale server is normally a literal `100.x`. `networkPolicy.js` is the only real gate — no defence in depth below it. |
| DNS-based mesh bypass | `networkPolicy.js` checks the URL **string**, never the resolved IP, so `http://evil.localhost` (or a rebinding answer) still passes. |
| Mobile IPv6 mesh | Tailscale IPv6 (`fd7a:115c:a1e0::/48`) is rejected — the module is IPv4-only. Fails closed, but the "private mesh" claim is IPv4-only in practice. |
| True multi-GB binary streaming | Still base64 + fragment; not raw byte streams. |
| Desktop P2P stream cap | Peer-declared `wireSizeInBytes` can now only **lower** the cap, never raise it (clamped to `limit * 4`). STOMP frames over eight times the receive limit (plus 64 KiB) are dropped before parsing since 2026-12-04, but websocket-client still reads the whole frame into memory first. |
| Mobile fragment DoS caps | Desktop's validator is ported: UUID id, safe-integer index/total, `MAX_RECEIVING_FRAGMENTS` 4096. Since 2026-12-04 a fragment count that cannot fit the local receive limit is refused too. |
| Password-change rate limiting | `updateOwnPassword` never touches `BruteForceProtectionService`. BCrypt strength 12 → an authenticated caller can burn CPU, and a session-hijacker can brute-force the current password unthrottled. |
| Server password strength | Cannot be enforced: all clients pre-hash, so `UserValidator` only ever sees a 128-hex string. `minlength=12` in the UI is advisory. |
| Session cookie flags | `SameSite=Lax` by default since 2026-12-04, and the JDBC session cookie honours `server.servlet.session.cookie.*`. `reverse-proxy/compose.yml` sets the forward-headers strategy and `Secure`; the plain `docker-compose` setup does not, which suits HTTP over Tailscale but leaves JSESSIONID without `Secure` behind any other TLS proxy unless `SERVER_SERVLET_SESSION_COOKIE_SECURE=true` is set. |
| `/donate` open redirect | Server still redirects to the `funding` field fetched from GitHub with no scheme/host allowlist; default-off (`CC_DONATIONS_ENABLED=false`). The mobile app opens only `https` links on an allowlisted host since 2026-12-04. |
| Desktop update check | Since 2026-12-04 no request is made while update notifications are off (desktop and mobile). With them on, clients still fetch `version.json` from GitHub once a day. |
| iOS native CI | No macOS/`xcodebuild` job. |
| Provenance attestations | Docs only; no SLSA/attest on tags. |
| `style-src 'unsafe-inline'` | Still required for legacy inline styles. |
| Username change | Still uses `prompt()`. |
| FloatingActivity class | Still in APK (unused, not launched, `exported="false"`). |
| pip-audit / Trivy | Soft-fail (`|| true` / exit-code 0). `npm audit` does gate. |
| README | Some historical ADB/READ_LOGS text may remain marked deprecated. |

## Fixed in the fourth review pass (2026-07-18)

Four independent reviews audited
the branch after it had been called merge-ready. Two P0s and eight P1s, several of
them self-inflicted. Every fix below has a regression test.

| Was | Now |
|-----|-----|
| **P0 — sync was broken in the default configuration.** Clients published a flat v2 envelope, but the server rebuilds relayed messages from three getters on `ClipboardData`, dropping `v`/`senderDeviceId`/`counter`/`ts`. Receivers saw no `v`, called it legacy v1, and refused it. Protocol v2 had therefore **never been in effect over P2S** — it silently degraded to v1 until strict-v1 rejection turned the no-op into an outage | Clients nest the envelope inside `payload`, which the server relays verbatim. Matches what P2P always did, and works against old unpatched servers too |
| **P0 — one P2P frame disabled protocol v2 globally (mobile).** No fragment-metadata validation, so `receivingFragments[id][index]` with `id="__proto__"` wrote `Object.prototype.allowLegacyV1`; a destructuring default fires only on `undefined`, so the inherited value won on both transports | Desktop's validator ported, fragment map is null-prototype, `allowLegacyV1` read as an own property and passed explicitly |
| `CC_TRUSTED_PROXY_CIDRS` shipped as `10.0.0.0/8,172.16.0.0/12` — the ranges where *clients* live, so any LAN client could choose its own lockout key | Single-host example, with the reason spelled out |
| Duplicate `X-Forwarded-For` lines: `getHeader()` returns the **first**, which is the client's | All values joined via `getHeaders()`, then walked right-to-left |
| `203.0.113.050`, `::::`, `1.2.3.4:5678` all passed as distinct lockout keys | Hops canonicalised through `InetAddress`; leading zeros and malformed IPv6 refused; unusable right-most hop fails closed to the socket peer |
| Trusted-proxy path had **zero** tests — all five ran with the header ignored | 12 cases covering duplicates, ports, spellings, all-trusted, junk |
| H2 password guard matched only `jdbc:h2:file:`, so `jdbc:h2:~/x` booted with an empty password (and `CIPHER=AES` with no key) | Detected by exclusion of `jdbc:h2:mem:` |
| Desktop allowed cleartext to the **public `ts.net` apex**; mobile already refused it | Suffix-only on both |
| Three sibling compose files still published `0.0.0.0:8080` while CI checked only two | All bound to `CC_BIND_ADDRESS` (loopback default); CI asserts every file |
| `cipher_enabled` with no cipher manager returned ciphertext **as plaintext** | Fails closed |
| Desktop/mobile disagreed on 4 of 34 envelopes (int-vs-float, present-null) | Shared corpus run by both suites; whole-valued floats normalised, since JSON.parse cannot distinguish `5.0` from `5` |
| RN's regex URL polyfill rejected uppercase schemes, so `HTTPS://` failed on device but passed in jest | Scheme lowercased; the URL suite now runs against **both** parsers |
| Keyring migration stripped secrets from disk whether or not they were stored — a headless box silently lost a working login | Only keys actually persisted are stripped |
| A keyring read error minted a **new device identity** each launch, so TOFU never converged | Read errors raise instead of regenerating |
| Peer-declared `wireSizeInBytes` set the cap meant to bound it | Clamped |
| Announce branch relayed an attacker-supplied `fromPeerId` when the session was unregistered | Server-assigned id required |
| CSP `connect-src ws: wss:` allowed a socket to any host | Enumerated from `CC_ALLOWED_ORIGINS` |
| Redirects were followed without re-checking the mesh policy; mobile cold-start restored a stored URL without validating it | Redirects disabled; cold start re-validates |

Tests: desktop 35 → 49, mobile 28 → 54, server 14 → 26.

## Fixed in the second review pass (2026-07-17)

Findings from an adversarial re-review, each with a regression test:

| Was | Now |
|-----|-----|
| **v1 downgrade**: deleting `"v"` skipped replay, counter, timestamp, self-origin, and binding checks entirely | v1 rejected unless `allow_legacy_v1` is set (desktop); mobile is strict-only |
| **`bound: false` bypass**: the flag sits outside the AEAD, so flipping it skipped the metadata check and let sender/counter/ts be rewritten | Un-bound ciphertext rejected under the same opt-in |
| **Replay-cache eviction**: one global 2048-entry window, so junk senders evicted a victim's history and let a captured message replay cleanly | Per-sender window, bounded sender count |
| **Pre-auth replay poisoning**: replay state was updated before the AEAD verified, so one forged message pinned a victim's counter and stalled it | Replay state is touched only after the ciphertext authenticates |
| **`<certificates src="user" />`** app-wide — no NSC existed before, so this *added* user-CA trust and made HTTPS interception easier | System CAs only |
| **Exported-activity capture proxy**: any app could `startActivity(MainActivity, ACTION_CAPTURE_CLIPBOARD)` and have ClipCascade read + transmit the clipboard, working around the Android 10+ background-read block | Internal actions require a token from private storage; the dead `capture_clipboard_now` branch removed |
| **`100.064.0.1` allowed as CGNAT**: `Number('064')` is 64 but WHATWG reads octal 52 → public IP over cleartext. Tests ran Node's parser; RN ships a regex polyfill | Leading-zero octets rejected; `ts.net` apex no longer matches |
| **`CC_ALLOWED_ORIGINS=*` accepted** → CSWSH on both WS endpoints | Startup fails with an explanation |
| **Left-most `X-Forwarded-For`** → clients behind a proxy could forge their IP and defeat brute-force limits | Right-most untrusted hop; `CC_TRUSTED_PROXY_CIDRS` documented |
| **0.0.0.0 bind** on the Tailscale overlay (Compose *appends* `ports`, so an overlay could not fix it) | Base compose owns the bind; defaults to `127.0.0.1` |
| Desktop `" http://evil.com"` and `http://[::ffff:8.8.8.8]` bypassed the public-HTTP block | Both rejected |
| `curl .../main/install.sh \| sh` in CI | Pinned `anchore/sbom-action` |
| Migrate + Tailscale compose never validated in CI | Both validated; bind address asserted |
| AES mocked as `jest.fn()` → every protocol test vacuous | Real AES-256-GCM via node crypto |

## Fixed in the third review pass (2026-07-18)

The second pass's fixes were themselves reviewed adversarially. Two of them were
bypassable:

| Was | Now |
|-----|-----|
| **The v1 rejection was bypassable on P2P.** `unwrap_inbound` only runs when the payload is a dict containing `payload`; a pre-3.2.0 peer's bare `{nonce,ciphertext,tag}` blob has no such key and fell through to a direct decrypt with no version, counter, timestamp, or binding. It never consulted `allow_legacy_v1`, so it was *more* permissive than the v1 path that had just been closed. One blob replayed five times through `P2PManager._receive` was accepted five times | All legacy decrypts route through `protocol_v2.decrypt_legacy_blob`, refused unless opted in. Mobile refuses outright. STOMP was already clean |
| **Forwarded headers still let a client choose its own address.** Right-most hop selection was right, but the resolver looped over eleven header candidates; when `X-Forwarded-For` was absent or all hops were trusted (the ordinary LAN case) it fell through to `Proxy-Client-IP`, `HTTP_VIA` and friends, which no proxy overwrites | One header only (`CC_FORWARDED_HEADER`, default `X-Forwarded-For`), falling back to the socket peer. Hops must be IP literals, so a hostname no longer reaches `InetAddress.getByName` |
| Desktop accepted counters above 2^53-1, diverging from mobile; one absurd counter pinned a sender's window and wedged that device until restart | Bounded to `Number.MAX_SAFE_INTEGER` |
| Mobile envelope validation accepted `0`, `-1`, and fractional counters | Parity with `protocol_v2.py` |
| Unused `encrypt`/`decrypt` helpers remained next to the closed path | Removed |

**Lesson recorded for the next pass:** the second pass's tests drove
`unwrap_inbound` directly and never exercised a transport's receive path, which
is exactly where the bypass lived. Test the reachable entry point, not just the
helper.

Tests: desktop 22 → 34, mobile 13 → 28, server 4 → 14.

## Next steps

```text
Do NOT claim remaining work is done. Priority:
1. Confirm the 12-byte GCM nonce on a real iOS device. The emit side is fixed
   (cipher_manager.py) but CryptoKit was never executed here, so it is reasoned
   from Apple's contract rather than observed.
2. Put a desktop<->mobile ciphertext test in CI. It was checked by hand on
   2026-12-04; each suite still only tests itself.
3. Mobile P2P Ed25519 (or HMAC) signed signaling matching desktop device_trust.
4. Interactive pairing UI (or document TOFU as intentional).
5. Rate-limit updateOwnPassword.
6. iOS CI if certificates available; release provenance on tags.
7. Drop style-src unsafe-inline after scrubbing inline styles.

Verify: scripts/check-versions.py, desktop unittest, mobile jest, mvnw test.
Cross-test: encrypted v2 clipboard desktop<->mobile on P2S, on real devices.
```
