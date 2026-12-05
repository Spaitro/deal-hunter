"""Price-tracker web app: FastAPI backend + the single-page dashboard.

    python3 -m tracker.app                 # http://0.0.0.0:8780
    ADMIN_PASSWORD=secret python3 -m tracker.app

See DEPLOY.md for running it on a server.
"""

from __future__ import annotations

import collections
import csv
import hashlib
import hmac
import io
import json
import logging
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper.uae_sourcing import AED_TO_USD, STORES  # noqa: E402

from . import config, db, deals, engine  # noqa: E402
from .matching import CATEGORIES, PRESETS, build_rule, parse_track_list  # noqa: E402
from .scheduler import SCHEDULER  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
log = logging.getLogger("tracker")

# ------------------------------------------------------------------ logging


class RingHandler(logging.Handler):
    """Keeps the last few hundred log lines for the dashboard's log panel."""

    def __init__(self, size: int = 400):
        super().__init__(logging.INFO)
        self.lines: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append({"ts": record.created, "level": record.levelname,
                           "name": record.name, "msg": record.getMessage()[:500]})


RING = RingHandler()


_NOISY = ("scrapling", "http", "uae_sourcing", "httpx", "asyncio")


def _quiet(record: logging.LogRecord) -> bool:
    """The fetch layer logs every request at INFO — far too chatty for a server.
    (Scrapling resets its own logger level on first use, so filter at the handler.)"""
    return record.levelno >= logging.WARNING or not record.name.startswith(_NOISY)


def setup_logging() -> None:
    root = logging.getLogger()
    if not any(isinstance(h, RingHandler) for h in root.handlers):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        root.addHandler(RING)
    for handler in root.handlers:
        if _quiet not in handler.filters:
            handler.addFilter(_quiet)


# ------------------------------------------------------------------ setup


def create_item(name: str, category: str, **overrides: Any) -> int:
    category = category if category in CATEGORIES else "other"
    spec = build_rule(name, category)
    spec.update({k: v for k, v in overrides.items() if v is not None})
    order = (db.scalar("SELECT MAX(sort_order) FROM items") or 0) + 1
    with db.tx() as con:
        cur = con.execute(
            "INSERT INTO items(name, category, query, must, must_not, use_presets, min_price, max_price, "
            "target_price, track_interval, discover_interval, sort_order, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name.strip(), category, spec["query"], json.dumps(spec["must"]), json.dumps(spec["must_not"]),
             int(spec.get("use_presets", True)), spec.get("min_price"), spec.get("max_price"),
             spec.get("target_price"), spec.get("track_interval"), spec.get("discover_interval"),
             order, db.now()),
        )
        return cur.lastrowid


def import_list(text: str) -> dict[str, int]:
    existing = {(i["name"].lower(), i["category"]) for i in db.list_items()}
    added = skipped = 0
    for entry in parse_track_list(text):
        if (entry["name"].lower(), entry["category"]) in existing:
            skipped += 1
            continue
        create_item(entry["name"], entry["category"])
        existing.add((entry["name"].lower(), entry["category"]))
        added += 1
    return {"added": added, "skipped": skipped}


def seed_if_empty() -> None:
    if db.scalar("SELECT COUNT(*) FROM items"):
        return
    seed = Path(config.SEED_FILE)
    if seed.exists():
        result = import_list(seed.read_text(encoding="utf-8"))
        log.info("seeded %d items from %s", result["added"], seed)


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging()
    db.init()
    seed_if_empty()
    if config.SCHEDULER_ENABLED:
        SCHEDULER.start()
    yield
    SCHEDULER.stop()


app = FastAPI(title="Sourcing Tracker", lifespan=lifespan, docs_url=None, redoc_url=None)

# ------------------------------------------------------------------ auth


def _sign(payload: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_token() -> str:
    expires = str(int(time.time()) + config.SESSION_DAYS * 86400)
    return f"{expires}.{_sign(expires)}"


def token_ok(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    expires, sig = token.split(".", 1)
    return hmac.compare_digest(sig, _sign(expires)) and expires.isdigit() and int(expires) > time.time()


_OPEN_PATHS = {"/api/login", "/api/me", "/healthz"}
_attempts: dict[str, list[float]] = collections.defaultdict(list)
_attempts_lock = threading.Lock()


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    path = request.url.path
    if config.ADMIN_PASSWORD and path.startswith("/api/") and path not in _OPEN_PATHS:
        if not token_ok(request.cookies.get("session")):
            return JSONResponse({"detail": "login required"}, status_code=401)
    return await call_next(request)


@app.get("/api/me")
def me(request: Request) -> dict[str, Any]:
    needs = bool(config.ADMIN_PASSWORD)
    return {"auth_required": needs, "logged_in": (not needs) or token_ok(request.cookies.get("session"))}


@app.post("/api/login")
async def login(request: Request, response: Response) -> dict[str, Any]:
    ip = request.client.host if request.client else "?"
    with _attempts_lock:
        recent = [t for t in _attempts[ip] if time.time() - t < 600]
        _attempts[ip] = recent
        if len(recent) >= 10:
            raise HTTPException(429, "too many attempts — wait 10 minutes")
        recent.append(time.time())
    body = await request.json()
    if not config.ADMIN_PASSWORD or not hmac.compare_digest(
            str(body.get("password", "")).encode(), config.ADMIN_PASSWORD.encode()):
        raise HTTPException(401, "wrong password")
    response.set_cookie("session", make_token(), max_age=config.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE)
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response) -> dict[str, Any]:
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    status = SCHEDULER.status()
    return {"ok": True, "scheduler": status["running"], "last_tick": status["last_tick"]}


# ------------------------------------------------------------------ helpers

RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400, "all": None}


