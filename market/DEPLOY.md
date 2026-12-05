# Deploying the Sourcing Tracker

The tracker is one Python process: a FastAPI web app plus a built-in scheduler
thread. It stores everything in one SQLite file (`$TRACKER_DATA_DIR/tracker.db`).
Run **exactly one instance**, because two instances would both run the schedule.

What it needs: a small Linux VPS (**2 GB RAM, 1–2 vCPU, ~10 GB disk**). The image
includes the stealth browsers, which account for most of the size and memory. Pick a
region close to the stores (UAE/Middle East if you can): stores block datacenter
IPs far from their customers more often.

## Option A — VPS with Docker + automatic HTTPS (recommended)

1. Point a domain's **A record** at the server's IP (e.g. `prices.example.com`).
2. On the server:

```bash
git clone <your repo> tracker && cd tracker      # or copy this folder over
cp .env.example .env
nano .env        # set DOMAIN, ADMIN_PASSWORD, SECRET_KEY
docker compose up -d --build
```

3. Open `https://prices.example.com` and sign in with `ADMIN_PASSWORD`.

Caddy fetches the HTTPS certificate on its own. On first start, the 79 models in
`TRACK_IT.txt` are imported and a discovery runs right away (about 5 minutes). After that,
the schedule takes over:

| What | Default | Where to change |
|---|---|---|
| Discovery: full search on every enabled store, finds new listings | every 60 min | Items & settings |
| Price check: re-checks known listings for price and stock | every 10 min | Items & settings, or per model |
| Manual run | buttons in the header and on each model | — |

Useful commands:

```bash
docker compose logs -f tracker          # live log
docker compose restart tracker          # restart (history is kept on the volume)
docker compose up -d --build            # deploy a new version
```

### Backups

All the data is in the `tracker-data` volume. This takes a consistent copy while the app is running:

```bash
docker compose exec tracker python3 -c "import sqlite3; s=sqlite3.connect('/data/tracker.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d)"
docker compose cp tracker:/data/backup.db ./backup-$(date +%F).db
```

Put that in a daily cron job to keep off-server copies.

## Option B — plain VPS without Docker

```bash
sudo apt install python3-venv
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m scrapling install && camoufox fetch     # optional stealth browsers
ADMIN_PASSWORD=... SECRET_KEY=... TRACKER_DATA_DIR=/var/lib/tracker python -m tracker.app
```

Keep it running with systemd (`/etc/systemd/system/tracker.service`):

```ini
[Unit]
Description=Sourcing Tracker
After=network-online.target

[Service]
WorkingDirectory=/opt/tracker
Environment=ADMIN_PASSWORD=change-me
Environment=SECRET_KEY=long-random-string
Environment=TRACKER_DATA_DIR=/var/lib/tracker
Environment=COOKIE_SECURE=1
ExecStart=/opt/tracker/.venv/bin/python -m tracker.app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then put Caddy in front for HTTPS (`/etc/caddy/Caddyfile`):

```
prices.example.com {
    reverse_proxy 127.0.0.1:8780
}
```

## Option C — Render

`render.yaml` is a blueprint for a **paid** instance with a 1 GB disk. Render's free
plan won't work: it sleeps when idle, which stops the schedule, and it wipes the
database on every deploy.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_PASSWORD` | empty (no login) | dashboard password, **set it on any public server** |
| `SECRET_KEY` | derived | signs session cookies; set a long random value |
| `TRACKER_DATA_DIR` | `./var` | where `tracker.db` lives |
| `HOST` / `PORT` | `0.0.0.0` / `8780` | bind address |
| `COOKIE_SECURE` | `0` | `1` when served over HTTPS |
| `SESSION_DAYS` | `30` | how long a login lasts |
| `TRACKER_SCHEDULER` | `1` | `0` turns the background schedule off (API/dashboard only) |
| `TRACKER_SEED` | `TRACK_IT.txt` | list imported when the database is empty |

## Legacy Atlas site

The older catalog/compare site (`webapp/serve.py`, port 8770) still works as
before (`./start.sh`). The Docker image now starts the tracker instead.
