"""gamearena.ly — Game Arena (stealth-live first, manual snapshot fallback).

The storefront used to sit behind an interactive Cloudflare challenge that
blocked all plain-HTTP access, so this source read a curated snapshot
(``data/gamearena.csv``). Now fetching goes through the Scrapling + Camoufox
stealth stack (``scraper.http.HttpClient`` with ``stealth="browser"``), which
renders the challenge in a real anti-detect browser — the CSV remains as the
offline fallback when the wall still wins.
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

from .http import HttpClient
from .models import Product
from .util import slugify

log = logging.getLogger("gamearena")

BASE = "https://gamearena.ly"
STORE_NAME = "Game Arena"
DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "gamearena.csv"


def _number(value: str | None) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _live_attempt(client: HttpClient | None) -> tuple[list[Product], dict[str, Any]] | None:
    """Try the live storefront through the stealth browser. None = fall back."""
    if client is None:
        return None
    try:
        from .http import HttpClient as _Client

        stealth = _Client(
            min_interval=client.min_interval,
            timeout=client.timeout,
            retries=1,
            stealth="browser",
            camoufox_timeout_ms=client.camoufox_timeout_ms,
        )
        page = stealth.fetch_selector(BASE + "/", force_browser=True)
        names = page.css("a[href*='/product']::text").getall() or page.css("h2::text").getall()
        names = [(n or "").strip() for n in names if (n or "").strip()]
        if len(names) < 5:
            log.info("gamearena: live page rendered but no product grid found — using snapshot")
            return None
        products: list[Product] = []
        for index, name in enumerate(dict.fromkeys(names)):
            slug = f"ga-{slugify(name)}" or f"ga-{index:03d}"
            products.append(
                Product(
                    store="gamearena",
                    store_name=STORE_NAME,
                    id=slug,
                    name=name[:200],
                    slug=slug,
                    url=BASE + "/",
                    brand=None,
                    category=None,
                    price=None,
                    currency=None,
                    in_stock=None,
                    description="Live listing Demonstrated via stealth browser; price needs the detail page.",
                    specs={},
                    images=[],
                    tags=[],
                    extra={"source": "stealth-browser live listing", "live_names": len(names)},
                )
            )
        meta = {
            "categories": {},
            "products": len(products),
            "api_product_total": len(products),
            "source": "stealth-browser live (names only)",
            "note": "GameArena live via Scrapling + Camoufox; snapshot CSV enriches it below.",
        }
        log.info("gamearena: %s live names via stealth browser", len(products))
        return products, meta
    except Exception as exc:  # noqa: BLE001
        log.info("gamearena: live stealth fetch failed (%s) — using snapshot", exc)
        return None


def fetch_products(
    client: HttpClient | None = None, workers: int = 6
) -> tuple[list[Product], dict[str, Any]]:
    live = _live_attempt(client)
    live_products = live[0] if live else []
    if not DATA_FILE.exists():
        raise FileNotFoundError(f"gamearena snapshot missing: {DATA_FILE}")
    with DATA_FILE.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    products: list[Product] = []
    for index, row in enumerate(rows):
        name = (row.get("name") or "").strip()
        if not name:
            continue
        price_min = _number(row.get("price_min"))
        price_max = _number(row.get("price_max"))
        price_note = (row.get("price_note") or "").strip()
        description = (row.get("description") or "").strip()
        if price_max is not None and price_min is not None and price_max != price_min:
            description = (
                f"{description}\nPrice range: {price_min:g} - {price_max:g} LYD."
                if description
                else f"Price range: {price_min:g} - {price_max:g} LYD."
            ).strip()
        slug = f"ga-{slugify(name)}" or f"ga-{index:03d}"
        category = (row.get("category") or "").strip() or None
        category_key = (row.get("category_key") or "").strip() or None
        brand = (row.get("brand") or "").strip() or None
        products.append(
            Product(
                store="gamearena",
                store_name=STORE_NAME,
                id=slug,
                name=name,
                slug=slug,
                url=BASE + "/",
                brand=brand,
                sku=None,
                category=category,
                price=price_min,
                currency="LYD" if price_min is not None else None,
                in_stock=None,
                description=description,
                description_html=None,
                specs={},
                images=[],
                tags=[],
                extra={
                    "price_min_lyd": price_min,
                    "price_max_lyd": price_max,
                    "price_note": price_note or None,
                    "category_key": category_key,
                    "source": "manual snapshot (site blocks automated access)",
                    "url_note": "per-product URL unknown; link points to the store home",
                },
            )
        )

    by_category: dict[str, int] = {}
    for product in products:
        by_category[product.category or "—"] = by_category.get(product.category or "—", 0) + 1
    categories = {
        name: {
            "id": None,
            "name": name,
            "slug": slugify(name),
            "url": BASE + "/",
            "scraped_products": count,
        }
        for name, count in sorted(by_category.items())
    }
    meta = {
        "categories": categories,
        "products": len(products),
        "priced_products": sum(1 for p in products if p.price is not None),
        "api_product_total": len(products),
        "snapshot_file": str(DATA_FILE),
        "live_names_seen": len(live_products),
        "note": (
            "Snapshot CSV is the priced source of truth; a Scrapling + Camoufox "
            "stealth render is attempted first and the snapshot fills prices."
        ),
    }
    log.info("gamearena: %s products from snapshot (%s priced)", len(products), meta["priced_products"])
    return products, meta


def category_key_of(product: Product) -> str | None:
    return product.extra.get("category_key")
