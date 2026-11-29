# Klikuj 💪

A small PWA for running a "clicking challenge" with friends: a daily goal, a live
group overview, and evening push reminders. Built with FastAPI + SQLite, no JS framework.

The original assignment (in Czech) is in [ZADANI.md](ZADANI.md).

## Features

- Daily goal per person, with a few days of back-fill for fixing typos
- Live group view that polls every few seconds
- Weekly overview, per-person profile with heatmap and chart
- Web push reminders (PWA, works on iOS when installed to the home screen)
- Admin page: manage users, reset passwords, configure the challenge

## Tech stack

FastAPI · SQLite (WAL) · Jinja2 templates · vanilla JS · scrypt password hashing ·
Web Push (VAPID). Runs as a single uvicorn worker (the reminder scheduler lives in-process).

## Deployment (cloudflared in Docker)

The app **publishes no port** — only cloudflared reaches it over a shared Docker network.

1. Create (or reuse) the network cloudflared runs on:
   ```bash
   docker network create cloudflared
   docker network connect cloudflared <cloudflared-container>
   ```
2. `cp .env.example .env` and fill it in (see the table below).
3. `docker compose up -d --build`
4. In the tunnel (Cloudflare Zero Trust → Tunnels → Public hostname) set the service to
   **`http://klikuj:8080`**.
5. Log in, then under **Settings → Admin** set the challenge start date and add your friends.
6. Remove the `ADMIN_PASSWORD` line from `.env` (it otherwise stays visible in `docker inspect`)
   and re-run `docker compose up -d`.

**Recommended Cloudflare settings:** Always Use HTTPS + HSTS, a rate-limit rule on
`POST /login`, Rocket Loader off. Do **not** enable Cloudflare Access (it breaks the
service worker / notifications).

## Local demo

```bash
docker network create cloudflared            # first time only
echo "VAPID_SUBJECT=mailto:demo@example.com" > .env
docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --build
docker compose exec klikuj python -m app.seed_demo --reset
```

Runs on `http://localhost:8080`. Demo users: `tomas` (admin), `petr`, `jana`, `martin`,
`eva`, `lukas` — password `demo`. **Never run `seed_demo` in production** — it wipes
entries and resets every password to `demo`.

## Automatic updates

Once a day (around 04:00) the server checks `main` on GitHub. If there is a newer commit it
backs up the DB and keys to `backups/` (last 14 kept) → `git reset --hard origin/main` →
`docker compose up -d --build` → waits for the container to become `healthy`. If the new
version doesn't come up, it rolls back to the previous code and image.

```bash
git clone https://github.com/kouzik/klikuj.git ~/klikuj   # the deployment must be a git clone
sudo ~/klikuj/deploy/install-auto-update.sh               # once – installs the systemd timer
systemctl list-timers klikuj-update.timer                 # next scheduled run
journalctl -u klikuj-update -n 50                         # log of recent updates
sudo systemctl start klikuj-update                        # run now (deploys only if newer)
~/klikuj/scripts/auto-update.sh --force                   # redeploy even without a new commit
```

Don't edit tracked files on the server — the update aborts if it finds local changes.
Note: anything that lands on `main` is deployed to the server automatically within 24 h.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `VAPID_SUBJECT` | **required** | Contact for push services (`https://…` or `mailto:…`) |
| `ADMIN_USERNAME` | `admin` | First admin account (only when the DB is empty) |
| `ADMIN_PASSWORD` | random | First admin's password; if unset, printed once to the log |
| `TUNNEL_NETWORK` | `cloudflared` | Docker network cloudflared runs on |
| `COOKIE_SECURE` | `auto` | Secure cookie; `auto` = secure when the request came over HTTPS |
| `APP_TIMEZONE` | `Europe/Prague` | Timezone used to compute days |
| `SESSION_DAYS` | `180` | How long a login stays valid |

## Security

- **Passwords:** scrypt; session tokens are stored in the DB as SHA-256 only; changing a
  password logs out other devices.
- **Login:** failed-attempt limits per user (10 / 15 min) and per IP (30 / 15 min).
- **CSRF:** SameSite=Lax cookies + rejecting state-changing requests with
  `Sec-Fetch-Site: cross-site/same-site`.
- **Headers:** CSP with no inline scripts, `frame-ancestors 'none'`, `nosniff`,
  `Cache-Control: private, no-store` on authenticated pages.
- **Push:** only known push services (Google, Mozilla, Apple, Microsoft), with a timeout
  and no redirects; max 5 devices per user.

## Backup & restore

Back up **both the database and the VAPID key** — without the key, notifications stop
working for everyone after a restore.

```bash
mkdir -p backup
docker compose exec klikuj python -c "import sqlite3; s=sqlite3.connect('/data/klikuj.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close()"
docker compose cp klikuj:/data/backup.db ./backup/klikuj-$(date +%F).db
docker compose cp klikuj:/data/vapid_private.pem ./backup/vapid_private.pem
docker compose cp klikuj:/data/secret.key ./backup/secret.key
docker compose exec klikuj rm /data/backup.db
```

The backup contains password hashes and the private key — keep it off public storage.
The DB schema migrates itself on startup (migrations in `app/db.py`, version in
`PRAGMA user_version`). App icons are generated with `python3 scripts/make_icons.py`.
