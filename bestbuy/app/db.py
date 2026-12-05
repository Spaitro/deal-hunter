"""SQLite storage: settings, watches, products, offers, price history, alerts."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = Path(os.environ["OBH_DB"]) if os.environ.get("OBH_DB") else DATA_DIR / "watcher.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watches (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    type             TEXT NOT NULL,            -- all | category | sku | search
    query            TEXT NOT NULL DEFAULT '', -- categoryId / sku list / search terms
    conditions       TEXT NOT NULL DEFAULT '', -- csv; empty = any
    min_discount_pct REAL NOT NULL DEFAULT 0,
    min_savings      REAL NOT NULL DEFAULT 0,
    min_price        REAL NOT NULL DEFAULT 0,
    max_price        REAL NOT NULL DEFAULT 0,  -- 0 = no limit
    min_rating       REAL NOT NULL DEFAULT 0,
    min_score        REAL NOT NULL DEFAULT 0,
    include_words    TEXT NOT NULL DEFAULT '', -- csv; title must contain ALL groups (| = OR inside group)
    exclude_words    TEXT NOT NULL DEFAULT '', -- csv; title must contain NONE
    alert            INTEGER NOT NULL DEFAULT 1,
    enabled          INTEGER NOT NULL DEFAULT 1,
    created_at       REAL NOT NULL,
    last_run         REAL,
    last_error       TEXT,
    last_count       INTEGER,
    sku_cache        TEXT,                     -- search watches: cached sku list (json)
    sku_cache_at     REAL
);

CREATE TABLE IF NOT EXISTS products (
    sku           TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    image         TEXT,
    web_url       TEXT,
    cart_url      TEXT,
    regular_price REAL,
    new_price     REAL,          -- current price of the NEW item
    rating        REAL,
    review_count  INTEGER,
    starred       INTEGER NOT NULL DEFAULT 0,
    hidden        INTEGER NOT NULL DEFAULT 0,
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    sku          TEXT NOT NULL,
    condition    TEXT NOT NULL,
    price        REAL NOT NULL,
    prev_price   REAL,
    lowest_price REAL NOT NULL,
    highest_price REAL NOT NULL,
    score        REAL NOT NULL DEFAULT 0,
    active       INTEGER NOT NULL DEFAULT 1,
    first_seen   REAL NOT NULL,
    last_seen    REAL NOT NULL,
    last_change  REAL NOT NULL,
    PRIMARY KEY (sku, condition)
);

CREATE TABLE IF NOT EXISTS offer_watch (
    watch_id  INTEGER NOT NULL,
    sku       TEXT NOT NULL,
    condition TEXT NOT NULL,
    last_seen REAL NOT NULL,
    PRIMARY KEY (watch_id, sku, condition)
);

CREATE TABLE IF NOT EXISTS price_history (
    sku       TEXT NOT NULL,
    condition TEXT NOT NULL,
    price     REAL NOT NULL,
    ts        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_hist ON price_history (sku, condition, ts);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    sku        TEXT NOT NULL,
    condition  TEXT NOT NULL,
    kind       TEXT NOT NULL,        -- new | drop | back | low
    price      REAL NOT NULL,
    prev_price REAL,
    score      REAL,
    watches    TEXT,                 -- json list of watch names
    channels   TEXT,                 -- json: {channel: "ok"|error}
    read       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_alerts_key ON alerts (sku, condition, ts);

CREATE TABLE IF NOT EXISTS stats (
    day   TEXT PRIMARY KEY,
    calls INTEGER NOT NULL DEFAULT 0
);
"""


class DB:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)

    # ---- low level -------------------------------------------------------
    def q(self, sql: str, args: tuple | list = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def x(self, sql: str, args: tuple | list = ()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            return cur.lastrowid or cur.rowcount

    def tx(self):
        """Context manager for a transaction (BEGIN ... COMMIT)."""
        db = self

        class _Tx:
            def __enter__(self):
                db.lock.acquire()
                db.conn.execute("BEGIN")
                return db

            def __exit__(self, et, ev, tb):
                try:
                    db.conn.execute("ROLLBACK" if et else "COMMIT")
                finally:
                    db.lock.release()

        return _Tx()

    # ---- settings --------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        return {r["key"]: json.loads(r["value"]) for r in self.q("SELECT key, value FROM settings")}

    def set_settings(self, values: dict[str, Any]) -> None:
        with self.tx():
            for k, v in values.items():
                self.conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, json.dumps(v)),
                )

    # ---- stats -----------------------------------------------------------
    def count_call(self, n: int = 1) -> None:
        day = time.strftime("%Y-%m-%d")
        self.x(
            "INSERT INTO stats(day, calls) VALUES(?, ?) ON CONFLICT(day) DO UPDATE SET calls = calls + ?",
            (day, n, n),
        )

    def calls_today(self) -> int:
        r = self.one("SELECT calls FROM stats WHERE day=?", (time.strftime("%Y-%m-%d"),))
        return r["calls"] if r else 0
