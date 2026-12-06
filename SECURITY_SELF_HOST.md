# Self-host security checklist

ClipCascade reads clipboard data by design. Treat every connected client as a trusted device on the same clipboard bus.

## Recommended: Tailscale (or similar mesh VPN)

Prefer running the server and all clients on a **Tailscale tailnet** so you never open port 8080 to the public internet.

- Full guide: [`docs/TAILSCALE.md`](docs/TAILSCALE.md)
- Compose overlay: `ClipCascade_Server/docker-compose/docker-compose.tailscale.yml`
- Clients allow **HTTP** only for the hosts in [Cleartext (HTTP) allow-list](#cleartext-http-allow-list) below: loopback, private LAN ranges, Tailscale addresses and MagicDNS `*.ts.net` names
- For public hostnames, use **HTTPS** (or Tailscale Serve)
- Set `CC_ALLOWED_ORIGINS` to every exact origin you use, e.g.  
  `http://homeserver.tail-XXXX.ts.net:8080,http://100.x.y.z:8080`  
  (comma-separated; no `*`)

## What the server learns from your password

The apps and the server's web pages sign in with format 2
([`docs/LOGIN_FORMAT_2.md`](docs/LOGIN_FORMAT_2.md)). This decides how much you have to trust
whoever runs the server.

- At sign-in the client sends a credential derived from your username and password with
  PBKDF2-SHA256 at 664,937 iterations, under a label of its own. The server stores it under
  BCrypt. Before format 2 it sent an unsalted SHA3-512 hash of the password.
- The key that encrypts your clipboard is still derived from the **same password**, with a
  different salt: your username, the password itself and the optional encryption salt from
  advanced settings. The credential does not lead to the key; the only way from one to the
  other is guessing the password.
- So whoever runs or compromises the server, and anyone else who can read the sign-in request
  (a TLS-terminating proxy, or anyone on the network path when the server URL is plain
  `http://` outside a Tailscale or other WireGuard tunnel), can still test password guesses
  offline, but each guess costs 664,937 PBKDF2 iterations instead of one SHA3 hash. A guessed
  password still gives them the key, and the key decrypts every clipboard message they have
  recorded or will see.
- There is no forward secrecy: the key stays the same until the password changes.
- The server's web pages come from the server. A server you do not trust can change them and
  read the password typed into them; on such a server, sign in with the desktop or Android
  app only.
- An account created on an older server keeps its old stored value until its first
  sign-in with the password on the new server, which moves it to format 2. Until then, a
  sign-in attempt shows that the username exists. An administrator can move an account nobody
  uses by setting a new password for it on the admin page.

What to do:

- Run your own server, on a network you control. Do not use a server run by someone you would not give your clipboard to.
- Use a long random password, for example five or more random words, or 20 or more random characters. The slow derivation makes each guess expensive, but a short or reused password can still be guessed.
- Optionally set the same long random **encryption salt** on every device (advanced settings). It goes into the key but is never sent to the server, so a recovered password alone is then not enough to derive the key. Every device must use exactly the same salt, or they cannot decrypt each other's messages.
- Update the server before the apps. Apps from before sign-in format 2 cannot sign in to a
  format 2 server (they show an error such as `Login failed: 426`), and newer apps send nothing to an older
  server and ask you to update it.

## Server deployment

- Do not expose a fresh server until `CC_INITIAL_ADMIN_PASSWORD` is set.
- Set `CC_ALLOWED_ORIGINS` to the exact browser origin(s), comma-separated. The server **refuses to start** on `*`: a wildcard origin is applied verbatim to both WebSocket endpoints, so any website a user visits could open a socket with their session cookie and read their clipboard.
- Set `CC_SERVER_DB_PASSWORD` before first boot when using H2. It must be two strong values separated by one space: `<file password> <user password>`. The server refuses to start without it, on a value in any other format, on the placeholder from the example files, and, for a new database, on the public default that earlier versions shipped. That default is still accepted for an existing database from an earlier version being migrated (see [`docs/MIGRATE_EXISTING_DOCKER.md`](docs/MIGRATE_EXISTING_DOCKER.md)); rotate it once the migration is verified.
- Set `CC_TRUSTED_PROXY_CIDRS` **only** if the server sits behind a reverse proxy you control, as a comma-separated CIDR list of that proxy's addresses — ideally a single host, e.g. `172.18.0.2/32`. Every compose file passes it, and `CC_FORWARDED_HEADER`, through from `.env`. The reverse-proxy example trusts only the bundled proxy's own address.
  > **Keep the range as narrow as possible, and never let it contain clients.** Anything inside it is trusted to declare who it is forwarding for, so a *client* inside the range can name its own address and pick its own brute-force lockout key on every request. A broad range like `10.0.0.0/8` on a LAN or Docker network is the failure case: it looks like "my internal network" but it is where the clients live.

  It controls whether `X-Forwarded-For` is believed:
  - **Unset (default):** forwarded headers are ignored entirely and the socket peer is authoritative. Correct for a direct bind, including Tailscale. Clients cannot forge their IP.
  - **Set:** the right-most hop that is not itself a trusted proxy is used. Do not set it to a range that includes clients, or they regain control of their recorded IP.
  - Behind a proxy with this unset, every user collapses into the proxy's single IP, so per-IP brute-force limits stop distinguishing them.
- Use HTTPS/WSS for any non-local **public** deployment. Tailscale/LAN HTTP is acceptable on private mesh.
- Pin Docker image tags or digests. Avoid `latest` for production.
- Keep `CC_SIGNUP_ENABLED=false` unless you intentionally run a public registration server.
- Keep `CC_P2P_ENABLED=false` unless you accept STUN/ICE network metadata exposure (P2S over Tailscale is preferred).
- Size `CC_MAX_MESSAGE_SIZE_IN_MiB` deliberately. The server holds a whole message in memory per WebSocket session, so memory use grows with the limit times the number of devices sending at once, and any logged-in account can make the server buffer that much. The plain `docker-compose.yml` uses 1 MiB, enough for text. The migration compose file and its `.env` example use 100 MiB, with the Java heap and the container memory limit raised to match, so that images and files sync on a private server for one household; keep that only if you trust every account on the server, and raise the memory limit with the size, or large messages get the container killed.

Sessions and sockets:

- A session that has not logged in yet expires after about 30 minutes; after login it lasts `CC_SESSION_TIMEOUT` (24 hours by default).
- An open WebSocket closes when the login session it was opened with ends (logout, expiry or revocation). A connected socket keeps its session from expiring while idle.
- With `CC_SESSION_PERSISTENCE_ENABLED=true`, sessions survive a restart and expired ones are removed from the database every minute.
- The admin page cannot change the admin's own password. Use the account page, which asks for the current password.

## Client privacy

- Keep client encryption enabled on every device.
- Do not use the public community server for sensitive clipboard content (see the password section above).
- Avoid saving passwords locally on shared machines.
- Treat incoming files as untrusted. Download into a safe folder and scan before opening. Received file names are cleaned before saving: path separators, characters Windows forbids, control and bidirectional-text characters are replaced or removed, reserved Windows names such as `CON` get a `_` prefix, and long names are shortened. One clipboard item holds at most 1000 files on both clients.

## Client protocol

- Prefer encryption enabled on every device (`cipher_enabled`).
- Protocol v2 binds type/device/counter/timestamp by encrypting them inside the ciphertext (GCM AAD is not used, because the React Native AES-GCM binding exposes no AAD parameter), and rejects replays. Replay state is only updated after the ciphertext authenticates, so an unauthenticated peer cannot evict history or stall a device by pinning its counter.
- Pre-3.2.0 (v1 / un-bound) messages are **rejected by default**: they carry no counter, timestamp, or binding, so accepting them would let anyone who can inject into the transport strip the envelope and replay old clipboard content. Set `allow_legacy_v1` on desktop only while some device still runs < 3.2.0; it applies to both relayed (P2S) and P2P messages. Mobile is strict-only.
- Messages more than 10 minutes away from the receiving device's clock are rejected. A P2P message is judged by the arrival of its first fragment, so a slow large transfer is not rejected on the way. The first rejection in a run tells the user to check the date and time settings.
- With `cipher_enabled=false` there is no authentication of any kind: the payload and its metadata are attacker-modifiable and replay protection is not meaningful. Do not treat plaintext mode as protected by v2.
- P2P signaling is signed with a per-device Ed25519 key (desktop only). Trust is **TOFU**: the first validly self-signed `DEVICE_ANNOUNCE` for an unseen device ID is trusted automatically — there is no pairing prompt and no fingerprint confirmation. The server scopes each signaling room to one authenticated account, so joining a room requires that account's credentials; a malicious *server*, however, can still inject a device.
- When the server ends a session (for example after a restart without session persistence), a client with saved credentials logs in again by itself, waiting about 5 s, 15 s and 60 s, then every 5 minutes. If the server refuses the saved credentials, or none are saved, the client shows that it is signed out instead of retrying.

## Cleartext (HTTP) allow-list

Both clients apply the same rules (desktop `core/config.py`, mobile `networkPolicy.js`):

- The server URL must be exactly `http://` or `https://`, a host, an optional port and an optional trailing `/`. User info, paths, queries, fragments, backslashes, `%` escapes, spaces, control characters and non-ASCII characters are refused, as are IPv4 addresses with leading zeros and port 0 or above 65535.
- `http://` is allowed only to:
  - `localhost` and names ending in `.localhost`
  - IPv4 `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, and Tailscale's `100.64.0.0/10`
  - names ending in `.ts.net` (Tailscale MagicDNS), with at least one label before it
  - desktop only: IPv6 `::1` and `fc00::/7`, which includes Tailscale's `fd7a:115c:a1e0::/48`. Mobile does not accept IPv6 server addresses.
- Everything else needs `https://`, explicitly including link-local `169.254.0.0/16` (cloud metadata services live there), `0.0.0.0/8`, `198.18.0.0/15`, `240.0.0.0/4`, multicast, IPv6 link-local, IPv4-mapped, IPv4-compatible and translated IPv6 forms (6to4, Teredo, NAT64), documentation ranges, public addresses and every other DNS name.
- The check reads the address as typed; it does not resolve DNS. A name ending in `.ts.net` or `.localhost` that resolves somewhere else is still sent cleartext.
- A `*.ts.net` name is private only while the machine is reached over the tailnet. With Tailscale Funnel on, the same name is published on the internet; Funnel itself serves only HTTPS, but use `https://` in the clients for such a host anyway.
- Desktop keeps its two environment overrides: `CLIPCASCADE_ALLOW_PRIVATE_HTTP=false` limits HTTP to loopback, and `CLIPCASCADE_ALLOW_INSECURE_HTTP=true` allows HTTP to any host (not recommended).

## Android capture

- `READ_LOGS` and overlay (`SYSTEM_ALERT_WINDOW`) are no longer requested or used; the logcat capture path is gone.
- Use the Share sheet, Quick Settings tile, or the in-session notification/capture actions.
- Cleartext HTTP is gated in `networkPolicy.js` (the allow-list above). Android's network security config permits cleartext at the base config because it can only scope by domain, not by IP range, and a Tailscale server is normally a literal `100.x` address — so the JS check is the real gate, not a second layer. Do not point release clients at public HTTP servers.
- Only system CAs are trusted. Do not add `<certificates src="user" />` to the base config: it would apply to every domain, letting any user- or MDM-installed CA intercept HTTPS to a public server.
- The app caps clipboard images at 16 megapixels.

## Known network egress

- **Server:** the web dashboard's update check fetches the project's `version.json` from GitHub (cached for an hour) unless `CC_UPDATE_CHECK_ENABLED=false`. Donation metadata is fetched from the project's GitHub repository only when `CC_DONATIONS_ENABLED=true` (off by default).
- **Clients:** while update notifications are on (the default), desktop and Android fetch the project's `version.json` from GitHub at startup and once a day; with them off, nothing is fetched for updates. Nothing is fetched for the Donate / Support entry until you click it; then the client fetches the project's `metadata.json` from GitHub and opens its `funding` link only if it is an `https` link on the allow-listed hosts. No clipboard data is sent in either request, but GitHub sees the device's IP address.
- **P2P mode** uses the configured STUN server.

## Signing / provenance

See [`docs/SIGNING.md`](docs/SIGNING.md) for release signing, SBOM, and digest pinning guidance.
