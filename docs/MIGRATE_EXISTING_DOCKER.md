# Migrate an existing Docker volume to hardened ClipCascade

Goal: replace `sathvikrao/clipcascade:latest` with the hardened server image built from this
branch **without losing users or server settings**.

User accounts and server settings live in the H2 database on the Docker volume. Desktop and
mobile app settings stay on each device.

## What is preserved

| Data | Where | Migrates? |
|------|--------|-----------|
| Users, passwords (bcrypt), server config in DB | Docker volume `/database` | **Yes**, with the same volume and the same H2 password |
| Login sessions | Server memory | **No.** Each client signs in again once with the typed password, which moves the account to sign-in format 2 |
| Desktop `DATA` / keyring secrets | Each PC | **Yes** (local) |
| Mobile AsyncStorage / Keychain | Each phone | **Yes** (local) |
| Container env (message size, P2P, etc.) | Old compose file | Copy into the new `.env` |

## Critical differences vs `latest`

1. **`CC_SERVER_DB_PASSWORD` is required**, and it must be the password the database was
   created with: two values separated by one space, `<file password> <user password>` (the
   database URL uses `CIPHER=AES`, so H2 needs both). If you never set it on `latest`,
   upstream's built-in default applies:
   `QjuGlhE3uwylBBANMkX1 o2MdEoFgbU5XkFvTftky`
   The server accepts that value only for an existing upstream database like yours and refuses
   it for a new one: it shipped in upstream's `application.properties`, so it is public. Rotate
   it once the migration is verified. Rotating needs H2's offline tools while the server is
   stopped, and there is no tested procedure for it yet (listed as open in
   [`HARDENING_NEXT_STEPS.md`](../HARDENING_NEXT_STEPS.md)). Until then the value only protects
   the database file at rest, so keep the volume and its backups private.
2. **`CC_ALLOWED_ORIGINS=*` now refuses to start.** Use exact origins, e.g.
   `http://100.64.0.1:8080` (your Tailscale IP; `tailscale ip -4`). A wildcard
   let any website open an authenticated WebSocket with your session cookie and
   read your clipboard.
3. The process runs as **uid 10001** (non-root). Old images wrote the database as root, so the
   volume needs a one-time `chown`.
4. **Sessions last 24 hours instead of a year** (`CC_SESSION_TIMEOUT` went from `525960m` to
   `1440m`). When a session ends, its open WebSocket closes and clients with a saved login sign
   in again by themselves. Set `CC_SESSION_TIMEOUT=525960m` in `.env` to keep year-long sessions.
5. **`CC_BIND_ADDRESS` is required** by the migration compose file. Set it to this host's
   Tailscale IP; without it Compose refuses to start rather than publishing on every interface.
6. **The image is not `sathvikrao/clipcascade:latest`** until upstream merges and publishes
   these changes: build it from this branch (step 4 below).
7. **Every device needs a client built from this branch.** Its clients refuse messages without
   the protocol v2 envelope, and current upstream releases do not understand it, so the two
   cannot exchange clipboard content.
8. **The migration file allows 100 MiB messages**, with the Java heap and container memory limit
   raised to match. That suits a private server for one household; read the trade-off in
   [`SECURITY_SELF_HOST.md`](../SECURITY_SELF_HOST.md#server-deployment) and lower
   `CC_MAX_MESSAGE_SIZE_IN_MiB` if you only sync text.

## Your previous compose → new

Old:

```yaml
image: sathvikrao/clipcascade:latest
ports:
  - "100.64.0.1:8080:8080"
volumes:
  - clipcascade-data:/database
environment:
  - CC_ALLOWED_ORIGINS=*
  # no CC_SERVER_DB_PASSWORD
```

New: `ClipCascade_Server/docker-compose/docker-compose.migrate-from-latest.yml` with
`.env.migrate.example` copied to `.env`.

## Step-by-step

```bash
# 0) On the host that has the volume, in a checkout of this branch
cd /path/to/ClipCascade

# 1) Stop the old container (wherever its compose file lives)
docker stop clipcascade   # or: docker compose down   (never with -v, which deletes volumes)

# 2) Back up the volume (optional but recommended)
docker run --rm -v clipcascade-data:/database -v "$PWD":/backup alpine \
  tar czf /backup/clipcascade-database-backup.tgz -C /database .

# 3) Hand the volume to the non-root user the new image runs as
docker run --rm -v clipcascade-data:/database alpine \
  chown -R 10001:10001 /database

# 4) Build the hardened image
cd ClipCascade_Server/ClipCascade_Backend
./mvnw -DskipTests package
docker build -t clipcascade:hardening .

# 5) Settings for the migration compose file
cd ../docker-compose
cp .env.migrate.example .env
# edit .env: CC_BIND_ADDRESS, CC_ALLOWED_ORIGINS, and confirm CC_SERVER_DB_PASSWORD

# 6) Start
docker compose -f docker-compose.migrate-from-latest.yml --env-file .env up -d

# 7) Health
curl -sS http://100.64.0.1:8080/health   # -> OK
docker logs clipcascade --tail 80
```

## Clients after cutover

- The server URL stays the same, e.g. `http://100.64.0.1:8080`: the clients built from this
  branch allow HTTP to Tailscale addresses (see the
  [allow-list](../SECURITY_SELF_HOST.md#cleartext-http-allow-list)).
- Install desktop and Android clients built from this branch on every device. If Android will
  not install your APK over the upstream app (a different signing key), uninstall the upstream
  app first and sign in again.
- A desktop upgraded from upstream moves its secrets into the operating system's keyring on
  first start. Its saved login is in the old sign-in format, so it is dropped and the app asks
  for the password.
- After the server restart, sign in once on each client with the password. The first such
  sign-in moves the account to sign-in format 2 ([`LOGIN_FORMAT_2.md`](LOGIN_FORMAT_2.md)); from
  then on, clients with a saved login sign in again by themselves.
- Keep client encryption on, with a long random password (see
  [what the server learns from your password](../SECURITY_SELF_HOST.md#what-the-server-learns-from-your-password)).

## Failure modes

| Symptom | Cause | Fix |
|---------|--------|-----|
| Compose stops with "required variable … is missing a value" | `CC_BIND_ADDRESS`, `CC_ALLOWED_ORIGINS` or `CC_SERVER_DB_PASSWORD` not set | Set it in `.env` and pass `--env-file .env` |
| The server refuses `CC_SERVER_DB_PASSWORD` at startup | Not two values separated by one space, still an example placeholder, or upstream's default on a volume with no database | Use the password the database was created with; if the server treats the volume as new, check that the old volume is mounted (`docker volume ls`) |
| H2 wrong password / cannot open DB | Password ≠ original | Use upstream's default above, or the password you had set |
| Permission denied on `/database` | Volume still root-owned | Step 3 (`chown -R 10001:10001`) |
| Tailnet clients get "connection refused" | `CC_BIND_ADDRESS` is not this host's Tailscale IP | `tailscale ip -4`, then recreate the container |
| WebSocket / browser fails | `CC_ALLOWED_ORIGINS=*` or a missing origin | Exact origins, e.g. `http://100.64.0.1:8080` |
| Empty admin / “no users” | Wrong volume or fresh path | Confirm volume name `clipcascade-data` external |

## Roll back

```bash
docker compose -f docker-compose.migrate-from-latest.yml down
# start previous compose with sathvikrao/clipcascade:latest again
# same volume clipcascade-data
```

Rollback only works if you did not change the H2 password or damage the volume; otherwise
restore the backup from step 2.
