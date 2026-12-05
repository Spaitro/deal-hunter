"""One Best Buy open-box scan, then a static snapshot of the dashboard.

    python cloud/run_bestbuy.py --state state --out site/bestbuy

Environment: BESTBUY_API_KEY (required for real data), NTFY_URL (phone alerts),
DEMO=1 (simulated catalog — local testing only).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bestbuy"))
sys.path.insert(0, str(ROOT / "cloud"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state")
    ap.add_argument("--out", default="site/bestbuy")
    ap.add_argument("--no-scan", action="store_true", help="only rebuild the snapshot")
    args = ap.parse_args()
    state, out = Path(args.state).resolve(), Path(args.out).resolve()
    state.mkdir(parents=True, exist_ok=True)
    os.environ["OBH_DB"] = str(state / "bestbuy.db")

    from app import main as web            # noqa: E402  (OBH_DB must be set first)
    from app import settings as cfg        # noqa: E402
    from app.packs import PACKS            # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402
    import freeze                          # noqa: E402

    db = web.db
    # --- first run: install the PC hardware watches instead of the generic one
    if not db.one("SELECT 1 FROM watches LIMIT 1"):
        now = time.time()
        for w in PACKS["pc-hardware"]["watches"]:
            row = {**web.clean_watch(w), "created_at": now}
            db.x(f"INSERT INTO watches({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
        print(f"seeded {len(PACKS['pc-hardware']['watches'])} PC hardware watches")
    # --- settings that make sense in the cloud
    cfg.update(db, {
        "notify_desktop": False,
        "notify_browser": True,
        "demo_mode": os.environ.get("DEMO") == "1",
        "ntfy_url": os.environ.get("NTFY_URL", ""),
    })

    if not args.no_scan:
        s = cfg.load(db)
        if s["api_key"] or s["demo_mode"]:
            asyncio.run(web.scanner.scan())
            st = web.scanner.status
            print("scan:", json.dumps(st.get("last_summary")), "error:", st.get("last_error"))
        else:
            web.scanner.status["last_error"] = "BESTBUY_API_KEY secret is not set yet."
            print("skipped scan: no BESTBUY_API_KEY")

    # --- snapshot
    out.mkdir(parents=True, exist_ok=True)
    freeze.copy_page(
        ROOT / "bestbuy" / "static", out, extra_scripts=["bestbuy_static.js"],
        extra_css=("body.static-snapshot #scan-btn, body.static-snapshot [data-tab=settings],"
                   "body.static-snapshot #w-new, body.static-snapshot #presets, body.static-snapshot .toolbar .muted.small,"
                   "body.static-snapshot .watch .actions, body.static-snapshot [data-act=star],"
                   "body.static-snapshot [data-act=hide], body.static-snapshot [data-act=watch],"
                   "body.static-snapshot #a-read, body.static-snapshot #a-clear, body.static-snapshot #f-hidden,"
                   "body.static-snapshot label:has(#f-hidden), body.static-snapshot #export,"
                   "body.static-snapshot .banner button{display:none!important} main{padding-bottom:40px}"),
    )
    (out / "bestbuy_static.js").write_text((ROOT / "cloud" / "bestbuy_static.js").read_text())

    rows = web.deal_rows(inactive=True, sort="score")
    keep = [r for r in rows if r["active"] or time.time() - r["last_seen"] < 14 * 86400]
    for r in keep:
        pts = db.q("SELECT price, ts FROM price_history WHERE sku=? AND condition=? ORDER BY ts DESC LIMIT 40",
                   (r["sku"], r["condition"]))
        r["spark"] = [[p["price"], p["ts"]] for p in reversed(pts)]
        if r["spark"] and r["active"]:
            r["spark"].append([r["price"], time.time()])
    conds = sorted({r["condition"] for r in keep})
    freeze.write_json(out, "deals_all.json", {"items": keep, "conditions": conds})

    client = TestClient(web.app)  # no `with`: that would run startup and launch the scan loop
    if True:
        status = client.get("/api/status").json()
        status.update(running=False, progress="", next_scan=None)
        if not cfg.load(db)["api_key"] and not cfg.load(db)["demo_mode"]:
            status["last_error"] = "Best Buy API key not set yet (GitHub secret BESTBUY_API_KEY)."
        freeze.write_json(out, "status.json", status)
        # public site: never publish secrets, not even masked
        pub = client.get("/api/settings").json()
        for k in list(pub):
            if k in cfg.SECRET_KEYS:
                pub[k] = ""
        freeze.write_json(out, "settings.json", pub)
        urls = ["/api/watches", "/api/packs", "/api/alerts?limit=200"]
        urls += [f"/api/alerts?limit=200&kind={k}" for k in ("new", "drop", "low", "back")]
        urls += [f"/api/history/{sku}" for sku in sorted({r['sku'] for r in keep})]
        print("freeze:", freeze.freeze_urls(client, urls, out))
    print(f"snapshot: {len(keep)} deals -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