def _since(range_: str) -> int:
    span = RANGES.get(range_, RANGES["7d"])
    return 0 if span is None else db.now() - span


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or not old:
        return None
    return round((new - old) / old * 100, 2)


def _downsample(points: list[list[Any]], limit: int) -> list[list[Any]]:
    if len(points) <= limit:
        return points
    step = len(points) / limit
    picked = [points[int(i * step)] for i in range(limit)]
    picked[-1] = points[-1]
    return picked


def _best_at(item_ids: list[int], ts: int) -> dict[int, float | None]:
    """Best price per item as of `ts` (last snapshot at or before)."""
    if not item_ids:
        return {}
    marks = ",".join("?" * len(item_ids))
    found = db.rows(
        f"""SELECT s.item_id, s.best FROM item_snapshots s
            JOIN (SELECT item_id, MAX(ts) AS ts FROM item_snapshots
                  WHERE ts <= ? AND item_id IN ({marks}) GROUP BY item_id) m
            ON m.item_id = s.item_id AND m.ts = s.ts""",
        (ts, *item_ids),
    )
    return {r["item_id"]: r["best"] for r in found}


# ------------------------------------------------------------------ overview


@app.get("/api/overview")
def overview() -> dict[str, Any]:
    now = db.now()
    items = db.list_items()
    ids = [i["id"] for i in items]
    latest = _best_at(ids, now)
    day_ago = _best_at(ids, now - 86400)
    week_ago = _best_at(ids, now - 7 * 86400)
    snaps = {r["item_id"]: r for r in db.rows(
        """SELECT s.* FROM item_snapshots s
           JOIN (SELECT item_id, MAX(ts) AS ts FROM item_snapshots GROUP BY item_id) m
           ON m.item_id = s.item_id AND m.ts = s.ts""")}
    lows = {r["item_id"]: r["low"] for r in db.rows(
        "SELECT item_id, MIN(best) AS low FROM item_snapshots WHERE best IS NOT NULL GROUP BY item_id")}
    spark: dict[int, list[list[Any]]] = collections.defaultdict(list)
    for r in db.rows("SELECT item_id, ts, best FROM item_snapshots WHERE ts >= ? ORDER BY ts",
                     (now - 7 * 86400,)):
        if r["best"] is not None:
            spark[r["item_id"]].append([r["ts"], r["best"]])

    refs = deals.load_refs()
    con = db.conn()
    out_items = []
    for item in items:
        snap = snaps.get(item["id"]) or {}
        best = latest.get(item["id"])
        ctx = deals.context(con, item, refs)
        line = spark.get(item["id"], [])
        if line and best is not None:
            line = line + [[now, best]]
        out_items.append({
            "id": item["id"], "name": item["name"], "category": item["category"],
            "enabled": item["enabled"], "query": item["query"],
            "best": best, "best_store": snap.get("best_store"), "avg": snap.get("avg"),
            "n_listings": snap.get("n_listings") or 0, "n_in_stock": snap.get("n_in_stock") or 0,
            "n_stores": snap.get("n_stores") or 0,
            "chg_24h": _pct(best, day_ago.get(item["id"])),
            "chg_7d": _pct(best, week_ago.get(item["id"])),
            "low": lows.get(item["id"]), "target_price": item.get("target_price"),
            "last_checked_at": item.get("last_checked_at"),
            "last_discovery_at": item.get("last_discovery_at"),
            "spark": _downsample(line, 48),
            "deal": deals.rate(best, ctx),
            "used_median": (ctx["used"] or {}).get("median"),
            "msrp": ctx["msrp"],
        })

    events_24h = db.rows("SELECT type, COUNT(*) AS n FROM events WHERE ts >= ? GROUP BY type",
                         (now - 86400,))
    last_run = db.row("SELECT * FROM runs WHERE status != 'running' ORDER BY id DESC LIMIT 1")
    if last_run:
        last_run["stats"] = json.loads(last_run["stats"] or "{}")
    return {
        "now": now,
        "usd_rate": AED_TO_USD,
        "categories": CATEGORIES,
        "items": out_items,
        "kpis": {
            "items": sum(1 for i in items if i["enabled"]),
            "listings": db.scalar("SELECT COUNT(*) FROM listings WHERE status = 'active' AND ignored = 0") or 0,
            "stores_with_listings": db.scalar(
                "SELECT COUNT(DISTINCT store) FROM listings WHERE status = 'active' AND ignored = 0") or 0,
            "stores_enabled": len(engine.enabled_stores()),
            "events_24h": {r["type"]: r["n"] for r in events_24h},
            "points": db.scalar("SELECT COUNT(*) FROM price_points") or 0,
            "hot_deals": sum(1 for i in out_items if deals.is_hot(i["deal"])),
        },
        "last_run": last_run,
        "events": _events(limit=25),
        "scheduler": SCHEDULER.status(),
    }


# ------------------------------------------------------------------ charts
def _median(values: list[float]) -> float | None:
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    mid = len(clean) // 2
    return clean[mid] if len(clean) % 2 else round((clean[mid - 1] + clean[mid]) / 2, 2)


