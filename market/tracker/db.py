"""SQLite storage (WAL) — one file, safe for the API threads + the scheduler.

Price history is stored change-only: a row lands in `price_points` when a
listing first appears and whenever its price or stock state changes. The
listing's `last_checked` says how far the last value is known to hold, so a
chart simply extends every series to that moment. That keeps months of
10-minute checks at a few MB.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT 'other',
    query           TEXT NOT NULL,
    must            TEXT NOT NULL DEFAULT '[]',
    must_not        TEXT NOT NULL DEFAULT '[]',
    use_presets     INTEGER NOT NULL DEFAULT 1,
    min_price       REAL,
    max_price       REAL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    track_interval  INTEGER,            -- minutes; NULL = global setting
    discover_interval INTEGER,          -- minutes; NULL = global setting
    target_price    REAL,               -- alert when the best price goes below
    ref_id          TEXT,               -- PCPrice.Watch model id; NULL = auto, '-' = none
    sort_order      INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    last_discovery_at INTEGER,
    last_checked_at INTEGER
);

CREATE TABLE IF NOT EXISTS listings (
    id              INTEGER PRIMARY KEY,
    item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    store           TEXT NOT NULL,
    store_name      TEXT NOT NULL,
    url             TEXT NOT NULL,
    url_key         TEXT NOT NULL,
    name            TEXT NOT NULL,
    image           TEXT,
    brand           TEXT,
    price           REAL,
    compare_at      REAL,
    in_stock        INTEGER,            -- 1 / 0 / NULL (store does not say)
    status          TEXT NOT NULL DEFAULT 'active',   -- active | gone | excluded
    ignored         INTEGER NOT NULL DEFAULT 0,       -- muted by the user
    miss_count      INTEGER NOT NULL DEFAULT 0,
    first_seen      INTEGER NOT NULL,
    last_seen       INTEGER NOT NULL,
    last_checked    INTEGER NOT NULL,
    note            TEXT,
    UNIQUE (item_id, store, url_key)
);
CREATE INDEX IF NOT EXISTS ix_listings_item ON listings(item_id);

CREATE TABLE IF NOT EXISTS price_points (
    listing_id      INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    ts              INTEGER NOT NULL,
    price           REAL,
    in_stock        INTEGER
);
CREATE INDEX IF NOT EXISTS ix_points_listing_ts ON price_points(listing_id, ts);

CREATE TABLE IF NOT EXISTS item_snapshots (
    item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    ts              INTEGER NOT NULL,
    best            REAL,               -- cheapest active listing not marked out of stock
    best_store      TEXT,
    best_listing    INTEGER,
    avg             REAL,
    n_listings      INTEGER,
    n_in_stock      INTEGER,
    n_stores        INTEGER
);
CREATE INDEX IF NOT EXISTS ix_snap_item_ts ON item_snapshots(item_id, ts);

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY,
    ts              INTEGER NOT NULL,
    item_id         INTEGER REFERENCES items(id) ON DELETE CASCADE,
    listing_id      INTEGER REFERENCES listings(id) ON DELETE CASCADE,
    type            TEXT NOT NULL,
    old             REAL,
    new             REAL,
    pct             REAL,
    message         TEXT,
    tier            TEXT                -- deal rank for hot_deal events
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_item ON events(item_id, ts);

CREATE TABLE IF NOT EXISTS raw_hits (
    item_id         INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    ts              INTEGER NOT NULL,
    data            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL,      -- discover | track
    trigger         TEXT NOT NULL,      -- schedule | manual
    started_at      INTEGER NOT NULL,
    finished_at     INTEGER,
    status          TEXT NOT NULL DEFAULT 'running',
    items           INTEGER NOT NULL DEFAULT 0,
    stats           TEXT NOT NULL DEFAULT '{}',
    error           TEXT
);
CREATE INDEX IF NOT EXISTS ix_runs_started ON runs(started_at);

CREATE TABLE IF NOT EXISTS store_health (
    store           TEXT PRIMARY KEY,
    last_ok_at      INTEGER,
    last_error_at   INTEGER,
    last_error      TEXT,
    ok_count        INTEGER NOT NULL DEFAULT 0,
    error_count     INTEGER NOT NULL DEFAULT 0,
    empty_count     INTEGER NOT NULL DEFAULT 0,
    avg_ms          REAL,
    last_hits       INTEGER
);

-- PCPrice.Watch reference per model id (see deals.py)
CREATE TABLE IF NOT EXISTS market_refs (
    ref_id          TEXT PRIMARY KEY,
    fetched_at      INTEGER NOT NULL,
    ok              INTEGER NOT NULL,   -- 0 = PCPrice.Watch has no such model
    data            TEXT NOT NULL DEFAULT '{}'
);

-- deals the user starred to keep an eye on
CREATE TABLE IF NOT EXISTS deal_watch (
    listing_id      INTEGER PRIMARY KEY REFERENCES listings(id) ON DELETE CASCADE,
    saved_at        INTEGER NOT NULL,
    saved_price     REAL,
    saved_tier      TEXT,
    note            TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);
"""

