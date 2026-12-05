# Sourcing Tracker (main app)

A sourcing system that runs on its own on a server. It **discovers** every listing of
your tracked models across the UAE stores (hourly), **re-checks** their prices and stock
(every 10 minutes), keeps the full history and charts it.

```bash
pip install -r requirements.txt
python3 -m tracker.app                      # http://127.0.0.1:8780
ADMIN_PASSWORD=secret python3 -m tracker.app
python3 tracker/test_tracker.py             # offline tests
```

Server deployment (Docker + automatic HTTPS): see **[DEPLOY.md](DEPLOY.md)**.

| Piece | File | What it does |
|---|---|---|
| Matching | `tracker/matching.py` | per-model rules: “RTX 4060” keeps real 4060 cards and drops 4060 Ti, laptops, gaming PCs and accessories; RAM kits vs single sticks vs SO-DIMM; B650 vs B650E; 13600K vs 13600KF |
| Engine | `tracker/engine.py` | runs the store adapters from `scraper/uae_sourcing.py`, applies the rule, records listings, price changes and events; a store that errors never marks listings as gone |
| Scheduler | `tracker/scheduler.py` | hourly discovery, 10-minute price checks (global or per model), manual “run now”, one job at a time |
| Deals | `tracker/deals.py` | rates every price Crazy / Great / Good / Fair / Above market / Overpriced against the UAE market now, the model's 30-day typical price, launch MSRP and the used eBay market ([PCPrice.Watch](https://www.pcprice.watch), refreshed every 12h); ranks run 🤯 Mind-blowing › 🔥 Crazy › ★ Great › Good › Normal › Above market › Overpriced (at or under the used price = at least Crazy). **Deals** lists live deals, a watchlist (★) and history; **Alerts** pings (sound + desktop) for crazy/mind-blowing finds |
| Storage | `tracker/db.py` | SQLite (WAL); price history stored change-only, so it stays small |
| Web | `tracker/app.py`, `tracker/static/` | FastAPI + dashboard: best price per model, 24h/7d moves, per-store price charts, change feed, store health, run log, CSV export, password login |

The model list is seeded from `TRACK_IT.txt` (79 models) on first start; add, edit or
import more from **Items & settings** in the dashboard. Each model's **Match rule**
dialog shows exactly which store results were kept or dropped, and why.

## Best Buy US · Open-Box

Best Buy's open-box offers (official API, USD, converted to AED like the other USD shops)
are a store everywhere: live sourcing (`bestbuy` key), the tracker (on by default), and the
catalog archiver (`python3 main.py --stores bestbuy` — PC parts + monitors open-box feed,
override with `BESTBUY_CATEGORIES="abcat0507000:PC Parts,abcat0509000:Monitors"`).

The API key comes from `BESTBUY_API_KEY`, or is read from the Best Buy watcher app
(`~/Desktop/besbuywatcher_API`, Settings → API key; path override `BESTBUY_WATCHER_DB`).
With no key the store shows a Best Buy search link instead. Names carry the condition as
`[Excellent]` / `[Certified]`; the note shows the USD open-box and new prices. It uses plain
HTTP (not the stealth stack), throttled under Best Buy's 5 requests/second; each search costs
2 API calls (50,000/day limit).

---

# Catalog Archiver + Atlas compare site

Two parts:

1. **Archiver** (`main.py`) — scrapes the **entire** product catalog of the four stores into
   one normalised dataset (JSON + CSV + a static HTML catalog).
2. **Atlas** (`webapp/`, see [SITE.md](SITE.md)) — a zero-dependency web app with an
   auto-comparing system and one-click fetch buttons.

```bash
pip install -r requirements.txt
./start.sh              # archiver (if needed) + comparison site on :8770
python3 main.py         # or just re-scrape from the terminal
```

---

# Part 3 — UAE Sourcing (live best-price across 40 stores)

Type a product name, get the cheapest live price across the UAE gaming market:

