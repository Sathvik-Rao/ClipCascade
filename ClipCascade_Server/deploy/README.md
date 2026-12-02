# Local ClipCascade deployment (11 November 2026)

ClipCascade runs only on Glass. Nox's server and health guard remain masked.
Both clients use the same account. Its new password is stored in rbw; both clients derive the matching end-to-end encryption key from it.

- Signaling: `clipcascade-server.service`, Java runtime and private database in `~/.local/share/clipcascade-server`, listening on loopback port 5033.
- Desktop: `clipcascade-headless.service` uses its Python virtual environment and a `local-server.conf` drop-in pointing at `http://127.0.0.1:5033/clipcascade`.
- Samsung: `https://clipcascade.presley.nz:8443/clipcascade`. Router DNS resolves this hostname to Glass's reserved address, `192.168.1.102`.
- HTTPS: `clipcascade-https.service`. Caddy binds Glass's LAN address and permits the home subnet plus Samsung's exact WireGuard address, `10.66.66.3/32`. Samsung routes LAN traffic through WireGuard even at home. No WAN forwarding was added.
- Certificate: `clipcascade-certificate-renew.timer` checks daily. Certbot's DNS hook uses the existing SSH connection to Pi to authorize renewal using its existing Porkbun DNS credentials. No Porkbun account credentials are stored on Glass. Pi runs no ClipCascade service.
- Monitoring: Glass's `clipcascade-health-guard.timer` verifies signaling, TLS, Android foreground/recovery services, Shizuku clipboard worker and recent bidirectional data-channel proofs every two minutes. Metadata stays local; it sends no messages.
- Phone ADB: reserved home address `192.168.1.125:5555`. Glass's existing ADB keepalive and diagnostic collector now use that address.

12 November connectivity repair: the LAN-only Caddy rule returned HTTP 403 to Samsung's VPN address. The backend also ignored proxy headers, redirecting expired HTTPS sessions to unreachable `http://clipcascade.presley.nz:8080/clipcascade/login`. The deployed server now uses `--server.forward-headers-strategy=framework`; retain this argument when updating. The health guard checks the unauthenticated session redirect as well as the login page and data channel. Android authentication retries now have a 15-second deadline, reuse valid sessions, and report specific failures without exposing credentials. The signed release was upgraded in place.

The removed Nox runtime database was unavailable. The preserved database lacked the saved client account, so that account was restored locally using its saved authentication hash. With the user’s authorization, its password was subsequently replaced and saved in rbw, and both clients were updated. Pre-repair databases remain backed up. The archived database's default administrator password was disabled.

The service files and Caddy configuration here are the deployed sources. Retain the private runtime database, client config, keys, certificate state and logs when updating. Build Android with Java 17 and the existing signing identity:

```sh
pueue add --working-directory "$PWD/ClipCascade_Mobile/src" -- env JAVA_HOME=/usr/lib/jvm/java-17-openjdk python3 scripts/install_samsung_release.py --build-only
```

Verify the completed queue result, then rerun without `--build-only`, adding `--device` with the intended Samsung serial. Never uninstall or clear app data. A data-channel challenge verifies transport; actual clipboard acceptance also needs a reversible text fixture in both directions.

Verified after password replacement: real Samsung-to-Glass and Glass-to-Samsung text transfer, original clipboard restoration, and the complete local health check. The local rbw package and MCP adapter were permanently updated to support the current Vaultwarden write protocol and preserve omitted notes. Reproducible package source is in `~/.local/share/rbw-vaultwarden-fix`.
