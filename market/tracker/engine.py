"""Discovery + tracking engine.

    discover  search an item on every enabled store, record every listing that
              passes the item's rule (new listings appear here)
    track     re-search the item only on the stores that already have
              listings for it, update prices / stock, notice listings that
              disappeared

Both go through the same path: per store, run the sourcing adapter for the
item's query, filter through the rule, then reconcile with the database in a
single transaction. A store that errors (or answers with nothing at all) is
treated as "unknown" — its listings are left alone instead of being counted as
missing, so a store outage never wipes history.
"""

from __future__ import annotations

import concurrent.futures
import html
import json
import logging
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from scraper.http import HttpClient
from scraper.uae_sourcing import STORES, _run_adapter

from . import db
from .matching import Rule

log = logging.getLogger("tracker.engine")

# Stores left out of the default set: browser-only walls (slow, fragile on a
# datacenter IP), Amazon (soft-blocks bursts), the wholesale/B2B feeds and the
# Cloudflare store whose fallback is an archived snapshot.
DEFAULT_OFF = {"amazon_ae", "uaepc", "gamearena", "tradeling"}
# Hits filled from an archived snapshot are not live prices — never tracked.
STALE_MARKERS = ("catalog price", "catalog snapshot")
_DROP_PARAMS = {"fbclid", "gclid", "ref", "srsltid", "_pos", "_sid", "_ss", "_psq", "_v"}


def store_catalog() -> list[dict[str, Any]]:
    out = []
    for key, entry in STORES.items():
        browser_only = entry["kind"] == "link"
        out.append({
            "key": key,
            "name": entry["name"],
            "home": entry["home"],
            "kind": entry["kind"],
            "browser_only": browser_only,
            "default_on": not browser_only and key not in DEFAULT_OFF,
            "note": entry.get("note"),
        })
    return out


def enabled_stores(settings: dict[str, Any] | None = None) -> list[str]:
    settings = settings or db.get_settings()
    chosen = settings.get("stores")
    if chosen is None:
        return [s["key"] for s in store_catalog() if s["default_on"]]
    return [key for key in chosen if key in STORES]


