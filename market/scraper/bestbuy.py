"""Best Buy US — open-box offers through the official Best Buy API (USD).

Serves both halves of the project:
  * live sourcing / tracker   ``search_openbox(query)``  (Products search → Open Box by SKU)
  * catalog archiver          ``fetch_products(client)`` (whole open-box feed of PC categories)

Unlike the scraped stores this is an official JSON API, so it does NOT go through the
stealth ``HttpClient``: that client treats 401/403 as a bot wall and escalates to a
browser, which is wrong for "your API key is invalid". Plain stdlib HTTP is used instead.

API key, first match wins:
  1. ``BESTBUY_API_KEY`` environment variable
  2. the Best Buy watcher app's settings DB (``BESTBUY_WATCHER_DB``, default
     ``<Desktop>/besbuywatcher_API/data/watcher.db``) — set it once in that app's Settings.

Prices are USD; the sourcing engine converts them to AED like the other USD shops.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .models import Product

log = logging.getLogger("bestbuy")

API = "https://api.bestbuy.com"
STORE = "bestbuy"
STORE_NAME = "Best Buy US · Open-Box"
WATCHER_DB = Path(os.environ.get(
    "BESTBUY_WATCHER_DB",
    Path(__file__).resolve().parents[3] / "besbuywatcher_API" / "data" / "watcher.db",
))
# Catalog archive scope: category id -> label. Override with BESTBUY_CATEGORIES="id:Label,id:Label".
CATALOG_CATEGORIES = {
    "abcat0507000": "PC Parts (Cards & Components)",
    "abcat0509000": "Monitors",
}
MAX_PAGES = 10          # Best Buy needs a cursorMark past 10 pages
MIN_GAP = 0.25          # Best Buy allows 5 requests/second per key; stay under it
SKU_BATCH = 50          # openBox(sku in(...)) accepts up to 100


class BestBuyError(IOError):
    pass


_lock = threading.Lock()
_last_call = 0.0


def api_key() -> str:
    key = os.environ.get("BESTBUY_API_KEY", "").strip()
    if key:
        return key
    try:
        if WATCHER_DB.exists():
            con = sqlite3.connect(f"file:{WATCHER_DB}?mode=ro", uri=True, timeout=3)
            try:
                row = con.execute("SELECT value FROM settings WHERE key='api_key'").fetchone()
            finally:
                con.close()
            if row:
                return str(json.loads(row[0]) or "").strip()
    except (sqlite3.Error, ValueError) as exc:
        log.debug("bestbuy: watcher db unreadable (%s)", exc)
    return ""


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    key = api_key()
    if not key:
        raise BestBuyError("no Best Buy API key (set BESTBUY_API_KEY or save it in the Best Buy watcher)")
    query = urllib.parse.urlencode({**(params or {}), "apiKey": key})
    url = f"{API}{path}?{query}"
    delay = 1.5
    for attempt in range(4):
        global _last_call
        with _lock:  # one process-wide throttle: the tracker fans out on threads
            wait = _last_call + MIN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last_call = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                       "User-Agent": "catalog-scraper/bestbuy"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(delay)
                delay *= 2
                continue
            if exc.code == 404:
                return {}
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8", "replace"))
                err = body.get("errorMessage") or body.get("error") or body.get("message") or ""
                detail = err.get("message", "") if isinstance(err, dict) else str(err)
            except Exception:  # noqa: BLE001
                pass
            if exc.code in (401, 403):
                raise BestBuyError(f"Best Buy API key rejected or over quota ({exc.code}) {detail}".strip()) from exc
            raise BestBuyError(f"Best Buy HTTP {exc.code} {detail}".strip()) from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            if attempt < 3:
                time.sleep(delay)
                delay *= 2
                continue
            raise BestBuyError(f"Best Buy unreachable: {exc}") from exc
    raise BestBuyError("Best Buy: gave up after retries")


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def site_url(sku: str) -> str:
    return f"https://www.bestbuy.com/site/{sku}.p?skuId={sku}"


def flatten(item: dict[str, Any]) -> list[dict[str, Any]]:
    """One openBox result -> one dict per open-box offer (condition)."""
    sku = str(item.get("sku") or "").strip()
    names = item.get("names") or {}
    links = item.get("links") or {}
    new = item.get("prices") or {}
    reviews = item.get("customerReviews") or {}
    base = {
        "sku": sku,
        "title": (names.get("title") or f"Best Buy SKU {sku}").strip(),
        "url": links.get("web") or site_url(sku),
        "cart_url": links.get("addToCart"),
        "image": (item.get("images") or {}).get("standard"),
        "new_price": _num(new.get("current")),
        "regular_price": _num(new.get("regular")),
        "rating": _num(reviews.get("averageScore")),
        "reviews": reviews.get("count"),
        "description": ((item.get("descriptions") or {}).get("short") or "").strip(),
    }
    out = []
    for offer in item.get("offers") or []:
        price = _num((offer.get("prices") or {}).get("current"))
        if price is None:
            continue
        cond = str(offer.get("condition") or "open-box").lower()
        out.append({**base, "condition": cond, "price": price,
                    "offer_regular": _num((offer.get("prices") or {}).get("regular"))})
    return out


def _openbox_by_skus(skus: list[str]) -> list[dict[str, Any]]:
    offers: list[dict[str, Any]] = []
    for i in range(0, len(skus), SKU_BATCH):
        chunk = ",".join(skus[i:i + SKU_BATCH])
        data = _get(f"/beta/products/openBox(sku in({chunk}))", {"pageSize": 100})
        for item in data.get("results") or []:
            offers += flatten(item)
    return offers


def search_openbox(query: str, max_skus: int = 50) -> list[dict[str, Any]]:
    """Open-box offers for a free-text query: Products search -> openBox(sku in …)."""
    words = [w for w in re.split(r"[^A-Za-z0-9\-]+", query or "") if w]
    if not words:
        return []
    expr = "&".join(f"search={w}" for w in words)
    data = _get(f"/v1/products(({expr}))", {"format": "json", "show": "sku", "pageSize": max(1, min(max_skus, 100))})
    skus = [str(p["sku"]) for p in data.get("products") or [] if p.get("sku")]
    return _openbox_by_skus(skus) if skus else []


def _categories() -> dict[str, str]:
    raw = os.environ.get("BESTBUY_CATEGORIES", "").strip()
    if not raw:
        return dict(CATALOG_CATEGORIES)
    out = {}
    for part in raw.split(","):
        cid, _, label = part.partition(":")
        if cid.strip():
            out[re.sub(r"[^A-Za-z0-9_]", "", cid)] = label.strip() or cid.strip()
    return out


def fetch_products(client: Any = None) -> tuple[list[Product], dict[str, Any]]:
    """Catalog archiver source: every open-box offer in the PC categories (USD)."""
    products: list[Product] = []
    seen: set[str] = set()
    pages_read: dict[str, int] = {}
    for cid, label in _categories().items():
        for page in range(1, MAX_PAGES + 1):
            data = _get(f"/beta/products/openBox(categoryId={cid})", {"pageSize": 100, "page": page})
            results = data.get("results") or []
            pages_read[cid] = page
            for item in results:
                for o in flatten(item):
                    pid = f"{o['sku']}-{o['condition']}"
                    if pid in seen:
                        continue
                    seen.add(pid)
                    products.append(_to_product(o, label, cid))
            total = ((data.get("metadata") or {}).get("page") or {}).get("total")
            if (total and page >= total) or (not total and len(results) < 100):
                break
        log.info("bestbuy: %s -> %s offers so far", label, len(products))
    return products, {"categories": _categories(), "pages": pages_read, "currency": "USD"}


def _to_product(o: dict[str, Any], category: str, category_id: str) -> Product:
    new = o["new_price"] if o["new_price"] and o["new_price"] > o["price"] else None
    brand = o["title"].split(" - ", 1)[0].strip() if " - " in o["title"] else None
    return Product(
        store=STORE, store_name=STORE_NAME,
        id=f"{o['sku']}-{o['condition']}",
        name=f"{o['title']} [{o['condition'].title()}]",
        slug=o["sku"], url=o["url"], brand=brand, sku=o["sku"],
        category=category, category_id=category_id,
        price=o["price"], currency="USD", compare_at_price=new,
        in_stock=True, rating=o["rating"], reviews=o["reviews"],
        description=o["description"],
        images=[o["image"]] if o["image"] else [],
        tags=["open-box", o["condition"]],
        extra={"condition": o["condition"], "new_price": o["new_price"],
               "regular_price": o["regular_price"], "add_to_cart": o["cart_url"],
               "source": "Best Buy API /beta/products/openBox"},
    )
