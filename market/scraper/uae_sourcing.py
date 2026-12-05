"""Live sourcing engine — best price for a product across 40 gaming stores.

Unlike the archiver (which snapshots whole catalogues), this module answers:
    "I want <product> — who sells it cheapest right now?"

Each store is queried live through its most reliable search channel:

| #  | Store              | Channel used                                    |
|----|--------------------|-------------------------------------------------|
|  1 | GCC Gaming PC      | search page JSON-LD ItemList (server-rendered)  |
|  2 | Vektra PC          | Shopify official `search/suggest.json`          |
|  3 | GCC Gamers         | search page embedded product JSON (Next.js RSC) |
|  4 | Budget Gamer UAE   | WooCommerce official Store API (`wc/store/v1`)  |
|  5 | Anigma             | Shopify official `search/suggest.json`          |
|  6 | Amazon UAE         | search page HTML (server-side parse)            |
|  7 | Noon UAE           | deep search link (bot-wall blocks servers)      |
|  8 | Gear-Up            | deep search link (Kasada bot-wall blocks servers)|
|  9 | Microless UAE      | `/search/?query=` HTML                          |
| 10 | ArabGamers         | Shopify official `search/suggest.json`          |
| 11 | HCOM Group         | deep search link (site in maintenance)          |
| 12 | UAEPC Computers    | deep search link (JS-only search, no server API) |
| 13 | INNOX Technologies | OpenCart `route=product/search` HTML (rate-limited) |
| 14 | Al Ershad Infotech | Shopify official `search/suggest.json`          |
| 15 | Geekay             | deep search link (WAF blocks servers)           |
| 16 | Newegg             | deep search link (CAPTCHA blocks servers; US store, USD) |
| -- | Best Buy US        | official API, open-box offers (US store, USD → AED) |
| -- | Walmart (US)       | deep search link (CAPTCHA wall, no public API)  |
| -- | Target (US)        | deep search link (no public search API)         |
| -- | Central Computers  | deep search link (Cloudflare, no public API)    |
| -- | PCPartPicker       | deep search link (no public API)                |
| 17 | Shop MMI           | WooCommerce Store API (USD-native, → AED)       |
| 18 | Crown Electronics  | full-catalog API, filtered locally (USD or LYD → AED) |
| 19 | PC Master          | Odoo `/shop?search=` listing (LYD → USD → AED)  |
| -- | Microtech          | Next.js `/store` catalogue, filtered locally (LYD → USD → AED) |
| 20 | Game Arena         | archived snapshot (Cloudflare-blocked live)     |
| 21 | PC Builder UAE     | inline `SHOP_PRODUCTS` catalogue from `shop.php`, filtered locally |
| 22 | Alpha Computers    | WooCommerce official Store API                  |
| 23 | Overclockers UAE   | WooCommerce official Store API                  |
| 24 | Hextech Computer   | WooCommerce official Store API (broken escapes repaired) |
| 25 | Evertech Computers | WooCommerce official Store API                  |
| 26 | My Gaming Hub      | WooCommerce official Store API                  |
| 27 | Computronic UAE    | Shopify official `search/suggest.json`          |
| 28 | Blumen IT          | `/search?search=` results in `__NEXT_DATA__`    |
| 29 | PC Garage          | XHR fragment JSON from `/products?search=`      |
| 30 | Earth Gate Trading | server-rendered `/en/search?text=` cards        |
| 31 | Games Store        | Odoo `/shop?search=` listing                    |
| 32 | Tradeling (B2B)    | Camoufox render of `/ae-en/products/{q}` (wholesale) |
| 33 | Gegroup            | deep search link (Sucuri JS wall + JS-only grid) |
| 34 | DOFORT Global      | deep search link (every page answers HTTP 503)  |

Libyan-dinar listings convert at **10 LYD = 1 USD**, then to AED at 0.27.

Usage:
    from scraper.uae_sourcing import search_all, STORES
    result = search_all("RTX 4060", per_store=8)
    result["verdict"]   # cheapest store, spread %, counts
    result["hits"]      # ranked hits across all stores

    python3 sourcing.py "RTX 4060" --stores vektra amazon --limit 10
"""

from __future__ import annotations

import concurrent.futures
import html as html_lib
import json
import logging
import re
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any

from .http import HttpClient, parse_html
from .util import absolute, clean_str, to_number

log = logging.getLogger("uae_sourcing")

CURRENCY = "AED"

# Display conversion: 1 AED = 0.27 USD (user-set rate). Live prices are
# collected in AED; USD is shown next to them, never used for ranking.
AED_TO_USD = 0.27

# Libyan dinar peg for the catalog stores (PC Master, Crown, GameArena):
# 10 LYD = 1 USD (user-set rate). Chain: LYD -> USD -> AED.
LYD_PER_USD = 10.0


def lyd_to_aed(lyd: float | None) -> float | None:
    if lyd is None:
        return None
    return round(float(lyd) / LYD_PER_USD / AED_TO_USD, 2)


def usd_to_aed(usd: float | None) -> float | None:
    if usd is None:
        return None
    return round(float(usd) / AED_TO_USD, 2)


# ------------------------------------------------------------------ model


@dataclass
class SourcingHit:
    store: str = ""
    store_name: str = ""
    name: str = ""
    price: float | None = None
    currency: str = CURRENCY
    usd: float | None = None  # display conversion of price (AED_TO_USD)
    compare_at_price: float | None = None
    url: str = ""
    image: str | None = None
    brand: str | None = None
    in_stock: bool | None = None
    relevance: float = 0.0
    note: str | None = None  # e.g. "bot-protected — open in browser"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------ helpers


def _q(query: str) -> str:
    return urllib.parse.quote_plus(query.strip())