def url_key(url: str) -> str:
    """Stable identity of a product URL: no scheme/www/tracking params/slash."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    host = parts.netloc.lower().removeprefix("www.")
    path = urllib.parse.unquote(parts.path).rstrip("/") or "/"
    params = sorted(
        (k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _DROP_PARAMS
    )
    query = urllib.parse.urlencode(params)
    return f"{host}{path}" + (f"?{query}" if query else "")


# ------------------------------------------------------------------ fetching


@dataclass
class FetchResult:
    hits: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0                  # everything the adapter returned (priced or not)
    error: str | None = None
    ms: int = 0

    @property
    def conclusive(self) -> bool:
        """The store answered with real results — absence of a listing means something."""
        return self.error is None and self.total > 0


def fetch_store(client: HttpClient, store: str, query: str, limit: int) -> FetchResult:
    started = time.monotonic()
    try:
        raw = _run_adapter(STORES[store], client, query, limit)
    except Exception as exc:  # noqa: BLE001 - one store must never break a run
        return FetchResult(error=f"{type(exc).__name__}: {exc}"[:240],
                           ms=int((time.monotonic() - started) * 1000))
    hits = []
    for hit in raw:
        data = hit.to_dict()
        note = (data.get("note") or "").lower()
        if not data.get("price") or not data.get("url"):
            continue
        if any(marker in note for marker in STALE_MARKERS):
            continue
        data["name"] = html.unescape(data.get("name") or "").strip()
        hits.append(data)
    # only live priced hits prove the store answered: a lone deep-link or an
    # archived-snapshot fill says nothing about what is listed right now
    return FetchResult(hits=hits, total=len(hits), ms=int((time.monotonic() - started) * 1000))


# Hard ceiling for one store search, whatever the fetch layer does underneath
# (a browser escalation legitimately takes ~60 s; a socket that never answers
# must not freeze the whole run).
STORE_DEADLINE = 120.0
# A store that blows the deadline this often is skipped for the rest of the run.
MAX_TIMEOUTS = 2


def fetch_with_deadline(client: HttpClient, store: str, query: str, limit: int,
                        deadline: float = STORE_DEADLINE) -> FetchResult:
    box: dict[str, FetchResult] = {}

    def target() -> None:
        box["result"] = fetch_store(client, store, query, limit)

    worker = threading.Thread(target=target, name=f"fetch-{store}", daemon=True)
    worker.start()
    worker.join(deadline)
    if "result" in box:
        return box["result"]
    # the daemon thread is abandoned; it ends whenever its socket gives up
    return FetchResult(error=f"timed out after {deadline:.0f}s", ms=int(deadline * 1000))


class JobCache:
    """Per-run memo: items that share a query (RAM sizes) fetch each store once.

    Also aggregates per-store health so it is written once at the end, and
    benches a store for the rest of the run once it keeps timing out.
    """

    def __init__(self, client: HttpClient, limit: int, deadline: float = STORE_DEADLINE):
        self.client = client
        self.limit = limit
        self.deadline = deadline
        self._results: dict[tuple[str, str], FetchResult] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._guard = threading.Lock()
        self._timeouts: dict[str, int] = {}
        self.health: dict[str, dict[str, Any]] = {}

    def fetch(self, store: str, query: str) -> FetchResult:
        key = (store, query.strip().lower())
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key in self._results:
                return self._results[key]
            if self._timeouts.get(store, 0) >= MAX_TIMEOUTS:
                return FetchResult(error="skipped for this run: store keeps timing out")
            result = fetch_with_deadline(self.client, store, query, self.limit, self.deadline)
            if result.error and result.error.startswith("timed out"):
                with self._guard:
                    self._timeouts[store] = self._timeouts.get(store, 0) + 1
                log.warning("%s timed out on %r", store, query)
            self._results[key] = result
            self._note_health(store, result)
            return result

    def _note_health(self, store: str, result: FetchResult) -> None:
        with self._guard:
            h = self.health.setdefault(store, {"ok": 0, "err": 0, "empty": 0, "ms": [],
                                               "last_error": None, "hits": 0})
            h["ms"].append(result.ms)
            if result.error:
                h["err"] += 1
                h["last_error"] = result.error
            elif result.total == 0:
                h["empty"] += 1
            else:
                h["ok"] += 1
                h["hits"] += len(result.hits)

    def flush_health(self) -> None:
        ts = db.now()
        with db.tx() as con:
            for store, h in self.health.items():
                avg = sum(h["ms"]) / len(h["ms"]) if h["ms"] else None
                con.execute(
                    """
                    INSERT INTO store_health(store, last_ok_at, last_error_at, last_error,
                                             ok_count, error_count, empty_count, avg_ms, last_hits)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(store) DO UPDATE SET
                        last_ok_at    = COALESCE(excluded.last_ok_at, store_health.last_ok_at),
                        last_error_at = COALESCE(excluded.last_error_at, store_health.last_error_at),
                        last_error    = COALESCE(excluded.last_error, store_health.last_error),
                        ok_count      = store_health.ok_count + excluded.ok_count,
                        error_count   = store_health.error_count + excluded.error_count,
                        empty_count   = store_health.empty_count + excluded.empty_count,
                        avg_ms        = CASE WHEN store_health.avg_ms IS NULL THEN excluded.avg_ms
                                             ELSE store_health.avg_ms * 0.7 + excluded.avg_ms * 0.3 END,
                        last_hits     = excluded.last_hits
                    """,
                    (store, ts if h["ok"] else None, ts if h["err"] else None, h["last_error"],
                     h["ok"], h["err"], h["empty"], avg, h["hits"]),
                )


# ------------------------------------------------------------------ reconcile


def _stock(value: Any) -> int | None:
    if value is True:
        return 1
    if value is False:
        return 0
    return None


def _fmt(price: float | None) -> str:
    return "—" if price is None else f"{price:,.0f} AED"


def _event(con, ts, item_id, listing_id, kind, old=None, new=None, pct=None, message="",
           tier=None) -> None:
    con.execute(
        "INSERT INTO events(ts, item_id, listing_id, type, old, new, pct, message, tier) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts, item_id, listing_id, kind, old, new, pct, message, tier),
    )


def suspect_floor(prices: list[float]) -> float:
    """Prices under 45% of the model's median are almost always a store-side
    error or a mislabeled accessory: they never count as the best price."""
    prices = sorted(p for p in prices if p)
    if len(prices) < 3:
        return 0.0
    mid = len(prices) // 2
    median = prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2
    return median * 0.45


def snapshot_values(con, item_id: int) -> dict[str, Any]:
    active = con.execute(
        "SELECT id, store, store_name, price, in_stock FROM listings "
        "WHERE item_id = ? AND status = 'active' AND ignored = 0 AND price IS NOT NULL",
        (item_id,),
    ).fetchall()
    floor = suspect_floor([r["price"] for r in active])
    buyable = [r for r in active if r["in_stock"] != 0 and r["price"] >= floor]
    best = min(buyable, key=lambda r: r["price"]) if buyable else None
    return {
        "best": best["price"] if best else None,
        "best_store": best["store_name"] if best else None,
        "best_listing": best["id"] if best else None,
        "avg": round(sum(r["price"] for r in buyable) / len(buyable), 2) if buyable else None,
        "n_listings": len(active),
        "n_in_stock": sum(1 for r in active if r["in_stock"] == 1),
        "n_stores": len({r["store"] for r in active}),
    }


def write_snapshot(con, item: dict[str, Any], ts: int, quiet: bool) -> dict[str, Any]:
    snap = snapshot_values(con, item["id"])
    prev = con.execute(
        "SELECT * FROM item_snapshots WHERE item_id = ? ORDER BY ts DESC LIMIT 1", (item["id"],)
    ).fetchone()
    low = con.execute("SELECT MIN(best) FROM item_snapshots WHERE item_id = ? AND best IS NOT NULL",
                      (item["id"],)).fetchone()[0]
    fields = ("best", "best_listing", "n_listings", "n_in_stock", "n_stores")
    changed = prev is None or any(prev[f] != snap[f] for f in fields)
    if changed or ts - prev["ts"] >= 3600:
        con.execute(
            "INSERT INTO item_snapshots(item_id, ts, best, best_store, best_listing, avg, "
            "n_listings, n_in_stock, n_stores) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item["id"], ts, snap["best"], snap["best_store"], snap["best_listing"], snap["avg"],
             snap["n_listings"], snap["n_in_stock"], snap["n_stores"]),
        )
    best = snap["best"]
    if best is not None and not quiet:
        if low is not None and best < low - 0.005:
            pct = round((best - low) / low * 100, 2)
            _event(con, ts, item["id"], snap["best_listing"], "new_low", low, best, pct,
                   f"{item['name']}: new lowest price {_fmt(best)} at {snap['best_store']} "
                   f"(previous low {_fmt(low)})")
        target = item.get("target_price")
        prev_best = prev["best"] if prev is not None else None
        if target and best <= target and (prev_best is None or prev_best > target):
            _event(con, ts, item["id"], snap["best_listing"], "target_hit", target, best, None,
                   f"{item['name']}: {_fmt(best)} at {snap['best_store']} is at or below your "
                   f"target of {_fmt(target)}")
        _deal_event(con, item, snap, ts)
    return snap


def _deal_event(con, item: dict[str, Any], snap: dict[str, Any], ts: int) -> None:
    """Flag the best price when it rates Great or better — once per day, unless
    it climbs a rank or gets cheaper still."""
    from . import deals

    best = snap["best"]
    verdict = deals.rate(best, deals.context(con, item))
    if not deals.is_hot(verdict):
        return
    last = con.execute("SELECT new, tier FROM events WHERE item_id = ? AND type = 'hot_deal' AND ts >= ? "
                       "ORDER BY ts DESC LIMIT 1", (item["id"], ts - 86400)).fetchone()
    if last is not None and best >= last["new"] - 0.005 and not deals.better(verdict["tier"], last["tier"] or "great"):
        return
    why = f" — {verdict['reasons'][0]}" if verdict["reasons"] else ""
    _event(con, ts, item["id"], snap["best_listing"], "hot_deal", verdict["usual"], best, verdict["score"],
           f"{item['name']}: {verdict['label'].lower()} — {_fmt(best)} at {snap['best_store']}, "
           f"{abs(verdict['score']):.0f}% under the usual price{why}", tier=verdict["tier"])


def reconcile(
    item: dict[str, Any],
    matched: dict[tuple[str, str], dict[str, Any]],
    conclusive_stores: set[str],
    kind: str,
    settings: dict[str, Any],
    raw: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Write one item's check results. Returns counters for the run stats."""
    ts = db.now()
    item_id = item["id"]
    # the very first look at an item fills the baseline — no "new listing" noise
    quiet = item.get("last_discovery_at") is None and item.get("last_checked_at") is None
    alert_pct = float(settings.get("alert_min_pct") or 0)
    threshold = int(settings.get("miss_threshold") or 3)
    stats = {"seen": 0, "new": 0, "changes": 0, "gone": 0}

    with db.tx() as con:
        existing = {
            (r["store"], r["url_key"]): dict(r)
            for r in con.execute("SELECT * FROM listings WHERE item_id = ?", (item_id,))
        }
        for key, hit in matched.items():
            stats["seen"] += 1
            price = float(hit["price"])
            stock = _stock(hit.get("in_stock"))
            row = existing.get(key)
            if row is None:
                cur = con.execute(
                    "INSERT INTO listings(item_id, store, store_name, url, url_key, name, image, brand, "
                    "price, compare_at, in_stock, status, first_seen, last_seen, last_checked, note) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                    (item_id, hit["store"], hit["store_name"], hit["url"], key[1], hit["name"],
                     hit.get("image"), hit.get("brand"), price, hit.get("compare_at_price"), stock,
                     ts, ts, ts, hit.get("note")),
                )
                listing_id = cur.lastrowid
                con.execute("INSERT INTO price_points(listing_id, ts, price, in_stock) VALUES(?, ?, ?, ?)",
                            (listing_id, ts, price, stock))
                stats["new"] += 1
                if not quiet:
                    _event(con, ts, item_id, listing_id, "new_listing", None, price, None,
                           f"{hit['store_name']} listed {hit['name'][:90]} at {_fmt(price)}")
                continue

            listing_id = row["id"]
            muted = bool(row["ignored"])
            old_price = row["price"]
            price_changed = old_price is None or abs(price - old_price) > 0.005
            stock_changed = stock != row["in_stock"]
            if price_changed or stock_changed:
                con.execute("INSERT INTO price_points(listing_id, ts, price, in_stock) VALUES(?, ?, ?, ?)",
                            (listing_id, ts, price, stock))
                stats["changes"] += 1
            if price_changed and old_price and not muted:
                pct = round((price - old_price) / old_price * 100, 2)
                if abs(pct) >= alert_pct:
                    kind_ = "price_drop" if price < old_price else "price_rise"
                    _event(con, ts, item_id, listing_id, kind_, old_price, price, pct,
                           f"{row['store_name']}: {_fmt(old_price)} → {_fmt(price)} "
                           f"({pct:+.1f}%) — {hit['name'][:80]}")
            if stock_changed and not muted:
                if row["in_stock"] == 1 and stock == 0:
                    _event(con, ts, item_id, listing_id, "out_of_stock", None, price, None,
                           f"{row['store_name']}: out of stock — {hit['name'][:80]}")
                elif row["in_stock"] == 0 and stock == 1:
                    _event(con, ts, item_id, listing_id, "back_in_stock", None, price, None,
                           f"{row['store_name']}: back in stock at {_fmt(price)} — {hit['name'][:80]}")
            if row["status"] == "gone" and not muted:
                _event(con, ts, item_id, listing_id, "returned", None, price, None,
                       f"{row['store_name']}: listing is back at {_fmt(price)} — {hit['name'][:80]}")
            con.execute(
                "UPDATE listings SET store_name = ?, url = ?, name = ?, image = COALESCE(?, image), "
                "brand = COALESCE(?, brand), price = ?, compare_at = ?, in_stock = ?, status = 'active', "
                "miss_count = 0, last_seen = ?, last_checked = ?, note = ? WHERE id = ?",
                (hit["store_name"], hit["url"], hit["name"], hit.get("image"), hit.get("brand"),
                 price, hit.get("compare_at_price"), stock, ts, ts, hit.get("note"), listing_id),
            )

        for key, row in existing.items():
            if key in matched or row["status"] != "active":
                continue
            if row["store"] not in conclusive_stores:
                continue  # store errored / was not searched: no evidence either way
            misses = row["miss_count"] + 1
            if misses >= threshold:
                con.execute("UPDATE listings SET status = 'gone', miss_count = ?, last_checked = ? "
                            "WHERE id = ?", (misses, ts, row["id"]))
                con.execute("INSERT INTO price_points(listing_id, ts, price, in_stock) VALUES(?, ?, NULL, NULL)",
                            (row["id"], ts))
                stats["gone"] += 1
                if not row["ignored"]:
                    _event(con, ts, item_id, row["id"], "gone", row["price"], None, None,
                           f"{row['store_name']}: listing disappeared — {row['name'][:80]}")
            else:
                con.execute("UPDATE listings SET miss_count = ?, last_checked = ? WHERE id = ?",
                            (misses, ts, row["id"]))

        write_snapshot(con, item, ts, quiet)
        if kind == "discover":
            con.execute("UPDATE items SET last_discovery_at = ?, last_checked_at = ? WHERE id = ?",
                        (ts, ts, item_id))
            if raw is not None:
                con.execute(
                    "INSERT INTO raw_hits(item_id, ts, data) VALUES(?, ?, ?) "
                    "ON CONFLICT(item_id) DO UPDATE SET ts = excluded.ts, data = excluded.data",
                    (item_id, ts, json.dumps(raw, ensure_ascii=False)),
                )
        else:
            con.execute("UPDATE items SET last_checked_at = ? WHERE id = ?", (ts, item_id))
    return stats