@app.get("/api/charts")
def charts(range: str = "30d") -> dict[str, Any]:  # noqa: A002
    """Aggregated series for the Charts view + dashboard pulse.

    Everything is swept from `item_snapshots` (one row per item per run),
    so even the "all" range stays cheap. Buckets adapt to the range.
    """
    now = db.now()
    since = _since(range)
    if not since:
        first = db.scalar("SELECT MIN(ts) FROM item_snapshots")
        since = first or now
    span = now - since
    if span <= 90000:
        step = 3600
    elif span <= 10 * 86400:
        step = 6 * 3600
    elif span <= 45 * 86400:
        step = 86400
    elif span <= 150 * 86400:
        step = 7 * 86400
    else:
        step = 30 * 86400
    edges = []
    cursor = since or 0
    while cursor <= now:
        edges.append(cursor)
        cursor += step
    if not edges or edges[-1] < now:
        edges.append(now)

    items = [i for i in db.list_items(enabled_only=True)]
    cats = {i["id"]: i["category"] for i in items}
    snaps = db.rows(
        "SELECT item_id, ts, best, n_listings FROM item_snapshots "
        "WHERE ts >= ? ORDER BY item_id, ts", (since,))
    prior = db.rows(
        "SELECT s.item_id, s.ts, s.best, s.n_listings FROM item_snapshots s "
        "JOIN (SELECT item_id, MAX(ts) AS ts FROM item_snapshots "
        "WHERE ts < ? GROUP BY item_id) m ON m.item_id = s.item_id AND m.ts = s.ts",
        (since,)) if since else []
    per_item: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in prior:
        per_item[r["item_id"]].append(r)
    for r in snaps:
        per_item[r["item_id"]].append(r)

    portfolio, coverage = [], []
    cat_series: dict[str, list[list[Any]]] = collections.defaultdict(list)
    for edge in edges:
        bests: dict[int, float | None] = {}
        listed = 0
        for item_id in cats:
            rows = per_item.get(item_id, [])
            value, count = None, 0
            for r in rows:
                if r["ts"] > edge:
                    break
                value, count = r["best"], r["n_listings"] or 0
            bests[item_id] = value
            listed += count
        priced = [v for v in bests.values() if v is not None]
        portfolio.append([edge, round(sum(priced), 2) if priced else None, len(priced)])
        coverage.append([edge, listed])
        by_cat: dict[str, list[float]] = collections.defaultdict(list)
        for item_id, value in bests.items():
            if value is not None:
                by_cat[cats[item_id]].append(value)
        for cat, values in by_cat.items():
            cat_series[cat].append([edge, _median(values)])

    listings = db.rows(
        "SELECT store, store_name, price, item_id FROM listings "
        "WHERE status = 'active' AND ignored = 0 AND price IS NOT NULL")
    names = {i["id"]: i["name"] for i in db.list_items()}
    per_store: dict[str, dict[str, Any]] = {}
    for listing in listings:
        s = per_store.setdefault(listing["store"], {
            "store": listing["store"], "store_name": listing["store_name"],
            "prices": [], "cheapest": None})
        s["prices"].append(listing["price"])
        if s["cheapest"] is None or listing["price"] < s["cheapest"]["price"]:
            s["cheapest"] = {"price": listing["price"],
                             "item": names.get(listing["item_id"], "")}
    stores = [{
        "store": s["store"], "store_name": s["store_name"],
        "listings": len(s["prices"]), "median": _median(s["prices"]),
        "cheapest": s["cheapest"],
    } for s in per_store.values()]
    stores.sort(key=lambda s: s["listings"], reverse=True)
    stores = stores[:12]

    ev_rows = db.rows("SELECT ts, type FROM events WHERE ts >= ?", (since,))
    daily: dict[int, dict[str, int]] = collections.defaultdict(
        lambda: {"drops": 0, "rises": 0, "lows": 0, "new": 0})
    for r in ev_rows:
        day = r["ts"] - (r["ts"] % 86400)
        bucket = daily[day]
        if r["type"] in ("price_drop",):
            bucket["drops"] += 1
        elif r["type"] == "price_rise":
            bucket["rises"] += 1
        elif r["type"] in ("new_low", "target_hit"):
            bucket["lows"] += 1
        elif r["type"] in ("new_listing", "returned"):
            bucket["new"] += 1
    pulse = [{"t": day, **counts} for day, counts in sorted(daily.items())]

    movers = db.rows(
        "SELECT e.ts, e.type, e.old, e.new, e.pct, i.name AS item_name, "
        "l.store_name, l.url FROM events e "
        "LEFT JOIN items i ON i.id = e.item_id LEFT JOIN listings l ON l.id = e.listing_id "
        "WHERE e.ts >= ? AND e.pct IS NOT NULL AND e.type IN ('price_drop', 'price_rise') "
        "ORDER BY ABS(e.pct) DESC LIMIT 10", (since,))
    for m in movers:
        m["pct"] = round(m["pct"], 1)

    first = next((p[1] for p in portfolio if p[1] is not None), None)
    last = next((p[1] for p in reversed(portfolio) if p[1] is not None), None)
    totals = collections.Counter()
    for counts in daily.values():
        for key in ("drops", "rises", "lows", "new"):
            totals[key] += counts[key]
    return {
        "range": range, "since": since, "now": now, "step": step,
        "n_items": len(items),
        "portfolio": portfolio,
        "coverage": coverage,
        "categories": [{"key": c, "label": CATEGORIES.get(c, c), "series": s}
                       for c, s in sorted(cat_series.items())],
        "stores": stores,
        "pulse": pulse,
        "movers": movers,
        "summary": {
            "total_now": last, "total_then": first,
            "chg": _pct(last, first),
            "drops": totals["drops"], "rises": totals["rises"],
            "lows": totals["lows"], "new": totals["new"],
        },
    }


