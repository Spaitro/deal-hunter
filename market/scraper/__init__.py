"""Source registry: every supported store and how to scrape it."""

from __future__ import annotations

from typing import Any

from . import bestbuy, crown, gamearena, pcmaster, shopmmi
from .http import HttpClient
from .models import Product

SOURCES: dict[str, dict[str, Any]] = {
    "pcmaster": {
        "label": "PC Master (pcmaster.ly)",
        "home": "https://pcmaster.ly/shop",
        "fetch": pcmaster.fetch_products,
        "extras": None,
    },
    "shopmmi": {
        "label": "Shop MMI (shopmmi.com)",
        "home": "https://shopmmi.com/shop-mmi/",
        "fetch": shopmmi.fetch_products,
        "extras": None,
    },
    "crown": {
        "label": "Crown Electronics (crown.ly)",
        "home": "https://crown.ly/store",
        "fetch": crown.fetch_products,
        "extras": crown.fetch_extras,
    },
    "gamearena": {
        "label": "Game Arena (gamearena.ly)",
        "home": "https://gamearena.ly/",
        "fetch": gamearena.fetch_products,
        "extras": None,
    },
    "bestbuy": {
        "label": "Best Buy US · Open-Box (bestbuy.com, USD)",
        "home": "https://www.bestbuy.com",
        "fetch": bestbuy.fetch_products,
        "extras": None,
    },
}


def fetch(store: str, client: HttpClient, workers: int = 6) -> tuple[list[Product], dict[str, Any]]:
    """Return (products, metadata) for one store."""
    if store not in SOURCES:
        raise KeyError(f"unknown source: {store} (choose from {', '.join(SOURCES)})")
    if store == "pcmaster":
        return SOURCES[store]["fetch"](client, workers=workers)
    return SOURCES[store]["fetch"](client)