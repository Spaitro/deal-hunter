# 🎯 Deal Hunter

PC-hardware price watcher for **US open-box (Best Buy)**, the **UAE** and **Libya**, running for
free in the cloud: **GitHub Actions** does the scanning on a schedule, **Cloudflare Pages** serves
the dashboards, **ntfy** pushes deal alerts to your phone.

| Part | What | Refresh |
|---|---|---|
| `/bestbuy/` | Best Buy open-box deals on GPUs, CPUs, boards, RAM, PSUs, cooling, cases, SSDs, gaming monitors — deal score, price history, all-time lows | every 15 min |
| `/market/` | Sourcing Tracker: 79 models across the UAE + Libyan stores (+ Best Buy), best price per model, moves, deal ranks vs. market / 30-day / used eBay | hourly |
| `/catalog/` | Full catalogs of PC Master, Shop MMI, Crown, Game Arena + Best Buy open-box, matched across stores | every 6 h |

The sites are **read-only snapshots** of the two apps; to edit watches/settings, run the apps locally
(`bestbuy/` → `./run.sh`, `market/` → `python3 -m tracker.app`).

## Layout

```
bestbuy/   Best Buy open-box watcher (FastAPI app)
market/    UAE/Libya sourcing tracker + catalog archiver
cloud/     run_all.py (scheduler for one pass), run_bestbuy.py, run_market.py,
           freeze.py + static_shim.js (turn the apps into static snapshots)
.github/workflows/scan.yml   the schedule
```

## Secrets (repo → Settings → Secrets and variables → Actions)

| Secret | Needed for |
|---|---|
| `BESTBUY_API_KEY` | Best Buy data (free key at developer.bestbuy.com) |
| `NTFY_URL` | phone alerts — `https://ntfy.sh/<your secret topic>`; subscribe to the topic in the ntfy app |
| `CLOUDFLARE_API_TOKEN` | auto-deploy — token with *Account → Cloudflare Pages → Edit* |
| `CLOUDFLARE_ACCOUNT_ID` | auto-deploy |

## Notes / limits

- Price history and alert state live in the Actions cache (`state/`). If it is ever evicted the
  next run simply starts a fresh history.
- GitHub pauses scheduled workflows in public repos after 60 days without repository activity —
  any commit (or re-enabling it on the Actions tab) resumes it.
- Runs from GitHub's US datacenters: stores that block datacenter traffic or need a browser show
  up as search links / are skipped. No anti-bot browsers are installed in the cloud.
- Prices are snapshots of public listings and the Best Buy API — confirm on the store before buying.