# ------------------------------------------------------------------ items


@app.get("/api/items/{item_id}")
def item_detail(item_id: int, range: str = "7d", show_excluded: bool = False) -> dict[str, Any]:  # noqa: A002
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "item not found")
    now = db.now()
    since = _since(range)
    status_sql = "" if show_excluded else "AND status != 'excluded'"
    listings = db.rows(f"SELECT * FROM listings WHERE item_id = ? {status_sql} "
                       "ORDER BY (status = 'active') DESC, ignored, price", (item_id,))
    ids = [l["id"] for l in listings]
    series: dict[int, list[list[Any]]] = collections.defaultdict(list)
    stats: dict[int, dict[str, Any]] = {}
    if ids:
        marks = ",".join("?" * len(ids))
        # last point before the window so every line starts at the left edge
        before = db.rows(
            f"""SELECT p.* FROM price_points p
                JOIN (SELECT listing_id, MAX(ts) AS ts FROM price_points
                      WHERE ts < ? AND listing_id IN ({marks}) GROUP BY listing_id) m
                ON m.listing_id = p.listing_id AND m.ts = p.ts""", (since, *ids))
        inside = db.rows(f"SELECT * FROM price_points WHERE ts >= ? AND listing_id IN ({marks}) "
                         "ORDER BY ts", (since, *ids))
        for p in before:
            series[p["listing_id"]].append([since, p["price"], p["in_stock"]])
        for p in inside:
            series[p["listing_id"]].append([p["ts"], p["price"], p["in_stock"]])
        agg = db.rows(f"""SELECT listing_id, MIN(price) AS low, MAX(price) AS high, COUNT(*) AS n
                          FROM price_points WHERE listing_id IN ({marks}) AND price IS NOT NULL
                          GROUP BY listing_id""", ids)
        stats = {r["listing_id"]: r for r in agg}
        first = db.rows(f"""SELECT p.listing_id, p.price FROM price_points p
                            JOIN (SELECT listing_id, MIN(ts) AS ts FROM price_points
                                  WHERE listing_id IN ({marks}) GROUP BY listing_id) m
                            ON m.listing_id = p.listing_id AND m.ts = p.ts""", ids)
        first_price = {r["listing_id"]: r["price"] for r in first}
        day = db.rows(f"""SELECT p.listing_id, p.price FROM price_points p
                          JOIN (SELECT listing_id, MAX(ts) AS ts FROM price_points
                                WHERE ts <= ? AND listing_id IN ({marks}) GROUP BY listing_id) m
                          ON m.listing_id = p.listing_id AND m.ts = p.ts""", (now - 86400, *ids))
        day_price = {r["listing_id"]: r["price"] for r in day}
    floor = engine.suspect_floor([l["price"] for l in listings
                                  if l["status"] == "active" and not l["ignored"] and l["price"]])
    ctx = deals.context(db.conn(), item)
    for listing in listings:
        listing["suspect"] = bool(listing["price"] and listing["price"] < floor)
        buyable = listing["status"] == "active" and not listing["ignored"] and not listing["suspect"]
        listing["deal"] = deals.rate(listing["price"], ctx) if buyable and listing["in_stock"] != 0 else None
        line = series.get(listing["id"], [])
        if listing["status"] == "active" and listing["price"] is not None:
            line.append([listing["last_checked"], listing["price"], listing["in_stock"]])
        listing["series"] = line
        st = stats.get(listing["id"], {})
        listing["low"] = st.get("low")
        listing["high"] = st.get("high")
        listing["changes"] = max(0, (st.get("n") or 1) - 1)
        listing["first_price"] = first_price.get(listing["id"]) if ids else None
        listing["chg_24h"] = _pct(listing["price"], day_price.get(listing["id"])) if ids else None
        listing["chg_first"] = _pct(listing["price"], listing["first_price"])

    best_line = db.rows("SELECT ts, best, best_store, avg, n_listings, n_in_stock FROM item_snapshots "
                        "WHERE item_id = ? AND ts >= ? ORDER BY ts", (item_id, since))
    prior = db.row("SELECT ts, best, best_store, avg, n_listings, n_in_stock FROM item_snapshots "
                   "WHERE item_id = ? AND ts < ? ORDER BY ts DESC LIMIT 1", (item_id, since))
    if prior:
        best_line.insert(0, {**prior, "ts": since})
    if best_line:
        best_line.append({**best_line[-1], "ts": now})
    low = db.row("SELECT MIN(best) AS low, MAX(best) AS high FROM item_snapshots "
                 "WHERE item_id = ? AND best IS NOT NULL", (item_id,)) or {}
    current = engine_snapshot(item_id)
    ref = deals.load_refs([ctx["ref_id"]]).get(ctx["ref_id"]) if ctx["ref_id"] else None
    cheaper_at = None
    if current["best"] is not None:
        cheaper_at = db.scalar("SELECT MAX(ts) FROM item_snapshots WHERE item_id = ? AND best < ?",
                               (item_id, current["best"] - 0.005))
    tracked_since = db.scalar("SELECT MIN(ts) FROM item_snapshots WHERE item_id = ?", (item_id,))
    return {
        "item": item,
        "deal": {
            "verdict": deals.rate(current["best"], ctx),
            "context": ctx,
            "auto_ref": deals.auto_ref(item["name"], item["category"]),
            "ref_fetched_at": (ref or {}).get("fetched_at"),
            "used_history": [p for p in (ref or {}).get("history", []) if p[0] >= since - 7 * 86400],
            "cheaper_at": cheaper_at,
            "tracked_since": tracked_since,
            "source": deals.SOURCE,
        },
        "presets": PRESETS.get(item["category"], []),
        "categories": CATEGORIES,
        "current": current,
        "all_time_low": low.get("low"),
        "all_time_high": low.get("high"),
        "best_line": best_line,
        "listings": listings,
        "events": _events(item_id=item_id, limit=60),
        "range": range,
        "since": since,
        "now": now,
        "usd_rate": AED_TO_USD,
        "raw_at": db.scalar("SELECT ts FROM raw_hits WHERE item_id = ?", (item_id,)),
    }


