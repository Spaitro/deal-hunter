"""crown.ly — React SPA on a custom Node API (Railway).

Public storefront endpoints under /api/store/* expose the whole catalogue.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .http import HttpClient
from .models import Product
from .util import absolute, bullets, clean_str, extract_specs, html_to_text, to_number, unique

log = logging.getLogger("crown")

BASE = "https://crown.ly"
STORE_NAME = "Crown Electronics"


def _specs(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    if isinstance(value, dict):
        return {str(k): clean_str(v) for k, v in value.items()}
    text = clean_str(value) or ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return {str(k): clean_str(v) for k, v in parsed.items()}
    except (ValueError, TypeError):
        pass
    specs: dict[str, Any] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for sep in (":", "=", "|"):
            if sep in line:
                key, _, val = line.partition(sep)
                if key.strip() and val.strip():
                    specs[key.strip()] = val.strip()
                break
        else:
            specs.setdefault("specs", [])
            specs["specs"] = (specs["specs"] if isinstance(specs.get("specs"), list) else [])
            specs["specs"].append(line)  # type: ignore[union-attr]
    return specs


def fetch_products(client: HttpClient) -> tuple[list[Product], dict[str, Any]]:
    categories = client.get_json(f"{BASE}/api/store/categories")
    raw = client.get_json(f"{BASE}/api/store/products")

    products: list[Product] = []
    for item in raw:
        quantity = to_number(item.get("quantity"))
        cash = to_number(item.get("priceCashLyd"))
        bank = to_number(item.get("priceBankLyd"))
        flags = [
            label
            for key, label in (
                ("isFeatured", "featured"),
                ("isNewArrival", "new"),
                ("isBestSeller", "best_seller"),
            )
            if item.get(key)
        ]
        images = [
            absolute(img, BASE)
            for img in (item.get("images") or [])
        ]
        description_html = clean_str(item.get("description"))
        variants = item.get("variants") or []
        products.append(
            Product(
                store="crown",
                store_name=STORE_NAME,
                id=str(item.get("id")),
                name=clean_str(item.get("name")) or "",
                url=f"{BASE}/product/{item.get('id')}",
                brand=clean_str(item.get("brand")),
                sku=clean_str(item.get("sku")),
                barcode=clean_str(item.get("barcode")),
                category=clean_str(item.get("categoryName")),
                category_id=str(item.get("categoryId")) if item.get("categoryId") else None,
                price=cash if cash is not None else to_number(item.get("priceUsd")),
                currency="LYD" if cash is not None else "USD",
                in_stock=(quantity or 0) > 0,
                stock=int(quantity) if isinstance(quantity, (int, float)) else None,
                description=html_to_text(description_html),
                description_html=description_html,
                specs={**extract_specs(description_html), **_specs(item.get("specifications"))},
                images=unique([img for img in images if img]),
                tags=unique(flags + [clean_str(v.get("name")) for v in variants if isinstance(v, dict)]),
                extra={
                    "model": clean_str(item.get("model")),
                    "highlights": bullets(html_to_text(description_html)),
                    "price_usd": to_number(item.get("priceUsd")),
                    "price_cash_lyd": cash,
                    "price_bank_lyd": bank,
                    "warranty": clean_str(item.get("warranty")),
                    "quantity": quantity,
                    "custom_exchange_rate": item.get("useCustomExchangeRate"),
                    "custom_cash_rate": item.get("customCashRate"),
                    "custom_bank_rate": item.get("customBankRate"),
                    "custom_rate_note": clean_str(item.get("customRateNote")),
                    "featured": bool(item.get("isFeatured")),
                    "new_arrival": bool(item.get("isNewArrival")),
                    "best_seller": bool(item.get("isBestSeller")),
                    "variants": variants,
                },
            )
        )

    category_meta = {
        str(c.get("id")): {
            "id": c.get("id"),
            "name": clean_str(c.get("name")),
            "slug": c.get("slug") or c.get("name"),
            "icon": c.get("icon"),
            "image": absolute(c.get("image"), BASE) if c.get("image") else None,
            "sort_order": c.get("sortOrder"),
            "product_count_reported": c.get("productCount"),
            "url": f"{BASE}/store",
        }
        for c in categories
    }
    for product in products:
        if product.category_id in category_meta:
            meta = category_meta[product.category_id]
            product.extra.setdefault("category_icon", meta.get("icon"))
            product.extra.setdefault("category_image", meta.get("image"))

    for product in products:
        product.extra["category_scraped"] = sum(
            1 for other in products if other.category_id == product.category_id
        )

    expected = sum(int(c.get("productCount") or 0) for c in categories)
    meta = {
        "categories": category_meta,
        "reported_category_total": expected,
        "api_product_total": len(products),
        "note": (
            "category productCount is an admin-side counter that also counts "
            "items hidden from the storefront; the public API total is authoritative."
        ),
    }
    return products, meta


def fetch_extras(client: HttpClient) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    for key, path in (
        ("pc_builds", "/api/store/pc-builds"),
        ("offers", "/api/store/offers"),
        ("featured_deals", "/api/store/featured-deals"),
        ("showcase", "/api/store/showcase"),
        ("settings", "/api/store/settings"),
    ):
        try:
            extras[key] = client.get_json(f"{BASE}{path}")
        except Exception as exc:  # noqa: BLE001 - extras are optional
            log.warning("crown: optional endpoint %s failed (%s)", path, exc)
    return extras