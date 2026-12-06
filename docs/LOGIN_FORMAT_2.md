# Login format 2: a login credential the encryption key cannot be derived from

Status: implemented. The server no longer receives a fast, unsalted hash of the password the
clipboard key is derived from.

## The problem with format 1

Until this change every client logged in with **format 1**:

- the login request carried `lowercase-hex(SHA3-512(UTF-8(password)))`, unsalted;
- the clipboard encryption key was `PBKDF2-HMAC-SHA256(password, username + password + extra
  salt, 664,937 rounds by default)`.

Both come from the same password, but only one of them is slow. Whoever runs the server, has a
copy of its memory or logs, terminates its TLS, or reads a plain `http://` login on the way can
test password guesses against the SHA3 value at billions of guesses per second on one GPU,
without paying the PBKDF2 cost, then derive the key once and decrypt every clipboard message
they recorded or will see.

## Goals

1. What the server receives at login is as slow to attack as the encryption key itself, salted,
   and gives no shortcut to the key.
2. Existing accounts move over without an administrator resetting passwords, on H2 and on
   PostgreSQL, with no schema change.
3. Every mismatch between client and server versions fails closed with a message that says
   what to update. No client ever falls back to format 1 on its own, and no server accepts it
   from an old client.
4. The clipboard encryption key does not change, so updated and not-yet-updated devices keep
   decrypting each other's clipboard during the roll-out.

