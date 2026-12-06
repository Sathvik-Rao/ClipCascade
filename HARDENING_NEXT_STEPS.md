# ClipCascade hardening handoff

Branch `hardening/security-baseline`. Independent audit (2026-07-16) found over-claiming; blockers below were fixed in a follow-up patch. Remaining items are honestly **not** "fully done."

## Sign-in format 2 (2026-12-06)

Closes the first open item of the review below: the login credential and the clipboard
encryption key are now derived separately. Design, protocol and reasoning:
[`docs/LOGIN_FORMAT_2.md`](docs/LOGIN_FORMAT_2.md).

**Sign-in format 2**

- Clients no longer send an unsalted SHA3-512 of the password. They send a credential derived
  with PBKDF2-HMAC-SHA256 over 664,937 iterations, salted with a fixed label and the username,
  then put through one more labelled HMAC step. Guessing the password from it now costs as much
  as guessing it from the encryption key; before, each guess cost one SHA3. The encryption key
  is unchanged, so updated and not-yet-updated devices keep decrypting each other's clipboard.
- The server stores the credential as `{login2}` followed by its BCrypt hash (cost 12) in the
  existing password column: no schema change, the same on H2 and PostgreSQL. An account keeps
  its old value until its first sign-in with the typed password on an updated app or on the web
  page. The server then answers `409`, the client repeats the request once with the old value
  added, and the server stores format 2 in its place. Sessions are not touched.
- Mixed versions fail closed. The server refuses a sign-in without `login_format=2` with `426`
  before checking anything (older apps show an error such as "Login failed: 426"). An updated app finds no format
  marker on an older server's login page and sends nothing. An app that has signed in to an
  account with format 2 refuses a later request for the old value, which only a server restored
  from a backup, or a hostile one, would make. Signing in again automatically never sends the
  old value.
- A saved format 1 login (encryption off with "save password") is discarded once, and the app
  asks for the password.
- Every route that sets a password takes only a format 2 credential and refuses a SHA3 digest.
  The initial administrator from `CC_INITIAL_ADMIN_PASSWORD` is stored in format 2.
- The username salts the credential, so a rename needs a password for the new name:
  `/admin/update-username` takes `newPassword`, and for the administrator's own account also
  `currentPassword`. The account page asks for them in a dialog instead of the browser's
  `prompt()`; renaming another user on the admin page sets a new password for them.
- The reverse-proxy `check_connection.py` signs in with format 2 and moves a format 1 account
  the same way.

**Server**

- A failed sign-in no longer leaves the submitted form in the session. Since Spring Security 6.5
  (Spring Boot 3.5, which this branch uses; upstream 3.5.1 is on 3.4), the exception that the
  default failure handler keeps in the session carries the failed request. With
  `CC_SESSION_PERSISTENCE_ENABLED=true` the password field of a failed attempt, the SHA3 digest of
  the mistyped password, was written to the session table and stayed there after the next
  successful sign-in. The failure handler no longer stores the exception, a successful sign-in
  removes one left in its session, and at start a server with persistent sessions deletes such
  records that an earlier build left.

**Security review**

A separate security review of the change found no bypass, downgrade or credential leak, and two
low-severity flaws in the move from format 1, both fixed:

- An account moves to format 2 only when its username was submitted exactly as stored. Spring
  Security trims the username before it looks the account up, while every client derives the
  credential from the name as typed. A move started with `alice ` therefore stored a credential
  that only `alice ` could match, and every device that typed `alice` was refused from then on
  as if its password were wrong. Such a move is now rejected like a wrong password, and the
  account stays in format 1.
- The move is written only if the stored password is still the value that was checked. Before,
  a password that an administrator set while a sign-in was being checked was silently replaced.

The Android username field also no longer autocorrects or spell-checks, like the web pages, so
the keyboard does not add the trailing space that set off the first flaw.

**Tests**