def engine_snapshot(item_id: int) -> dict[str, Any]:
    return engine.snapshot_values(db.conn(), item_id)


ITEM_FIELDS = {"name", "category", "query", "must", "must_not", "use_presets", "min_price", "max_price",
               "enabled", "track_interval", "discover_interval", "target_price", "ref_id"}


def _clean_item_payload(body: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in body.items():
        if key not in ITEM_FIELDS:
            continue
        if key in ("must", "must_not"):
            if isinstance(value, str):
                value = [v.strip() for v in value.splitlines()]
            value = [str(v).strip() for v in value or [] if str(v).strip()]
        elif key in ("min_price", "max_price", "target_price"):
            value = float(value) if value not in (None, "") else None
        elif key in ("track_interval", "discover_interval"):
            value = max(1, int(value)) if value not in (None, "", 0) else None
        elif key in ("use_presets", "enabled"):
            value = bool(value)
        elif key in ("name", "query"):
            value = str(value).strip()
            if not value:
                raise HTTPException(400, f"{key} cannot be empty")
        elif key == "ref_id":
            value = str(value or "").strip().lower() or None
            if value and value != "-" and not deals._REF_ID.match(value):  # noqa: SLF001
                raise HTTPException(400, "market reference: letters, digits and _ only (or - for none)")
        elif key == "category" and value not in CATEGORIES:
            raise HTTPException(400, "unknown category")
        out[key] = value
    return out


@app.post("/api/items")
async def add_item(request: Request) -> dict[str, Any]:
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required")
    extra = _clean_item_payload({k: v for k, v in body.items() if k not in ("name", "category")})
    item_id = create_item(name, body.get("category") or "other", **extra)
    if body.get("discover_now", True):
        SCHEDULER.enqueue("discover", [item_id])
    return {"id": item_id, "item": db.get_item(item_id)}


@app.post("/api/items/suggest")
async def suggest_rule(request: Request) -> dict[str, Any]:
    body = await request.json()
    return build_rule(str(body.get("name") or ""), body.get("category") or "other")


@app.put("/api/items/{item_id}")
async def update_item(item_id: int, request: Request) -> dict[str, Any]:
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "item not found")
    changes = _clean_item_payload(await request.json())
    if changes:
        sets = ", ".join(f"{k} = ?" for k in changes)
        values = [json.dumps(v) if k in ("must", "must_not") else (int(v) if isinstance(v, bool) else v)
                  for k, v in changes.items()]
        with db.tx() as con:
            con.execute(f"UPDATE items SET {sets} WHERE id = ?", (*values, item_id))
    updated = db.get_item(item_id)
    result: dict[str, Any] = {"item": updated}
    rule_keys = {"must", "must_not", "use_presets", "min_price", "max_price", "category"}
    if rule_keys & changes.keys():
        result["reapplied"] = engine.reapply_rule(updated)
    if "ref_id" in changes or "name" in changes or "category" in changes:
        ref = deals.ref_for(updated)
        if ref:
            deals.refresh_async(ref_ids=[ref])
    if "query" in changes and changes["query"] != item["query"]:
        SCHEDULER.enqueue("discover", [item_id])
        result["rediscover"] = True
    return result


@app.delete("/api/items/{item_id}")
def delete_item(item_id: int) -> dict[str, Any]:
    with db.tx() as con:
        con.execute("DELETE FROM items WHERE id = ?", (item_id,))
    return {"ok": True}


@app.post("/api/items/{item_id}/preview")
async def preview(item_id: int, request: Request) -> dict[str, Any]:
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "item not found")
    spec = _clean_item_payload(await request.json())
    hits = engine.preview_rule(item, spec)
    return {"hits": hits, "accepted": sum(1 for h in hits if h["ok"]), "total": len(hits)}


@app.post("/api/import")
async def import_items(request: Request) -> dict[str, Any]:
    body = await request.json()
    result = import_list(str(body.get("text") or ""))
    if result["added"] and body.get("discover_now", True):
        new_ids = [i["id"] for i in db.list_items() if i["last_discovery_at"] is None]
        SCHEDULER.enqueue("discover", new_ids)
    return result


@app.post("/api/listings/{listing_id}")
async def update_listing(listing_id: int, request: Request) -> dict[str, Any]:
    body = await request.json()
    listing = db.row("SELECT * FROM listings WHERE id = ?", (listing_id,))
    if not listing:
        raise HTTPException(404, "listing not found")
    if "ignored" in body:
        with db.tx() as con:
            con.execute("UPDATE listings SET ignored = ? WHERE id = ?", (int(bool(body["ignored"])), listing_id))
            item = db.get_item(listing["item_id"])
            engine.write_snapshot(con, item, db.now(), quiet=True)
    return {"listing": db.row("SELECT * FROM listings WHERE id = ?", (listing_id,))}


# ------------------------------------------------------------------ runs / scheduler


