# Atlas — cross-store catalog compare

A **zero-dependency web app** on top of the archived catalogue. Search all four stores at
once, auto-detect the *same product* listed in different shops, and compare prices,
specifications and stock side by side. Fetching is a button, not a terminal command.

## Two ways to use it

**1. Single HTML file — just open it**

```
catalog.html          ← double-click, no server needed
```

Everything is baked in: all 624 products, the search/filter engine and the full comparison
logic. Regenerate it any time with `python3 webapp/build_singlefile.py` (the archiver does it
automatically after every scrape). Because the file is standalone, the **fetch buttons hand
off to the local server when it is running** and otherwise print the exact commands to
refresh — the data on screen always stays usable.

**2. Live site — fetching and streaming enabled**

```bash
./start.sh                      # first run scrapes if needed, then opens the browser
python3 webapp/serve.py --open  # or start it directly (http://127.0.0.1:8770)
python3 webapp/test_api.py      # smoke-test every endpoint (starts its own server)
```

Both run the **same UI and the same engine** (`app.js` + either the server API or the embedded
`local_api.js`), so results are identical — verified by comparing group detection, search and
filters between the two.

Requires **no web framework** — `python3 webapp/serve.py` and it runs.

## What it does

**Auto comparing** — the interesting part. The four shops describe identical hardware in
completely different words (`معالجات` vs `CPUs`, `AMD Ryzen™ 9 9950X3D Tray` vs
`RYZEN 7 9800X3D BOX`), so matching runs on normalised keys instead of titles:

| Step | Approach |
|---|---|
| category | Arabic + English keyword map → one canonical bucket (`cpu`, `gpu`, `ram`, `cooling`, …) |
| brand | explicit brand field, else sniffed from the leading word, with alias table (`T-Force → teamgroup`, `logi → logitech`) |
| model | the core alphanumeric token (`9800x3d`, `b860m`, `5060ti`, `ds900`) extracted from the title |
| variants | capacity (`16gb` vs `32gb`) and colour/RGB differences are **not** the same SKU → split, and flagged as a warning instead of silently merged |

Currently **61 products / 22 groups** are detected as the same item in 2–3 stores.
Clicking the `★ n matches` badge on any card instantly opens the auto-comparison for the whole
group.

**Price normalisation** — PC Master publishes only LYD, Crown publishes both, Shop MMI's API
is USD-only. Everything is converted to USD at an editable rate (shown in the header, saved to
`.rate.json`) while native prices stay visible, so nothing is hidden by the conversion.

**Verdict engine** — the compare view outputs, per group: cheapest store, how much more the
dearest costs, stock availability per store, how many specs are shared, and a spec matrix
where the winning value per row is highlighted (higher-is-better for capacity/cores/cache,
lower-is-better for latency/price).

**Fetch buttons** — `⟳ Fetch all` or one store at a time. The scrape runs as a background job
and the console streams its log live over SSE; the catalogue reloads automatically when it
finishes. Fetching a single store reuses the cached snapshot of the others, so the merged
catalogue never shrinks.

## UI

* sticky header: brand, instant search (`/` to focus), USD→LYD rate, fetch buttons
* stat strip: totals per store, cross-store match count, last fetch time (clickable filters)
* filters: store chips, stock, category, brand, max USD price slider, sort
  (best match / most matches / price / name / in-stock), grid ⇄ table view, pagination
* table-first listing (no images): product, store, category, brand, USD + native price,
  stock, and compare actions per row — cheapest listing highlighted, `★ n` badge
  auto-compares that model across stores in one click (grid view still available)
* product drawer: gallery, prices, description, spec table, highlights, and the same model in
  other stores with match % and variant warnings → “compare all N listings”
* compare modal: auto verdict, per-store price blocks with delta %, full spec matrix
* comparison tray at the bottom (up to 6 products)
* **👑 Kings view**: every category crowned by lowest median USD price, with per-store
  medians, cheapest single listing, runner-up and an overall price king
  (`GET /api/kings?rate=`, same algorithm in Python and the offline engine)

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/state` | stores, facets, totals, match groups, rate, freshness |
| `GET /api/products?q&store&category&brand&stock&sort&page&per_page&only=duplicates` | filtered catalogue |
| `GET /api/product/<store>/<id>` | one product + cross-store matches with similarity + variant warnings |
| `POST /api/compare` `{keys, rate}` | auto-comparison: cards, spec matrix, verdict |
| `POST /api/fetch` `{stores}` | start a background scrape |
| `GET /api/job` · `GET /api/job/stream` | job status · live SSE log |
| `POST /api/rate` `{rate}` | persist the USD→LYD rate |
| `GET /sourcing` | ⚡ UAE Sourcing page — live best-price search across 34 stores |
| `GET /api/sourcing/stores` | the 34 stores (live vs browser-link) |
| `GET,POST /api/sourcing/search` `q&stores&limit` | parallel live search, AED-normalised hits + cheapest verdict |

## Files

```
start.sh                 one-command start
catalog.html             exported single-file site (open directly, offline)
sourcing.py              CLI: live best-price across 34 stores
webapp/serve.py          stdlib HTTP server, routing, jobs, SSE, CORS
webapp/compare.py        matching, canonical categories/brands, price normalisation, verdict
webapp/build_singlefile.py  bakes data + engine + UI into catalog.html
webapp/static/           index.html · styles.css · app.js · local_api.js · sourcing.html
webapp/test_api.py       40-check smoke test of the whole API
webapp/test_sourcing.py  smoke test of the sourcing API (live)
scraper/uae_sourcing.py  34-store live sourcing engine (parallel search, AED verdict)
```

The catalogue file (`out/all_products.json`) is re-read automatically whenever it changes, so
the scraper and the site can run independently. Every scrape also refreshes `catalog.html`,
so the file you double-click is never stale.