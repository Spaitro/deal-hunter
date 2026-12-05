"""shopmmi.com — WordPress + WooCommerce.

Uses the official WooCommerce Store API (public, rate-limit friendly).
"""

from __future__ import annotations

import logging
from typing import Any

from .http import HttpClient
from .models import Product
from .util import clean_str, extract_specs, html_to_text, slugify, to_number, unique

log = logging.getLogger("shopmmi")

BASE = "https://shopmmi.com"
API = f"{BASE}/wp-json/wc/store/v1"
STORE_NAME = "Shop MMI"
PER_PAGE = 100


def _total_pages(client: HttpClient, url: str) -> int:
    response = client.get(url)
    try:
        return max(1, int(response.headers.get("X-WP-TotalPages", "1")))
    except ValueError:
        return 1


def fetch_products(client: HttpClient) -> tuple[list[Product], dict[str, Any]]:
    categories_raw = client.get_json(f"{API}/products/categories?per_page=100")

    first = client.get_json(f"{API}/products?per_page={PER_PAGE}&page=1")
    pages = _total_pages(client, f"{API}/products?per_page={PER_PAGE}&page=1")
    raw_items = list(first)
    for page in range(2, pages + 1):
        raw_items += client.get_json(f"{API}/products?per_page={PER_PAGE}&page={page}")
        log.info("shopmmi: page %s/%s fetched (%s items)", page, pages, len(raw_items))

    # Variable products only expose variation ids in the list -> pull details.
    details: dict[str, dict] = {}
    for item in raw_items:
        if item.get("variations"):
            pid = str(item["id"])
            try:
                details[pid] = client.get_json(f"{API}/products/{pid}")
            except Exception as exc:  # noqa: BLE001
                log.warning("shopmmi: detail %s failed (%s)", pid, exc)

    products: list[Product] = []
    for item in raw_items:
        item = {**item, **details.get(str(item["id"]), {})}
        prices = item.get("prices") or {}
        units = int(prices.get("currency_minor_unit") or 2)
        currency = prices.get("currency_code") or "USD"
        price = to_number(prices.get("price"))
        regular = to_number(prices.get("regular_price"))
        if price is not None:
            price = price / (10**units)
        if regular is not None:
            regular = regular / (10**units)
        on_sale = str(item.get("on_sale")).lower() == "true"
        description_html = clean_str(item.get("description"))
        images = [
            img.get("src")
            for img in (item.get("images") or [])
            if isinstance(img, dict) and img.get("src")
        ]
        cats = item.get("categories") or []
        tags = [clean_str(t.get("name")) for t in (item.get("tags") or [])]
        brands = [clean_str(b.get("name")) for b in (item.get("brands") or [])]
        attrs = item.get("attributes") or []
        specs = {
            clean_str(a.get("name")) or "attribute": clean_str(a) for a in attrs if isinstance(a, dict)
        }
        stock_text = clean_str((item.get("stock_availability") or {}).get("text"))
        rating = to_number(item.get("average_rating")) or 0
        products.append(
            Product(
                store="shopmmi",
                store_name=STORE_NAME,
                id=str(item.get("id")),
                name=clean_str(item.get("name")) or "",
                slug=clean_str(item.get("slug")) or slugify(item.get("name") or ""),
                url=clean_str(item.get("permalink")) or "",
                brand=unique([b for b in brands if b])[0] if brands else None,
                sku=clean_str(item.get("sku")),
                category=clean_str(cats[0]) if cats else None,
                category_id=str(cats[0].get("id")) if cats else None,
                price=price,
                currency=currency,
                compare_at_price=regular if on_sale and regular != price else None,
                in_stock=str(item.get("is_in_stock")).lower() == "true",
                stock=int(to_number(item.get("low_stock_remaining")) or 0),
                rating=rating or None,
                reviews=int(to_number(item.get("review_count")) or 0) or None,
                description=html_to_text(clean_str(item.get("short_description")))
                or html_to_text(description_html),
                description_html=description_html,
                specs={**extract_specs(description_html), **specs},
                images=unique(images),
                tags=unique([t for t in tags if t]),
                extra={
                    "type": item.get("type"),
                    "on_sale": on_sale,
                    "purchasable": str(item.get("is_purchasable")).lower() == "true",
                    "in_stock_label": stock_text,
                    "categories": [clean_str(c) for c in cats],
                    "tags": [t for t in tags if t],
                    "brands": [b for b in brands if b],
                    "regular_price": regular,
                    "sale_price": (price if on_sale else None),
                    "weight": clean_str(item.get("weight")),
                    "dimensions": clean_str(item.get("dimensions")),
                    "variation_ids": item.get("variations") or [],
                    "parent": str(item.get("parent") or 0),
                },
            )
        )

    category_meta = {
        str(c.get("id")): {
            "id": c.get("id"),
            "name": clean_str(c.get("name")),
            "slug": c.get("slug"),
            "count": c.get("count"),
            "image": (c.get("image") or {}).get("source") if isinstance(c.get("image"), dict) else c.get("image"),
            "url": c.get("link"),
        }
        for c in categories_raw
    }
    meta = {
        "categories": category_meta,
        "api_product_total": len(products),
        "note": (
            "The Store API reports prices in USD minor units; the storefront "
            "additionally shows a shop-rate LYD figure computed on the client."
        ),
    }
    return products, meta