@app.post("/api/run")
async def run_now(request: Request) -> dict[str, Any]:
    body = await request.json()
    kind = body.get("kind", "track")
    ids = body.get("item_ids")
    if ids is not None:
        ids = [int(i) for i in ids]
    elif body.get("category"):
        ids = [i["id"] for i in db.list_items(enabled_only=True) if i["category"] == body["category"]]
    try:
        job = SCHEDULER.enqueue(kind, ids, trigger="manual")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"job": job.public() if job else None, "scheduler": SCHEDULER.status()}


@app.post("/api/cancel")
async def cancel(request: Request) -> dict[str, Any]:
    body = await request.json()
    return {"ok": SCHEDULER.cancel(body.get("job_id"))}


@app.get("/api/status")
def status() -> dict[str, Any]:
    return {**SCHEDULER.status(), "alerts": alert_counts()}


@app.get("/api/runs")
def runs(limit: int = 50) -> dict[str, Any]:
    found = db.rows("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (min(limit, 500),))
    for r in found:
        r["stats"] = json.loads(r["stats"] or "{}")
    return {"runs": found}


@app.get("/api/logs")
def logs(limit: int = 200) -> dict[str, Any]:
    return {"lines": list(RING.lines)[-limit:]}


# ------------------------------------------------------------------ events


def _events(item_id: int | None = None, kind: str | None = None, limit: int = 100,
            before: int | None = None, since: int | None = None) -> list[dict[str, Any]]:
    where, params = [], []
    if since:
        where.append("e.ts >= ?")
        params.append(since)
    if item_id:
        where.append("e.item_id = ?")
        params.append(item_id)
    if kind:
        kinds = kind.split(",")
        where.append(f"e.type IN ({','.join('?' * len(kinds))})")
        params += kinds
    if before:
        where.append("e.id < ?")
        params.append(before)
    sql = ("SELECT e.*, i.name AS item_name, i.category, l.store_name, l.url, l.name AS listing_name "
           "FROM events e LEFT JOIN items i ON i.id = e.item_id LEFT JOIN listings l ON l.id = e.listing_id")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY e.id DESC LIMIT ?"
    return db.rows(sql, (*params, min(limit, 3000)))


@app.get("/api/events")
def events(item_id: int | None = None, type: str | None = None, limit: int = 100,  # noqa: A002
           before: int | None = None, range: str | None = None) -> dict[str, Any]:  # noqa: A002
    since = _since(range) if range else None
    rows = _events(item_id, type, limit, before, since)
    return {"events": rows, "since": since, "now": db.now(), "capped": len(rows) >= min(limit, 3000)}


# ------------------------------------------------------------------ stores / settings


@app.get("/api/stores")
def stores() -> dict[str, Any]:
    enabled = set(engine.enabled_stores())
    health = {r["store"]: r for r in db.rows("SELECT * FROM store_health")}
    counts = {r["store"]: r for r in db.rows(
        "SELECT store, COUNT(*) AS listings, SUM(in_stock = 1) AS in_stock, COUNT(DISTINCT item_id) AS items "
        "FROM listings WHERE status = 'active' AND ignored = 0 GROUP BY store")}
    out = []
    for entry in engine.store_catalog():
        key = entry["key"]
        out.append({**entry, "enabled": key in enabled, "health": health.get(key),
                    "listings": (counts.get(key) or {}).get("listings", 0),
                    "items": (counts.get(key) or {}).get("items", 0)})
    return {"stores": out}


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    settings = db.get_settings()
    settings["stores"] = engine.enabled_stores(settings)
    return {"settings": settings, "defaults": db.DEFAULT_SETTINGS}


@app.put("/api/settings")
async def put_settings(request: Request) -> dict[str, Any]:
    body = await request.json()
    clean: dict[str, Any] = {}
    bounds = {"discover_interval": (5, 1440), "track_interval": (1, 1440), "concurrency": (1, 8),
              "store_workers": (1, 16), "per_store_limit": (5, 50), "miss_threshold": (1, 20)}
    for key, (lo, hi) in bounds.items():
        if key in body:
            clean[key] = max(lo, min(hi, int(body[key])))
    if "alert_min_pct" in body:
        clean["alert_min_pct"] = max(0.0, float(body["alert_min_pct"]))
    if "paused" in body:
        clean["paused"] = bool(body["paused"])
    if body.get("alert_min_tier") in deals.HOT:
        clean["alert_min_tier"] = body["alert_min_tier"]
    if "stores" in body:
        clean["stores"] = [s for s in body["stores"] if s in STORES]
    db.save_settings(clean)
    return get_settings()


# ------------------------------------------------------------------ market references


@app.get("/api/market")
def market() -> dict[str, Any]:
    """Which PCPrice.Watch reference each model uses, and how fresh it is."""
    known = {r["ref_id"]: r for r in db.rows("SELECT ref_id, fetched_at, ok FROM market_refs")}
    refs = deals.load_refs()
    out = []
    for item in db.list_items():
        ref = deals.ref_for(item)
        row = known.get(ref) if ref else None
        data = refs.get(ref) or {}
        out.append({
            "id": item["id"], "name": item["name"], "category": item["category"],
            "ref_id": ref, "override": item.get("ref_id"),
            "status": "off" if not ref else "pending" if not row else "ok" if row["ok"] else "missing",
            "fetched_at": row["fetched_at"] if row else None,
            "msrp": data.get("msrp"), "used": data.get("used"),
        })
    return {"items": out, "source": deals.SOURCE, "refresh_hours": deals.REFRESH_HOURS}


# ------------------------------------------------------------------ deals


def _listing_status(l: dict[str, Any]) -> str:
    if l["status"] != "active":
        return "gone"
    if l["ignored"]:
        return "muted"
    return "out" if l["in_stock"] == 0 else "live"


@app.get("/api/deals")
def deals_page(days: int = 30) -> dict[str, Any]:
    """Every buyable listing rated against its model's references, the user's
    watchlist, and the hot-deal history."""
    now = db.now()
    con = db.conn()
    refs = deals.load_refs()
    items = {i["id"]: i for i in db.list_items(enabled_only=True)}
    rows = db.rows("SELECT * FROM listings WHERE price IS NOT NULL ORDER BY item_id, price")
    by_item: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
    for l in rows:
        by_item[l["item_id"]].append(l)
    # when each listing reached its current price (history is change-only)
    since_rows = db.rows("SELECT listing_id, MAX(ts) AS ts FROM price_points GROUP BY listing_id")
    price_since = {r["listing_id"]: r["ts"] for r in since_rows}
    watch = {r["listing_id"]: r for r in db.rows("SELECT * FROM deal_watch")}

    live, rated = [], {}
    for item_id, listings in by_item.items():
        item = items.get(item_id)
        if not item:
            continue
        active = [l for l in listings if l["status"] == "active" and not l["ignored"]]
        floor = engine.suspect_floor([l["price"] for l in active])
        buyable = [l for l in active if l["in_stock"] != 0 and l["price"] >= floor]
        ctx = deals.context(con, item, refs, prices=[l["price"] for l in buyable])
        usual = deals.usual_price(ctx)
        for l in listings:
            ok = l in buyable
            verdict = deals.rate(l["price"], ctx) if ok else None
            entry = {
                "listing_id": l["id"], "item_id": item_id, "item": item["name"],
                "category": item["category"], "store": l["store"], "store_name": l["store_name"],
                "name": l["name"], "url": l["url"], "image": l["image"], "price": l["price"],
                "compare_at": l["compare_at"], "in_stock": l["in_stock"],
                "status": _listing_status(l), "deal": verdict, "usual": usual,
                "saving": round(usual - l["price"], 2) if usual and ok else None,
                "used_median": (ctx["used"] or {}).get("median"),
                "price_since": price_since.get(l["id"]), "first_seen": l["first_seen"],
                "is_best": bool(buyable) and l["id"] == min(buyable, key=lambda x: x["price"])["id"],
                "watched": l["id"] in watch,
            }
            rated[l["id"]] = entry
            if deals.at_least(verdict, "good"):
                live.append(entry)
    live.sort(key=lambda e: e["deal"]["score"])

    watched = []
    for listing_id, w in watch.items():
        entry = rated.get(listing_id)
        if not entry:
            continue
        watched.append({**entry, "saved_at": w["saved_at"], "saved_price": w["saved_price"],
                        "saved_tier": w["saved_tier"], "note": w["note"],
                        "chg_saved": _pct(entry["price"], w["saved_price"])})
    watched.sort(key=lambda e: e["saved_at"], reverse=True)

    since = now - max(1, min(days, 365)) * 86400
    history = db.rows(
        "SELECT e.id, e.ts, e.item_id, e.listing_id, e.new AS price, e.pct AS score, e.message, "
        "i.name AS item, i.category, l.store_name, l.url FROM events e "
        "LEFT JOIN items i ON i.id = e.item_id LEFT JOIN listings l ON l.id = e.listing_id "
        "WHERE e.type = 'hot_deal' AND e.ts >= ? ORDER BY e.ts DESC LIMIT 300", (since,))
    for h in history:
        cur = rated.get(h["listing_id"])
        h["now_price"] = cur["price"] if cur else None
        h["now_status"] = cur["status"] if cur else "gone"
        h["now_deal"] = cur["deal"] if cur else None
    per_day: dict[int, int] = collections.Counter(h["ts"] - h["ts"] % 86400 for h in history)

    hot = [e for e in live if deals.is_hot(e["deal"])]
    return {
        "now": now, "days": days, "usd_rate": AED_TO_USD, "categories": CATEGORIES,
        "live": live, "watched": watched, "history": history,
        "per_day": [[d, n] for d, n in sorted(per_day.items())],
        "summary": {
            "mind": sum(1 for e in live if e["deal"]["tier"] == "mind"),
            "crazy": sum(1 for e in live if e["deal"]["tier"] == "crazy"),
            "great": sum(1 for e in live if e["deal"]["tier"] == "great"),
            "good": sum(1 for e in live if e["deal"]["tier"] == "good"),
            "hot_saving": round(sum(e["saving"] or 0 for e in hot), 2),
            "models_with_hot": len({e["item_id"] for e in hot}),
            "fired": len(history),
            "watched": len(watched),
        },
    }


@app.post("/api/deals/watch")
async def deal_watch(request: Request) -> dict[str, Any]:
    body = await request.json()
    listing_id = int(body.get("listing_id") or 0)
    listing = db.row("SELECT * FROM listings WHERE id = ?", (listing_id,))
    if not listing:
        raise HTTPException(404, "listing not found")
    with db.tx() as con:
        if body.get("on", True):
            con.execute("INSERT INTO deal_watch(listing_id, saved_at, saved_price, saved_tier, note) "
                        "VALUES(?, ?, ?, ?, ?) ON CONFLICT(listing_id) DO UPDATE SET note = excluded.note",
                        (listing_id, db.now(), listing["price"], body.get("tier"),
                         (str(body.get("note") or "").strip() or None)))
        else:
            con.execute("DELETE FROM deal_watch WHERE listing_id = ?", (listing_id,))
    return {"ok": True}


# ------------------------------------------------------------------ alerts


def _alert_tiers(settings: dict[str, Any] | None = None) -> list[str]:
    """Ranks that count as an alert: the chosen floor and everything better."""
    floor = (settings or db.get_settings()).get("alert_min_tier") or "crazy"
    return deals.TIER_KEYS[:deals.RANK.get(floor, deals.RANK["crazy"]) + 1]


def alert_counts() -> dict[str, Any]:
    settings = db.get_settings()
    tiers = _alert_tiers(settings)
    marks = ",".join("?" * len(tiers))
    found = db.row(f"SELECT COUNT(*) AS n, MAX(id) AS latest FROM events WHERE type = 'hot_deal' "
                   f"AND tier IN ({marks}) AND id > ?", (*tiers, settings["alerts_seen_id"])) or {}
    latest = db.row(f"SELECT id, message, tier FROM events WHERE type = 'hot_deal' AND tier IN ({marks}) "
                    "ORDER BY id DESC LIMIT 1", tiers)
    return {"unread": found.get("n") or 0, "latest": latest}


@app.get("/api/alerts")
def alerts(limit: int = 100) -> dict[str, Any]:
    """Mind-blowing / crazy deals (or whatever the alert rank is set to), newest first,
    each with what the listing looks like right now."""
    settings = db.get_settings()
    tiers = _alert_tiers(settings)
    marks = ",".join("?" * len(tiers))
    found = db.rows(
        f"SELECT e.id, e.ts, e.item_id, e.listing_id, e.old AS usual, e.new AS price, e.pct AS score, "
        f"e.tier, e.message, i.name AS item, i.category, l.store_name, l.name AS listing_name, l.url, "
        f"l.image, l.price AS now_price, l.in_stock, l.status, l.ignored FROM events e "
        f"LEFT JOIN items i ON i.id = e.item_id LEFT JOIN listings l ON l.id = e.listing_id "
        f"WHERE e.type = 'hot_deal' AND e.tier IN ({marks}) ORDER BY e.id DESC LIMIT ?",
        (*tiers, min(limit, 500)))
    for a in found:
        a["label"] = deals.TIER_LABEL.get(a["tier"], a["tier"])
        a["unread"] = a["id"] > settings["alerts_seen_id"]
        a["saving"] = round(a["usual"] - a["price"], 2) if a["usual"] and a["price"] else None
        if a["status"] != "active" or a["ignored"]:
            a["now"] = "gone"
        elif a["in_stock"] == 0:
            a["now"] = "out"
        elif a["now_price"] is not None and a["now_price"] > a["price"] + 0.5:
            a["now"] = "up"
        elif a["now_price"] is not None and a["now_price"] < a["price"] - 0.5:
            a["now"] = "cheaper"
        else:
            a["now"] = "live"
    return {"alerts": found, "min_tier": settings["alert_min_tier"], "tiers": tiers,
            "seen_id": settings["alerts_seen_id"], "ranks": [[k, deals.TIER_LABEL[k]] for k in deals.HOT],
            "usd_rate": AED_TO_USD}


@app.post("/api/alerts/seen")
async def alerts_seen(request: Request) -> dict[str, Any]:
    body = await request.json()
    upto = body.get("id") or db.scalar("SELECT MAX(id) FROM events WHERE type = 'hot_deal'") or 0
    db.save_settings({"alerts_seen_id": max(int(upto), db.get_settings()["alerts_seen_id"])})
    return alert_counts()


@app.post("/api/market/refresh")
def market_refresh() -> dict[str, Any]:
    deals.refresh_async(force=True)
    return {"ok": True}


# ------------------------------------------------------------------ quick search / export


@app.get("/api/search")
def quick_search(q: str, all_stores: bool = False) -> dict[str, Any]:
    from scraper.uae_sourcing import search_all

    wanted = None if all_stores else engine.enabled_stores()
    return search_all(q, stores=wanted, per_store=10)


@app.get("/api/export.csv")
def export_csv(item_id: int | None = None) -> StreamingResponse:
    sql = ("SELECT i.category, i.name AS item, l.store_name, l.name, l.price, l.in_stock, l.url, "
           "l.first_seen, l.last_seen FROM listings l JOIN items i ON i.id = l.item_id "
           "WHERE l.status = 'active' AND l.ignored = 0")
    params: tuple = ()
    if item_id:
        sql += " AND i.id = ?"
        params = (item_id,)
    sql += " ORDER BY i.sort_order, l.price"
    buf = io.StringIO()
    buf.write("﻿")
    writer = csv.writer(buf)
    writer.writerow(["category", "item", "store", "listing", "price_aed", "price_usd", "in_stock",
                     "url", "first_seen_utc", "last_seen_utc"])
    for r in db.rows(sql, params):
        writer.writerow([
            CATEGORIES.get(r["category"], r["category"]), r["item"], r["store_name"], r["name"],
            f"{r['price']:.2f}", f"{r['price'] * AED_TO_USD:.2f}",
            {1: "yes", 0: "no"}.get(r["in_stock"], "unknown"), r["url"],
            time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["first_seen"])),
            time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["last_seen"])),
        ])
    stamp = time.strftime("%Y%m%d-%H%M")
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="prices-{stamp}.csv"'})


# ------------------------------------------------------------------ pages

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


def main() -> None:
    import uvicorn

    uvicorn.run("tracker.app:app", host=config.HOST, port=config.PORT, log_level="info",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
