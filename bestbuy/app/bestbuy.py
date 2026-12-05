"""Best Buy API client (Open Box / Buying Options beta + Products + Categories)."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable

import httpx

BASE = "https://api.bestbuy.com"
OPENBOX_CHUNK = 40  # SKUs per openBox(sku in(...)) request (API max is 100)
TOP_LEVEL_CATEGORIES = [
    "abcat0100000",  # TV & Home Theater
    "abcat0200000",  # Audio
    "abcat0400000",  # Cameras & Camcorders
    "abcat0500000",  # Computers & Tablets
    "abcat0700000",  # Video Games
    "abcat0800000",  # Cell Phones
    "abcat0900000",  # Appliances
]


class BestBuyError(Exception):
    pass


def site_url(sku: str) -> str:
    return f"https://www.bestbuy.com/site/{sku}.p?skuId={sku}"


def normalize(item: dict[str, Any]) -> dict[str, Any]:
    """Flatten one openBox result into our product shape."""
    sku = str(item.get("sku", "")).strip()
    names = item.get("names") or {}
    images = item.get("images") or {}
    links = item.get("links") or {}
    prices = item.get("prices") or {}
    reviews = item.get("customerReviews") or {}
    offers = []
    for o in item.get("offers") or []:
        p = o.get("prices") or {}
        cur = p.get("current")
        if cur is None:
            continue
        offers.append({
            "condition": str(o.get("condition") or "open-box").lower(),
            "price": float(cur),
            "regular": float(p["regular"]) if p.get("regular") is not None else None,
        })
    return {
        "sku": sku,
        "name": names.get("title") or f"SKU {sku}",
        "image": images.get("standard"),
        "web_url": links.get("web") or site_url(sku),
        "cart_url": links.get("addToCart"),
        "regular_price": float(prices["regular"]) if prices.get("regular") is not None else None,
        "new_price": float(prices["current"]) if prices.get("current") is not None else None,
        "rating": reviews.get("averageScore"),
        "review_count": reviews.get("count"),
        "offers": offers,
    }


class BestBuyClient:
    def __init__(self, api_key: str, rps: float = 4, on_call: Callable[[], None] | None = None):
        self.api_key = api_key.strip()
        self.min_gap = 1.0 / max(0.5, rps)
        self._last = 0.0
        self._lock = asyncio.Lock()
        self.on_call = on_call
        self.http = httpx.AsyncClient(timeout=30, headers={"User-Agent": "openbox-deal-watcher/1.0"})

    async def close(self):
        await self.http.aclose()

    async def _throttle(self):
        async with self._lock:
            wait = self._last + self.min_gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        if not self.api_key:
            raise BestBuyError("No Best Buy API key set — add it in Settings (or enable demo mode).")
        params = {**(params or {}), "apiKey": self.api_key}
        url = BASE + path
        delay = 1.5
        for attempt in range(4):
            await self._throttle()
            if self.on_call:
                self.on_call()
            try:
                r = await self.http.get(url, params=params)
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise BestBuyError(f"Network error: {e}") from e
                await asyncio.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as e:
                    raise BestBuyError("Best Buy returned invalid JSON") from e
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                await asyncio.sleep(delay)
                delay *= 2
                continue
            msg = _error_message(r)
            if r.status_code in (401, 403):
                raise BestBuyError(f"Access denied ({r.status_code}): {msg} — check your API key / daily quota.")
            if r.status_code == 404:
                return {"results": [], "products": [], "categories": []}
            raise BestBuyError(f"HTTP {r.status_code}: {msg}")
        raise BestBuyError("Gave up after retries")

    # ---- open box --------------------------------------------------------
    async def _openbox_pages(self, path: str, max_pages: int) -> tuple[list[dict], bool]:
        """Returns (normalized products, complete) — complete=False if max_pages cut it short."""
        out: list[dict] = []
        page = 1
        while True:
            try:
                data = await self.get(path, {"pageSize": 100, "page": page})
            except BestBuyError:
                if page == 1:
                    raise
                return out, False   # deep pages need a cursor; keep what we have

            results = data.get("results") or []
            out.extend(normalize(r) for r in results)
            meta = data.get("metadata") or {}
            total_pages = (meta.get("page") or {}).get("total")
            more = (page < total_pages) if total_pages else len(results) >= 100
            if not more:
                return out, True
            if page >= max_pages:
                return out, False
            page += 1

    async def openbox_all(self, max_pages: int):
        """No documented 'all products' endpoint: try the bare feed, else sweep every top-level category."""
        try:
            items, complete = await self._openbox_pages("/beta/products/openBox", max_pages)
            if items:
                return items, complete
        except BestBuyError as e:
            if "Access denied" in str(e):
                raise
        seen: dict[str, dict] = {}
        complete = True
        for cid in TOP_LEVEL_CATEGORIES:
            items, done = await self._openbox_pages(f"/beta/products/openBox(categoryId={cid})", max_pages)
            complete &= done
            for it in items:
                seen[it["sku"]] = it
        return list(seen.values()), complete

    async def openbox_category(self, category_id: str, max_pages: int):
        cid = re.sub(r"[^A-Za-z0-9_]", "", category_id)
        if not cid:
            raise BestBuyError("Category watch has no category id")
        return await self._openbox_pages(f"/beta/products/openBox(categoryId={cid})", max_pages)

    async def openbox_skus(self, skus: list[str]):
        skus = [s for s in dict.fromkeys(re.sub(r"\D", "", s) for s in skus) if s]
        out: list[dict] = []
        for i in range(0, len(skus), OPENBOX_CHUNK):
            chunk = ",".join(skus[i:i + OPENBOX_CHUNK])
            items, _ = await self._openbox_pages(f"/beta/products/openBox(sku in({chunk}))", 5)
            out.extend(items)
        return out, True

    # ---- products / categories ------------------------------------------
    async def search_skus(self, terms: str, pages: int) -> list[str]:
        words = [w for w in re.split(r"[^A-Za-z0-9\-]+", terms) if w]
        if not words:
            raise BestBuyError("Search watch has no search words")
        expr = "&".join(f"search={w}" for w in words)
        skus: list[str] = []
        for page in range(1, pages + 1):
            data = await self.get(f"/v1/products(({expr}))", {
                "format": "json", "show": "sku", "pageSize": 100, "page": page, "sort": "bestSellingRank.asc",
            })
            skus += [str(p["sku"]) for p in data.get("products") or [] if p.get("sku")]
            if page >= (data.get("totalPages") or 1):
                break
        return skus

    async def search_categories(self, name: str) -> list[dict]:
        word = re.sub(r"[^A-Za-z0-9 ]", "", name).strip()
        if not word:
            return []
        pattern = "*".join(word.split())
        data = await self.get(f"/v1/categories(name={pattern}*)", {
            "format": "json", "show": "id,name,path", "pageSize": 30,
        })
        out = []
        for c in data.get("categories") or []:
            path = " › ".join(p.get("name", "") for p in c.get("path") or [])
            out.append({"id": c.get("id"), "name": c.get("name"), "path": path})
        return out

    async def test(self) -> str:
        data = await self.get("/beta/products/openBox(categoryId=abcat0502000)", {"pageSize": 100})
        n = len(data.get("results") or [])
        return f"API key works ✔ — e.g. {n}{'+' if n >= 100 else ''} open-box laptops right now"


def _error_message(r: httpx.Response) -> str:
    try:
        j = r.json()
        if isinstance(j, dict):
            err = j.get("errorMessage") or j.get("error") or j.get("message")
            if isinstance(err, dict):
                err = err.get("message")
            if err:
                return str(err)
    except ValueError:
        pass
    return (r.text or r.reason_phrase or "")[:200]
