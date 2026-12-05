"""FastAPI app: REST API + live event stream + static dashboard."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import scoring, settings
from .bestbuy import BestBuyError
from .categories import QUICK_CATEGORIES
from .db import DB
from .packs import PACKS
from .scanner import Hub, Scanner, alert_payload

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).resolve().parent.parent / "static"

db = DB()
hub = Hub()
scanner = Scanner(db, hub)

WATCH_FIELDS = {
    "name": str, "type": str, "query": str, "conditions": str, "min_discount_pct": float,
    "min_savings": float, "min_price": float, "max_price": float, "min_rating": float, "min_score": float,
    "include_words": str, "exclude_words": str, "alert": int, "enabled": int,
}


def seed():
    if not db.one("SELECT 1 FROM watches LIMIT 1"):
        db.x("""INSERT INTO watches(name,type,query,min_discount_pct,created_at)
                VALUES('All open-box · 25%+ off','all','',25,?)""", (time.time(),))


@asynccontextmanager
async def lifespan(_: FastAPI):
    seed()
    task = asyncio.create_task(scanner.run_forever())
    yield
    task.cancel()
    await scanner.notifier.close()


app = FastAPI(title="Best Buy Open-Box Deal Watcher", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


# ---- status / scanning -----------------------------------------------------
@app.get("/api/status")
def status():
    snap = scanner.snapshot()
    snap["counts"] = db.one("""SELECT
        (SELECT COUNT(*) FROM offers WHERE active=1) AS active_offers,
        (SELECT COUNT(*) FROM products) AS products,
        (SELECT COUNT(*) FROM alerts WHERE read=0 AND kind!='test') AS unread,
        (SELECT COUNT(*) FROM watches WHERE enabled=1) AS watches""")
    return snap


@app.post("/api/scan")
def scan_now(body: dict = Body(default={})):
    if scanner.lock.locked():
        return {"ok": False, "message": "A scan is already running"}
    scanner.trigger(body.get("watch_id"))
    return {"ok": True}


@app.get("/api/events")
async def events(request: Request):
    q = hub.subscribe()

    async def gen():
        try:
            yield f"event: status\ndata: {json.dumps(scanner.snapshot())}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev, data = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"event: {ev}\ndata: {json.dumps(data)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- settings -------------------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return settings.public(db)


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    before = settings.load(db)
    after = settings.update(db, body)
    if (before["api_key"], before["demo_mode"]) != (after["api_key"], after["demo_mode"]) and \
            (after["api_key"] or after["demo_mode"]):
        scanner.trigger()
    hub.publish("status", scanner.snapshot())
    return settings.public(db)


@app.post("/api/settings/test-key")
async def test_key(body: dict = Body(default={})):
    s = settings.load(db)
    key = (body.get("api_key") or "").strip()
    if key and "•" not in key:
        s["api_key"] = key
    if s["api_key"]:
        s["demo_mode"] = False   # always test the real key when there is one
    client = scanner.client(s)
    try:
        return {"ok": True, "message": await client.test()}
    except BestBuyError as e:
        return {"ok": False, "message": str(e)}
    finally:
        await client.close()


@app.post("/api/notify/test")
async def test_notify(body: dict = Body(default={})):
    s = settings.load(db)
    channel = body.get("channel")
    row = db.one("""SELECT o.*, p.* FROM offers o JOIN products p USING(sku)
                    WHERE o.active=1 ORDER BY o.score DESC LIMIT 1""")
    sample = row and {**row, "kind": "test", "watches": ["Test"]}
    sample = sample or {
        "sku": "6505727", "condition": "excellent", "kind": "test", "price": 279.99, "score": 88,
        "name": "Sony - WH-1000XM5 Wireless Noise-Canceling Headphones (sample)", "regular_price": 399.99,
        "new_price": 399.99, "rating": 4.6, "review_count": 9800, "watches": ["Test"],
        "image": None, "web_url": None,
    }
    a = alert_payload(sample)
    hub.publish("alert", a)
    if channel == "browser":
        return {"results": {"browser": "ok"}}
    channels = [channel] if channel else scanner.notifier.channels(s)
    if not channels:
        return {"results": {}, "message": "No push channels configured yet."}
    results = {}
    for ch in channels:
        results.update(await scanner.notifier.send_batch(s, [a], only=ch))
    return {"results": results}


@app.get("/api/categories")
async def categories(q: str = ""):
    q = q.strip()
    if not q:
        return QUICK_CATEGORIES
    local = [c for c in QUICK_CATEGORIES if q.lower() in c["name"].lower()]
    s = settings.load(db)
    if not s["api_key"] and not s["demo_mode"]:
        return local
    client = scanner.client(s)
    try:
        remote = await client.search_categories(q)
    except BestBuyError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await client.close()
    seen = {c["id"] for c in local}
    return local + [c for c in remote if c["id"] not in seen]


# ---- watches ---------------------------------------------------------------
def clean_watch(body: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, typ in WATCH_FIELDS.items():
        if k in body and body[k] is not None:
            v = body[k]
            try:
                out[k] = int(bool(v)) if typ is int else typ(v) if typ is not str else str(v).strip()
            except (TypeError, ValueError) as e:
                raise HTTPException(400, f"Bad value for {k}") from e
    if "type" in out and out["type"] not in ("all", "category", "sku", "search"):
        raise HTTPException(400, "type must be all, category, sku or search")
    return out


@app.get("/api/watches")
def list_watches():
    rows = db.q("""SELECT w.*, (SELECT COUNT(*) FROM offer_watch ow JOIN offers o USING(sku, condition)
                    WHERE ow.watch_id=w.id AND o.active=1) AS active_offers FROM watches w ORDER BY w.id""")
    for r in rows:
        r.pop("sku_cache", None)
    return rows


@app.post("/api/watches")
def create_watch(body: dict = Body(...)):
    w = clean_watch(body)
    if not w.get("name") or not w.get("type"):
        raise HTTPException(400, "name and type are required")
    w["created_at"] = time.time()
    cols = ",".join(w)
    wid = db.x(f"INSERT INTO watches({cols}) VALUES({','.join('?' * len(w))})", list(w.values()))
    if w.get("enabled", 1) and not scanner.lock.locked():
        scanner.trigger(wid)
    return db.one("SELECT * FROM watches WHERE id=?", (wid,))


@app.get("/api/packs")
def list_packs():
    return [{"id": k, "title": v["title"], "count": len(v["watches"])} for k, v in PACKS.items()]


@app.post("/api/packs/{pack_id}")
def install_pack(pack_id: str):
    pack = PACKS.get(pack_id)
    if not pack:
        raise HTTPException(404, "Unknown pack")
    existing = {r["name"] for r in db.q("SELECT name FROM watches")}
    added = []
    for w in pack["watches"]:
        if w["name"] in existing:
            continue
        w = {**clean_watch(w), "created_at": time.time()}
        db.x(f"INSERT INTO watches({','.join(w)}) VALUES({','.join('?' * len(w))})", list(w.values()))
        added.append(w["name"])
    if added and not scanner.lock.locked():
        scanner.trigger()
    return {"added": added, "skipped": len(pack["watches"]) - len(added)}


@app.put("/api/watches/{wid}")
def update_watch(wid: int, body: dict = Body(...)):
    w = clean_watch(body)
    old = db.one("SELECT * FROM watches WHERE id=?", (wid,))
    if not old:
        raise HTTPException(404)
    if w:
        sets = ",".join(f"{k}=?" for k in w)
        db.x(f"UPDATE watches SET {sets} WHERE id=?", [*w.values(), wid])
    if (w.get("type", old["type"]), w.get("query", old["query"])) != (old["type"], old["query"]):
        db.x("UPDATE watches SET sku_cache=NULL, sku_cache_at=NULL WHERE id=?", (wid,))
        db.x("DELETE FROM offer_watch WHERE watch_id=?", (wid,))
    return db.one("SELECT * FROM watches WHERE id=?", (wid,))


@app.delete("/api/watches/{wid}")
def delete_watch(wid: int):
    db.x("DELETE FROM offer_watch WHERE watch_id=?", (wid,))
    db.x("DELETE FROM watches WHERE id=?", (wid,))
    return {"ok": True}


# ---- deals -----------------------------------------------------------------
def deal_rows(q: str = "", condition: str = "", min_pct: float = 0, min_score: float = 0,
              max_price: float = 0, watch: int = 0, starred: bool = False, hidden: bool = False,
              inactive: bool = False, sort: str = "score", new_hours: float = 0) -> list[dict]:
    where = ["1=1"]
    args: list[Any] = []
    if not inactive:
        where.append("o.active=1")
    if condition:
        where.append("o.condition=?")
        args.append(condition)
    if starred:
        where.append("p.starred=1")
    where.append("p.hidden=?")
    args.append(1 if hidden else 0)
    if watch:
        where.append("EXISTS (SELECT 1 FROM offer_watch ow WHERE ow.watch_id=? AND ow.sku=o.sku AND ow.condition=o.condition)")
        args.append(watch)
    if new_hours:
        where.append("o.first_seen >= ?")
        args.append(time.time() - new_hours * 3600)
    for word in q.lower().split():
        where.append("(LOWER(p.name) LIKE ? OR o.sku = ?)")
        args += [f"%{word}%", word]
    rows = db.q(f"""SELECT o.*, p.name, p.image, p.web_url, p.cart_url, p.regular_price, p.new_price, p.rating,
                    p.review_count, p.starred, p.hidden,
                    (SELECT COUNT(*) FROM price_history h WHERE h.sku=o.sku AND h.condition=o.condition) AS hist_n,
                    (SELECT GROUP_CONCAT(watch_id) FROM offer_watch ow WHERE ow.sku=o.sku AND ow.condition=o.condition) AS watch_ids
                    FROM offers o JOIN products p USING(sku) WHERE {' AND '.join(where)}""", args)
    out = []
    for r in rows:
        m = scoring.deal_metrics(r["price"], r["regular_price"], r["new_price"], None)
        if m["pct"] < min_pct or r["score"] < min_score or (max_price and r["price"] > max_price):
            continue
        r.update(m)
        r["label"] = scoring.label(r["score"])
        r["at_low"] = r["hist_n"] > 1 and r["price"] <= r["lowest_price"] + 0.005
        r["url"] = r["web_url"]
        out.append(r)
    keys = {
        "score": lambda r: -r["score"], "pct": lambda r: -r["pct"], "savings": lambda r: -r["savings"],
        "price": lambda r: r["price"], "price_desc": lambda r: -r["price"], "newest": lambda r: -r["first_seen"],
        "changed": lambda r: -r["last_change"],
    }
    out.sort(key=keys.get(sort, keys["score"]))
    return out


@app.get("/api/deals")
def deals(q: str = "", condition: str = "", min_pct: float = 0, min_score: float = 0, max_price: float = 0,
          watch: int = 0, starred: bool = False, hidden: bool = False, inactive: bool = False,
          sort: str = "score", new_hours: float = 0, limit: int = 60, offset: int = 0):
    rows = deal_rows(q, condition, min_pct, min_score, max_price, watch, starred, hidden, inactive, sort, new_hours)
    conds = [r["condition"] for r in db.q("SELECT DISTINCT condition FROM offers ORDER BY condition")]
    page = rows[offset:offset + limit]
    for r in page:
        pts = db.q("""SELECT price, ts FROM price_history WHERE sku=? AND condition=? ORDER BY ts DESC LIMIT 40""",
                   (r["sku"], r["condition"]))
        r["spark"] = [[p["price"], p["ts"]] for p in reversed(pts)]
        if r["spark"] and r["active"]:
            r["spark"].append([r["price"], time.time()])
    return {"total": len(rows), "items": page, "conditions": conds}


@app.get("/api/deals.csv")
def deals_csv(q: str = "", condition: str = "", min_pct: float = 0, min_score: float = 0, max_price: float = 0,
              watch: int = 0, starred: bool = False, sort: str = "score"):
    rows = deal_rows(q, condition, min_pct, min_score, max_price, watch, starred, False, False, sort)
    buf = io.StringIO()
    wr = csv.writer(buf)
    wr.writerow(["sku", "name", "condition", "open_box_price", "new_price_ref", "savings", "pct_off",
                 "score", "lowest_seen", "rating", "reviews", "first_seen", "url"])
    for r in rows:
        wr.writerow([r["sku"], r["name"], r["condition"], r["price"], r["ref"], r["savings"], r["pct"], r["score"],
                     r["lowest_price"], r["rating"], r["review_count"],
                     time.strftime("%Y-%m-%d %H:%M", time.localtime(r["first_seen"])), r["url"]])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=openbox-deals.csv"})


@app.get("/api/history/{sku}")
def history(sku: str):
    p = db.one("SELECT * FROM products WHERE sku=?", (sku,))
    if not p:
        raise HTTPException(404)
    offers = db.q("SELECT * FROM offers WHERE sku=? ORDER BY price", (sku,))
    hist = db.q("SELECT condition, price, ts FROM price_history WHERE sku=? ORDER BY ts", (sku,))
    alerts = db.q("SELECT * FROM alerts WHERE sku=? ORDER BY ts DESC LIMIT 30", (sku,))
    return {"product": p, "offers": offers, "history": hist, "alerts": alerts}


@app.post("/api/products/{sku}/{flag}")
def flag_product(sku: str, flag: str, body: dict = Body(default={})):
    if flag not in ("starred", "hidden"):
        raise HTTPException(400)
    db.x(f"UPDATE products SET {flag}=? WHERE sku=?", (1 if body.get("value", True) else 0, sku))
    return {"ok": True}


@app.post("/api/watch-sku/{sku}")
def watch_sku(sku: str):
    """One-click: add this SKU to the 'Starred SKUs' watch (created on demand)."""
    w = db.one("SELECT * FROM watches WHERE type='sku' AND name='★ My SKUs'")
    if w:
        skus = list(dict.fromkeys([*w["query"].replace(",", " ").split(), sku]))
        db.x("UPDATE watches SET query=?, enabled=1 WHERE id=?", (" ".join(skus), w["id"]))
    else:
        db.x("""INSERT INTO watches(name,type,query,created_at,last_run) VALUES('★ My SKUs','sku',?,?,?)""",
             (sku, time.time(), time.time()))
    db.x("UPDATE products SET starred=1 WHERE sku=?", (sku,))
    return {"ok": True}


# ---- alerts ----------------------------------------------------------------
@app.get("/api/alerts")
def alerts(limit: int = 100, offset: int = 0, kind: str = ""):
    where, args = "a.kind != 'test'", []
    if kind:
        where += " AND a.kind=?"
        args.append(kind)
    rows = db.q(f"""SELECT a.*, p.name, p.image, p.web_url, p.cart_url, p.regular_price, p.new_price, p.rating,
                    p.review_count FROM alerts a LEFT JOIN products p USING(sku)
                    WHERE {where} ORDER BY a.ts DESC LIMIT ? OFFSET ?""", [*args, limit, offset])
    total = db.one(f"SELECT COUNT(*) n FROM alerts a WHERE {where}", args)["n"]
    return {"total": total, "items": [alert_payload(r) for r in rows]}


@app.post("/api/alerts/read")
def alerts_read():
    db.x("UPDATE alerts SET read=1 WHERE read=0")
    return {"ok": True}


@app.delete("/api/alerts")
def alerts_clear():
    db.x("DELETE FROM alerts")
    return {"ok": True}
