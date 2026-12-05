"""Runtime configuration — everything comes from environment variables.

    TRACKER_DATA_DIR   where the SQLite database lives      (default ./var)
    ADMIN_PASSWORD     enables the login screen when set     (default: open)
    SECRET_KEY         signs session cookies                 (default: derived)
    HOST / PORT        bind address                          (0.0.0.0 / 8780)
    TRACKER_SCHEDULER  "0" disables the background scheduler (API-only replica)
    TRACKER_SEED       path of a list to import on first start (TRACK_IT.txt)
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("TRACKER_DATA_DIR", PROJECT / "var"))
DB_PATH = str(DATA_DIR / "tracker.db")

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY") or hashlib.sha256(
    ("tracker:" + ADMIN_PASSWORD + ":" + str(DATA_DIR)).encode()
).hexdigest()
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))
# Mark the session cookie Secure when served over HTTPS (behind Caddy).
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8780"))

SCHEDULER_ENABLED = os.environ.get("TRACKER_SCHEDULER", "1") != "0"
SEED_FILE = os.environ.get("TRACKER_SEED", str(PROJECT / "TRACK_IT.txt"))