```bash
python3 sourcing.py "RTX 4060"
python3 sourcing.py "Ryzen 7 9800X3D" --stores vektra amazon_ae anigma --limit 5
python3 sourcing.py "RTX 4060" --json        # full machine-readable payload
python3 sourcing.py --list-stores            # the 35 covered stores
```

Or open **⚡ UAE Sourcing** in the site header (`/sourcing`), or call the API:

```
GET /api/sourcing/stores                     the 35 stores (live vs browser-link)
GET /api/sourcing/search?q=RTX+4060&limit=8  ranked hits + verdict (GET or POST)
```

How it works (`scraper/uae_sourcing.py`): every query fans out in parallel to all
35 stores, each through its most reliable live channel — official Shopify
predictive-search APIs (Vektra, Anigma, ArabGamers, Al Ershad, Computronic), the
WooCommerce Store API (Budget Gamer, Alpha Computers, Overclockers, Hextech
Computers, Evertech, My Gaming Hub), server-rendered JSON-LD (GCC Gaming PC,
Microless), embedded Next.js product JSON (GCC Gamers, Blumen IT), an inline
catalogue JSON (PC Builder UAE), an XHR HTML fragment (PC Garage), Odoo shop
listings (PC Master, Games Store), OpenCart search HTML (INNOX), plain
server-rendered cards (Earth Gate Trading), a rendered B2B grid (Tradeling),
search-page HTML (Amazon UAE).
All fetching runs on the Scrapling + Camoufox
stealth stack (`scraper/http.py`): TLS-impersonated `Fetcher` first, escalating
to the `StealthyFetcher` browser and then the Camoufox anti-detect browser
whenever a bot-wall answers instead of the page. The four catalog stores join in too: Shop MMI
(WooCommerce API, USD-native), Crown (full-catalog API), PC Master (Odoo live
search backed by the archived catalog), and Game Arena (live OpenCart
`route=product/search` behind Cloudflare, backed by the archived snapshot).
Libyan-dinar prices convert at 10 LYD = 1 USD, then
to AED. Results are normalised to AED, ranked by
query relevance then price, and the verdict names the cheapest listing, the
cheapest confirmed in-stock listing, the dearest-vs-cheapest spread, and any
sale discounts. The hardest-walled stores (Noon, Gear-Up, Geekay and Newegg
bot-walls; HCOM maintenance; Gegroup's Sucuri wall + JS-only grid; DOFORT Global
answering every page with HTTP 503) are attempted through the
stealth browser first — the bot-walls are IP-reputation blocks that a UAE
residential connection would clear — so wherever the wall still wins you always
get a one-click deep search link to open in your own browser. Results cache for
5 minutes, and a host that lost the browser escalation stays parked for 10
minutes so repeat queries stay fast. Every price is shown in AED with its USD
equivalent (1 AED = 0.27 USD).
Smoke-tested with `python3 webapp/test_sourcing.py`.

| Live adapters (28) | Browser link (7) |
|---|---|
| GCC Gaming PC, Vektra PC, GCC Gamers, Budget Gamer UAE, Anigma, Amazon UAE, Microless UAE, ArabGamers, INNOX Technologies, Al Ershad Infotech, UAEPC Computers, Shop MMI, Crown Electronics, PC Master, Microtech, Game Arena, PC Builder UAE, Alpha Computers, Overclockers UAE, Hextech Computer, Evertech Computers, My Gaming Hub, Computronic UAE, Blumen IT, PC Garage, Earth Gate Trading, Games Store, Tradeling (B2B) | Noon UAE, Gear-Up, HCOM Group, Geekay, Newegg (US, USD), Gegroup, DOFORT Global |

† Game Arena answers plain requests with a Cloudflare interstitial. The stealth
Chromium render clears it and the real OpenCart search page is parsed live; the
archived catalog snapshot (Fetch keeps it fresh) stays as the priced fallback —
always verify on their site.