# ------------------------------------------------------------------ per item


def stores_for(item: dict[str, Any], kind: str, enabled: list[str]) -> list[str]:
    if kind == "discover":
        return list(enabled)
    have = {r["store"] for r in db.rows(
        "SELECT DISTINCT store FROM listings WHERE item_id = ? AND status != 'excluded'", (item["id"],))}
    return [s for s in enabled if s in have]


def match_hits(rule: Rule, results: dict[str, FetchResult]) -> tuple[dict, list[dict]]:
    matched: dict[tuple[str, str], dict[str, Any]] = {}
    raw: list[dict[str, Any]] = []
    for store, result in results.items():
        for hit in result.hits:
            ok, why = rule.check(hit["name"], hit["price"])
            raw.append({
                "store": store, "store_name": hit["store_name"], "name": hit["name"],
                "price": hit["price"], "url": hit["url"], "in_stock": hit.get("in_stock"),
                "image": hit.get("image"), "brand": hit.get("brand"),
                "compare_at_price": hit.get("compare_at_price"), "note": hit.get("note"),
                "ok": ok, "why": why,
            })
            if not ok:
                continue
            key = (store, url_key(hit["url"]))
            # one product page can show up twice (variants): keep the cheaper
            if key not in matched or hit["price"] < matched[key]["price"]:
                matched[key] = hit
    return matched, raw


