"""Background scanner: fetch watches → diff offers → record history → fire alerts."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from typing import Any

from . import scoring, settings
from .bestbuy import BestBuyClient, BestBuyError
from .db import DB
from .demo import DemoClient
from .notifier import Notifier, in_quiet_hours

log = logging.getLogger("watcher")
SEARCH_CACHE_SEC = 6 * 3600


class Hub:
    """Fan-out of live events to connected browsers (Server-Sent Events)."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self.subs.discard(q)

    def publish(self, event: str, data: Any):
        for q in list(self.subs):
            try:
                q.put_nowait((event, data))
            except asyncio.QueueFull:
                pass


def parse_skus(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"(?<!\d)\d{6,8}(?!\d)", text or "")))


def word_groups(csv: str) -> list[list[str]]:
    return [[w.strip().lower() for w in g.split("|") if w.strip()] for g in (csv or "").split(",") if g.strip()]


def in_scope(w: dict, name: str, condition: str) -> bool:
    """Watch filters that define which offers a watch covers (not price rules)."""
    conds = [c.strip().lower() for c in (w["conditions"] or "").split(",") if c.strip()]
    if conds and condition not in conds:
        return False
    title = name.lower()
    if any(not any(x in title for x in g) for g in word_groups(w["include_words"])):
        return False
    if any(any(x in title for x in g) for g in word_groups(w["exclude_words"])):
        return False
    return True


def passes_rules(w: dict, d: dict) -> bool:
    """Per-watch alert thresholds."""
    if d["pct"] < (w["min_discount_pct"] or 0):
        return False
    if d["savings"] < (w["min_savings"] or 0):
        return False
    if w["min_price"] and d["price"] < w["min_price"]:
        return False
    if w["max_price"] and d["price"] > w["max_price"]:
        return False
    if w["min_rating"] and (d.get("rating") or 0) < w["min_rating"]:
        return False
    if d["score"] < (w["min_score"] or 0):
        return False
    return True