† WooCommerce shops disagree on decimals: most bill in fils
(`currency_minor_unit: 2`) but Overclockers and Hextech configure zero decimals.
The adapter trusts each store's own flag instead of always dividing by 100 —
otherwise a 1,879 AED card reads as 18.79 AED. Hextech's API also emits illegal
JSON escapes in product descriptions (`<br \>`), which the decoder repairs.

† PC Builder UAE's own `search.php` filters a seven-item placeholder dataset in
the browser, so it is bypassed: the real 700+ item catalogue is read from the
`SHOP_PRODUCTS` JSON that `shop.php` embeds and filtered locally.

† PC Garage is AMD-focused, so an NVIDIA query legitimately returns nothing; PC
Garage, PC Builder and Games Store mark out-of-stock listings rather than
hiding them.

† Tradeling is a wholesale marketplace: its search shell is server-rendered but
empty, and the products come from an API that refuses server-side callers, so
the page is rendered in Camoufox. Prices are per piece and carry minimum order
quantities — read them as trade prices, not retail.

---

# Part 1 — Archiver

A single stealth scraper that archives the **entire** product catalog of the four
stores into one normalised dataset (JSON + CSV) plus a self-contained, searchable HTML catalog.

Fetching and parsing use **Scrapling + Camoufox only** (cloned under `vendor/`):
`scraper/http.py` fetches every URL through Scrapling's `Fetcher` (TLS-impersonated
HTTP), escalates bot-wall answers to Scrapling's `StealthyFetcher` (Cloudflare-aware
browser), then to the Camoufox anti-detect browser — parsing is Scrapling `Selector`
CSS/XPath throughout. No `requests` / `BeautifulSoup` anywhere.

```bash
pip install -r requirements.txt
python -m scrapling install   # stealth browsers
camoufox fetch                # anti-detect browser
```

Each store runs on a different platform, so each one is scraped through its most reliable
channel — no brittle CSS selectors where an API/sitemap exists.

| Store | Platform | Channel used | Products |
|---|---|---|---|
| `pcmaster.ly/shop` | Odoo 17 | `sitemap.xml` ∪ paginated `/shop` listing → per-product schema.org **JSON-LD** (`Product` + `BreadcrumbList`), pages rendered via Scrapling + Camoufox stealth when Odoo rate-limits | 211 |
| `shopmmi.com/shop-mmi` | WooCommerce | public **Store API** `/wp-json/wc/store/v1/products` via Scrapling `Fetcher` (+ details for variable products, categories endpoint) | 105 |
| `crown.ly/store` | custom React SPA + Node API | storefront API `/api/store/products`, `/api/store/categories`, `/api/store/pc-builds`, `/api/store/offers`, `/api/store/featured-deals`, `/api/store/settings` via Scrapling `Fetcher` | 217 |
| `gamearena.ly` | Cloudflare-walled OpenCart storefront | live `index.php?route=product/search` (stealth Chromium clears the interstitial) with curated `data/gamearena.csv` as priced fallback | 91 |
| | | **Total** | **624** |

## Install & run

```bash
pip install -r requirements.txt

python3 main.py                     # all four stores -> ./out
python3 main.py --stores crown      # one store only
python3 main.py --images            # also download every product image
python3 main.py --delay 0.8 --workers 4 -v
```

Options: `--stores`, `--out`, `--delay` (min seconds between requests per host),
`--workers` (parallel page fetches), `--timeout`, `--retries`, `--images`, `--title`, `-v`.

The client is polite by default: per-host throttling, exponential backoff with retries, and a
real browser User-Agent.

## Output (`./out`)