- Server: the credential against fixed vectors and the JDK's own PBKDF2; the password encoder;
  sign-in, the move from format 1, a refused move, `426`, `400`, sign-up, password changes and
  renames against an H2 database in PostgreSQL mode with sessions kept in it, including a check
  that no attempt leaves its values in a session. A move under a padded username is refused and
  leaves the account in format 1, and a move after the stored value changed fails and keeps the
  new value. CI also runs the web pages' credential code under Node against the same vectors
  (`src/test/js/login-credential.test.mjs`).
- Desktop and mobile: the vectors, every server answer above, the remembered moved accounts,
  discarded format 1 logins, and signing in again with a saved credential.
- End to end, on a build of the same change: a local server started on a database that the server
  before this change had written (format 1 accounts, sessions kept in the database, one failed
  sign-in kept in a session): the failed sign-in record was removed at start. An older desktop
  whose session was kept went on syncing; a fresh sign-in from it got `426`. Updated desktops
  moved accounts at their first sign-in and synced encrypted text with each other and with that
  older desktop in every direction. The Android release build, on an Android 15 emulator, moved an
  account, refused a wrong password, signed in again, and synced encrypted text with a desktop
  both ways. On the web pages (served from `localhost`, so through Web Crypto) the admin account
  was moved at sign-in, changed its password and renamed itself; a user was added, given a new
  password and renamed, and each result was checked by signing in from a desktop. On a page served
  over plain HTTP only the derivation was run: it matched the vectors in plain JavaScript.
  `check_connection.py` and the API.md login example each moved an account. At the end every
  account was in format 2 and no session held a failed sign-in.

**Still open**

- PBKDF2 is not memory-hard. Anyone who sees the credential or the database can still try
  passwords offline at 664,937 iterations per guess, so only a long random password is safe.
- Until an account has been moved, a `409` tells a guesser that it exists (rate limited like
  any sign-in). An administrator can move an account nobody uses by setting a new password.
- The iOS app runs the JavaScript PBKDF2 fallback, twice per sign-in with encryption on; one run
  took about 8 seconds under Node on a Mac. It was not built or measured on a phone.
- A hostile server can still read a password typed into the web pages it serves, and can ask a
  freshly installed app for the old value once.
- Format 2 on Android was checked on an emulator only, not on a real phone.
- The other open items of the review below are unchanged.

## Review of the changes against upstream 3.5.1 (2026-12-04)

Fixes from an independent review (2026-12-04) of everything this branch changes against upstream
v3.5.1.

**Server**

- A session that has not logged in expires after about 30 minutes; after login,
  `CC_SESSION_TIMEOUT` applies. With `CC_SESSION_PERSISTENCE_ENABLED=true`, expired sessions are
  deleted from the database every minute (before, never, so requests to the login page without a
  cookie grew the table without bound).
- An open WebSocket closes when the login session it was opened with ends: logout, expiry or
  revocation (before, expiry left it open). A connected socket keeps its session from expiring
  while idle. The periodic check closes a socket only when two rounds in a row (20 s apart) miss
  its login: logging in again on a session kept in the database hides it from one round.
- The admin page can no longer change the admin's own password; the account page, which asks
  for the current password, does that.
- The per-user socket cap holds under parallel connects.
- Receive limits use the larger of a message's declared size and the size derived from its
  payload, so a sender cannot understate it.