Not a goal: protecting the password from a server that serves you a malicious web page (see
[Residual risks](#residual-risks)).

## The format 2 login credential

```text
stretched  = PBKDF2-HMAC-SHA256(
                 password   = UTF-8(password),
                 salt       = UTF-8("ClipCascade login 2") || 0x00 || UTF-8(username),
                 iterations = 664937,
                 length     = 32 bytes)
credential = lowercase-hex(PBKDF2-HMAC-SHA256(
                 password   = stretched,
                 salt       = UTF-8("ClipCascade login credential 2"),
                 iterations = 1,
                 length     = 32 bytes))
```

- The password and the username are used exactly as typed: no trimming, no Unicode
  normalization (the encryption key has always done the same).
- The iteration count and both labels are fixed by the format, not by settings. Every client
  of an account, including the web pages the server serves, must produce the same value, and
  the web pages cannot know a device's advanced settings. 664,937 is the default key
  derivation cost, so the login is never the cheaper of the two ways to attack the password.
- The second step is a single HMAC-SHA256 keyed with `stretched` (PBKDF2 with one iteration is
  `HMAC-SHA256(stretched, label || 00 00 00 01)`). It is written as PBKDF2 so that every client
  can compute it with the PBKDF2 function it already has, including the Android native module.
- The result is 64 lowercase hexadecimal characters. Format 1 values are 128, so the two can
  never be confused.

Where it is computed:

| Client | Implementation | Time for one credential |
|---|---|---|
| Desktop | `hashlib.pbkdf2_hmac` (`ClipCascade_Desktop/src/utils/login_credential.py`) | well under a second |
| Android | `@react-native-module/pbkdf2`, native code (`ClipCascade_Mobile/src/LoginCredential.js`) | under a second (a whole sign-in took about 1 s on an Android 15 emulator) |
| iOS | the same module's JavaScript fallback | about 8 s under Node on a Mac in the test suite; not measured on a phone |
| Web pages, HTTPS or `localhost` | Web Crypto (`static/assets/js/login-credential.js`) | about 0.07 s (Chromium on a Mac) |
| Web pages, plain HTTP (tailnet) | the same file's plain JavaScript PBKDF2, because browsers offer Web Crypto only in secure contexts | about 0.5 s (Chromium on a Mac) |

Test vectors (computed with Python's `hashlib`; every implementation in this repository is
tested against them):

| Username | Password | Format 2 credential |
|---|---|---|
| `admin` | `test-admin-password` | `ee03421f32d9912e373e907640bdc134eb00729de186c604d8b53686c209bb49` |
| `alice` | `correct horse battery staple` | `c89198794905b60722d64a9b3182cc473dcde69be2fa7a4583ec76f0158803ef` |
| `Ünïcødé` | `пароль 🔑 Ünïcødé` | `7c564f36879181cc603cf288a1e8b929c91180d6e90ce2b71b7c383c180adc4f` |
| `admin` | `admin123` | `e4c7571b273fb9b4b27fa6c73f41e0055d9b042dfe412796ca8ee8a06b418b06` |

### The encryption key does not change

```text
key = PBKDF2-HMAC-SHA256(UTF-8(password), UTF-8(username + password + extra salt),
                         iterations from settings (default 664937), 32 bytes)
```

Keeping it means a device that has not been updated yet still decrypts what an updated device
sends, and the other way round; only the way devices sign in changes. A later format can derive
the key from `stretched` as well (one slow step instead of two), at the cost of a flag day for
encryption.

### Why the credential cannot be turned into the key

- The key and `stretched` come from separate PBKDF2 runs with different salts. Knowing one
  reveals nothing about the other; the only route from the credential to the key is to guess
  the password, and each guess costs 664,937 PBKDF2 iterations. That is the same price as
  attacking the key directly from a recorded ciphertext, so the login is no longer the weak
  side.
- The credential is a keyed hash of `stretched`, never `stretched` itself. Even a contrived
  account whose two salts happened to coincide would hand the server an HMAC of the key, which
  does not reveal the key.
- The extra encryption salt from advanced settings still goes into the key only. It is never
  part of the login, so with a long random extra salt a guessed password alone still does not
  give the key.

### What each party learns

| Who | Format 1 | Format 2 |
|---|---|---|
| Server operator, anyone with the server's memory or logs, a TLS-terminating proxy, a reader of plain-HTTP logins | SHA3-512 of the password: guesses at GPU hash speed, then the key | The credential: guesses at 664,937 PBKDF2 iterations each, the same cost as attacking the key from ciphertext |
| Someone with a copy of the database | `bcrypt(SHA3-512)`, cost 12 | `bcrypt(credential)`, cost 12, on top of the PBKDF2 cost |
| Someone who replays a captured login value | Can sign in (the value is password-equivalent for login) | The same: the credential is password-equivalent for login, so TLS or a WireGuard tunnel still matters |

## Server storage

- A format 2 account stores `{login2}` followed by the BCrypt hash (cost 12, version `$2b$`) of
  the 64-character credential. A format 1 account keeps its existing value, which is the BCrypt
  hash of the 128-character SHA3 digest (truncated to 72 characters by BCrypt, as before).
- The prefix tells the two apart, so the `users` table needs no new column. This works the same
  on H2 and PostgreSQL, and a database restored from an older backup simply has format 1 rows.
- Every place that stores a password writes format 2: login upgrade, sign-up, `/update-password`,
  the admin routes that register a user, set a user's password or rename a user, and the
  initial administrator created from `CC_INITIAL_ADMIN_PASSWORD` (the server derives that
  credential itself from the raw value, once, at first start).
- The routes that take a new password accept only a format 2 credential (64 lowercase hex
  characters) and refuse a SHA3 digest with `400`, so no new format 1 account can appear.
- A failed sign-in leaves nothing in the session. The default failure handler stores the
  exception in the session, and since Spring Security 6.5 that exception carries the failed
  request, password field included; with persistent sessions it was written to the database and
  stayed after the next successful sign-in. This affects builds on Spring Boot 3.5 (Spring
  Security 6.5); v3.5.1 was on Spring Boot 3.4 and did not keep the request. The failure
  handler no longer stores the exception, a successful sign-in removes one left in its session,
  and a server with persistent sessions deletes all such records when it starts.

## The login protocol

1. `GET /login`. The login form carries, next to `_csrf`, a hidden input
   `<input type="hidden" name="login_format" value="2">`. A client that does not find it, or
   finds another value, stops before sending anything (see [Mixed versions](#mixed-versions)).
2. `POST /login`, form-encoded: `username`, `password` (the format 2 credential),
   `login_format=2`, `_csrf`. Redirects are not followed by the desktop client.
3. The server answers:

   | Answer | Meaning |
   |---|---|
   | `302` to `/` | Signed in. |
   | `302` to `/login?error` | Wrong username or password, account disabled or locked (as before). |
   | `409`, JSON `{"error":"login_upgrade_required"}` | The account still has a format 1 password. Send the same request again with `legacy_password` added (below). |
   | `426`, plain text | The request has no `login_format=2`: it comes from a client older than this server. Nothing was checked. |
   | `400`, plain text | `login_format=2` with a `password` that is not 64 lowercase hex characters, or a malformed `legacy_password`. Nothing was checked. |

### Moving an existing account to format 2

The server cannot compute the new credential from what it stores (it never had the password),
so the first format 2 sign-in of a format 1 account proves the old password once:

1. The client sends the format 2 credential as usual.
2. The server loads the account, applies the usual lockout checks (this counts as an attempt),
   sees the format 1 value and answers `409 login_upgrade_required`.
3. A client that has the typed password repeats the request with
   `legacy_password = lowercase-hex(SHA3-512(UTF-8(password)))`, reusing the same session and
   CSRF token.
4. The server checks `legacy_password` against the stored format 1 hash, and that the username
   was submitted exactly as stored: the login filter trims it before the lookup, and a
   credential derived from a padded name would lock out every device that types the real one.
   If both hold, it stores `{login2}` + `bcrypt(credential)`, but only if the stored value is
   still the one it checked (an administrator may have set a new password meanwhile, or
   another sign-in may have moved the account first; then that value stays and this sign-in
   fails). From then on the account never accepts a format 1 value. If a check fails, the
   usual failure (`302 /login?error`) is returned and counted.

Rules for clients:

- The legacy proof is sent only after a `409` from the server, only during an interactive
  sign-in with the password the user just typed, and never by an automatic re-login (which has
  no password, only a saved format 2 credential).
- After any successful format 2 sign-in, the desktop and Android apps remember the pair (server
  address, username). If a server later answers `409` for a remembered pair, the app refuses
  and says so, instead of sending the SHA3 digest: the account was already moved, so the
  request can only come from a server that was rolled back to an old backup or that is lying.
  Recovery in the honest case: sign in once on the server's web page, which upgrades the
  account again, or have the administrator set a new password.
- The web pages served by the server upgrade an account the same way, without a memory (a server
  that wanted the password could change those pages anyway).

Sessions are not touched by the upgrade: a device that is already signed in stays signed in.

### Saved logins from older versions

A desktop or Android app that saved the format 1 digest for automatic sign-in (only possible
with encryption off and "save password" on) cannot turn it into a format 2 credential. The
updated app discards it and asks for the password once.

### Usernames are part of the credential

Because the username salts the credential, renaming an account invalidates its stored
credential. `/admin/update-username` therefore takes `newPassword`, the format 2 credential for
the **new** username, and for the administrator's own account also `currentPassword`, the
format 2 credential for the old username. The web page computes both from one typed password,
so renaming yourself keeps your password. Renaming another user means giving them a new
password. As before, a rename signs the account out everywhere and changes its encryption key,
so every device signs in again with the new name.

## Mixed versions

| Client | Server | Result |
|---|---|---|
| Format 1 app (any release before this change) | Format 2 server | Sign-in refused with `426` before any password check. Older apps show an error such as "Login failed: 426". A session the device already had keeps working until it ends, so devices can be updated one at a time. |
| Format 2 app | Format 1 server (any release before this change) | The login page has no `login_format` marker, so the app sends nothing and says the server must be updated first. It never falls back to SHA3. |
| Format 2 app | Format 2 server, account not moved yet | `409`, then the one-time legacy proof during an interactive sign-in (above). An automatic re-login signs out with a message asking for an interactive sign-in. |
| Format 2 app | Format 2 server, account moved | Normal sign-in. |
| Format 2 app that remembers the account as moved | Format 2 server answering `409` for it | Refused with a message; nothing sent. |
| A newer format (login page says `3`) | Format 2 app | The app says it is too old for the server and sends nothing. |
| Any web browser | Any server | The pages come from the server, so they always match it. A page left open across the upgrade gets `426` (or a CSRF error) and works after a reload. |

Clipboard encryption is identical in both formats, so devices on either side of the roll-out
keep syncing as long as they have a session.

## Residual risks

- Guessing the password from the credential is still possible for anyone who sees it, at
  664,937 PBKDF2-SHA256 iterations per guess. Only a long random password (five or more random
  words, or 20 or more random characters) makes that hopeless. PBKDF2 is not memory-hard; a
  later format could move to Argon2id once every client, including the web pages served over
  plain HTTP on a tailnet (where browsers offer no Web Crypto), has an implementation.
- The salt is the username, not a random value, so precomputation for a common username and
  common passwords is possible. A per-account random salt would need a lookup before login
  that tells existing accounts from missing ones; that was left out.
- The credential is password-equivalent for signing in, exactly as the SHA3 digest was.
- A server that is hostile can change the web pages it serves and read the password typed
  into them. Against such a server, sign in with the desktop or Android app only.
- A hostile server can ask a freshly installed app for the one-time legacy proof, because the
  app has no memory yet that the account was moved. Everything else it can ask for gives it
  only the format 2 credential.
- During the upgrade window, an attacker who sends a format 2 login for a username can tell
  from the `409` that this account exists and has not been moved yet. The attempt is rate
  limited like any other sign-in. An administrator can end this for an account nobody uses by
  setting a new password for it on the admin page, which stores format 2.
- The iOS app uses the JavaScript fallback of the PBKDF2 module, and with encryption on now
  runs it twice per sign-in (credential and key). One run took about 8 seconds under Node on a
  Mac in the test suite; the app was not built or measured on a phone for this change.

## Roll-out and rollback

Roll-out, in order:

1. Back up the server's data volume with the container stopped (the usual pre-upgrade backup).
2. Deploy the format 2 server. Existing sessions survive when session persistence is on, so
   devices that are signed in keep syncing. At start the server removes failed sign-in records
   that an older server left in stored sessions (see [Server storage](#server-storage)).
3. Update the desktop and Android apps. An updated app with a valid saved session goes on using
   it; its next interactive sign-in uses format 2.
4. Move each account by signing in once interactively, either in an updated app or on the
   server's web page. Until then, the account is still stored as format 1.

Rollback: an older server cannot check a format 2 password, so going back after accounts were
moved means restoring the backup from step 1 (or setting new passwords with the older server's
tools). Format 2 apps will refuse to sign in to the older server until it is upgraded again.

## Alternatives considered

- **Changing the encryption key as well** (one slow derivation feeding both, as Bitwarden
  does): cheaper sign-in, but every device would have to update at the same moment or stop
  decrypting the others. Left for a later format.
- **OPAQUE or SRP**: would stop a passive reader of the login from replaying it, but a hostile
  server can still guess offline from its stored verifier at the cost of the client-side
  derivation, which is the property format 2 already has, and neither exists for all three
  client platforms plus the web pages without new native code.
- **Argon2id**: better against GPUs, but needs new native or WebAssembly code on Android, iOS,
  desktop and the web pages.
- **A per-server or per-account random salt advertised before login**: stronger against
  precomputation, at the cost of an enumeration-safe lookup endpoint and of keeping that salt
  through backups and server moves.
