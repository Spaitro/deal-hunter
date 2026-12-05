# Stealth refactor — what changed, what works, what does not

Date: 2026-10-03 (round 1) · closed out: 2026-10-04 (round 2)
Scope: replace all fetching/scraping with **Scrapling + Camoufox only**, and make the
JS-driven / bot-walled stores (Game Arena, UAEPC, INNOX, Noon, Gear-Up, Geekay, Newegg,
HCOM) work live.

---

## 1. Dependencies and layout

| Item | Status |
|---|---|
| `vendor/Scrapling` | cloned (https://github.com/D4Vinci/Scrapling), 7.5 MB, `main` |
| `vendor/camoufox` | cloned (https://github.com/daijro/camoufox), 29 MB, `main` |
| `requirements.txt` | now only `scrapling[fetchers]>=0.4.15` + `camoufox>=0.5` |
| Installed via pip | `scrapling 0.4.15`, `camoufox 0.5.6`, `curl_cffi`, `patchright`, `browserforge` |
| `vendor/` is gitignored from the image (`.dockerignore`) | Docker installs from PyPI instead |
| Patchright Chromium 1243 | **installed** (393 MB, `~/.cache/ms-playwright/chromium-1243`) |
| Camoufox Firefox 152.0.4-beta.31 | **installed** (663 MB zip → `~/.cache/camoufox/browsers/official/152.0.4-beta.31-3a7958c8`) |

`requests`, `beautifulsoup4` and direct `lxml` usage were removed from project code.
Parsing is now Scrapling's `Selector` (CSS/XPath/`find_all`) everywhere.

---

## 2. Architecture: three-tier fetch

`scraper/http.py` — every URL in the project goes through `HttpClient`:

```
1. Fetcher          Scrapling static engine, TLS impersonated as Chrome,
                    stealthy headers + google referer. Fast.  (JSON APIs, plain HTML)
2. StealthyFetcher  Scrapling stealth Chromium (patchright), solve_cloudflare=True
3. Camoufox         anti-detect Firefox fork, humanized input, shared warm session
```

Writes go through Scrapling (`.css()`, `.xpath()`, `.attrib`, `.get_all_text()`).

New `CamoufoxSession` class: one warm headless Camoufox browser per process, a lock
serialising renders (Playwright sync API is not thread-safe), auto-reset on crash.

Escalation is cheap when no browser is installed:
`_escalate()` probes `_chromium_installed()` / `CamoufoxSession.available()` first and
skips engines whose binary is missing, instead of paying a failed launch + retries on
every request.

---

## 3. Store-by-store results

Live-verified via `search_all("RTX 4060", per_store=4)` against all 20 stores.

### Working live (12 consistently priced, verified `RTX 4060` and `Ryzen 7 9800X3D`)

| Store | Channel | Notes |
|---|---|---|
| GCC Gaming PC | server-rendered JSON-LD ItemList | 4/4 priced |
| Vektra PC | Shopify `search/suggest.json` | 4/4 |
| GCC Gamers | Next.js RSC flight payload, `json`-parsed | 4/4 — **rewritten this round** |
| Budget Gamer UAE | WooCommerce Store API | 4/4 |
| Anigma | Shopify suggest | 4/4 |
| Microless UAE | search HTML + JSON-LD | 3/4 |
| ArabGamers | Shopify suggest | 4/4 |
| Al Ershad Infotech | Shopify suggest | 4/4 |
| Shop MMI (LYD zone) | WooCommerce Store API (USD → AED) | priced |
| Crown Electronics (LYD zone) | `/api/store/products` (full catalog) | 210 items in; 0 hits for `RTX 4060`, 1+ for `Ryzen 7 9800X3D` |
| INNOX Technologies | **fixed in round 1** — see below | 3/3 priced |
| PC Master (LYD zone) | Odoo `.oe_product` cards + `د.ل` text | 4/4 — **fixed this round** |
| Game Arena (LYD zone) | live OpenCart `route=product/search` | **fixed this round** — 1 real hit for `RTX 4060` |

Amazon UAE was 4/4 in the first round and then started answering with its own
"an error occurred while processing your request" page — an IP-level soft block from the
repeated automated searches, not an adapter problem (see §4d).

### Fixed in round 1

**INNOX Technologies** — was hitting HTTP 429 and contributing only a browser link.
Root cause: the adapter queried `index.php?route=product/search&search=…`, which the
server ignores (returns the homepage). Their real form posts to `search.php?search=…`.
New `_innox()` parses `/p/<slug>` anchors, walks up to the card node for the AED price
and unit count, drops promo chrome ("Deal of the Day"), and re-ranks by relevance.
Camoufox render remains as fallback.

**UAEPC Computers** — `/en/search?q=` is a JS shell with no API and no JSON-LD.
Found a better channel: the 12 `/en/products/<category>` listings are server-rendered
with full cards (`NAME | specs | $USD | AED N | M units`). New `_uaepc_live()` sweeps
all 12 categories in parallel and token-filters locally. Verified:
`Dell` → 6 priced hits (AED 285–610).

### Fixed in round 2 (this pass)

**Browser binaries** — both installed. Camoufox had failed twice at ~5.7/663 MB because
`camoufox fetch` downloads the whole archive in one non-resumable `requests.get` stream.
Worked around with a resumable `curl -C -` loop plus sha256 verification, then installed
through the same layout `camoufox.pkgman` uses (`browsers/official/152.0.4-beta.31-3a7958c8`,
`version.json`, `config.json`, `COMPAT_FLAG`). `camoufox_path()` and `camoufox-bin` both resolve.

**`_chromium_installed()` probed the wrong package** — it asked `playwright` for its Chromium
path (revision 1234) while Scrapling launches *patchright*'s Chromium (revision 1243). Each
package only sees its own cache directory, so the stealth-Chromium engine was reported
"not installed" while a working binary sat on disk, and the tier-2 engine was never even
attempted. Fixed to probe through `patchright.sync_api`. This was the single reason the
Cloudflare-walled stores could not be reached in round 1.

**Game Arena** — round 1 fell back to the `data/gamearena.csv` snapshot because the live
site was assumed unreachable. It is reachable: the Cloudflare interstitial is cleared by the
stealth Chromium, and the store is plain OpenCart with SEO search routes. New
`_gamearena_live()` queries `index.php?route=product/search&search=…` (the round-1 config
used a WordPress-style `?s=&post_type=product`, which silently returned the homepage's
"Featured" grid instead of results) and parses `div.product-layout` cards: title, link,
`3,200.000LYD` price, `.price-old` compare-at, cart button as the stock signal. Verified:
`RTX 4060` → NVIDIA RTX 4060 8GB at AED 1,185.19 (3,200 LYD) live; `RTX` → 6 priced hits.

**GCC Gamers** — no longer regex-based. Products ride in the Next.js App Router flight
stream (`self.__next_f.push([1, "<json string>"])`). `_rsc_flight()` decodes those chunks
with a real JSON string decoder and `initialProducts` is then parsed with `json`, so titles
containing escaped quotes (`16\" WQXGA`) and nested objects survive intact. The old
hand-rolled unescape split on `{\"id\":\d+,\"title\":` and could span neighbouring objects.
Their search is also phrase-narrow — `"RTX 4060"` genuinely returns `"total":1` — so the
adapter now widens to the strongest query token like `_gccgamingpc()` does. Verified: 1 → 4 hits.

**PC Master** — the live Odoo cards were parsed for prices but the theme had moved the
amount out of `.oe_price`/`.o_shop_price` into `.product_price > .oe_currency_value`, so every
live hit came back unpriced; `_snapshot_fill()` was then called with a zero budget because
unpriced hits still counted against `limit`. Fixed the selector chain (with a `د.ل` text
fallback), counted only priced hits against the budget, and only stopped widening the query
once something priced came back. Verified: 0 → 4 priced hits.

**Wall circuit breaker** — `_browser_search()` now records a host that lost both stealth
engines for 10 minutes (`_WALLED_HOSTS`, cleared by `clear_cache()`), instead of paying a
serialised ~170 s of browser renders on every new query. Render budgets were also tightened
(`camoufox_timeout_ms` 45 s → 35 s, challenge wait 30 s → 12 s).

**Soft-block detection** — Amazon.ae throttles by answering HTTP 200 with a ~2 KB stub HTML
shell (no `<title>`, no `</html>`) instead of a 403. `looks_blocked()` only knew about
status codes and challenge markers, so the fetch was accepted as a real page and the search
returned nothing with no escalation. It now treats that shape as blocked; the check requires
`<html` to be present, so JSON endpoints can never match it.

---

## 4. Still not working

### 4a. ~~Browser binaries are not installed~~ — resolved

Both engines are installed and exercised. `scrapling install` and `camoufox fetch` remain
in the Dockerfile, so the container gets them too.

### 4b. Four stores stay on the browser deeplink — and they are IP-level blocks

With both engines live, all four were tested end to end. They are not fixable in code:
the block is this machine's IP reputation, not the fingerprint.

| Store | Wall | Diagnosis |
|---|---|---|
| Noon UAE | `403 Access Denied` (Akamai `errors.edgesuite.net`), 303-byte body, same from Chromium and Camoufox | Akamai edge rejects the IP outright — it never serves a challenge to solve |
| Gear-Up | Cloudflare `Just a moment…`, "Verification successful. Waiting for gear-up.me to respond" | Challenge solves but the redirect never fires; a manual `page.reload()` stays on the interstitial. First launch of each run is fine — only the repeat is refused |
| Geekay | Cloudflare `Just a moment…`, "Verification successful. Waiting…" | same as Gear-Up |
| Newegg | Cloudflare `Just a moment…`, "Our system have detected unusual traffic from this device… If our systems do not detect any violations from your IP address within the next 10 minutes, it may be unblocked" | explicitly an IP-reputation verdict |
| HCOM Group | serves `Maintenance Mode – HCOM Group LLC` (site-wide, not a wall) | the site itself is down for maintenance; no adapter can read a maintenance page |

`CamoufoxSession.render()` gained `_await_challenge_clear()` (poll the title until it leaves
"Just a moment / Attention required / Checking your browser") because the interstitials solve
themselves and navigate a few seconds after load — snapshotting right after `goto` caught the
challenge page instead of the real one. It does not help these four: they never clear.

Running from a UAE residential IP, or routing through one, is what would unlock them.

### 4c. Correct-but-empty results (not a bug)

- **UAEPC — `RTX 4060` → 0 hits.** It is a wholesale laptop/server dealer; the sweep
  returns 0 because it genuinely does not stock RTX 4060 or Ryzen desktop CPUs.
  Verified positively with `Dell` (6 hits) and `monitor`.
- **Crown Electronics — 0 hits for this query.** Checked directly against the API: all 210
  products contain `rtx` (5060/5070/5050/3050 families) but **none** contain `4060`. The
  filter is right; Crown does not carry it.
- **PC Master — 0 hits for the exact phrase, 14 for `RTX`.** The Odoo search treats the
  phrase as a literal, so the token fallback widens to `RTX`. Not stock-limited.

### 4d. Known rough edges

- **INNOX is aggressive about rate limiting** (429s). If live hits drop out, that is
  the WAF, not the adapter; the Camoufox fallback covers it.
- **Amazon UAE soft-blocks after a burst.** It answers HTTP 200 with a stub HTML shell,
  and the browser render then shows Amazon's own Arabic error page ("an error occurred
  while processing your request"). The adapter now escalates correctly, but there is
  nothing to read until the throttle lifts — space out `amazon.ae` queries.
- Playwright/Camoufox print harmless `Task was destroyed but it is pending` /
  `TargetClosedError` / `resource_tracker: leaked semaphore` noise at process exit when a
  browser session closes abruptly. Exit status is unaffected.
- A cold search with both browsers installed takes ~2–4 minutes: one serialised render per
  walled store. The circuit breaker in §3 makes every later query fast.
- Game Arena's *archiver* source still reads `data/gamearena.csv` (91 rows) rather than
  crawling the live store. Its SEO category pages (`/Main/GraphicsCards`, `/Main/CPU`, …,
  with counts) are reachable and would replace the snapshot — deliberately left out of this
  pass, since the archiver already produces valid output and this is new coverage, not a fix.

---

## 5. Commands

```bash
pip install -r requirements.txt
scrapling install      # stealth Chromium
camoufox fetch         # anti-detect Firefox

python3 main.py                          # archive the 4 catalog stores
python3 sourcing.py "RTX 4060"           # live best-price across 34 stores
python3 webapp/test_sourcing.py          # smoke test (34 stores, 27 live)
```

`webapp/test_sourcing.py` expects **34 stores / 27 live search adapters** (see round 3
below), and its HTTP timeout is 420 s because a cold first search pays a browser render per
walled store. README live/browser-link tables updated to match.

---

## 6. Round 3 — second wave of UAE stores (20 → 34)

Date: 2026-10-04. Fourteen storefronts added to the sourcing registry; `budgetgamer.ae` was
already covered, so the net new count is 13 plus one store promoted from deeplink to live.

| Store | Channel found | Result |
|---|---|---|
| Alpha Computers | WooCommerce Store API | live, priced |
| Overclockers UAE | WooCommerce Store API | live, priced |
| Hextech Computer | WooCommerce Store API | live, priced |
| Evertech Computers | WooCommerce Store API | live, priced |
| My Gaming Hub | WooCommerce Store API | live, priced |
| Computronic UAE | Shopify `search/suggest.json` | live, priced |
| Blumen IT | `/search?search=` results in `__NEXT_DATA__` | live, priced |
| PC Garage | `X-Requested-With` XHR fragment JSON from `/products?search=` | live, priced |
| Earth Gate Trading | server-rendered `/en/search?text=` cards | live, priced |
| Games Store | Odoo `/shop?search=` (cards are `td.oe_product`) | live, priced |
| PC Builder UAE | inline `const SHOP_PRODUCTS` catalogue in `shop.php` | live, priced |
| Tradeling (B2B) | Camoufox render of `/ae-en/products/{q}` | live, priced (wholesale) |
| Gegroup | — | deeplink (Sucuri JS wall **and** a JS-only grid) |
| DOFORT Global | — | deeplink (every page answers HTTP 503) |

### 6a. Two bugs the new stores exposed in the shared code

- **WooCommerce decimal scale.** The Store API always reports money in the currency's
  minor unit, but several UAE shops configure **zero** decimals
  (`currency_minor_unit: 0`) and quote whole dirhams. The adapter divided by 100
  unconditionally, so Overclockers' `1879` AED graphics card ranked as **18.79 AED** and
  would have won every "cheapest" verdict. It now reads each store's own flag. This was
  invisible while only Budget Gamer (which bills in fils) was covered.
- **Tolerant JSON decoding.** `_json_body()` now recovers from the two mangling styles the
  new stores use: WooCommerce splices its Store-API payload into `<html><body>[…]</body></html>`,
  and Hextech emits illegal escapes (`<br \>`) inside product descriptions. Both previously
  yielded an empty result set.

`HttpClient.get()` also learned to forward per-request `headers`/`params`/`cookies` to the
Scrapling static engine — PC Garage only serves its product grid as JSON when the request
carries `X-Requested-With: XMLHttpRequest`.

### 6b. Deliberately bypassed search endpoints

- **PC Builder UAE's `search.php` is a decoy.** It filters `window.pcParts` in the browser,
  and that dataset is seven placeholder rows pointing at `amazon.com`. The real 724-item
  catalogue is embedded in `shop.php` as `SHOP_PRODUCTS`, which is read and filtered
  locally instead (same trick as Crown).
- **Tradeling's REST API refuses server callers** (`{"error":"Not allowed to access"}` for
  every route), and the search page is server-rendered as a complete-looking *empty* shell.
  The page is rendered in Camoufox and the cards read through their `data-testid` hooks,
  which survive theme changes better than the utility-class markup. The term goes in the
  URL *path*, so it is percent-encoded rather than form-encoded — hence the `path_q` flag
  and the shared `_search_page()` helper.
- **PC Garage is AMD-only.** `RTX 4060` legitimately returns 0 there; verified positively
  with `radeon` (71 products, priced). Out-of-stock cards are marked rather than hidden.

### 6c. Still blocked (unchanged from round 2)

Noon, Gear-Up, Geekay, Newegg, HCOM — same IP-reputation/maintenance walls. Gegroup and
DOFORT Global join them as deeplinks. A UAE residential IP would clear the bot-walls.