- `CC_TRUSTED_PROXY_CIDRS` and `CC_FORWARDED_HEADER` can also be set as Spring properties, and
  every compose file passes them through from `.env`. The reverse-proxy example uses a named
  volume and trusts only the bundled proxy's own address. **Upgrading a reverse-proxy install:**
  earlier copies kept the database in `./cc_users`; move it first
  ([`reverse-proxy/README.md`](ClipCascade_Server/reverse-proxy/README.md#upgrading-from-an-earlier-copy-of-these-files)),
  or the server starts on a new, empty database.
- `CC_SERVER_DB_PASSWORD` must be `<file password> <user password>`. The example placeholders
  are refused, and so is upstream's public default for a new database; that default is still
  accepted for an existing upstream database being migrated.
- The container healthcheck follows `CC_PORT`.
- Spring Boot 3.5.16, with newer Tomcat, Netty, Jackson and PostgreSQL driver versions for
  advisories the image scan reports.

**Clients**

- Both clients check the server URL against one grammar and one cleartext allow-list
  ([`SECURITY_SELF_HOST.md`](SECURITY_SELF_HOST.md#cleartext-http-allow-list)). Before, a
  backslash in the host (`http://evil.com\.ts.net`) passed as a Tailscale name while the HTTP
  stack sent the login to `evil.com` in cleartext. Link-local `169.254.0.0/16` and the other
  special ranges now need HTTPS. Only ASCII whitespace is trimmed around a typed URL, on both
  clients alike.
- Received file names are cleaned instead of failing the whole batch, by the same rules on both
  clients (a Windows device name such as `CON` is prefixed, also when shortening produces one);
  mobile now also takes at most 1000 files per item.
- Nothing is fetched at startup for the Donate link; it fetches the project's metadata only when
  clicked. Update checks are unchanged.
- When the server ends a session, both clients sign in again with saved credentials (after
  about 5 s, 15 s and 60 s, then every 5 minutes), or show once that they are signed out. A
  refused sign-in is tried once more two minutes later, because the server's lockout after
  failed logins looks like a wrong password. With encryption on, no password is saved, so a
  client cannot sign in again by itself: set `CC_SESSION_PERSISTENCE_ENABLED=true` on the
  server so that a restart does not end every session.
- A P2P message is checked against the clock by the arrival of its first fragment, and the first
  clock-skew rejection in a run tells the user to check the date and time settings. Only a
  message that decrypts and is not a replay can raise that notice.
- At each start the send counter jumps to at least the current time in milliseconds times 1000,
  so a lost or restored DATA file no longer restarts counters that peers already saw. Older
  clients accept these counters as they are.
- The replay cache evicts the lowest counter instead of the oldest entry. Encrypted fields must
  be strict base64 of the right length before anything decodes them: a crafted frame could make
  the mobile app allocate hundreds of MB, and would crash an iOS build.
- Desktop: P2P signed signaling works through the server. It never did, because the server
  adds a field to every relayed announce that the signature did not cover. A device that joins
  second now also gets the first one's announce, without a reconnect, and offers to it wait for
  that announce instead of being dropped. Checked with two desktops through a real server: both
  trusted each other and every item arrived. Desktops built before this change still sign the old
  way, so in P2P mode every desktop needs it.
- Desktop: P2P data channels open again. pyOpenSSL 26.5 (2 December 2026) passes on an error
  that the pinned aiortc releases expect to be swallowed, so the DTLS handshake never finished
  although ICE succeeded. The requirement files keep pyOpenSSL below 26.5 until aiortc is raised
  to 1.17 or later.
- Desktop: the `allow_legacy_v1` opt-in (off by default) now also covers relayed (P2S) messages.
- Desktop: secrets are kept only in the platform keyring backend, plaintext keyring backends are
  refused, and keyring entries from upstream 3.5.x are migrated on first start. A secret the
  keyring refused is not written again on every clipboard send, only after a new value, a logout
  or a restart. A P2P device identity is used only once the keyring has stored it; without a
  credential store P2P stops with one message instead of making a new identity at every start.
- Mobile: clipboard images are capped at 16 megapixels (was 40). On Android 9 and later an image
  above the cap is scaled to it, not to the next power of two below it, which kept as little as a
  quarter (a 24 MP photo arrived as 6 MP). An image with more than 8 bits per channel (a 16-bit
  PNG, a 10-bit HEIF) decodes at eight bytes per pixel instead of four, so it is capped at 8
  megapixels and stays within the same memory.
- Mobile: the Quick Settings tile and the notification's "Share clipboard now" action read the
  clipboard once the app's window has focus. They used to read it while the app was still coming
  to the front, before Android allows a read, so a tap made while sync was running shared
  nothing. The notification action is also handled when another app is in front; it used to
  work only while ClipCascade was on screen.
- Mobile: reopening, from Recents, a task that the Quick Settings tile started no longer captures
  the clipboard a second time. A tile tap made while sync was off is dropped instead of being
  reported as expired whenever sync next starts.
- Mobile: a session recovered by signing in again keeps its CSRF token in the keychain like the
  other secrets, and the login page is recognised when the server URL names its default port.
- Mobile: the notification library's tap-handling activity is no longer exported. Notifee
  declares it exported with no permission, so any app on the phone could start it with a made-up
  notification tap and reach the app's notification handlers, for example "Share clipboard now".
  Notifications reach it through PendingIntents, which do not need it exported.

**CI**

- CI builds the server image and scans it with Trivy, the Java libraries in the jar included, and
  fails on HIGH or CRITICAL findings that have a fix (`scripts/trivy-scan.sh`); `.trivyignore`
  entries need a reason and an expiry date (`scripts/check-trivyignore.py`). The scan used to
  report findings without failing.
- `pip-audit` gates the Linux, Windows and macOS desktop dependency sets, with a reviewed
  exception list (`scripts/pip-audit-gate.py`).
- CI builds the Android APK as a release build, signed with the debug key because CI has no
  upload key, and checks that it carries its JavaScript bundle; the APK is then discarded. The
  debug key is React Native's template key, which is public, so such an APK is for testing only:
  anyone could sign an "update" that Android installs over it, keeping its data and stored
  secrets.
- Jobs get a read-only token, and no checkout keeps credentials. Every action in CI is pinned to a
  commit SHA.
- Desktop CI tests run against the real Linux dependency set; cipher-on cases from the shared
  corpus run on both clients; `check-versions.py` covers iOS (3.5.1, build 30501).

**Still open**

- The server receives an unsalted SHA3-512 of the same password the encryption key is derived
  from, so a hostile server can guess the password offline and then decrypt everything
  ([`SECURITY_SELF_HOST.md`](SECURITY_SELF_HOST.md#what-the-server-learns-from-your-password)).
  Separate derivations for the login and the key are the first of the next steps below.
  (Done since: see Sign-in format 2 above.)
- In P2S mode, a DATA file copied to a second desktop gives both desktops one device id, and
  each drops the other's messages as its own.
- There is no tested procedure for rotating the H2 database's file and user passwords, so a
  server migrated from upstream keeps upstream's public default until one exists
  ([`docs/MIGRATE_EXISTING_DOCKER.md`](docs/MIGRATE_EXISTING_DOCKER.md)).
- The Android changes were checked on an Android 15 emulator only, as the release APK in P2S mode:
  sign-in, text in both directions, image scaling, the tile (also reopened from Recents, and
  after a tap made while sync was off) and the notification action. Not yet checked on a real
  phone: a vendor battery manager stopping the sync service, image scaling on a low-RAM phone
  or on Android 8 (which keeps the power-of-two scaling), saving received files to a chosen
  folder, secrets after a reboot, and P2P mode. The iOS app was not built or run for these
  changes.

## Upstream 3.5.1 merge (2026-12-04)

Branch `hardening/merge-upstream-3.5.1` merges upstream `v3.5.1` (`2f027d8`) into
this fork. Every hardening rule of the earlier passes (below) was kept: protocol
v2 inside `payload`, v1 and unbound ciphertext refused, CCB1 never advertised,
`_cc_control` frames dropped, secrets in the OS keyring under the same service
and account names, cleartext only to loopback / RFC1918 / `100.64.0.0/10` /
`*.ts.net`, CSP `script-src 'self'`, and fail-closed startup on missing secrets.

**Wire changes a deployment will notice.** New clients send
`x-clipcascade-no-self-echo: true` and `x-clipcascade-receive-limit` on CONNECT
and put `metadata.contentSizeBytes` in each frame. An older server ignores all
three and keeps echoing a client's own message back to it; the new client drops
that echo as self-originated. This holds for servers 3.0.0 and later; earlier
servers predate the `metadata` field. New server: P2S now enforces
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
configured server and its peers. The Shizuku shell helper and log reader are
not in this tree. The clients never advertise or accept the CCB1 binary path,
but the server still relays it between clients that use it. Upstream's release
workflow is kept unchanged on this branch: for a pushed commit without a pull
request it still expands the head commit message inside a shell step
(`release.yml`, "Look up merged PR"). Still worth doing: pin the actions in
the release and PR-title workflows to commit hashes, as CI's now are;
`CC_UPDATE_CHECK_ENABLED` defaults to true, so a default server still fetches
`version.json` from GitHub; upstream's Windows MSI installs into `C:\ClipCascade`,
where any local account can replace the executable unless the folder's
permissions are tightened.

The desktop Donate menu now opens only `https` links on the same allowlist as
mobile.

**Left open from that review:** replay windows are not persisted across
restarts; inbound sharing has no per-type toggles; received files get no
quarantine or Mark-of-the-Web; mobile has dead code and unused provider paths; a
refused CONNECT gets no ERROR frame; a revoked session is not re-checked after
the transaction that revoked it commits (closing sockets when their session
ends does not cover this: a login that completes with the old password between
the revocation and the commit keeps a valid session, and its socket); the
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
| Version 3.5.1 on every app surface, iOS included, checked by `check-versions.py` | Done |
| Login credential derived separately from the encryption key (sign-in format 2, `docs/LOGIN_FORMAT_2.md`) | Done; desktop, Android (emulator), web pages and a database written by the previous server checked end to end |
| CI: versions and script tests, server, mobile jest, desktop tests, Android release-build check, compose rendering, SBOM artifact, blocking Trivy and `pip-audit` | Present |

## Tailscale / private mesh (supported)

- Desktop + mobile allow HTTP only to loopback, RFC 1918, Tailscale
  `100.64.0.0/10` and `*.ts.net` (desktop also `::1` and `fc00::/7`); full list
  in `SECURITY_SELF_HOST.md`
- Android network security config permits cleartext app-wide (it can only
  scope by domain, and a Tailscale server is normally a literal 100.x), so
  `networkPolicy.js` is the actual gate — see the partial table below
- The server publishes its port on `CC_BIND_ADDRESS`, the host's Tailscale IP
- Docs: `docs/TAILSCALE.md`, compose overlay `docker-compose.tailscale.yml`

## Still partial / not done (do not claim otherwise)

| Area | Reality |
|------|---------|
| **Desktop → iOS encrypted sync** | **Fix applied, not yet confirmed on a device.** Desktop emitted a 16-byte GCM nonce (PyCryptodome's default when none is passed); Apple's CryptoKit `AES.GCM.Nonce(data:)` accepts only 12, so every encrypted message was undecryptable on iOS. `cipher_manager.py` now emits 12 bytes, which Android and desktop also accept, and decryption stays length-agnostic so older 16-byte messages still open. Still needs a real iOS device to confirm end to end — nobody here could execute CryptoKit. |
| Interactive P2P pairing UI | **TOFU** only — first validly self-signed `DEVICE_ANNOUNCE` is auto-trusted; no pin/dialog. Blast radius is limited by the server scoping each signaling room to one authenticated account (`P2PWebSocketHandler.java:84,266,279`), so joining needs that account's credentials — but a malicious *server* can still inject a device. The `p2p_require_pairing` config flag was **removed**: it was never read, so it implied a control that did not exist. |
| Mobile P2P **signed** signaling | **Not implemented** — mobile still sends unsigned OFFER/ANSWER/ICE; desktop rejects them. |
| Desktop↔mobile P2P mesh | Broken until mobile signs; **use P2S over Tailscale** (recommended). `server_mode` is fetched from the server, so a server can push clients into P2P where this silently cannot work. |
| Cipher-off mode | v2 metadata (sender/counter/ts) is **unauthenticated** when `cipher_enabled=false`; replay protection there is not meaningful. Documented, not fixed. |
| Android cleartext scope | `network_security_config.xml` permits cleartext at the **base config**, because Android can only scope by domain and a Tailscale server is normally a literal `100.x`. `networkPolicy.js` is the only real gate — no defence in depth below it. |
| DNS-based mesh bypass | Both clients check the address **as typed**, never the resolved IP, so a `*.localhost` or `*.ts.net` name that resolves elsewhere (or a rebinding answer) still gets cleartext. |
| Mobile IPv6 mesh | Mobile accepts no IPv6 server address, so Tailscale IPv6 (`fd7a:115c:a1e0::/48`) works on desktop only. Fails closed, but on mobile the "private mesh" is IPv4-only. |
| True multi-GB binary streaming | Still base64 + fragment; not raw byte streams. |
| Desktop P2P stream cap | Peer-declared `wireSizeInBytes` can now only **lower** the cap, never raise it (clamped to `limit * 4`). STOMP frames over eight times the receive limit (plus 64 KiB) are dropped before parsing since 2026-12-04, but websocket-client still reads the whole frame into memory first. |
| Mobile fragment DoS caps | Desktop's validator is ported: UUID id, safe-integer index/total, `MAX_RECEIVING_FRAGMENTS` 4096. Since 2026-12-04 a fragment count that cannot fit the local receive limit is refused too. |
| Password-change rate limiting | `updateOwnPassword` never touches `BruteForceProtectionService`. BCrypt strength 12 → an authenticated caller can burn CPU, and a session-hijacker can brute-force the current password unthrottled. |
| Server password strength | Cannot be enforced: all clients derive the credential before sending it, so `UserValidator` only ever sees 64 hex characters (sign-in format 2). `minlength=12` in the UI is advisory. |
| Session cookie flags | `SameSite=Lax` by default since 2026-12-04, and the JDBC session cookie honours `server.servlet.session.cookie.*`. `reverse-proxy/compose.yml` sets the forward-headers strategy and `Secure`; the plain `docker-compose` setup does not, which suits HTTP over Tailscale but leaves JSESSIONID without `Secure` behind any other TLS proxy unless `SERVER_SERVLET_SESSION_COOKIE_SECURE=true` is set. |
| `/donate` open redirect | Server still redirects to the `funding` field fetched from GitHub with no scheme/host allowlist; default-off (`CC_DONATIONS_ENABLED=false`). Both clients open only `https` links on an allowlisted host. |
| Client requests to GitHub | With update notifications on (the default), desktop and mobile fetch the project's `version.json` at startup and once a day, so GitHub sees each device's IP; with them off, nothing. The Donate entry fetches the project's `metadata.json` only when clicked. |
| iOS native CI | No macOS/`xcodebuild` job. |
| Provenance attestations | Docs only; no SLSA/attest on tags. |
| `style-src 'unsafe-inline'` | Still required for legacy inline styles. |
| FloatingActivity class | Still in APK (unused, not launched, `exported="false"`). |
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
   from Apple's contract rather than observed. Measure sign-in format 2 there
   too (JavaScript PBKDF2).
2. Give each desktop its own device id in P2S even when DATA is copied.
3. Mobile P2P Ed25519 (or HMAC) signed signaling matching desktop device_trust.
4. Interactive pairing UI (or document TOFU as intentional).
5. Rate-limit updateOwnPassword.
6. iOS CI if certificates are available; release provenance on tags.
7. Drop style-src unsafe-inline after scrubbing inline styles.

Verify: scripts/check-versions.py, python3 -m unittest discover -s scripts/tests,
desktop unittest, mobile jest, mvnw test, and in ClipCascade_Server/ClipCascade_Backend
node --test src/test/js/login-credential.test.mjs.
Cross-test: encrypted v2 clipboard desktop<->mobile on P2S, on real devices.
```
