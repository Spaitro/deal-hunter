"""Runtime settings, stored in the DB and editable from the web UI."""
from __future__ import annotations

import os
from typing import Any

from .db import DB

DEFAULTS: dict[str, Any] = {
    # Best Buy
    "api_key": "",
    "demo_mode": False,             # use a simulated catalog instead of the real API
    "poll_interval_sec": 300,       # seconds between full scans
    "max_pages_per_watch": 10,      # 100 offers per page (API needs a cursor past 10)
    "search_sku_pages": 2,          # search watches: pages of products (100/page) to resolve into SKUs
    "requests_per_sec": 4,          # Best Buy allows 5/sec
    # alert logic
    "alert_on_new": True,           # an open-box offer we've never seen
    "alert_on_drop": True,          # price went down
    "alert_on_back": True,          # offer disappeared then came back
    "alert_on_low": True,           # price hit a new all-time low (tracked by us)
    "min_drop_pct": 2.0,            # ignore tiny price drops
    "global_min_score": 0,          # don't push alerts below this deal score
    "cooldown_hours": 12,           # don't re-alert same offer unless price is lower than last alert
    "alert_first_scan": False,      # first scan of a new watch only builds a baseline (no flood)
    "max_push_per_scan": 8,         # individual pushes per scan; the rest go out as one digest
    "quiet_start": "",              # "23:00" – push channels muted (dashboard still records)
    "quiet_end": "",                # "07:00"
    "warn_worse_than_new": True,    # skip/flag open-box priced >= the new item's sale price
    # channels
    "notify_browser": True,
    "notify_desktop": True,
    "notify_sound": True,
    "discord_webhook": "",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "ntfy_url": "",                 # e.g. https://ntfy.sh/my-secret-topic
    "ntfy_token": "",
    "pushover_user": "",
    "pushover_token": "",
    "webhook_url": "",              # generic JSON POST
    "email_to": "",
    "email_from": "",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_user": "",
    "smtp_password": "",
    "smtp_tls": True,
}

SECRET_KEYS = {
    "api_key", "discord_webhook", "telegram_bot_token", "ntfy_token",
    "pushover_token", "pushover_user", "smtp_password", "webhook_url",
}


def load(db: DB) -> dict[str, Any]:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in db.get_settings().items() if k in DEFAULTS})
    if not s["api_key"] and os.environ.get("BESTBUY_API_KEY"):
        s["api_key"] = os.environ["BESTBUY_API_KEY"].strip()
    return s


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "•" * len(value)
    return value[:4] + "•" * 6 + value[-4:]


def public(db: DB) -> dict[str, Any]:
    """Settings for the UI: secrets are masked (UI sends the mask back unchanged = keep)."""
    s = load(db)
    out = {}
    for k, v in s.items():
        if k in SECRET_KEYS:
            out[k] = mask(v)
            out[k + "__set"] = bool(v)
        else:
            out[k] = v
    return out


def update(db: DB, incoming: dict[str, Any]) -> dict[str, Any]:
    current = load(db)
    clean: dict[str, Any] = {}
    for k, v in incoming.items():
        if k not in DEFAULTS:
            continue
        if k in SECRET_KEYS:
            v = (v or "").strip()
            if "•" in v:          # untouched masked value
                continue
        default = DEFAULTS[k]
        try:
            if isinstance(default, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif isinstance(default, int):
                v = int(float(v))
            elif isinstance(default, float):
                v = float(v)
            else:
                v = str(v).strip()
        except (TypeError, ValueError):
            continue
        clean[k] = v
    if "poll_interval_sec" in clean:
        clean["poll_interval_sec"] = max(60, clean["poll_interval_sec"])
    if "requests_per_sec" in clean:
        clean["requests_per_sec"] = min(5, max(1, clean["requests_per_sec"]))
    if "max_pages_per_watch" in clean:
        clean["max_pages_per_watch"] = min(100, max(1, clean["max_pages_per_watch"]))
    if "search_sku_pages" in clean:
        clean["search_sku_pages"] = min(10, max(1, clean["search_sku_pages"]))
    db.set_settings(clean)
    current.update(clean)
    return current