def process_item(
    item: dict[str, Any], kind: str, cache: JobCache, settings: dict[str, Any],
    enabled: list[str], workers: int,
) -> dict[str, Any]:
    stores = stores_for(item, kind, enabled)
    if not stores:
        return {"skipped": True, "seen": 0, "new": 0, "changes": 0, "gone": 0, "errors": {}}
    results: dict[str, FetchResult] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(cache.fetch, store, item["query"]): store for store in stores}
        for future in concurrent.futures.as_completed(futures):
            results[futures[future]] = future.result()
    rule = Rule.from_item(item)
    matched, raw = match_hits(rule, results)
    conclusive = {store for store, result in results.items() if result.conclusive}
    stats = reconcile(item, matched, conclusive, kind, settings, raw)
    stats["errors"] = {store: r.error for store, r in results.items() if r.error}
    stats["stores"] = len(stores)
    return stats


def reapply_rule(item: dict[str, Any]) -> dict[str, int]:
    """After a rule edit: exclude listings the rule now rejects, and add the
    ones from the last discovery that it now accepts — no network needed."""
    rule = Rule.from_item(item)
    excluded = restored = 0
    with db.tx() as con:
        for listing in con.execute("SELECT * FROM listings WHERE item_id = ?", (item["id"],)).fetchall():
            ok, _ = rule.check(listing["name"], listing["price"])
            if not ok and listing["status"] != "excluded":
                con.execute("UPDATE listings SET status = 'excluded' WHERE id = ?", (listing["id"],))
                excluded += 1
            elif ok and listing["status"] == "excluded":
                con.execute("UPDATE listings SET status = 'active', miss_count = 0 WHERE id = ?",
                            (listing["id"],))
                restored += 1
    raw = db.row("SELECT data FROM raw_hits WHERE item_id = ?", (item["id"],))
    added = 0
    if raw:
        known = {(r["store"], r["url_key"]) for r in db.rows(
            "SELECT store, url_key FROM listings WHERE item_id = ?", (item["id"],))}
        matched = {}
        for hit in json.loads(raw["data"]):
            ok, _ = rule.check(hit["name"], hit["price"])
            key = (hit["store"], url_key(hit["url"]))
            if ok and key not in known and (key not in matched or hit["price"] < matched[key]["price"]):
                matched[key] = hit
        if matched:
            fresh = db.get_item(item["id"]) or item
            added = reconcile(fresh, matched, set(), "rule", db.get_settings())["new"]
    with db.tx() as con:
        write_snapshot(con, item, db.now(), quiet=True)
    return {"excluded": excluded, "restored": restored, "added": added}


def preview_rule(item: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply an unsaved rule to the last discovery's raw hits."""
    rule = Rule.from_item({**item, **spec})
    raw = db.row("SELECT data FROM raw_hits WHERE item_id = ?", (item["id"],))
    out = []
    for hit in json.loads(raw["data"]) if raw else []:
        ok, why = rule.check(hit["name"], hit["price"])
        out.append({**hit, "ok": ok, "why": why})
    out.sort(key=lambda h: (not h["ok"], h["price"] or 0))
    return out
