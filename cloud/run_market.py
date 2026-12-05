"""One UAE / Libya market-tracker pass, then a static snapshot of its dashboard.

    python cloud/run_market.py --state state --out site/market

Runs the tracker's own scheduler logic once (whatever is due: discovery or price
checks), forwards new hot-deal alerts to ntfy (NTFY_URL), and freezes the dashboard.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKET = ROOT / "market"


def ntfy(url: str, title: str, body: str, click: str | None, priority: int) -> None:
    headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore") or "Deal",
               "Priority": str(priority), "Tags": "moneybag"}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(url, data=f"{title}\n{body}".encode(), headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=20).read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state")
    ap.add_argument("--out", default="site/market")
    ap.add_argument("--no-scan", action="store_true")
    ap.add_argument("--max-items", type=int, default=0, help="testing: only the first N items")
    args = ap.parse_args()
    state, out = Path(args.state).resolve(), Path(args.out).resolve()
    (state / "market").mkdir(parents=True, exist_ok=True)
    os.environ["TRACKER_DATA_DIR"] = str(state / "market")
    os.environ["TRACKER_SCHEDULER"] = "0"
    os.environ.setdefault("TRACKER_SEED", str(MARKET / "TRACK_IT.txt"))
    os.chdir(MARKET)
    sys.path.insert(0, str(MARKET))
    sys.path.insert(0, str(ROOT / "cloud"))

    from fastapi.testclient import TestClient  # noqa: E402
    from tracker import app as tapp, db, deals  # noqa: E402
    from tracker.scheduler import Job  # noqa: E402
    import freeze  # noqa: E402

    tapp.setup_logging()
    db.init()
    tapp.seed_if_empty()
    sched = tapp.SCHEDULER
    started = time.time()

    if not args.no_scan:
        try:
            print("market refs:", deals.refresh())
        except Exception as exc:  # noqa: BLE001 — reference prices are optional
            print("market refs failed:", exc)
        settings = db.get_settings()
        items = db.list_items(enabled_only=True)
        if args.max_items:
            items = items[: args.max_items]
        with_listings = {r["item_id"] for r in db.rows(
            "SELECT DISTINCT item_id FROM listings WHERE status != 'excluded'")}
        now = time.time()
        discover, track = [], []
        for item in items:   # same rule as Scheduler.tick()
            d_every = (item.get("discover_interval") or settings["discover_interval"]) * 60
            t_every = (item.get("track_interval") or settings["track_interval"]) * 60
            last_d, last_c = item.get("last_discovery_at"), item.get("last_checked_at")
            if last_d is None or now - last_d >= d_every * 0.9:
                discover.append(item["id"])
            elif item["id"] in with_listings and (last_c is None or now - last_c >= t_every):
                track.append(item["id"])
        for n, (kind, ids) in enumerate((("discover", discover), ("track", track)), 1):
            if ids:
                job = Job(id=n, kind=kind, item_ids=ids, trigger="schedule")
                sched._run(job)
                print(f"{kind}: {len(ids)} items -> {job.status} {json.dumps(job.stats)}")

    # --- phone alerts for new hot deals
    marker = state / "market_alert_id.txt"
    last_id = int(marker.read_text()) if marker.exists() else None
    client = TestClient(tapp.app)  # no `with`: startup would start the scheduler threads
    alerts = client.get("/api/alerts?limit=100").json()
    found = alerts.get("alerts", alerts) if isinstance(alerts, dict) else alerts
    found = found if isinstance(found, list) else []
    top_id = max((a["id"] for a in found), default=last_id or 0)
    url = os.environ.get("NTFY_URL", "")
    if last_id is not None and url:
        for a in sorted((a for a in found if a["id"] > last_id), key=lambda a: a["id"])[:10]:
            usual = f" (usual {a['usual']:,.0f})" if a.get("usual") else ""
            title = f"{a.get('label', 'Deal')}: {a.get('item')} AED {a['price']:,.0f}{usual}"
            body = f"{a.get('store_name')} · {a.get('listing_name') or ''}"
            try:
                ntfy(url, title, body, a.get("url"), 5 if a.get("tier") == "mind" else 4)
            except Exception as exc:  # noqa: BLE001
                print("ntfy failed:", exc)
    marker.write_text(str(top_id))

    # --- snapshot
    out.mkdir(parents=True, exist_ok=True)
    freeze.copy_page(MARKET / "tracker" / "static", out, extra_css=(
        "body.static-snapshot a[data-view=search], body.static-snapshot #btn-track, body.static-snapshot #btn-discover, body.static-snapshot [data-check]{display:none!important}"))
    urls = ["/api/me", "/api/settings", "/api/status", "/api/overview", "/api/stores",
            "/api/market", "/api/runs?limit=60", "/api/logs?limit=250", "/api/alerts?limit=150"]
    urls += [f"/api/deals?days={d}" for d in (7, 30, 90)]
    urls += [f"/api/events?range={r}&limit=3000" for r in ("24h", "7d", "30d")]
    urls += [f"/api/charts?range={r}" for r in ("7d", "30d", "90d", "all")]
    for item in db.list_items(enabled_only=False):
        urls += [f"/api/items/{item['id']}?range={r}&show_excluded=false" for r in ("24h", "7d", "30d", "90d", "all")]
    print("freeze:", freeze.freeze_urls(client, urls, out), f"in {time.time() - started:.0f}s total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