class Scanner:
    def __init__(self, db: DB, hub: Hub):
        self.db = db
        self.hub = hub
        self.notifier = Notifier()
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.only_watch: int | None = None
        self.status: dict[str, Any] = {
            "running": False, "progress": "", "last_start": None, "last_end": None,
            "next_scan": None, "last_error": None, "last_summary": None,
        }

    def _set(self, **kw):
        self.status.update(kw)
        self.hub.publish("status", self.snapshot())

    def snapshot(self) -> dict:
        s = settings.load(self.db)
        return {**self.status, "calls_today": self.db.calls_today(), "demo_mode": s["demo_mode"],
                "has_key": bool(s["api_key"]), "interval": s["poll_interval_sec"],
                "quiet": in_quiet_hours(s)}

    def trigger(self, watch_id: int | None = None):
        self.only_watch = watch_id
        self.wake.set()

    def client(self, s: dict):
        if s["demo_mode"]:
            return DemoClient(on_call=self.db.count_call)
        return BestBuyClient(s["api_key"], s["requests_per_sec"], on_call=self.db.count_call)

    # ---- main loop -------------------------------------------------------
    async def run_forever(self):
        await asyncio.sleep(2)
        while True:
            s = settings.load(self.db)
            if s["api_key"] or s["demo_mode"]:
                try:
                    await self.scan(self.only_watch)
                except Exception as e:  # noqa: BLE001 — never let the loop die
                    log.exception("scan failed")
                    self._set(last_error=f"{type(e).__name__}: {e}", running=False, progress="")
            else:
                self._set(last_error="Add your Best Buy API key in Settings (or turn on demo mode) to start scanning.")
            self.only_watch = None
            interval = settings.load(self.db)["poll_interval_sec"]
            delay = interval * random.uniform(0.95, 1.05)
            self._set(next_scan=time.time() + delay)
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # ---- one scan --------------------------------------------------------
    async def _fetch(self, client, w: dict, s: dict) -> tuple[list[dict], bool]:
        t, q = w["type"], (w["query"] or "").strip()
        if t == "all":
            return await client.openbox_all(s["max_pages_per_watch"])
        if t == "category":
            return await client.openbox_category(q, s["max_pages_per_watch"])
        if t == "sku":
            skus = parse_skus(q)
            if not skus:
                raise BestBuyError("SKU watch has no SKUs")
            return await client.openbox_skus(skus)
        if t == "search":
            cached = json.loads(w["sku_cache"]) if w.get("sku_cache") else None
            if cached is None or time.time() - (w["sku_cache_at"] or 0) > SEARCH_CACHE_SEC:
                cached = await client.search_skus(q, s["search_sku_pages"])
                self.db.x("UPDATE watches SET sku_cache=?, sku_cache_at=? WHERE id=?",
                          (json.dumps(cached), time.time(), w["id"]))
            if not cached:
                return [], True
            return await client.openbox_skus(cached)
        raise BestBuyError(f"Unknown watch type {t}")

    async def scan(self, only_watch: int | None = None):
        if self.lock.locked():
            return
        async with self.lock:
            s = settings.load(self.db)
            sql = "SELECT * FROM watches WHERE enabled=1" + (" AND id=?" if only_watch else "") + " ORDER BY id"
            watches = self.db.q(sql, (only_watch,) if only_watch else ())
            if not watches:
                self._set(last_error="No enabled watches — add one on the Watches tab.")
                return
            t0 = time.time()
            self._set(running=True, last_start=t0, last_error=None, progress="Starting…")
            client = self.client(s)
            products: dict[str, dict] = {}
            covered: dict[tuple[str, str], list[dict]] = {}   # offer → watches covering it this scan
            complete_ids: list[int] = []
            ok_ids: list[int] = []
            errors: list[str] = []
            fetch_cache: dict[tuple[str, str], tuple[list[dict], bool]] = {}
            try:
                for i, w in enumerate(watches, 1):
                    self._set(progress=f"Watch {i}/{len(watches)}: {w['name']}")
                    try:
                        ck = (w["type"], w["query"])
                        if ck not in fetch_cache:
                            fetch_cache[ck] = await self._fetch(client, w, s)
                        items, complete = fetch_cache[ck]
                    except BestBuyError as e:
                        errors.append(f"{w['name']}: {e}")
                        self.db.x("UPDATE watches SET last_error=? WHERE id=?", (str(e), w["id"]))
                        if "Access denied" in str(e) or "No Best Buy API key" in str(e):
                            break   # pointless to continue with a bad key
                        continue
                    n = 0
                    for p in items:
                        for o in p["offers"]:
                            if in_scope(w, p["name"], o["condition"]):
                                products[p["sku"]] = p
                                covered.setdefault((p["sku"], o["condition"]), []).append(w)
                                n += 1
                    ok_ids.append(w["id"])
                    if complete:
                        complete_ids.append(w["id"])
                    self.db.x("UPDATE watches SET last_error=NULL, last_count=? WHERE id=?", (n, w["id"]))
            finally:
                await client.close()

            self._set(progress="Analyzing deals…")
            alerts = self._process(s, products, covered, complete_ids, t0)
            now = time.time()
            for wid in ok_ids:
                self.db.x("UPDATE watches SET last_run=? WHERE id=?", (now, wid))

            sent: dict[str, str] = {}
            if alerts:
                for a in alerts:
                    self.hub.publish("alert", a)
                if not in_quiet_hours(s):
                    self._set(progress=f"Sending {len(alerts)} alerts…")
                    sent = await self.notifier.send_batch(s, alerts)
                    for a in alerts:
                        self.db.x("UPDATE alerts SET channels=? WHERE id=?", (json.dumps(sent), a["id"]))
            summary = {
                "offers": len(covered), "alerts": len(alerts), "watches": len(watches),
                "seconds": round(now - t0, 1), "channels": sent, "errors": errors,
            }
            self._set(running=False, progress="", last_end=now, last_summary=summary,
                      last_error="; ".join(errors) if errors else None)
            self.hub.publish("scan", summary)

    # ---- diff + alert decisions -----------------------------------------
    def _process(self, s: dict, products: dict, covered: dict, complete_ids: list[int], t0: float) -> list[dict]:
        now = time.time()
        events: list[dict] = []
        with self.db.tx():
            c = self.db.conn
            for sku, p in products.items():
                c.execute(
                    """INSERT INTO products(sku,name,image,web_url,cart_url,regular_price,new_price,rating,review_count,first_seen,last_seen)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(sku) DO UPDATE SET name=excluded.name, image=COALESCE(excluded.image,image),
                         web_url=excluded.web_url, cart_url=COALESCE(excluded.cart_url,cart_url),
                         regular_price=COALESCE(excluded.regular_price,regular_price),
                         new_price=COALESCE(excluded.new_price,new_price), rating=excluded.rating,
                         review_count=excluded.review_count, last_seen=excluded.last_seen""",
                    (sku, p["name"], p["image"], p["web_url"], p["cart_url"], p["regular_price"], p["new_price"],
                     p["rating"], p["review_count"], now, now),
                )
            for (sku, cond), ws in covered.items():
                p = products[sku]
                o = next(x for x in p["offers"] if x["condition"] == cond)
                price = o["price"]
                prev = c.execute("SELECT * FROM offers WHERE sku=? AND condition=?", (sku, cond)).fetchone()
                prev = dict(prev) if prev else None
                hist_n = c.execute("SELECT COUNT(*) FROM price_history WHERE sku=? AND condition=?",
                                   (sku, cond)).fetchone()[0]
                lowest = min(prev["lowest_price"], price) if prev else price
                kind = None
                if prev is None:
                    baseline = all(w["last_run"] is None for w in ws) and not s["alert_first_scan"]
                    kind = None if baseline else "new"
                elif not prev["active"]:
                    kind = "back"
                elif price <= prev["price"] * (1 - s["min_drop_pct"] / 100) and price < prev["price"] - 0.005:
                    kind = "low" if price < prev["lowest_price"] - 0.005 else "drop"
                changed = prev is None or not prev["active"] or abs(price - prev["price"]) > 0.005
                if changed:
                    c.execute("INSERT INTO price_history(sku,condition,price,ts) VALUES(?,?,?,?)",
                              (sku, cond, price, now))
                    hist_n += 1
                sc = scoring.score(price, p["regular_price"], p["new_price"], o["regular"], p["rating"],
                                   p["review_count"], lowest, hist_n)
                if prev is None:
                    c.execute("""INSERT INTO offers(sku,condition,price,prev_price,lowest_price,highest_price,score,
                                 active,first_seen,last_seen,last_change) VALUES(?,?,?,?,?,?,?,1,?,?,?)""",
                              (sku, cond, price, None, price, price, sc, now, now, now))
                else:
                    c.execute("""UPDATE offers SET price=?, prev_price=?, lowest_price=?, highest_price=MAX(highest_price,?),
                                 score=?, active=1, last_seen=?, last_change=? WHERE sku=? AND condition=?""",
                              (price, prev["price"] if changed else prev["prev_price"], lowest, price, sc, now,
                               now if changed else prev["last_change"], sku, cond))
                for w in ws:
                    c.execute("""INSERT INTO offer_watch(watch_id,sku,condition,last_seen) VALUES(?,?,?,?)
                                 ON CONFLICT DO UPDATE SET last_seen=excluded.last_seen""", (w["id"], sku, cond, now))
                if kind:
                    events.append({"kind": kind, "sku": sku, "condition": cond, "price": price,
                                   "prev_price": prev["price"] if prev else None, "score": sc, "watches": ws, "o": o})

            # offers that vanished from a fully-scanned watch are gone (sold)
            if complete_ids:
                marks = ",".join("?" * len(complete_ids))
                c.execute(f"""UPDATE offers SET active=0, last_change=? WHERE active=1 AND last_seen < ? AND EXISTS (
                                SELECT 1 FROM offer_watch ow WHERE ow.sku=offers.sku AND ow.condition=offers.condition
                                AND ow.watch_id IN ({marks}))""", (now, t0, *complete_ids))

        return self._make_alerts(s, products, events, now)

    def _make_alerts(self, s: dict, products: dict, events: list[dict], now: float) -> list[dict]:
        enabled = {k for k in ("new", "drop", "back", "low") if s[f"alert_on_{k}"]}
        out = []
        for e in events:
            if e["kind"] not in enabled or e["score"] < s["global_min_score"]:
                continue
            p = products[e["sku"]]
            row = self.db.one("SELECT hidden FROM products WHERE sku=?", (e["sku"],))
            if row and row["hidden"]:
                continue
            m = scoring.deal_metrics(e["price"], p["regular_price"], p["new_price"], e["o"]["regular"])
            if m["worse_than_new"] and s["warn_worse_than_new"]:
                continue
            d = {**m, "price": e["price"], "rating": p["rating"], "score": e["score"]}
            matched = [w["name"] for w in e["watches"] if w["alert"] and passes_rules(w, d)]
            if not matched:
                continue
            last = self.db.one("SELECT price, ts FROM alerts WHERE sku=? AND condition=? AND kind!='test' "
                               "ORDER BY ts DESC LIMIT 1", (e["sku"], e["condition"]))
            if last and now - last["ts"] < s["cooldown_hours"] * 3600 and e["price"] >= last["price"] - 0.005:
                continue
            aid = self.db.x("""INSERT INTO alerts(ts,sku,condition,kind,price,prev_price,score,watches)
                               VALUES(?,?,?,?,?,?,?,?)""",
                            (now, e["sku"], e["condition"], e["kind"], e["price"], e["prev_price"], e["score"],
                             json.dumps(matched)))
            out.append(alert_payload({
                "id": aid, "ts": now, "sku": e["sku"], "condition": e["condition"], "kind": e["kind"],
                "price": e["price"], "prev_price": e["prev_price"], "score": e["score"], "watches": matched,
                "name": p["name"], "image": p["image"], "web_url": p["web_url"], "cart_url": p["cart_url"],
                "regular_price": p["regular_price"], "new_price": p["new_price"], "offer_regular": e["o"]["regular"],
                "rating": p["rating"], "review_count": p["review_count"],
            }))
        return out


def alert_payload(r: dict) -> dict:
    """Shape an alert (from a scan or a DB row joined with products) for the UI and notifiers."""
    m = scoring.deal_metrics(r["price"], r.get("regular_price"), r.get("new_price"), r.get("offer_regular"))
    watches = r.get("watches")
    if isinstance(watches, str):
        watches = json.loads(watches or "[]")
    return {
        "id": r.get("id"), "ts": r.get("ts"), "kind": r["kind"], "sku": r["sku"], "condition": r["condition"],
        "name": r.get("name") or f"SKU {r['sku']}", "image": r.get("image"),
        "url": r.get("web_url") or f"https://www.bestbuy.com/site/{r['sku']}.p?skuId={r['sku']}",
        "cart_url": r.get("cart_url"), "price": r["price"], "prev_price": r.get("prev_price"),
        "ref": m["ref"], "list": m["list"], "savings": m["savings"], "pct": m["pct"],
        "score": r.get("score") or 0, "label": scoring.label(r.get("score") or 0),
        "rating": r.get("rating"), "review_count": r.get("review_count"), "watches": watches or [],
        "channels": json.loads(r["channels"]) if isinstance(r.get("channels"), str) else r.get("channels"),
        "read": r.get("read", 0),
    }
