"""pcmaster.ly — Odoo eCommerce (no public JSON API).

Product URLs come from sitemap.xml; each product page ships schema.org
JSON-LD (Product + BreadcrumbList) plus Odoo-specific markup.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
from typing import Any

from .http import HttpClient, parse_html
from .models import Product
from .util import absolute, clean_str, extract_specs, html_to_text, to_number, unique

log = logging.getLogger("pcmaster")

BASE = "https://pcmaster.ly"
STORE_NAME = "PC Master"
SITEMAP = f"{BASE}/sitemap.xml"
PRODUCT_URL_RE = re.compile(r"^https?://pcmaster\.ly/shop/([a-z0-9][a-z0-9\-]*-(\d+))/?$")
PRODUCT_HREF_RE = re.compile(r'href="(/shop/[a-z0-9][a-z0-9\-]*-\d+)/?[^"]*"')
CATEGORY_RE = re.compile(r'href="(/shop/category/[^"#?]+)')
PLACEHOLDER_RE = re.compile(r"وصف تفصيلي منسق[^<]*", re.I)


def _sitemap_urls(client: HttpClient) -> list[str]:
    urls: list[str] = []
    for loc in re.findall(r"<loc>(.*?)</loc>", client.get(SITEMAP).text, re.S):
        loc = loc.strip()
        if loc not in urls:
            urls.append(loc)
    return urls


def _crawl_listing(client: HttpClient, max_pages: int = 60) -> tuple[list[str], dict[str, str]]:
    """Walk /shop pagination so products missing from the sitemap are captured."""
    product_urls: list[str] = []
    categories: dict[str, str] = {}
    seen_pages: set[str] = set()
    for page in range(1, max_pages + 1):
        page_url = f"{BASE}/shop" if page == 1 else f"{BASE}/shop/page/{page}"
        if page_url in seen_pages:
            break
        seen_pages.add(page_url)
        try:
            html = client.get(page_url).text
        except Exception as exc:  # noqa: BLE001
            log.warning("pcmaster: listing page %s failed (%s)", page, exc)
            break
        new_urls = [BASE + href for href in PRODUCT_HREF_RE.findall(html)]
        if not new_urls:
            break
        for url in new_urls:
            if url not in product_urls:
                product_urls.append(url)
        for href in CATEGORY_RE.findall(html):
            name = clean_str(href.rsplit("/", 1)[-1]) or href
            categories[name] = BASE + href
        log.info("pcmaster: listing page %s -> %s products so far", page, len(product_urls))
        if f"/shop/page/{page + 1}" not in html and f'page/{page + 1}' not in html:
            break
    return product_urls, categories


def _jsonld(html: str) -> list[Any]:
    blocks: list[Any] = []
    for raw in re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.S | re.I,
    ):
        raw = raw.strip()
        for candidate in (raw, raw.replace(",\n]", "\n]")):
            try:
                blocks.append(json.loads(candidate))
                break
            except ValueError:
                try:
                    blocks.append(json.loads(candidate.replace("'", '"')))
                    break
                except ValueError:
                    continue
    return blocks


def _flatten(blocks: list[Any]) -> list[dict]:
    flat: list[dict] = []
    for block in blocks:
        items = block if isinstance(block, list) else [block]
        flat += [i for i in items if isinstance(i, dict)]
    return flat


def _fetch_one(client: HttpClient, url: str) -> Product | None:
    try:
        html = client.get(url).text
    except Exception as exc:  # noqa: BLE001
        log.warning("pcmaster: %s failed (%s)", url, exc)
        return None

    blocks = _flatten(_jsonld(html))
    product_ld = next((b for b in blocks if b.get("@type") == "Product"), {})
    crumbs = next((b for b in blocks if b.get("@type") == "BreadcrumbList"), {})
    offer = product_ld.get("offers") or {}
    if isinstance(offer, list):
        offer = offer[0] if offer else {}

    slug_id = PRODUCT_URL_RE.match(url)
    pid = slug_id.group(2) if slug_id else url.rstrip("/").split("-")[-1]
    name = clean_str(product_ld.get("name")) or clean_str(
        re.search(r'<meta property="og:title" content="([^"]+)"', html)
    )

    images = [
        absolute(img, BASE)
        for img in re.findall(r"/web/image/product\.(?:product|template)/\d+/image_1024[^\"'\\s]*", html)
    ]
    primary = product_ld.get("image")
    for img in primary if isinstance(primary, list) else [primary]:
        if img:
            images.insert(0, absolute(str(img).replace("image_1920", "image_1024"), BASE))

    category = None
    category_url = None
    for crumb in crumbs.get("itemListElement") or []:
        item = crumb.get("item") or {}
        href = item if isinstance(item, str) else str(item.get("@id") or "")
        if "/shop/category/" in href:
            category = clean_str(crumb.get("name"))
            category_url = href

    availability = str(offer.get("availability") or "")
    in_stock = None
    if availability:
        in_stock = "instock" in availability.lower()

    description_html = None
    spec_tags: list[str] = []
    brand = None
    # Scrapling Selector replaces BeautifulSoup throughout.
    page = parse_html(html, url)

    # Odoo renders a rich "pcm-pdesc" block (highlight tags + prose).
    pdesc_list = page.css("div.pcm-pdesc")
    pdesc = pdesc_list[0] if pdesc_list else None
    if pdesc is not None:
        spec_tags = [t for t in pdesc.css(".pcm-pdesc-tag::text").getall() if (t or "").strip()]
        description_html = str(pdesc.html_content)
    else:
        blocks = page.css("div[placeholder*='\u0648\u0635\u0641 \u062a\u0641\u0635\u064a\u0644\u064a']")
        block = blocks[0] if blocks else None
        if block is None:
            sections = page.css(".oe_product_section_description")
            block = sections[0] if sections else None
        if block is not None:
            description_html = str(block.html_content)

    # Odoo product tags (first one is the brand, as filled in by the seller).
    field_tags = [
        (t or "").strip()
        for t in page.css(".o_product_tags span.small::text").getall()
    ]
    field_tags = [t for t in field_tags if t]
    if field_tags:
        brand = field_tags[0]
        spec_tags += field_tags[1:]

    # Drop the duplicated <h1> title from the description text.
    description_text = html_to_text(description_html) if description_html else ""
    if name and description_text.startswith(name):
        description_text = description_text[len(name) :].strip()

    specs: dict[str, Any] = {}
    sku_match = re.search(r"(?:SKU|رمز المنتج|كود المنتج)\s*[:\-]?\s*([A-Za-z0-9\-_]{3,})", html)
    if sku_match:
        specs["SKU"] = sku_match.group(1)

    price = to_number(offer.get("price"))
    if price is None:
        value = re.search(r'class="oe_currency_value"[^>]*>([\d.,]+)<', html)
        if value:
            price = to_number(value.group(1))

    if not brand:
        brand_nodes = page.css("[itemprop='brand']")
        brand = clean_str(brand_nodes[0].get_all_text(strip=True) if brand_nodes else None)

    return Product(
        store="pcmaster",
        store_name=STORE_NAME,
        id=pid,
        name=name or "",
        slug=slug_id.group(1) if slug_id else None,
        url=url,
        brand=brand,
        sku=clean_str(specs.get("SKU")),
        category=category,
        price=price,
        currency=offer.get("priceCurrency") or "LYD",
        in_stock=in_stock,
        description=description_text,
        description_html=description_html,
        specs={**extract_specs(description_html), **specs},
        images=unique([img for img in images if img]),
        tags=unique(spec_tags),
        extra={
            "availability": availability.rsplit("/", 1)[-1] if availability else None,
            "category_url": category_url,
            "schema_org_name": clean_str(product_ld.get("name")),
        },
    )


def fetch_products(client: HttpClient, workers: int = 6) -> tuple[list[Product], dict[str, Any]]:
    urls = _sitemap_urls(client)
    sitemap_products = [u for u in urls if PRODUCT_URL_RE.match(u)]
    listing_products, categories = _crawl_listing(client)

    product_urls = list(sitemap_products)
    for url in listing_products:
        if url not in product_urls:
            product_urls.append(url)

    log.info(
        "pcmaster: %s sitemap urls -> %s products, listing crawl -> %s products, union %s",
        len(urls),
        len(sitemap_products),
        len(listing_products),
        len(product_urls),
    )
    products: list[Product] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_fetch_one, client, url): url for url in product_urls}
        for index, future in enumerate(concurrent.futures.as_completed(futures), 1):
            product = future.result()
            if product:
                products.append(product)
            if index % 25 == 0 or index == len(product_urls):
                log.info("pcmaster: %s/%s pages parsed", index, len(product_urls))

    products.sort(key=lambda p: p.id)

    # Categories as they actually appear on the products (breadcrumb truth).
    for product in products:
        if product.category and product.category not in categories:
            categories[product.category] = product.extra.get("category_url") or ""

    # Product counts per category, for the verification report.
    per_category: dict[str, int] = {}
    for product in products:
        per_category[product.category or "uncategorised"] = per_category.get(
            product.category or "uncategorised", 0
        ) + 1

    meta = {
        "categories": {
            name: {
                "id": None,
                "name": name,
                "slug": url.rsplit("/", 1)[-1] if url else None,
                "url": url or None,
                "scraped_products": per_category.get(name, 0),
            }
            for name, url in sorted(categories.items())
        },
        "sitemap_urls": len(urls),
        "sitemap_product_urls": len(sitemap_products),
        "listing_product_urls": len(listing_products),
        "discovered_product_urls": len(product_urls),
        "api_product_total": len(products),
        "products_per_category": dict(sorted(per_category.items())),
        "urls_only_in_listing": [u for u in listing_products if u not in sitemap_products],
        "urls_only_in_sitemap": [u for u in sitemap_products if u not in listing_products],
        "non_product_sitemap_urls": [u for u in urls if not PRODUCT_URL_RE.match(u)],
    }
    return products, meta