_write_lock = threading.RLock()
_local = threading.local()


def _connect() -> sqlite3.Connection:
    path = Path(config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def conn() -> sqlite3.Connection:
    """One connection per thread (sqlite3 objects must not cross threads)."""
    con = getattr(_local, "con", None)
    if con is None or getattr(_local, "path", None) != config.DB_PATH:
        con = _connect()
        _local.con = con
        _local.path = config.DB_PATH
    return con


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """Serialised write transaction."""
    con = conn()
    with _write_lock:
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise


def init() -> None:
    con = conn()
    with _write_lock:
        con.executescript(SCHEMA)
        # columns added after the first release
        cols = {r[1] for r in con.execute("PRAGMA table_info(items)")}
        if "ref_id" not in cols:
            con.execute("ALTER TABLE items ADD COLUMN ref_id TEXT")
        if "tier" not in {r[1] for r in con.execute("PRAGMA table_info(events)")}:
            con.execute("ALTER TABLE events ADD COLUMN tier TEXT")


def rows(sql: str, params: Any = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn().execute(sql, params).fetchall()]


def row(sql: str, params: Any = ()) -> dict[str, Any] | None:
    found = conn().execute(sql, params).fetchone()
    return dict(found) if found else None


def scalar(sql: str, params: Any = ()) -> Any:
    found = conn().execute(sql, params).fetchone()
    return found[0] if found else None


def now() -> int:
    return int(time.time())


# ------------------------------------------------------------------ settings

DEFAULT_SETTINGS: dict[str, Any] = {
    "discover_interval": 60,     # minutes between full searches per item
    "track_interval": 10,        # minutes between price checks per item
    "concurrency": 3,            # items processed in parallel
    "store_workers": 8,          # stores queried in parallel per item
    "per_store_limit": 20,       # hits requested per store and query
    "miss_threshold": 3,         # checks a listing may be absent before "gone"
    "alert_min_pct": 1.0,        # smaller price moves are recorded but not flagged
    "paused": False,
    "stores": None,              # None = default set (see engine.default_stores)
    "alert_min_tier": "crazy",   # deals at or above this rank land in Alerts
    "alerts_seen_id": 0,         # last alert event the user has seen
}


def get_settings() -> dict[str, Any]:
    stored = {r["key"]: json.loads(r["value"]) for r in rows("SELECT key, value FROM settings")}
    return {**DEFAULT_SETTINGS, **stored}


def save_settings(values: dict[str, Any]) -> dict[str, Any]:
    with tx() as con:
        for key, value in values.items():
            if key in DEFAULT_SETTINGS:
                con.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )
    return get_settings()


# ------------------------------------------------------------------ items

ITEM_JSON = ("must", "must_not")


def item_out(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw)
    for key in ITEM_JSON:
        out[key] = json.loads(out.get(key) or "[]")
    out["use_presets"] = bool(out.get("use_presets"))
    out["enabled"] = bool(out.get("enabled"))
    return out


def get_item(item_id: int) -> dict[str, Any] | None:
    found = row("SELECT * FROM items WHERE id = ?", (item_id,))
    return item_out(found) if found else None


def list_items(enabled_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM items"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY sort_order, id"
    return [item_out(r) for r in rows(sql)]