def _squeeze(text: str | None) -> str:
    """Alphanumeric-only lowercase: '9800x 3D' and '9800X3D' become identical."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _relevance(name: str | None, query: str) -> float:
    """0..1 — every query word should appear; earlier/phrase matches win."""
    if not name:
        return 0.0
    text = re.sub(r"\s+", " ", name.lower())
    flat = _squeeze(name)
    words = [w for w in re.split(r"[\s,/\-]+", query.lower()) if len(w) > 1]
    if not words:
        return 0.0
    hits = sum(1 for w in words if w in text or _squeeze(w) in flat)
    score = hits / len(words)
    if query.lower() in text or _squeeze(query) in flat:
        score += 0.2
    if text.startswith(words[0]):
        score += 0.05
    return round(min(score, 1.0), 3)


def _usd(price: float | None) -> float | None:
    return round(float(price) * AED_TO_USD, 2) if price is not None else None


def _both(price: float | None) -> str:
    """'AED 1,750.00 (~$472.50)' — dual display for verdicts/CLI."""
    if price is None:
        return "—"
    return f"AED {float(price):,.2f} (~${_usd(price):,.2f})"


def _discount(price: Any, compare: Any) -> float | None:
    try:
        if price and compare and float(compare) > float(price):
            return round((float(compare) - float(price)) / float(compare) * 100, 1)
    except (TypeError, ValueError):
        pass
    return None


def _get(client: HttpClient, url: str, **kwargs: Any) -> Any:
    """GET through the Scrapling + Camoufox stealth stack (UA handled inside)."""
    return client.get(url, **kwargs)


# A backslash that JSON does not define as an escape (`\>`, `\<`, `\ ` …).
_BAD_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')


def _json_body(text: str) -> Any:
    """Parse a JSON response, tolerating the ways stores mangle their API output.

    Three real-world variants are handled, in order of preference:
      1. clean JSON;
      2. the payload spliced into an HTML wrapper — WooCommerce's Store API
         answers `<html><body>[…]</body></html>` and Computronic does the same;
      3. syntactically invalid escapes — Hextech Computer's own
         descriptions contain `<br \\>` inside product bodies, which is not a
         legal JSON escape, so drop the stray backslashes and retry.
    """
    stripped = (text or "").strip()
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for opener, closer in (("[", "]"), ("{", "}")):
        start = stripped.find(opener)
        end = stripped.rfind(closer)
        if start >= 0 and end > start:
            payload = stripped[start:end + 1]
            try:
                return json.loads(payload)
            except ValueError:
                repaired = _BAD_ESCAPE_RE.sub("", payload)
                try:
                    return json.loads(repaired)
                except ValueError:
                    continue
    return None


def _get_json(client: HttpClient, url: str, **kwargs: Any) -> Any:
    """GET + JSON decode, with `_json_body` as the tolerant fallback."""
    response = _get(client, url, **kwargs)
    try:
        return response.json()
    except Exception:  # noqa: BLE001 - HTML-wrapped or repair-needed payload
        return _json_body(response.text)


# ------------------------------------------------------------------ adapters
# Each adapter: (client, query, limit) -> list[SourcingHit]. Never raises.


def _shopify_suggest(
    client: HttpClient, base: str, store: str, store_name: str,
    query: str, limit: int,
) -> list[SourcingHit]:
    """Official Shopify predictive-search API — fast, stable, priced."""
    url = f"{base}/search/suggest.json?q={_q(query)}&resources[type]=product&resources[limit]={min(limit, 10)}"
    try:
        data = _get_json(client, url) or {}
        products = data.get("resources", {}).get("results", {}).get("products", [])
    except Exception as exc:  # noqa: BLE001
        log.warning("%s suggest failed (%s)", store, exc)
        return []
    hits: list[SourcingHit] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        handle_url = (item.get("url") or "").split("?")[0]
        hits.append(
            SourcingHit(
                store=store,
                store_name=store_name,
                name=clean_str(item.get("title")) or "",
                price=to_number(item.get("price")),
                currency=CURRENCY,
                compare_at_price=to_number(item.get("compare_at_price_min"))
                or to_number(item.get("compare_at_price_max")),
                url=absolute(handle_url, base) or "",
                image=absolute(item.get("image") or (item.get("featured_image") or {}).get("url") if isinstance(item.get("featured_image"), dict) else item.get("image"), base),
                brand=clean_str(item.get("vendor")),
                in_stock=bool(item.get("available")) if item.get("available") is not None else None,
                relevance=_relevance(clean_str(item.get("title")), query),
            )
        )
    return hits[:limit]


def _woocommerce_store_api(
    client: HttpClient, base: str, store: str, store_name: str,
    query: str, limit: int,
    to_aed=None,
) -> list[SourcingHit]:
    """Official WooCommerce Store API — priced, with stock status.

    to_aed(price, currency_code) -> (aed_price, native_note): converts
    non-AED shops (Shop MMI bills in USD) into the AED ranking.
    """
    attempts = [query] + [w for w in re.split(r"[\s,]+", query) if len(w) > 2][:2]
    raw_items: list[dict] = []
    for attempt in attempts:  # WC search is strict AND — retry with single tokens
        try:
            items = _get_json(
                client, f"{base}/wp-json/wc/store/v1/products?search={_q(attempt)}&per_page={min(limit, 20)}"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("%s store api failed (%s)", store, exc)
            return []
        if isinstance(items, list) and items:
            raw_items = items
            break
    hits: list[SourcingHit] = []
    for item in raw_items:
        prices = item.get("prices") or {}
        code = (prices.get("currency_code") or CURRENCY).upper()
        # WooCommerce reports money in the currency's *minor* unit, but some
        # UAE stores configure 0 decimals and quote whole dirhams
        # (`currency_minor_unit: 0`) — dividing those by 100 turns a 1,879 AED
        # GPU into 18.79. Trust the flag, default to the fils convention.
        scale = 10 ** int(prices.get("currency_minor_unit", 2) or 0)
        minor = to_number(prices.get("price"))
        price = (float(minor) / scale) if minor else None
        regular = to_number(prices.get("regular_price"))
        regular = (float(regular) / scale) if regular else None
        if to_aed is not None:
            price, native = to_aed(price, code)
            regular, _ = to_aed(regular, code)
        else:
            native = None
        if regular is not None and (price is None or regular <= price):
            regular = None
        stock = (item.get("stock_status") or "").lower()
        images = item.get("images") or []
        img = images[0].get("src") if images and isinstance(images[0], dict) else None
        hits.append(
            SourcingHit(
                store=store,
                store_name=store_name,
                name=clean_str(item.get("name")) or "",
                price=price,
                currency=CURRENCY,
                compare_at_price=regular,
                url=item.get("permalink") or "",
                image=img,
                in_stock=True if stock == "instock" else (False if stock == "outofstock" else None),
                relevance=_relevance(clean_str(item.get("name")), query),
                note=native,
            )
        )
    return hits[:limit]


def _usd_shop_to_aed(price: float | None, code: str) -> tuple[float | None, str | None]:
    """Converter for USD-native shops (Shop MMI, Crown's USD price)."""
    if price is None:
        return None, None
    return usd_to_aed(price), f"${price:,.2f}"


def _lyd_to_aed_note(price_lyd: float | None) -> tuple[float | None, str | None]:
    if price_lyd is None:
        return None, None
    return lyd_to_aed(price_lyd), f"{float(price_lyd):,.0f} LYD"


def _json_ld_itemlist(html_text: str) -> list[dict[str, Any]]:
    """Server-rendered schema.org ItemList blocks (gccgamingpc, microless…)."""
    out: list[dict[str, Any]] = []
    for match in re.finditer(
        r'<script type="application/ld\+json">(.*?)</script>', html_text, re.S
    ):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue
        blocks = data if isinstance(data, list) else [data]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("@type") == "ItemList":
                for element in block.get("itemListElement") or []:
                    item = (element or {}).get("item", element)
                    if isinstance(item, dict) and item.get("name"):
                        out.append(item)
            elif block.get("@type") == "Product" and block.get("name"):
                out.append(block)
    return out


def _offers_price(offers: Any) -> tuple[float | None, bool | None]:
    """(price, in_stock) from a schema.org offers node."""
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if not isinstance(offers, dict):
        return None, None
    price = to_number(offers.get("price"))
    avail = str(offers.get("availability") or "")
    stock = True if "InStock" in avail else (False if "OutOfStock" in avail else None)
    return price, stock


def _gccgamingpc(client, query, limit) -> list[SourcingHit]:
    base, store, store_name = "https://gccgamingpc.com", "gccgamingpc", "GCC Gaming PC"
    # Their search is phrase-ish: "rtx 4060" can return nothing while "rtx"
    # returns 200+. Fall back to the strongest token so we never miss.
    attempts = [query] + [w for w in re.split(r"[\s,]+", query) if len(w) > 2][:2]
    seen: dict[str, SourcingHit] = {}
    for attempt in attempts:
        try:
            text = _get(client, f"{base}/en/search?q={_q(attempt)}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("gccgamingpc search failed (%s)", exc)
            return list(seen.values())
        for item in _json_ld_itemlist(text):
            url = item.get("url") or ""
            if not url or url in seen:
                continue
            price, stock = _offers_price(item.get("offers"))
            image = item.get("image")
            if isinstance(image, list):
                image = image[0] if image else None
            seen[url] = SourcingHit(
                store=store, store_name=store_name,
                name=clean_str(item.get("name")) or "",
                price=float(price) if price is not None else None,
                currency=CURRENCY, url=url,
                image=absolute(image, base) if image else None,
                brand=clean_str((item.get("brand") or {}).get("name") if isinstance(item.get("brand"), dict) else item.get("brand")),
                in_stock=stock,
                relevance=_relevance(clean_str(item.get("name")), query),
            )
        if seen:
            break
    return list(seen.values())[:limit]


def _rsc_flight(html_text: str) -> str:
    """Decode a Next.js App Router flight payload into plain text.

    Each ``self.__next_f.push([1, "<json string>"])`` call ships one escaped
    chunk of the RSC stream. Re-joining them with a real JSON string decode
    (not a hand-rolled unescape) yields JSON with correct nesting, unicode
    escapes and embedded quotes, so the payload can be parsed with
    ``json`` instead of fragile regexes.
    """
    decoder = json.JSONDecoder()
    chunks: list[str] = []
    for match in re.finditer(r"self\.__next_f\.push\(\[1,\s*", html_text):
        try:
            value, _ = decoder.raw_decode(html_text[match.end():])
        except ValueError:
            continue
        if isinstance(value, str):
            chunks.append(value)
    return "".join(chunks)


def _gccgamers(client, query, limit) -> list[SourcingHit]:
    """GCC Gamers — products live in the Next.js RSC flight payload.

    The search grid is streamed as ``initialProducts`` inside
    ``self.__next_f.push`` chunks, so: decode the flight stream, then
    ``json``-parse the array. A phrase search is narrow on this store
    ("RTX 4060" → 1 product), so widen with the strongest query token when
    the phrase returns too little.
    """
    base, store, store_name = "https://gccgamers.com", "gccgamers", "GCC Gamers"
    decoder = json.JSONDecoder()
    seen: dict[str, SourcingHit] = {}

    attempts = [query] + [w for w in re.split(r"[\s,]+", query) if len(w) > 2][:2]
    for attempt in attempts:
        if len(seen) >= limit:
            break
        try:
            text = _get(client, f"{base}/ae/search?q={_q(attempt)}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("gccgamers search failed for %r (%s)", attempt, exc)
            break
        flight = _rsc_flight(text)
        products: list[dict[str, Any]] = []
        for match in re.finditer(r'"initialProducts":', flight):
            pos = match.end()
            while pos < len(flight) and flight[pos] in " \n\t":
                pos += 1
            if pos >= len(flight) or flight[pos] != "[":
                continue
            try:
                array, _ = decoder.raw_decode(flight[pos:])
            except ValueError:
                continue
            if isinstance(array, list):
                products.extend(p for p in array if isinstance(p, dict))
        for product in products:
            title = clean_str(product.get("title")) or ""
            price = to_number(product.get("price"))
            if not title or price is None:
                continue
            slug = clean_str(product.get("slug"))
            url = f"{base}/ae/product/{slug}" if slug else f"{base}/ae/search?q={_q(attempt)}"
            # "$undefined" is React's marker for a missing value, not a number.
            original = to_number(product.get("originalPrice"))
            stock_status = product.get("stockStatus")
            stock = bool(stock_status) if isinstance(stock_status, int) else None
            images = product.get("images") or []
            image = product.get("image") or (images[0] if isinstance(images, list) and images else None)
            seen.setdefault(url, SourcingHit(
                store=store, store_name=store_name, name=title, price=float(price),
                currency=CURRENCY,
                compare_at_price=float(original) if original and original > price else None,
                url=url, image=image,
                brand=clean_str(product.get("brand")),
                in_stock=stock,
                relevance=_relevance(title, query),
            ))
        if len(seen) >= limit:
            break

    hits = list(seen.values())
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits[:limit]


def _amazon_ae(client, query, limit) -> list[SourcingHit]:
    base, store, store_name = "https://www.amazon.ae", "amazon_ae", "Amazon UAE"
    text = ""
    for _ in range(2):  # Amazon randomly serves a robot-check page — retry once
        try:
            text = _get(client, f"{base}/s?k={_q(query)}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("amazon_ae search failed (%s)", exc)
            return []
        if "Robot Check" not in text and "captcha" not in text.lower()[:2000]:
            break
        time.sleep(2)
    else:
        return []
    if "Robot Check" in text:
        log.warning("amazon_ae served a robot check")
        return []

    page = parse_html(text, base)
    hits: list[SourcingHit] = []
    for block in page.css('div[data-component-type="s-search-result"]')[: limit * 2]:
        title = block.css("h2 span::text").get() or block.css("h2::text").get()
        title = (title or "").strip()
        if not title or len(title) < 4:
            continue
        links = block.css("a.a-link-normal.s-no-outline")
        if not links:
            links = block.css("h2 a")
        href = links[0].attrib.get("href") if links else ""
        url = absolute((href or "").split("?")[0], base) if href else ""
        price_text = block.css(".a-price .a-offscreen::text").get()
        price = to_number(price_text) if price_text else None
        imgs = block.css("img.s-image")
        hits.append(
            SourcingHit(
                store=store, store_name=store_name, name=title,
                price=float(price) if price is not None else None,
                currency=CURRENCY, url=url or f"{base}/s?k={_q(query)}",
                image=imgs[0].attrib.get("src") if imgs else None,
                in_stock=None,  # Amazon mixes sellers; detail page needed
                relevance=_relevance(title, query),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _microless(client, query, limit) -> list[SourcingHit]:
    base, store, store_name = "https://uae.microless.com", "microless", "Microless UAE"
    try:
        text = _get(client, f"{base}/search/?query={_q(query)}").text
    except Exception as exc:  # noqa: BLE001
        log.warning("microless search failed (%s)", exc)
        return []
    hits: list[SourcingHit] = []
    # Prefer JSON-LD when present, else fall back to product anchors.
    for item in _json_ld_itemlist(text):
        url = item.get("url") or ""
        if "/product" not in url:
            continue
        price, stock = _offers_price(item.get("offers"))
        image = item.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        hits.append(
            SourcingHit(
                store=store, store_name=store_name,
                name=clean_str(item.get("name")) or "",
                price=float(price) if price is not None else None,
                currency=CURRENCY, url=url,
                image=absolute(image, base) if image else None,
                in_stock=stock,
                relevance=_relevance(clean_str(item.get("name")), query),
            )
        )
    if not hits:
        page = parse_html(text, base)
        for block in page.css("div.product"):
            links = block.css(".product-title a")
            if not links:
                links = block.css('a[href*="/product/"]')
            if not links:
                continue
            href = links[0].attrib.get("href") or ""
            if "/product/" not in href:
                continue
            title = links[0].get_all_text(strip=True)
            if len(title) < 8:
                slug = href.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
                title = slug[:180] if len(slug) >= 8 else ""
            if not title:
                continue
            price_text = block.css(".product-price .price-amount::text").get() or block.css(".new-price::text").get()
            price = to_number(price_text) if price_text else None
            old_text = block.css(".old-price::text").get()
            compare = to_number(old_text) if old_text else None
            imgs = block.css("img")
            src = (imgs[0].attrib.get("data-src") or imgs[0].attrib.get("src")) if imgs else None
            if src and "pixel-paceholder" in src:
                src = imgs[0].attrib.get("data-src") or None
            hits.append(
                SourcingHit(
                    store=store, store_name=store_name, name=html_lib.unescape(title[:200]),
                    price=float(price) if price is not None else None,
                    currency=CURRENCY, url=href,
                    compare_at_price=float(compare) if compare and price and compare > price else None,
                    image=absolute(src, base) if src and src.startswith(("http", "//", "/")) else src,
                    relevance=_relevance(title, query),
                )
            )
            if len(hits) >= limit:
                break
    return hits[:limit]


def _generic_html_search(
    client: HttpClient, *, base: str, store: str, store_name: str,
    search_url: str, query: str, limit: int,
    link_substrings: tuple[str, ...] = ("/product",),
    price_pattern: str = r"AED\s*([\d,]+\.?\d*)",
    html_text: str | None = None,
) -> list[SourcingHit]:
    """Best-effort HTML search for custom/OpenCart-style stores.

    Pass pre-rendered ``html_text`` (Camoufox) for JS-walled pages, otherwise
    the URL is fetched through the fast Scrapling path.
    """
    if html_text is None:
        try:
            text = _get(client, search_url).text
        except Exception as exc:  # noqa: BLE001
            log.warning("%s search failed (%s)", store, exc)
            return []
    else:
        text = html_text
    hits = [
        SourcingHit(
            store=store, store_name=store_name,
            name=clean_str(item.get("name")) or "",
            price=float(price) if (price := _offers_price(item.get("offers"))[0]) is not None else None,
            currency=CURRENCY, url=item.get("url") or "",
            in_stock=_offers_price(item.get("offers"))[1],
            relevance=_relevance(clean_str(item.get("name")), query),
        )
        for item in _json_ld_itemlist(text)
        if item.get("url")
    ]
    if hits:
        return hits[:limit]

    page = parse_html(text, base)
    seen: set[str] = set()
    for anchor in page.css("a[href]"):
        href = anchor.attrib.get("href") or ""
        if not any(s in href for s in link_substrings) or href in seen:
            continue
        title = anchor.get_all_text(strip=True)
        if len(title) < 8 or len(title) > 220:
            slug = href.rstrip("/").rsplit("/", 1)[-1]
            slug = re.sub(r"\?.*$", "", slug).replace("-", " ").replace("_", " ")
            title = html_lib.unescape(slug[:180]) if len(slug) >= 8 else ""
        if len(title) < 8 or len(title) > 220:
            continue
        seen.add(href)
        card = anchor.parent
        card_text = card.get_all_text(strip=True) if card is not None else title
        amounts = re.findall(price_pattern, card_text)
        price = to_number(amounts[0]) if amounts else None
        imgs = anchor.css("img")
        if not imgs and card is not None:
            imgs = card.css("img")
        src = (imgs[0].attrib.get("src") or imgs[0].attrib.get("data-src")) if imgs else None
        hits.append(
            SourcingHit(
                store=store, store_name=store_name, name=html_lib.unescape(title),
                price=float(price) if price is not None else None,
                currency=CURRENCY, url=absolute(href, base) or "",
                image=absolute(src, base) if src else None,
                relevance=_relevance(title, query),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _innox(client, query, limit) -> list[SourcingHit]:
    """INNOX — server-rendered `search.php?search=` results (no browser needed).

    Product cards link to `/p/<slug>`; price/stock live on the card ancestor.
    Falls back to the Camoufox render when rate-limited (HTTP 429).
    """
    from .http import CamoufoxSession  # noqa: F401 (keeps browser fallback warm)

    base = "https://store.innoxuae.com"
    try:
        text = _get(client, f"{base}/search.php?search={_q(query)}").text
    except Exception as exc:  # noqa: BLE001
        log.warning("innox search failed (%s)", exc)
        if _browser_available():
            return _browser_search(client, "innox", query, limit,
                                   store_name="INNOX Technologies")
        return []
    page = parse_html(text, base)
    groups: dict[str, list] = {}
    for anchor in page.css("a[href]"):
        href = anchor.attrib.get("href") or ""
        if "/p/" not in href:
            continue
        groups.setdefault(href, []).append(anchor)
    hits: list[SourcingHit] = []
    for href, anchors in groups.items():
        title = max(
            (a.get_all_text(strip=True) for a in anchors), key=len, default=""
        )
        if len(title) < 8:
            continue
        node = anchors[0]
        card_text = ""
        for _ in range(5):
            node = node.parent
            if node is None:
                break
            card_text = node.get_all_text(strip=True)
            if "AED" in card_text:
                break
        amounts = re.findall(r"AED\s*([\d,]+\.?\d*)", card_text)
        price = to_number(amounts[0]) if amounts else None
        if price is None:
            continue
        img_src = None
        if node is not None:
            for img in node.css("img"):
                src = img.attrib.get("data-src") or img.attrib.get("src") or ""
                if src and "data:image" not in src:
                    img_src = src
                    break
        hits.append(
            SourcingHit(
                store="innox", store_name="INNOX Technologies",
                name=html_lib.unescape(title[:200]),
                price=float(price), currency=CURRENCY,
                url=absolute(href, base) or "",
                image=absolute(img_src, base) if img_src else None,
                in_stock=True,
                relevance=_relevance(title, query),
            )
        )
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    # Drop chrome/promo anchors ("Deal of the Day") that share a card price
    # but have nothing to do with the query.
    words = [w for w in re.split(r"[\s,/\-]+", query.lower()) if len(w) > 1]
    if words:
        hits = [
            h for h in hits
            if any(w in h.name.lower() or _squeeze(w) in _squeeze(h.name)
                   for w in words)
        ]
    if hits:
        return hits[:limit]
    if _browser_available() and "product" not in text.lower():
        return _browser_search(client, "innox", query, limit,
                               store_name="INNOX Technologies")
    return []


def _next_json(client: HttpClient, url: str) -> dict[str, Any]:
    """Decode the `__NEXT_DATA__` island a pages-router site embeds in its HTML."""
    try:
        html_text = _get(client, url).text
    except Exception as exc:  # noqa: BLE001
        log.warning("next data fetch failed (%s)", exc)
        return {}
    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html_text, re.S,
    )
    if not match:
        return {}
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return {}
    props = (data.get("props") or {}).get("pageProps") or {}
    return props if isinstance(props, dict) else {}


def _blumenit(client, query, limit) -> list[SourcingHit]:
    """Blumen IT — server-rendered `/search?search=` page, results in __NEXT_DATA__.

    Their header search box navigates to `/search?search=<term>&page=1`, so the
    route is a real query string (not the usual `?q=`). The payload is an
    array of product records with an integer AED price, an `old_price` and a
    `total_quantity` stock figure.
    """
    base = "https://blumenit.com"
    props = _next_json(client, f"{base}/search?search={_q(query)}&page=1")
    results = ((props.get("searchData") or {}).get("results") or [])
    hits: list[SourcingHit] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        title = clean_str(item.get("title")) or ""
        slug = clean_str(item.get("slug"))
        price = to_number(item.get("price"))
        if not title or price is None:
            continue
        old = to_number(item.get("old_price"))
        qty = to_number(item.get("total_quantity"))
        hits.append(
            SourcingHit(
                store="blumenit", store_name="Blumen IT",
                name=title, price=float(price), currency=CURRENCY,
                compare_at_price=float(old) if old and old > price else None,
                url=f"{base}/{slug}" if slug else f"{base}/search?search={_q(query)}",
                image=clean_str(item.get("thumbnail")),
                brand=clean_str(item.get("brand")),
                in_stock=(float(qty) > 0) if qty is not None else None,
                relevance=_relevance(title, query),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _pcgarage(client, query, limit) -> list[SourcingHit]:
    """PC Garage — the grid is an XHR fragment, not a page.

    `/products?search=…` only ships the shell; adding the AJAX header makes the
    same route answer `{"html": "<div class='product-card'>…", "total": n}`.
    Inside that fragment the title and the price are *siblings* of the image
    anchor rather than children of it, so each `div.product-card` is read
    directly. The AED amount is prefixed by an SVG whose accessible name is
    "Symbol of AED", not by the word itself. AMD-focused stock, so an empty
    answer for an NVIDIA query is correct, not a failure.
    """
    base = "https://www.pcgarage.me"
    url = (
        f"{base}/products?search={_q(query)}"
        "&min_price=0&max_price=300000&sort=newest&view=list&page=1"
    )
    try:
        payload = _get_json(client, url, headers={"X-Requested-With": "XMLHttpRequest"})
    except Exception as exc:  # noqa: BLE001
        log.warning("pcgarage xhr failed (%s)", exc)
        return []
    fragment = payload.get("html") if isinstance(payload, dict) else None
    if not fragment:
        return []
    page = parse_html(fragment, base)
    hits: list[SourcingHit] = []
    seen: set[str] = set()
    for card in page.css("div.product-card"):
        links = card.css("a.product-img[href]") or card.css("a[href*='/product/']")
        if not links:
            continue
        href = links[0].attrib.get("href") or ""
        titles = card.css("h4")
        title = clean_str(
            titles[0].get_all_text(strip=True) if titles
            else links[0].get_all_text(strip=True)
        ) or ""
        if not href or href in seen or len(title) < 3:
            continue
        seen.add(href)
        price_block = card.css("h5.price")
        block_text = price_block[0].get_all_text(strip=True) if price_block else card.get_all_text(strip=True)
        amounts = re.findall(r"([\d,]+\.?\d*)", block_text or "")
        price = to_number(amounts[0]) if amounts else None
        if price is None:
            continue
        old_nodes = card.css("h5.old-price, .old-price, del, s")
        compare = to_number(old_nodes[0].get_all_text(strip=True)) if old_nodes else None
        if compare is not None and compare <= price:
            compare = None
        imgs = card.css("img")
        src = (imgs[0].attrib.get("src") or imgs[0].attrib.get("data-src")) if imgs else None
        card_text = card.get_all_text(strip=True)
        stock = False if "Out of Stock" in card_text else True
        hits.append(
            SourcingHit(
                store="pcgarage", store_name="PC Garage",
                name=html_lib.unescape(title[:200]), price=float(price),
                currency=CURRENCY, url=absolute(href, base) or "",
                image=absolute(src, base) if src else None,
                compare_at_price=float(compare) if compare else None,
                in_stock=stock,
                relevance=_relevance(title, query),
            )
        )
        if len(hits) >= limit:
            break
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits


def _egfzco(client, query, limit) -> list[SourcingHit]:
    """Earth Gate Trading (EG FZCO) — server-rendered `/en/search?text=` cards.

    Their header form POSTs `searchtext` and redirects to this GET route. Cards
    are `div.product-box`: `h4` title, `.main-price` ("AED 109.00"), and an
    add-to-cart button that only renders for buyable items.
    """
    base = "https://www.egfzco.com"
    url = f"{base}/en/search?text={_q(query)}"
    try:
        text = _get(client, url).text
    except Exception as exc:  # noqa: BLE001
        log.warning("egfzco search failed (%s)", exc)
        return []
    if "No Items Found" in text:
        return []
    page = parse_html(text, base)
    hits: list[SourcingHit] = []
    for card in page.css("div.product-box"):
        links = card.css(".pro-text-holder a[href]") or card.css("a[href*='/products/']")
        if not links:
            continue
        href = links[0].attrib.get("href") or ""
        title = (
            clean_str(links[0].css("h4::text").get())
            or clean_str(card.css("h4::text").get())
            or ""
        )
        if len(title) < 4:
            continue
        price_text = card.css(".main-price").get() or card.css(".pricetag").get() or ""
        amounts = re.findall(r"([\d,]+\.?\d*)", price_text)
        price = to_number(amounts[0]) if amounts else None
        if price is None:
            continue
        imgs = card.css("img")
        src = (imgs[0].attrib.get("data-src") or imgs[0].attrib.get("src")) if imgs else None
        adders = card.css(".btn-add-to-cart")
        hits.append(
            SourcingHit(
                store="egfzco", store_name="Earth Gate Trading",
                name=html_lib.unescape(title[:200]), price=float(price),
                currency=CURRENCY, url=absolute(href, base) or "",
                image=absolute(src, base) if src else None,
                in_stock=True if adders else None,
                relevance=_relevance(title, query),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _games_store(client, query, limit) -> list[SourcingHit]:
    """Games Store (Ajman) — Odoo eCommerce, `/shop?search=` renders cards.

    Same platform as PC Master but a newer Odoo theme: the grid is a *table*,
    so cards are `td.oe_product`, the title carries a `content` attribute, and
    the price block keeps a machine-readable `[itemprop=price]` next to the
    formatted `.oe_currency_value` (the AED word is hidden behind an SVG).
    """
    base = "https://www.games-store.ae"
    seen: set[str] = set()
    hits: list[SourcingHit] = []
    attempts = [query] + [w for w in re.split(r"[\s,]+", query) if len(w) > 2][:1]
    for attempt in attempts:
        if len(hits) >= limit:
            break
        try:
            text = _get(client, f"{base}/shop?search={_q(attempt)}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("games-store search failed (%s)", exc)
            return []
        page = parse_html(text, base)
        # Scrapling's CSS engine takes one selector at a time; this theme puts
        # each card in a `td`, the older Odoo layouts use a `div`.
        cards = page.css("td.oe_product") + page.css("div.oe_product")
        for card in cards:
            # The image anchor carries the href but no text; the heading anchor
            # ([itemprop=name]) carries the full title in its `content`
            # attribute. Read the title from the heading and the href from
            # whichever anchor exists.
            name_links = card.css("[itemprop='name']") or card.css("h6 a[href]")
            link_nodes = name_links or card.css("a.oe_product_image_link")
            if not link_nodes:
                continue
            href = link_nodes[0].attrib.get("href") or ""
            if "/shop/" not in href or href in seen:
                continue
            title = (
                (clean_str(name_links[0].attrib.get("content"))
                 or clean_str(name_links[0].get_all_text(strip=True)))
                if name_links else None
            ) or ""
            if len(title) < 3:
                continue
            seen.add(href)
            price = to_number(card.css('.product_price [itemprop="price"]::text').get())
            if price is None:
                value = card.css(".product_price .oe_currency_value::text").get()
                price = to_number(value) if value else None
            if price is None:
                continue  # "Request a quote" cards
            imgs = card.css("img[itemprop='image']") or card.css("img")
            src = imgs[0].attrib.get("src") if imgs else None
            old = to_number(card.css(".oe_product_str_old_price::text").get())
            hits.append(
                SourcingHit(
                    store="gamesstore", store_name="Games Store",
                    name=html_lib.unescape(title[:200]), price=float(price),
                    currency=CURRENCY, url=absolute(href, base) or "",
                    image=absolute(src, base) if src else None,
                    compare_at_price=float(old) if old and old > price else None,
                    in_stock=True if card.css(".a-submit") else None,
                    relevance=_relevance(title, query),
                )
            )
            if len(hits) >= limit:
                break
        if hits:
            break
    return hits


def _tradeling(client, query, limit) -> list[SourcingHit]:
    """Tradeling (B2B) — results only exist after the client-side fetch.

    `/ae-en/products/<term>` is server-rendered as a complete-looking shell
    whose grid is empty; the products arrive from api.tradeling.com in the
    browser, and that REST API refuses server-side callers ("Not allowed to
    access"), so the page is rendered in Camoufox and the cards are read
    through their `data-testid` hooks — a testing contract that survives theme
    changes better than the utility-class markup. Prices are wholesale, per
    piece, and often carry a minimum order quantity.
    """
    from .http import CamoufoxSession

    base = "https://www.tradeling.com"
    url = f"{base}/ae-en/products/{urllib.parse.quote(query.strip())}?store=all"
    host = _host_of(url)
    cooldown = _WALLED_HOSTS.get(host)
    if cooldown and cooldown > time.time():
        log.info("%s still walled (cached %.0fs)", host, cooldown - time.time())
        return []
    if not CamoufoxSession.available():
        return []
    try:
        html_text = CamoufoxSession.render(
            url, wait_selector="[data-testid='product-price']", wait_ms=15000,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("tradeling render failed (%s)", exc)
        return []
    if not html_text or looks_walled(html_text):
        log.warning("%s could not be rendered past its wall", host)
        _WALLED_HOSTS[host] = time.time() + _WALL_TTL
        return []

    page = parse_html(html_text, base)
    hits: list[SourcingHit] = []
    seen: set[str] = set()
    # Collect the whole first page, then rank: relevance first, because the
    # marketplace grid mixes accessories in with the parts you searched for.
    for card in page.css("div.product-card")[:limit * 4]:
        names = card.css("[data-testid='product-name']")
        prices = card.css("[data-testid='product-price']")
        links = card.css("[data-testid='product-link'][href]")
        if not names or not prices or not links:
            continue
        title = clean_str(names[0].get_all_text(strip=True)) or ""
        href = links[0].attrib.get("href") or ""
        # "AED 1219.56 /piece" — the unit trails a slash, keep only the amount.
        amount = re.split(r"/", prices[0].get_all_text(strip=True))[0]
        price = to_number(re.sub(r"[^\d.,]", "", amount))
        if not title or not href or price is None or href in seen:
            continue
        seen.add(href)
        unit = clean_str(prices[0].css("[data-testid='product-unit']::text").get())
        card_text = re.sub(r"\s+", " ", card.get_all_text(strip=True))
        stock = False if re.search(r"out of stock|sold out", card_text, re.I) else None
        hits.append(
            SourcingHit(
                store="tradeling", store_name="Tradeling (B2B)",
                name=title, price=float(price), currency=CURRENCY,
                url=absolute(href, base) or "",
                in_stock=stock,
                relevance=_relevance(title, query),
                note=(f"wholesale per {unit.lstrip('/')}" if unit else "wholesale"),
            )
        )
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits[:limit]


_PCBUILDER_CATALOG = "https://www.pcbuilder.ae/shop.php"


def _pcbuilder(client, query, limit) -> list[SourcingHit]:
    """PC Builder UAE — the whole catalogue is one inline JSON array.

    `search.php` filters client-side over `window.pcParts`, which ships a tiny
    placeholder dataset, so searching it is pointless. `shop.php` instead
    embeds the real 700+ item catalogue as `const SHOP_PRODUCTS = [...]`;
    fetch it once and filter locally, exactly like the Crown adapter does.
    Detail pages are `product?id=<id>` and `hasStock` is the only stock flag.
    """
    base = "https://www.pcbuilder.ae"
    try:
        text = _get(client, _PCBUILDER_CATALOG).text
    except Exception as exc:  # noqa: BLE001
        log.warning("pcbuilder catalog failed (%s)", exc)
        return []
    match = re.search(r"const\s+SHOP_PRODUCTS\s*=\s*(\[.*?\]);", text, re.S)
    if not match:
        log.warning("pcbuilder catalog JSON not found")
        return []
    try:
        items = json.loads(match.group(1))
    except ValueError as exc:
        log.warning("pcbuilder catalog JSON unreadable (%s)", exc)
        return []
    if not isinstance(items, list):
        return []
    # The catalogue is stored click-sorted, not relevance-sorted, so collect
    # every token match and rank before slicing.
    hits: list[SourcingHit] = []
    for item in _token_filter(items, query, lambda it: it.get("name"), limit * 4):
        if not isinstance(item, dict):
            continue
        title = clean_str(item.get("name")) or ""
        price = to_number(item.get("price"))
        if not title or price is None:
            continue
        image = clean_str(item.get("image"))
        pid = item.get("id")
        hits.append(
            SourcingHit(
                store="pcbuilder", store_name="PC Builder UAE",
                name=title, price=float(price), currency=CURRENCY,
                url=f"{base}/product?id={pid}" if pid else _PCBUILDER_CATALOG,
                image=absolute(image, f"{base}/") if image else None,
                brand=clean_str(item.get("brand")),
                in_stock=bool(item.get("hasStock")),
                relevance=_relevance(title, query),
                note=clean_str(item.get("catName")) or None,
            )
        )
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits[:limit]


# ------------------------------------------- JS-walled stores (Camoufox live)
# These sites answer servers with bot-walls / JS-only search, so the shared
# Camoufox browser renders the search page and the generic HTML extractor
# runs on the rendered DOM. Tuned per store; failures return [] and the
# caller falls back to the one-click browser deeplink.
_BROWSER_CONFIGS: dict[str, dict[str, Any]] = {
    "uaepc": {
        "base": "https://uaepc.com",
        "search_url": "https://uaepc.com/en/search?q={q}",
        "wait": "main, a[href*='/products/'], a[href*='/product']",
        "links": ("/en/products/", "/fa/products/", "/ar/products/", "/product"),
        "price": r"(?:AED|د\.إ\.?|DHs?)\s*([\d,]+\.?\d*)",
    },
    "noon": {
        "base": "https://www.noon.com",
        "search_url": "https://www.noon.com/uae-en/search/?q={q}",
        "wait": "a[href*='/product/'], [class*='ProductBox']",
        "links": ("/uae-en/product/", "/product/"),
        "price": r"(?:AED|د\.إ\.?)\s*([\d,]+\.?\d*)",
    },
    "gearup": {
        "base": "https://gear-up.me",
        "search_url": "https://gear-up.me/catalogsearch/result/?q={q}",
        "wait": ".product-item, a.product-item-link",
        "links": ("/product", ".html"),
        "price": r"(?:AED|د\.إ\.?)\s*([\d,]+\.?\d*)",
    },
    "geekay": {
        "base": "https://geekay.com",
        "search_url": "https://geekay.com/catalogsearch/result/?q={q}",
        "wait": ".product-item, a.product-item-link",
        "links": ("/product", ".html"),
        "price": r"(?:AED|د\.إ\.?)\s*([\d,]+\.?\d*)",
    },
    "newegg": {
        "base": "https://www.newegg.com",
        "search_url": "https://www.newegg.com/p/pl?d={q}",
        "wait": ".item-cell, .item-title",
        "links": ("/p/", "/Product/"),
        "price": r"\$\s*([\d,]+\.?\d*)",
        "usd": True,
    },
    "hcom": {
        "base": "https://hcom.ae",
        "search_url": "https://hcom.ae/?s={q}&post_type=product",
        "wait": "ul.products li.product, .product",
        "links": ("/product",),
        "price": r"(?:AED|د\.إ\.?)\s*([\d,]+\.?\d*)",
    },
    "innox": {
        "base": "https://store.innoxuae.com",
        "search_url": "https://store.innoxuae.com/index.php?route=product/search&search={q}",
        "wait": ".product-thumb, .product-layout",
        "links": ("route=product/product", "/product/"),
        "price": r"(?:AED|د\.إ\.?)\s*([\d,]+\.?\d*)",
    },
    "gamearena": {
        "base": "https://gamearena.ly",
        "search_url": "https://gamearena.ly/index.php?route=product/search&search={q}",
        "wait": "div.product-layout, h4 a[href]",
        "links": ("/product",),
        "price": r"([\d,]+\.?\d*)\s*LYD",  # LYD-zone, converted on extraction
        "lyd": True,
    },
}


def _browser_available() -> bool:
    """True when a stealth browser binary is actually installed (not just pip).

    Either engine counts: the Patchright Chromium (cheaper, already cached by
    ``scrapling install``) clears plain Cloudflare interstitials, Camoufox is
    needed for the interactive challenges.
    """
    from .http import CamoufoxSession, _chromium_installed

    return _chromium_installed() or CamoufoxSession.available()


# A wall that survived both stealth browsers usually survives the next query
# too, and every retry costs a serialised browser render. Remember the losers
# for a few minutes so the fan-out stays fast; `clear_cache()` drops this too.
_WALL_TTL = 600.0
_WALLED_HOSTS: dict[str, float] = {}


def _host_of(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).netloc.lower()
    except Exception:  # noqa: BLE001
        return url


def _browser_search(
    client: HttpClient, key: str, query: str, limit: int,
    store_name: str | None = None, base: str | None = None,
) -> list[SourcingHit]:
    """Fetch a JS-walled search page through the stealth stack; extract hits.

    Order: the normal ``HttpClient`` fast fetch (which escalates itself to the
    stealth Chromium on a wall) and, when that wall survives, the Camoufox
    render. Whichever page survives ``looks_walled`` is parsed by the generic
    HTML extractor.
    """
    from .http import CamoufoxSession, _chromium_installed

    cfg = _BROWSER_CONFIGS.get(key)
    if cfg is None:
        return []
    # `path_q` stores put the term in the URL path, where `+` is a literal plus
    # rather than a space — percent-encode instead of form-encoding there.
    term = urllib.parse.quote(query.strip()) if cfg.get("path_q") else _q(query)
    url = cfg["search_url"].format(q=term)
    host = _host_of(url)
    cooldown = _WALLED_HOSTS.get(host)
    if cooldown and cooldown > time.time():
        log.info("%s still walled (cached %.0fs)", host, cooldown - time.time())
        return []

    html_text = ""
    # `browser_only` stores answer servers with a *valid but empty* page shell —
    # the grid only exists after their client-side fetch runs — so the fast
    # fetch would look like success while carrying no products.
    if _chromium_installed() and not cfg.get("browser_only"):
        try:
            response = client.get(url)
            if not looks_walled(response.text):
                html_text = response.text
            else:
                log.warning("%s still walled after the chromium render", host)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s stealth-browser fetch failed (%s)", host, exc)
    if not html_text and CamoufoxSession.available():
        try:
            html_text = CamoufoxSession.render(url, wait_selector=cfg.get("wait"))
        except Exception as exc:  # noqa: BLE001
            log.warning("%s camoufox render failed (%s)", host, exc)
    if not html_text or looks_walled(html_text):
        log.warning("%s could not be rendered past its wall", host)
        _WALLED_HOSTS[host] = time.time() + _WALL_TTL
        return []
    hits = _generic_html_search(
        client, base=cfg["base"] if base is None else base,
        store=key, store_name=store_name or key,
        search_url=url, query=query, limit=limit * 2,
        link_substrings=cfg["links"],
        price_pattern=cfg.get("price") or r"AED\s*([\d,]+\.?\d*)",
        html_text=html_text,
    )
    priced = [h for h in hits if h.price is not None]
    if cfg.get("lyd"):
        for hit in priced:
            hit.price, native = _lyd_to_aed_note(hit.price)
            hit.note = native
    if cfg.get("usd"):
        for hit in priced:
            aed = usd_to_aed(hit.price)
            hit.note = f"${hit.price:,.2f}"
            hit.price = aed
            hit.usd = _usd(aed)
    # Re-rank by relevance (rendered grids mix sponsored items first).
    priced.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return priced[:limit]


def looks_walled(html_text: str) -> bool:
    """True when rendered HTML is still a challenge/wall, not results.

    Cloudflare's interstitial says "Just a moment…"; other walls say
    "Are you human" / "Access Denied". Real result pages contain the word
    "product" (catalogues, cards, JSON-LD), so that vetoes false positives.
    """
    lowered = (html_text or "").lower()
    if len(html_text or "") < 3000:
        return True
    if "product" in lowered:
        return False
    return any(
        marker in lowered
        for marker in ("just a moment", "are you human", "access denied",
                       "request blocked", "are you a robot", "captcha",
                       "enable javascript", "verify you are human")
    )


# ------------------------------------------------- catalog stores (LYD zone)

_UAEPC_CATEGORIES = (
    "accessories", "aio", "computer-parts", "laptop-parts", "laptops",
    "mini-case", "monitors", "printers", "projectors", "server-parts",
    "servers", "switches",
)


def _uaepc_live(client, query, limit) -> list[SourcingHit]:
    """UAEPC — server-rendered category listings with USD + AED prices.

    The `/en/search?q=` page is a JS shell, but all 12 `/en/products/<cat>`
    listings render full cards server-side (`NAME | specs | $USD | AED N |
    M units`). Sweep them in parallel and token-filter locally — no browser.
    """
    import concurrent.futures

    base = "https://uaepc.com"

    def one_category(slug: str) -> list[SourcingHit]:
        try:
            text = _get(client, f"{base}/en/products/{slug}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("uaepc category %s failed (%s)", slug, exc)
            return []
        page = parse_html(text, base)
        pattern = re.compile(rf"/en/products/{re.escape(slug)}/.+")
        groups: dict[str, list] = {}
        for anchor in page.css("a[href]"):
            href = anchor.attrib.get("href") or ""
            if pattern.search(href):
                groups.setdefault(href, []).append(anchor)
        out: list[SourcingHit] = []
        for href, anchors in groups.items():
            card = anchors[0].parent
            card_text = card.get_all_text(strip=True) if card is not None else ""
            amounts = re.findall(r"AED\s*([\d,]+\.?\d*)", card_text)
            price = to_number(amounts[0]) if amounts else None
            if price is None:
                continue  # "Request a quote" cards carry no price
            name = ""
            for line in card_text.splitlines():
                line = line.strip()
                if line:
                    name = line
                    break
            if not name:
                name = max(
                    (a.get_all_text(strip=True) for a in anchors), key=len, default="")
            if len(name) < 3:
                continue
            units = re.search(r"(\d+)\s*units", card_text, re.I)
            img_src = None
            if card is not None:
                imgs = card.css("img")
                img_src = imgs[0].attrib.get("src") if imgs else None
            out.append(
                SourcingHit(
                    store="uaepc", store_name="UAEPC Computers",
                    name=html_lib.unescape(name[:200]),
                    price=float(price), currency=CURRENCY,
                    url=absolute(href, base) or "",
                    image=absolute(img_src, base) if img_src else None,
                    in_stock=True,
                    relevance=_relevance(name, query),
                    note=f"{units.group(1)} units" if units else None,
                )
            )
        return out

    hits: list[SourcingHit] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for cat_hits in pool.map(one_category, _UAEPC_CATEGORIES):
            hits.extend(cat_hits)
    seen: dict[str, SourcingHit] = {}
    for hit in hits:
        seen.setdefault(hit.url, hit)
    hits = _token_filter_matches(list(seen.values()), query, limit * 3)
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits[:limit]


def _token_filter_matches(
    hits: list[SourcingHit], query: str, limit: int
) -> list[SourcingHit]:
    """Keep hits whose name contains every query word (len>1), squeezed form."""
    words = [w for w in re.split(r"[\s,/\-]+", query.lower()) if len(w) > 1]
    flat_words = [_squeeze(w) for w in words]
    if not words:
        return hits[:limit]
    return [
        hit for hit in hits
        if all(w in hit.name.lower() or fw in _squeeze(hit.name)
               for w, fw in zip(words, flat_words))
    ][:limit]

def _token_filter(items: list[dict], query: str, get_name, limit: int) -> list[dict]:
    """Keep items whose name contains every query word (len>1).

    Matches on the squeezed form too, so '9800x3d' finds '9800x 3D'.
    """
    words = [w for w in re.split(r"[\s,/\-]+", query.lower()) if len(w) > 1]
    flat_words = [_squeeze(w) for w in words]
    out = [
        it for it in items
        if all(w in ((get_name(it) or "").lower()) or fw in _squeeze(get_name(it))
               for w, fw in zip(words, flat_words))
    ]
    return out[:limit] if words else items[:limit]


def _shopmmi(client, query, limit) -> list[SourcingHit]:
    """Shop MMI — same WooCommerce Store API as Budget Gamer, but USD-native."""
    return _woocommerce_store_api(
        client, "https://shopmmi.com", "shopmmi", "Shop MMI",
        query, limit, to_aed=_usd_shop_to_aed,
    )


def _bestbuy_openbox(client, query, limit) -> list[SourcingHit]:
    """Best Buy US open-box offers via the official API (USD -> AED).

    Not routed through the stealth client (see scraper/bestbuy.py). Without an
    API key it degrades to a deep search link like the walled stores; with a bad
    key it raises so the error shows up in store health instead of looking empty.
    """
    from . import bestbuy

    if not bestbuy.api_key():
        return _deeplink("bestbuy", bestbuy.STORE_NAME,
                         f"https://www.bestbuy.com/site/searchpage.jsp?st={_q(query)}",
                         "add a Best Buy API key (BESTBUY_API_KEY or the Best Buy watcher's Settings)")
    hits: list[SourcingHit] = []
    for o in bestbuy.search_openbox(query, max_skus=50):
        new = o["new_price"] if o["new_price"] and o["new_price"] > o["price"] else None
        new_txt = f" · new ${o['new_price']:,.2f}" if o["new_price"] else ""
        hits.append(SourcingHit(
            store="bestbuy",
            store_name=bestbuy.STORE_NAME,
            name=f"{o['title']} [{o['condition'].title()}]",
            price=usd_to_aed(o["price"]),
            compare_at_price=usd_to_aed(new),
            url=o["url"],
            image=o["image"],
            brand=o["title"].split(" - ", 1)[0] if " - " in o["title"] else None,
            in_stock=True,
            relevance=_relevance(o["title"], query),
            note=f"${o['price']:,.2f} open-box {o['condition']}{new_txt} (US store, USD)",
        ))
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits[:limit]


def _crown_live(client, query, limit) -> list[SourcingHit]:
    """Crown — one call returns the whole public catalogue; filter locally."""
    try:
        items = _get(client, "https://crown.ly/api/store/products").json()
    except Exception as exc:  # noqa: BLE001
        log.warning("crown live failed (%s)", exc)
        return []
    if not isinstance(items, list):
        return []
    hits: list[SourcingHit] = []
    for item in _token_filter(items, query, lambda it: it.get("name"), limit * 2):
        usd = to_number(item.get("priceUsd"))
        cash = to_number(item.get("priceCashLyd"))
        if usd:
            price, native = _usd_shop_to_aed(float(usd), "USD")
        else:
            price, native = _lyd_to_aed_note(cash)
        quantity = to_number(item.get("quantity"))
        images = item.get("images") or []
        hits.append(
            SourcingHit(
                store="crown", store_name="Crown Electronics",
                name=clean_str(item.get("name")) or "",
                price=price, currency=CURRENCY,
                url=f"https://crown.ly/product/{item.get('id')}",
                image=images[0] if images else None,
                brand=clean_str(item.get("brand")),
                in_stock=(float(quantity) > 0) if quantity is not None else None,
                relevance=_relevance(clean_str(item.get("name")), query),
                note=native,
            )
        )
        if len(hits) >= limit:
            break
    return hits


MICROTECH_HOME = "https://www.microtechstore.ly"
_MICROTECH_TTL = 120.0
_microtech_cache: dict[str, Any] = {"at": 0.0, "items": None}
_microtech_lock = threading.Lock()


def microtech_catalog(client: HttpClient) -> list[dict[str, Any]]:
    """Microtech (Next.js + Supabase): `/store` ships the whole
    catalogue as a `"products": [...]` array inside the RSC flight payload.
    Cached briefly so a tracker run fetches it once, not once per model."""
    with _microtech_lock:
        if _microtech_cache["items"] is not None and time.time() - _microtech_cache["at"] < _MICROTECH_TTL:
            return _microtech_cache["items"]
        flight = _rsc_flight(_get(client, f"{MICROTECH_HOME}/store").text)
        start = flight.find('"products":[')
        if start < 0:
            raise ValueError("no product array in the /store payload")
        items, _ = json.JSONDecoder().raw_decode(flight, start + len('"products":'))
        _microtech_cache.update(at=time.time(), items=items)
        return items


def _microtech(client, query, limit) -> list[SourcingHit]:
    try:
        items = microtech_catalog(client)
    except Exception as exc:  # noqa: BLE001
        log.warning("microtech catalogue failed (%s)", exc)
        return []
    hits: list[SourcingHit] = []
    for item in _token_filter(items, query, lambda it: it.get("name"), limit):
        usd = to_number(item.get("price_usd"))
        if usd:
            price, native = _usd_shop_to_aed(float(usd), "USD")
            native = f"{float(item['price']):,.0f} LYD" if to_number(item.get("price")) else native
        else:
            price, native = _lyd_to_aed_note(to_number(item.get("price")))
        was = to_number(item.get("original_price_usd"))
        stock = to_number(item.get("stock"))
        hits.append(SourcingHit(
            store="microtech", store_name="Microtech",
            name=clean_str(item.get("name")) or "",
            price=price, currency=CURRENCY,
            compare_at_price=usd_to_aed(was) if was else None,
            url=f"{MICROTECH_HOME}/product/{item.get('slug')}",
            image=item.get("image_url"),
            brand=clean_str((item.get("brand") or {}).get("name") if isinstance(item.get("brand"), dict) else item.get("brand")),
            in_stock=True if item.get("unlimited_stock") else (float(stock) > 0 if stock is not None else None),
            relevance=_relevance(clean_str(item.get("name")), query),
            note=native,
        ))
    return hits


def _pcmaster_live(client, query, limit) -> list[SourcingHit]:
    """PC Master (Odoo) — /shop?search= renders a filtered listing server-side.

    The site's own search ignores model numbers, so multi-word queries fall
    back to single tokens; the archived catalogue then fills any gaps.
    """
    base = "https://pcmaster.ly"

    hits: list[SourcingHit] = []
    seen: set[str] = set()
    attempts = [query] + [w for w in re.split(r"[\s,]+", query) if len(w) > 2][:2]
    for attempt in attempts:
        try:
            text = _get(client, f"{base}/shop?search={_q(attempt)}").text
        except Exception as exc:  # noqa: BLE001
            log.warning("pcmaster live failed (%s)", exc)
            break
        page = parse_html(text, base)
        for card in page.css("div.oe_product"):
            links = card.css("a.oe_product_image_link")
            if not links:
                links = card.css("a[href*='/shop/']")
            if not links:
                continue
            href = links[0].attrib.get("href") or ""
            if "/shop/" not in href or href in seen:
                continue
            title = links[0].attrib.get("title") or ""
            imgs = links[0].css("img")
            if not title and imgs:
                title = imgs[0].attrib.get("alt") or ""
            if len(title) < 3:
                continue
            seen.add(href)
            # Odoo themes move the amount between releases: the current markup
            # is .product_price > .oe_currency_value with the currency symbol
            # as a sibling, older ones used .oe_price / .o_shop_price.
            price_text = ""
            for selector in (".oe_currency_value", ".oe_price", ".o_shop_price", ".product_price"):
                nodes = card.css(f"{selector}::text")
                value = nodes.get() if nodes else None
                if value:
                    price_text = value
                    break
            if not price_text:
                price_text = card.css(".product_price").get()
            price_lyd = to_number(price_text) if price_text else None
            if price_lyd is None:
                # Last resort: the amount + "د.ل" appear in the card text.
                amounts = re.findall(r"([\d,]+\.?\d*)\s*د\.ل", card.get_all_text(strip=True))
                price_lyd = to_number(amounts[0]) if amounts else None
            price, native = _lyd_to_aed_note(price_lyd)
            src = (imgs[0].attrib.get("src") or "") if imgs else ""
            hits.append(
                SourcingHit(
                    store="pcmaster", store_name="PC Master",
                    name=html_lib.unescape(title.strip()),
                    price=price, currency=CURRENCY,
                    url=absolute(href, base) or "",
                    image=absolute(src, base) if src.startswith("/") else (src or None),
                    in_stock=None,  # Odoo lists publish availability only on the detail page
                    relevance=_relevance(title, query),
                    note=native,
                )
            )
            if len(hits) >= limit:
                break
        # Keep widening only while nothing priced came back: an unpriced first
        # page just means the live theme moved the price markup again.
        if any(h.price is not None for h in hits):
            break
    # Gap-fill from the archived catalogue (Fetch buttons keep it fresh).
    # Only priced live hits consume the budget — a card the live theme hid the
    # price for still needs one from the snapshot.
    priced_live = sum(1 for h in hits if h.price is not None)
    hits += _snapshot_fill("out/pcmaster_products.json", "pcmaster", "PC Master",
                           query, seen, limit - priced_live)
    return hits[:limit]


def _gamearena_live(client, query, limit) -> list[SourcingHit]:
    """Game Arena (OpenCart, LYD zone) — live `route=product/search` results.

    Cloudflare answers plain requests with a "Just a moment" interstitial, so
    the fetch escalates to the stealth browser automatically; once the real
    search page is through, the cards are fully server-rendered and parse as
    plain Scrapling CSS. Prices are LYD (`3,200.000LYD`) and get converted.
    """
    base = "https://gamearena.ly"
    search_url = f"{base}/index.php?route=product/search&search={_q(query)}"
    try:
        text = _get(client, search_url).text
    except Exception as exc:  # noqa: BLE001
        log.warning("gamearena live failed (%s)", exc)
        return []
    if looks_walled(text):
        log.warning("gamearena search still shows a bot-wall")
        return []

    page = parse_html(text, base)
    hits: list[SourcingHit] = []
    seen: set[str] = set()
    for card in page.css("div.product-layout"):
        anchors = card.css("h4 a[href]") or card.css(".image a[href]")
        if not anchors:
            continue
        href = anchors[0].attrib.get("href") or ""
        if not href or href in seen:
            continue
        title = anchors[0].get_all_text(strip=True)
        imgs = card.css("img")
        if len(title) < 3 and imgs:
            title = (imgs[0].attrib.get("title") or imgs[0].attrib.get("alt") or "").strip()
        if len(title) < 3:
            continue
        seen.add(href)
        # Search results print a bare `3,200.000LYD` next to an "Ex Tax" copy of
        # the same figure; the homepage cards wrap it in .price-new/.price-old.
        # Only a .price-old sibling is a genuine compare-at price.
        price_node = card.css("p.price")
        price_text = price_node[0].get_all_text(strip=True) if price_node else ""
        price_text = re.split(r"Ex\s*Tax", price_text, flags=re.I)[0]
        amounts = re.findall(r"([\d,]+\.?\d*)\s*LYD", price_text, re.I)
        price_lyd = to_number(amounts[0]) if amounts else None
        price, native = _lyd_to_aed_note(price_lyd)
        old_nodes = card.css(".price-old")
        compare_lyd = to_number(old_nodes[0].get_all_text(strip=True)) if old_nodes else None
        if compare_lyd is not None and compare_lyd <= (price_lyd or 0):
            compare_lyd = None
        src = ""
        if imgs:
            src = imgs[0].attrib.get("data-src") or imgs[0].attrib.get("src") or ""
        # OpenCart only renders the cart button for buyable (in-stock) items.
        stock = None
        for button in card.css("button[onclick*='cart.add']"):
            if "disabled" not in (button.attrib.get("class") or ""):
                stock = True
                break
        hits.append(
            SourcingHit(
                store="gamearena", store_name="Game Arena",
                name=html_lib.unescape(title),
                price=price, currency=CURRENCY,
                compare_at_price=lyd_to_aed(compare_lyd) if compare_lyd else None,
                url=absolute(href, base) or "",
                image=absolute(src, base) if src else None,
                in_stock=stock,
                relevance=_relevance(title, query),
                note=native,
            )
        )
        if len(hits) >= limit:
            break
    hits.sort(key=lambda h: (-h.relevance, h.price or float("inf")))
    return hits


def _snapshot_fill(filename: str, store: str, store_name: str,
                   query: str, seen_urls: set[str], limit: int) -> list[SourcingHit]:
    """Token-matching items from an archived snapshot, excluding seen URLs."""
    from pathlib import Path as _Path

    if limit <= 0:
        return []
    snapshot = _Path(__file__).resolve().parent.parent / filename
    if not snapshot.exists():
        return []
    try:
        items = json.loads(snapshot.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(items, list):
        return []
    hits: list[SourcingHit] = []
    for item in _token_filter(items, query, lambda it: it.get("name"), limit * 2):
        if not isinstance(item, dict):
            continue
        url = item.get("url") or ""
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        price_lyd = to_number(item.get("price"))
        price, native = _lyd_to_aed_note(price_lyd)
        images = item.get("images") or []
        hits.append(
            SourcingHit(
                store=store, store_name=store_name,
                name=clean_str(item.get("name")) or "",
                price=price, currency=CURRENCY,
                url=url, image=images[0] if images else None,
                brand=clean_str(item.get("brand")),
                in_stock=item.get("in_stock"),
                relevance=_relevance(clean_str(item.get("name")), query),
                note=((native + " · " if native else "") + "catalog price — verify live"),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def _gamearena_snapshot(query: str, limit: int) -> list[SourcingHit]:
    """GameArena — Cloudflare-blocked live, so search the archived snapshot."""
    from pathlib import Path as _Path

    for candidate in (
        _Path(__file__).resolve().parent.parent / "out" / "gamearena_products.json",
        _Path(__file__).resolve().parent.parent / "data" / "gamearena.csv",
    ):
        if candidate.exists():
            snapshot = candidate
            break
    else:
        return []
    try:
        if snapshot.suffix == ".json":
            items = json.loads(snapshot.read_text(encoding="utf-8"))
        else:
            import csv as _csv
            items = list(_csv.DictReader(snapshot.read_text(encoding="utf-8").splitlines()))
    except (ValueError, OSError) as exc:
        log.warning("gamearena snapshot unreadable (%s)", exc)
        return []
    if not isinstance(items, list):
        return []
    hits: list[SourcingHit] = []
    for item in _token_filter(items, query, lambda it: it.get("name"), limit):
        if not isinstance(item, dict):
            continue
        price_lyd = to_number(item.get("price"))
        price, native = _lyd_to_aed_note(price_lyd)
        images = item.get("images") or []
        image = images[0] if isinstance(images, list) and images else item.get("image")
        hits.append(
            SourcingHit(
                store="gamearena", store_name="Game Arena",
                name=clean_str(item.get("name")) or "",
                price=price, currency=CURRENCY,
                url=item.get("url") or "https://gamearena.ly/",
                image=image or None,
                brand=clean_str(item.get("brand")),
                in_stock=item.get("in_stock"),
                relevance=_relevance(clean_str(item.get("name")), query),
                note=((native + " · " if native else "") + "catalog snapshot — verify live"),
            )
        )
    return hits


def _deeplink(store: str, store_name: str, url: str, note: str) -> list[SourcingHit]:
    return [SourcingHit(store=store, store_name=store_name, url=url, note=note)]


def _search_page(entry: dict[str, Any], query: str) -> str:
    """The store's own search URL for ``query`` (also used as the fallback link).

    Stores that keep the term in the URL *path* (Tradeling) get it
    percent-encoded; everywhere else `+` correctly means "space" in a query
    string.
    """
    term = urllib.parse.quote(query.strip()) if entry.get("path_q") else _q(query)
    return entry["search_page"].format(q=term)


# ------------------------------------------------------------------ registry

# kind -> adapter builder. "link" stores are bot-walled: we return a deep
# search link so the user opens results in their own browser instead.
STORE_DEFS: list[dict[str, Any]] = [
    {"key": "gccgamingpc", "name": "GCC Gaming PC",
     "home": "https://gccgamingpc.com",
     "search_page": "https://gccgamingpc.com/en/search?q={q}",
     "kind": "gccgamingpc"},
    {"key": "vektra", "name": "Vektra PC",
     "home": "https://www.vektrapc.com",
     "search_page": "https://www.vektrapc.com/search?q={q}",
     "kind": "shopify", "base": "https://www.vektrapc.com"},
    {"key": "gccgamers", "name": "GCC Gamers",
     "home": "https://gccgamers.com",
     "search_page": "https://gccgamers.com/ae/search?q={q}",
     "kind": "gccgamers"},
    {"key": "budgetgamer", "name": "Budget Gamer UAE",
     "home": "https://budgetgamer.ae",
     "search_page": "https://budgetgamer.ae/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://budgetgamer.ae"},
    {"key": "anigma", "name": "Anigma",
     "home": "https://www.anigma.com",
     "search_page": "https://www.anigma.com/search?q={q}",
     "kind": "shopify", "base": "https://www.anigma.com"},
    {"key": "amazon_ae", "name": "Amazon UAE",
     "home": "https://www.amazon.ae",
     "search_page": "https://www.amazon.ae/s?k={q}",
     "kind": "amazon"},
    {"key": "noon", "name": "Noon UAE",
     "home": "https://www.noon.com/uae-en",
     "search_page": "https://www.noon.com/uae-en/search/?q={q}",
     "kind": "link", "note": "stealth-browser live search; browser link if the wall holds"},
    {"key": "gearup", "name": "Gear-Up",
     "home": "https://gear-up.me",
     "search_page": "https://gear-up.me/catalogsearch/result/?q={q}",
     "kind": "link", "note": "stealth-browser live search; browser link if the wall holds"},
    {"key": "microless", "name": "Microless UAE",
     "home": "https://uae.microless.com",
     "search_page": "https://uae.microless.com/search/?query={q}",
     "kind": "microless"},
    {"key": "arabgamers", "name": "ArabGamers",
     "home": "https://arabgamers.ae",
     "search_page": "https://arabgamers.ae/search?q={q}",
     "kind": "shopify", "base": "https://arabgamers.ae"},
    {"key": "hcom", "name": "HCOM Group",
     "home": "https://hcom.ae",
     "search_page": "https://hcom.ae/?s={q}&post_type=product",
     "kind": "link", "note": "stealth-browser live search; browser link if the wall holds"},
    {"key": "uaepc", "name": "UAEPC Computers",
     "home": "https://uaepc.com",
     "search_page": "https://uaepc.com/en/search?q={q}",
     "kind": "uaepc"},
    {"key": "innox", "name": "INNOX Technologies",
     "home": "https://store.innoxuae.com",
     "search_page": "https://store.innoxuae.com/search.php?search={q}",
     "kind": "innox"},
    {"key": "alershad", "name": "Al Ershad Infotech",
     "home": "https://www.alershadonline.com",
     "search_page": "https://www.alershadonline.com/search?q={q}",
     "kind": "shopify", "base": "https://www.alershadonline.com"},
    {"key": "geekay", "name": "Geekay",
     "home": "https://geekay.com",
     "search_page": "https://geekay.com/catalogsearch/result/?q={q}",
     "kind": "link", "note": "stealth-browser live search; browser link if the wall holds"},
    {"key": "newegg", "name": "Newegg",
     "home": "https://www.newegg.com",
     "search_page": "https://www.newegg.com/p/pl?d={q}",
     "kind": "link", "note": "stealth-browser live search; browser link if the wall holds (US store, USD prices)"},
    {"key": "walmart", "name": "Walmart (US)",
     "home": "https://www.walmart.com",
     "search_page": "https://www.walmart.com/search?q={q}",
     "kind": "link", "note": "bot-protected (CAPTCHA), no public API — open in browser (US store, USD)"},
    {"key": "target", "name": "Target (US)",
     "home": "https://www.target.com",
     "search_page": "https://www.target.com/s?searchTerm={q}",
     "kind": "link", "note": "no public search API — open in browser (US store, USD)"},
    {"key": "centralcomputer", "name": "Central Computers (US)",
     "home": "https://www.centralcomputer.com",
     "search_page": "https://www.centralcomputer.com/catalogsearch/result/?q={q}",
     "kind": "link", "note": "Cloudflare-protected, no public API — open in browser (US store, USD)"},
    {"key": "pcpartpicker", "name": "PCPartPicker (US lowest price)",
     "home": "https://pcpartpicker.com",
     "search_page": "https://pcpartpicker.com/search/?q={q}",
     "kind": "link", "note": "lowest US retailer price per part; no public API — open in browser"},
    {"key": "bestbuy", "name": "Best Buy US · Open-Box",
     "home": "https://www.bestbuy.com",
     "search_page": "https://www.bestbuy.com/site/searchpage.jsp?st={q}",
     "kind": "bestbuy",
     "note": "official Best Buy API, open-box offers only (US store, USD → AED); needs an API key"},
    {"key": "shopmmi", "name": "Shop MMI (LYD zone)",
     "home": "https://shopmmi.com/shop-mmi/",
     "search_page": "https://shopmmi.com/?s={q}&post_type=product",
     "kind": "shopmmi"},
    {"key": "crown", "name": "Crown Electronics (LYD zone)",
     "home": "https://crown.ly/store",
     "search_page": "https://crown.ly/store?search={q}",
     "kind": "crown"},
    {"key": "microtech", "name": "Microtech (LYD zone)",
     "home": "https://www.microtechstore.ly/store",
     "search_page": "https://www.microtechstore.ly/store",
     "kind": "microtech", "note": "whole catalogue read from /store, filtered locally (LYD → USD → AED)"},
    {"key": "pcmaster", "name": "PC Master (LYD zone)",
     "home": "https://pcmaster.ly/shop",
     "search_page": "https://pcmaster.ly/shop?search={q}",
     "kind": "pcmaster"},
    {"key": "gamearena", "name": "Game Arena (LYD zone)",
     "home": "https://gamearena.ly/",
     "search_page": "https://gamearena.ly/index.php?route=product/search&search={q}",
     "kind": "gamearena", "note": "live OpenCart search behind Cloudflare, backed by the archived catalog snapshot"},
    # ---- second wave: UAE storefronts added for wider coverage ----------
    {"key": "pcbuilder", "name": "PC Builder UAE",
     "home": "https://www.pcbuilder.ae",
     "search_page": "https://www.pcbuilder.ae/search.php?q={q}",
     "kind": "pcbuilder", "note": "search.php filters a placeholder dataset in JS; the real catalogue is read from shop.php"},
    {"key": "alphacomputers", "name": "Alpha Computers",
     "home": "https://alphacomputers.ae",
     "search_page": "https://alphacomputers.ae/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://alphacomputers.ae",
     "note": "a few of their product slugs are stale (one CPU links to a motherboard page) — the name and price are theirs"},
    {"key": "overclockers", "name": "Overclockers UAE",
     "home": "https://overclockers.ae",
     "search_page": "https://overclockers.ae/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://overclockers.ae"},
    {"key": "hextechcomputer", "name": "Hextech Computer",
     "home": "https://hextechcomputer.ae",
     "search_page": "https://hextechcomputer.ae/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://hextechcomputer.ae"},
    {"key": "evertech", "name": "Evertech Computers",
     "home": "https://evertechcomputers.com",
     "search_page": "https://evertechcomputers.com/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://evertechcomputers.com"},
    {"key": "mygamingshub", "name": "My Gaming Hub",
     "home": "https://mygamingshub.ae",
     "search_page": "https://mygamingshub.ae/?s={q}&post_type=product",
     "kind": "woocommerce", "base": "https://mygamingshub.ae"},
    {"key": "computronic", "name": "Computronic UAE",
     "home": "https://www.computronicuae.com",
     "search_page": "https://www.computronicuae.com/search?q={q}",
     "kind": "shopify", "base": "https://www.computronicuae.com"},
    {"key": "blumenit", "name": "Blumen IT",
     "home": "https://blumenit.com",
     "search_page": "https://blumenit.com/search?search={q}",
     "kind": "blumenit"},
    {"key": "pcgarage", "name": "PC Garage",
     "home": "https://www.pcgarage.me",
     "search_page": "https://www.pcgarage.me/products?search={q}",
     "kind": "pcgarage", "note": "AMD-focused stock — NVIDIA queries legitimately return nothing"},
    {"key": "egfzco", "name": "Earth Gate Trading",
     "home": "https://www.egfzco.com",
     "search_page": "https://www.egfzco.com/en/search?text={q}",
     "kind": "egfzco"},
    {"key": "gamesstore", "name": "Games Store",
     "home": "https://www.games-store.ae",
     "search_page": "https://www.games-store.ae/shop?search={q}",
     "kind": "gamesstore"},
    {"key": "tradeling", "name": "Tradeling (B2B)",
     "home": "https://www.tradeling.com/ae-en",
     "search_page": "https://www.tradeling.com/ae-en/products/{q}",
     "kind": "tradeling", "path_q": True,
     "note": "wholesale prices per piece, minimum order quantities; stealth-browser live search"},
    {"key": "gegroup", "name": "Gegroup",
     "home": "https://gegroup.ae",
     "search_page": "https://gegroup.ae/?s={q}&post_type=product",
     "kind": "link", "note": "Sucuri JS wall plus JS-only product grid — open in browser"},
    {"key": "dofort", "name": "DOFORT Global",
     "home": "https://dofortglobal.com",
     "search_page": "https://dofortglobal.com/",
     "kind": "link", "note": "site answers every page with HTTP 503 — open in browser"},
]

STORES = {entry["key"]: entry for entry in STORE_DEFS}


def _run_adapter(entry: dict[str, Any], client: HttpClient, query: str, limit: int) -> list[SourcingHit]:
    kind = entry["kind"]
    if kind == "link":
        # JS-walled stores: render the search page in Camoufox first so they
        # return live priced hits; the deeplink stays as the fallback.
        if _browser_available() and entry["key"] in _BROWSER_CONFIGS:
            hits = _browser_search(client, entry["key"], query, limit,
                                   store_name=entry["name"])
            if hits:
                return hits
        return _deeplink(entry["key"], entry["name"],
                         _search_page(entry, query),
                         entry.get("note") or "open in browser")
    if kind == "shopify":
        return _shopify_suggest(client, entry["base"], entry["key"], entry["name"], query, limit)
    if kind == "woocommerce":
        return _woocommerce_store_api(client, entry["base"], entry["key"], entry["name"], query, limit)
    if kind == "gccgamingpc":
        return _gccgamingpc(client, query, limit)
    if kind == "gccgamers":
        return _gccgamers(client, query, limit)
    if kind == "amazon":
        return _amazon_ae(client, query, limit)
    if kind == "microless":
        return _microless(client, query, limit)
    if kind == "innox":
        return _innox(client, query, limit)
    if kind == "blumenit":
        return _blumenit(client, query, limit)
    if kind == "pcgarage":
        return _pcgarage(client, query, limit)
    if kind == "egfzco":
        return _egfzco(client, query, limit)
    if kind == "gamesstore":
        return _games_store(client, query, limit)
    if kind == "pcbuilder":
        return _pcbuilder(client, query, limit)
    if kind == "tradeling":
        hits = _tradeling(client, query, limit)
        if hits:
            return hits
        return _deeplink(entry["key"], entry["name"],
                         _search_page(entry, query),
                         entry.get("note") or "open in browser")
    if kind == "uaepc":
        hits = _uaepc_live(client, query, limit)
        if hits:
            return hits
        if _browser_available():
            hits = _browser_search(client, "uaepc", query, limit,
                                   store_name=entry["name"])
            if hits:
                return hits
        return _deeplink(entry["key"], entry["name"],
                         _search_page(entry, query),
                         "no matching listings — open in browser")
    if kind == "bestbuy":
        return _bestbuy_openbox(client, query, limit)
    if kind == "shopmmi":
        return _shopmmi(client, query, limit)
    if kind == "crown":
        return _crown_live(client, query, limit)
    if kind == "pcmaster":
        return _pcmaster_live(client, query, limit)
    if kind == "microtech":
        return _microtech(client, query, limit)
    if kind == "gamearena":
        # Live OpenCart search first (the stealth browser clears the Cloudflare
        # interstitial); the snapshot is the safety net when the wall holds.
        hits = _gamearena_live(client, query, limit)
        if hits:
            return hits
        if _browser_available():
            hits = _browser_search(client, "gamearena", query, limit,
                                   store_name=entry["name"])
            if [h for h in hits if h.price is not None]:
                return hits
        return _gamearena_snapshot(query, limit)
    return []


# ------------------------------------------------------------------ public API

_CACHE: dict[tuple[str, str, int], tuple[float, dict]] = {}
_CACHE_TTL = 300.0


def search_all(
    query: str,
    stores: list[str] | None = None,
    per_store: int = 8,
    client: HttpClient | None = None,
    max_workers: int = 8,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Fan-out live search across the UAE stores. Returns ranked hits + verdict."""
    query = (query or "").strip()
    if not query:
        return {"query": "", "hits": [], "verdict": {"lines": ["empty query"]}, "stores": {}}
    wanted = [s for s in (stores or list(STORES)) if s in STORES] or list(STORES)
    cache_key = (query.lower(), ",".join(sorted(wanted)), per_store)
    if use_cache and cache_key in _CACHE:
        stamped, payload = _CACHE[cache_key]
        if time.time() - stamped < _CACHE_TTL:
            return {**payload, "cached": True}

    own_client = client or HttpClient(min_interval=0.2, timeout=18, retries=2)
    per_store_hits: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}

    def work(key: str) -> tuple[str, list[dict], str]:
        try:
            hits = _run_adapter(STORES[key], own_client, query, per_store)
            dicts = []
            for hit in hits:
                data = hit.to_dict()
                data["usd"] = _usd(data.get("price"))
                dicts.append(data)
            return key, dicts, ""
        except Exception as exc:  # noqa: BLE001 - one store must not kill the run
            log.warning("sourcing %s failed: %s", key, exc)
            return key, [], str(exc)[:160]

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for key, hits, error in pool.map(work, wanted):
            per_store_hits[key] = hits
            if error:
                errors[key] = error

    priced = [h for hits in per_store_hits.values() for h in hits if h.get("price")]
    priced.sort(key=lambda h: (-h.get("relevance", 0), h["price"] or float("inf")))
    unpriced = [h for hits in per_store_hits.values() for h in hits if not h.get("price")]
    ranked = (priced + unpriced)[:60]

    verdict = _verdict(query, ranked, per_store_hits)
    payload = {
        "query": query,
        "currency": CURRENCY,
        "usd_rate": AED_TO_USD,
        "hits": ranked,
        "verdict": verdict,
        "stores": {
            key: {
                "name": STORES[key]["name"],
                "home": STORES[key]["home"],
                "search_page": _search_page(STORES[key], query),
                "hits": len(per_store_hits.get(key, [])),
                "priced": sum(1 for h in per_store_hits.get(key, []) if h.get("price")),
                "error": errors.get(key),
            }
            for key in wanted
        },
        "searched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cached": False,
    }
    if use_cache:
        _CACHE[cache_key] = (time.time(), payload)
    return payload


def _verdict(query: str, ranked: list[dict], per_store: dict[str, list[dict]]) -> dict[str, Any]:
    # Only genuine matches (half the query words or better) can win "cheapest".
    relevant = [h for h in ranked if h.get("price") and (h.get("relevance") or 0) >= 0.5]
    exact = [h for h in relevant if (h.get("relevance") or 0) >= 1.0]
    priced = [h for h in ranked if h.get("price")]
    pool_source = exact or relevant
    in_stock = [h for h in pool_source if h.get("in_stock") is True]
    pool = in_stock or pool_source
    lines: list[str] = []
    cheapest: dict | None = None
    spread_pct: float | None = None
    if not pool:
        if priced:
            lines.append(f'no exact match for "{query}" — closest priced listings shown below')
        else:
            lines.append(f'no live prices found for "{query}" — try the browser links below')
    else:
        cheapest = min(pool_source, key=lambda h: h["price"])
        dearest = max(pool_source, key=lambda h: h["price"])
        lines.append(f"Cheapest: {cheapest['store_name']} at {_both(cheapest['price'])} — {cheapest['name'][:80]}")
        if in_stock:
            stock_best = min(in_stock, key=lambda h: h["price"])
            if stock_best != cheapest:
                lines.append(f"Cheapest confirmed in stock: {stock_best['store_name']} at {_both(stock_best['price'])} — {stock_best['name'][:80]}")
        if dearest["price"] and cheapest["price"] and dearest["price"] != cheapest["price"]:
            spread_pct = round((dearest["price"] - cheapest["price"]) / cheapest["price"] * 100, 1)
            lines.append(f"the dearest listing costs {spread_pct}% more than the cheapest")
        stock_names = sorted({h["store_name"] for h in in_stock})
        if stock_names:
            lines.append("in stock at " + ", ".join(stock_names[:6]))
        coverage = sum(1 for hits in per_store.values() if any(h.get("price") for h in hits))
        lines.append(f"live prices from {coverage}/{len(per_store)} stores")
        for hit in pool_source[:3]:
            discount = _discount(hit.get("price"), hit.get("compare_at_price"))
            if discount:
                lines.append(f"deal: {hit['store_name']} {discount}% off — {hit['name'][:60]}")
                break
    return {
        "cheapest": cheapest,
        "spread_pct": spread_pct,
        "priced_hits": len(priced),
        "relevant_hits": len(relevant),
        "exact_hits": len(exact),
        "lines": lines,
    }


def clear_cache() -> None:
    _CACHE.clear()
    _WALLED_HOSTS.clear()