| File | Contents |
|---|---|
| `catalog.html` | **Open this** — dark RTL browser catalog with live search, store/category/stock filters and sorting. No server, no dependencies, images load from the stores. |
| `all_products.json` | every product, full fidelity (nested `specs`, `images`, `tags`, `extra`) |
| `all_products.csv` | flat table, one row per product (UTF-8 BOM → opens correctly in Excel) |
| `<store>_products.json` / `.csv` | per-store exports |
| `<store>_categories.csv` | category tree with scraped product counts |
| `summary.json` | per-store statistics (counts, prices, categories, coverage) |
| `verification.json` | completeness check per store (see below) |
| `images/<store>/<id>/` | only with `--images`; local paths also recorded in `extra.local_images` |

## Product schema (identical across all stores)

```jsonc
{
  "store": "pcmaster", "store_name": "PC Master", "id": "4633",
  "name": "AMD Ryzen™ 9 9950X3D Tray", "slug": "…", "url": "https://…",
  "brand": "AMD", "sku": null, "barcode": null,
  "category": "معالجات", "category_id": null,
  "price": 6500.0, "currency": "LYD", "compare_at_price": null,
  "in_stock": true, "stock": null, "rating": null, "reviews": null,
  "description": "…", "description_html": "…",
  "specs": {"Socket": "AM5", "TDP": "120 W"},
  "images": ["https://…/image_1024"], "tags": ["…"],
  "extra": { /* store-specific raw fields */ }
}
```

`specs` are mined from the description (HTML spec tables, `Key: value` bullets) so the data is
usable without re-parsing HTML later.

## Completeness verification

`verification.json` (and the CLI summary) cross-checks *discovered product URLs* against
*successfully parsed products* for every store, and flags any product missing name, price,
image, category or stock state. Current state:

```
[CHECK] pcmaster: 211 products -> 2 missing category
[OK]    shopmmi : 105 products
[CHECK] crown   : 217 products -> 1 missing image; 3 missing category
```

The remaining flags are **source-side facts**, not scraper gaps: those products are published
without a category/image on the stores themselves. Discovery is double-sourced for Odoo
(`sitemap.xml` ∪ full listing pagination) so nothing that is browsable can be missed.

## Store-specific notes

* **PC Master (Odoo)** — no public JSON API. Product URLs come from the union of `sitemap.xml`
  and a full pagination walk of `/shop`; both agree on 211 products. Category comes from the
  breadcrumb, brand from the seller-filled `o_product_tags`, description from the `pcm-pdesc`
  block, price/stock from JSON-LD offers. Odoo publishes no stock quantity (only availability).
* **Shop MMI (WooCommerce)** — the Store API reports prices in **USD** minor units and ignores
  the `currency` parameter; the storefront additionally shows a shop-rate **LYD** figure that
  is computed client-side, so it is not part of the API. `X-WP-Total` confirms 105 products.
* **Crown (SPA API)** — `/api/store/products` returns the full public catalogue in one call
  (217 products, no pagination). Prices are captured three ways: `price_cash_lyd`,
  `price_bank_lyd` and `price_usd` in `extra`. The admin category counters sum to 339 because
  they include items hidden from the storefront; the public API total is authoritative.
  `/api/products` (admin) requires auth and is intentionally not used.

## Layout

```
start.sh                one-command start of the comparison site
vendor/Scrapling        upstream clone: https://github.com/D4Vinci/Scrapling (reference)
vendor/camoufox         upstream clone: https://github.com/daijro/camoufox (reference)
webapp/                 Atlas site: serve.py · compare.py · static/ · test_api.py
main.py                 CLI: scrape → export → verify
scraper/http.py         stealth fetch layer: Scrapling Fetcher → StealthyFetcher → Camoufox
scraper/models.py       Product dataclass + CSV row mapping
scraper/util.py         HTML→text, spec mining, number/URL normalisation
scraper/pcmaster.py     Odoo source
scraper/shopmmi.py      WooCommerce source
scraper/crown.py        Crown SPA API source
scraper/report.py       JSON/CSV/HTML exporters, summary + verification
```

Re-running is safe: files are overwritten, and with `--images` already downloaded images are
skipped.