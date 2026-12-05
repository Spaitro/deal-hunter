#!/usr/bin/env python3
"""Zero-dependency web server for the catalog comparison site.

    python3 serve.py [--port 8770] [--open]

API
    GET  /api/state                     stores, facets, counts, rate, freshness
    GET  /api/products?q&store&category&brand&stock&sort&page&per_page
    GET  /api/product/<store>/<id>      one product + its cross-store matches
    GET  /api/kings?rate=               cheapest store per category + overall king
    POST /api/compare  {keys:[...], rate} auto-comparison payload
    POST /api/fetch    {stores:[...]}   start a background scrape job
    GET  /api/job                       job status + log
    GET  /api/job/stream                server-sent live log while fetching
    POST /api/rate     {rate}           USD→LYD rate used for normalisation
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from webapp.compare import (  # noqa: E402
    DEFAULT_USD_LYD,
    CatalogIndex,
    compare_products,
    load_products,
    variant_warnings,
)

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
PROJECT = ROOT.parent
OUT_DIR = PROJECT / "out"
DATA_FILE = OUT_DIR / "all_products.json"
RATE_FILE = PROJECT / ".rate.json"
JOB_SCRIPT = PROJECT / "main.py"

_lock = threading.Lock()
_index: CatalogIndex | None = None
_index_stamp: float = 0.0
_rate: float = DEFAULT_USD_LYD


class Job:
    """A single background scrape run."""

    def __init__(self, stores: list[str]):
        self.stores = stores
        self.id = f"{int(time.time() * 1000):x}"
        self.status = "running"
        self.started = time.time()
        self.finished: float | None = None
        self.lines: list[str] = []
        self.queues: list[queue.Queue] = []
        self.thread = threading.Thread(target=self._run, daemon=True)

    def log(self, text: str) -> None:
        stamped = f"[{time.strftime('%H:%M:%S')}] {text}"
        self.lines.append(stamped)
        for sink in list(self.queues):
            sink.put(stamped)

    def _run(self) -> None:
        cmd = [sys.executable, str(JOB_SCRIPT), "--stores", *self.stores, "--out", str(OUT_DIR)]
        self.log(f"$ {' '.join(cmd[1:])}")
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                self.log(line.rstrip())
            code = proc.wait()
            self.status = "ok" if code == 0 else "error"
            self.log("done" if code == 0 else f"exit code {code}")
        except Exception as exc:  # noqa: BLE001
            self.status = "error"
            self.log(f"failed: {exc}")
        finally:
            self.finished = time.time()
            self.log(f"Catalogue now holds {len(get_index().products)} products")
            for sink in list(self.queues):
                sink.put(None)

    def subscribe(self) -> queue.Queue:
        sink: queue.Queue = queue.Queue()
        for line in list(self.lines):
            sink.put(line)
        if self.finished is not None:
            sink.put(None)
        self.queues.append(sink)
        return sink

    def unsubscribe(self, sink: queue.Queue) -> None:
        if sink in self.queues:
            self.queues.remove(sink)

    def payload(self) -> dict:
        return {
            "id": self.id,
            "stores": self.stores,
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "seconds": round((self.finished or time.time()) - self.started, 1),
            "log": self.lines[-200:],
        }


_job: Job | None = None


# --------------------------------------------------------------------- data

def read_rate() -> float:
    global _rate
    if RATE_FILE.exists():
        try:
            _rate = float(json.loads(RATE_FILE.read_text(encoding="utf-8"))["rate"])
        except (ValueError, KeyError, TypeError):
            pass
    return _rate


def save_rate(value: float) -> float:
    global _rate
    _rate = value
    RATE_FILE.write_text(json.dumps({"rate": value}), encoding="utf-8")
    return _rate


def get_index() -> CatalogIndex:
    """Load (and cache) the catalogue, reloading whenever the data file changes."""
    global _index, _index_stamp
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            "No catalogue found. Run `python3 main.py` first, or press Fetch in the UI."
        )
    stamp = DATA_FILE.stat().st_mtime
    with _lock:
        if _index is None or stamp != _index_stamp:
            products = load_products(str(DATA_FILE))
            _index = CatalogIndex(products, rate=read_rate())
            _index_stamp = stamp
        return _index


def public_product(index: CatalogIndex, product: dict, matches: int = 0) -> dict:
    from webapp.compare import display_prices

    return {
        "key": f"{product['store']}::{product['id']}",
        "store": product["store"],
        "store_name": product.get("store_name"),
        "id": product["id"],
        "name": product.get("name"),
        "url": product.get("url"),
        "image": (product.get("images") or [""])[0],
        "images": product.get("images") or [],
        "category": product.get("category"),
        "category_key": product.get("category_key"),
        "brand": product.get("brand"),
        "sku": product.get("sku"),
        "price": product.get("price"),
        "currency": product.get("currency"),
        "usd": product.get("usd"),
        "prices": display_prices(product, index.rate),
        "in_stock": product.get("in_stock"),
        "stock": product.get("stock"),
        "description": (product.get("description") or "")[:600],
        "spec_count": len(product.get("specs") or {}),
        "tags": product.get("tags") or [],
        "matches": matches,
        "group": index.group_of(f"{product['store']}::{product['id']}") if matches else [],
        "core_token": product.get("core_token"),
    }


def sorted_products(items: list[dict], sort: str) -> list[dict]:
    import re

    def price(product: dict) -> float:
        return product["usd"] if product["usd"] is not None else float("inf")

    def name_key(product: dict) -> str:
        return re.sub(r"\s+", " ", product.get("name") or "").lower()

    if sort == "price_asc":
        return sorted(items, key=price)
    if sort == "price_desc":
        return sorted(items, key=price, reverse=True)
    if sort == "name":
        return sorted(items, key=name_key)
    if sort == "stock":
        return sorted(items, key=lambda p: (p.get("in_stock") is not True, name_key(p)))
    if sort == "matches":
        return sorted(items, key=lambda p: (-p.get("matches", 0), name_key(p)))
    return items  # relevance order


def filter_products(index: CatalogIndex, params: dict) -> list[dict]:
    q = (params.get("q") or "").strip().lower()
    tokens = [t for t in re.split(r"[\s,]+", q) if len(t) > 1]
    store = params.get("store") or ""
    category = params.get("category") or ""
    brand = params.get("brand") or ""
    stock = params.get("stock") or ""
    only = params.get("only") or ""

    items = []
    for product in index.products:
        if store and product["store"] != store:
            continue
        if category and (product.get("category") or "—") != category:
            continue
        if brand and (product.get("brand") or "") != brand:
            continue
        if stock == "in" and product.get("in_stock") is not True:
            continue
        if stock == "out" and product.get("in_stock") is not False:
            continue
        if tokens:
            haystack = " ".join(
                str(x)
                for x in (
                    product.get("name"),
                    product.get("brand"),
                    product.get("category"),
                    product.get("sku"),
                    " ".join(product.get("tags") or []),
                    " ".join((product.get("specs") or {}).keys()),
                    " ".join(str(v) for v in (product.get("specs") or {}).values()),
                    product.get("core_token"),
                    product.get("store_name"),
                )
            ).lower()
            # every word must appear somewhere ("ryzen 7500" → "Ryzen 5 7500F Tray")
            if not all(token in haystack for token in tokens):
                continue
        items.append(product)

    if only == "duplicates":
        wanted = {k for group in index.duplicates() for k in [f"{p['store']}::{p['id']}" for p in group]}
        items = [p for p in items if f"{p['store']}::{p['id']}" in wanted]

    for product in items:
        key = f"{product['store']}::{product['id']}"
        product["matches"] = max(0, len(index.group_of(key)) - 1)
    return items


# ------------------------------------------------------------------ handler

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CatalogCompare/1.0"

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        sys.stderr.write("  %s %s\n" % (self.log_date_time_string(), fmt % args))

    # -- helpers
    def send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors()
        self.end_headers()
        self.wfile.write(body)

    def send_cors(self) -> None:
        # lets the exported single-file build (opened via file://) drive the API
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except ValueError:
            return {}

    def send_static(self, path: Path) -> None:
        if not path.is_file():
            self.send_error(404)
            return
        body = path.read_bytes()
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if "text" in ctype or "json" in ctype else ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_cors()
        self.end_headers()
        self.wfile.write(body)

    # -- routing
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if route in ("/", "/index.html"):
            return self.send_static(STATIC / "index.html")
        if route in ("/sourcing", "/sourcing.html"):
            return self.send_static(STATIC / "sourcing.html")
        if route.startswith("/static/"):
            return self.send_static(STATIC / route[len("/static/") :])
        if route == "/api/state":
            return self.api_state()
        if route == "/api/products":
            return self.api_products(params)
        if route == "/api/kings":
            return self.api_kings(params)
        if route.startswith("/api/product/"):
            return self.api_product(route.rsplit("/", 2)[-2], route.rsplit("/", 1)[-1])
        if route == "/api/job":
            return self.send_json(_job.payload() if _job else {"status": "idle"})
        if route == "/api/job/stream":
            return self.api_job_stream()
        if route == "/api/sourcing/stores":
            return self.api_sourcing_stores()
        if route == "/api/sourcing/search":
            return self.api_sourcing_search(params)
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        route = urllib.parse.urlparse(self.path).path
        body = self.read_body()
        if route == "/api/compare":
            return self.api_compare(body)
        if route == "/api/fetch":
            return self.api_fetch(body)
        if route == "/api/rate":
            return self.api_rate(body)
        if route == "/api/sourcing/search":
            return self.api_sourcing_search(body)
        self.send_error(404)

    # -- endpoints
    def api_state(self) -> None:
        index = get_index()
        groups = index.duplicates()
        stamp = DATA_FILE.stat().st_mtime if DATA_FILE.exists() else 0
        self.send_json(
            {
                "stores": index.facets()["stores"],
                "facets": index.facets(),
                "total": len(index.products),
                "duplicate_groups": len(groups),
                "products_with_matches": sum(len(g) for g in groups),
                "rate": index.rate,
                "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else None,
                "fetching": bool(_job and _job.status == "running"),
            }
        )

    def api_products(self, params: dict) -> None:
        index = get_index()
        items = filter_products(index, params)
        total = len(items)
        items = sorted_products(items, params.get("sort") or "relevance")
        page = max(1, int(params.get("page") or 1))
        per_page = min(60, max(1, int(params.get("per_page") or 24)))
        window = items[(page - 1) * per_page : page * per_page]
        self.send_json(
            {
                "total": total,
                "page": page,
                "per_page": per_page,
                "pages": max(1, -(-total // per_page)),
                "results": [public_product(index, p, matches=p.get("matches", 0)) for p in window],
            }
        )

    def api_kings(self, params: dict) -> None:
        from webapp.compare import category_kings

        index = get_index()
        try:
            rate = float(params.get("rate") or index.rate)
        except (TypeError, ValueError):
            rate = index.rate
        self.send_json(category_kings(index.products, rate=rate))

    def api_product(self, store: str, product_id: str) -> None:
        index = get_index()
        key = f"{store}::{product_id}"
        product = index.get(key)
        if product is None:
            return self.send_json({"error": "not found"}, 404)
        payload = public_product(index, product, matches=len(index.matches(key)))
        payload["specs"] = product.get("specs") or {}
        payload["description_html"] = product.get("description_html")
        payload["extra"] = product.get("extra") or {}
        payload["matches_list"] = [
            {
                **public_product(index, other),
                "similarity": round(_similarity(product, other), 2),
                "warnings": variant_warnings(product, other),
            }
            for other in index.matches(key)
        ]
        self.send_json(payload)

    def api_compare(self, body: dict) -> None:
        index = get_index()
        keys = [k for k in (body.get("keys") or []) if index.get(k)]
        if not keys:
            return self.send_json({"error": "no valid products"}, 400)
        rate = float(body.get("rate") or index.rate)
        products = [index.get(k) for k in keys]
        result = compare_products(products, rate=rate)
        base = products[0]
        for card in result["cards"]:
            card["warnings"] = variant_warnings(base, index.get(card["key"]))
        self.send_json(result)

    def api_fetch(self, body: dict) -> None:
        global _job
        if _job and _job.status == "running":
            return self.send_json({"error": "a fetch is already running"}, 409)
        stores = body.get("stores") or []
        valid = {"pcmaster", "shopmmi", "crown", "gamearena"}
        stores = [s for s in stores if s in valid] or sorted(valid)
        _job = Job(stores)
        _job.thread.start()
        self.send_json(_job.payload())

    def api_rate(self, body: dict) -> None:
        try:
            value = float(body.get("rate"))
        except (TypeError, ValueError):
            return self.send_json({"error": "invalid rate"}, 400)
        if not 0.1 <= value <= 100:
            return self.send_json({"error": "rate out of range"}, 400)
        save_rate(value)
        with _lock:
            if _index is not None:
                _index.rate = value
        self.send_json({"rate": value})

    def api_sourcing_stores(self) -> None:
        from scraper.uae_sourcing import STORES  # noqa: PLC0415

        self.send_json(
            {
                "stores": [
                    {
                        "key": key,
                        "name": entry["name"],
                        "home": entry["home"],
                        "live": entry["kind"] not in ("link",),
                        "note": entry.get("note"),
                    }
                    for key, entry in STORES.items()
                ]
            }
        )

    def api_sourcing_search(self, body: dict) -> None:
        from scraper.uae_sourcing import STORES, search_all  # noqa: PLC0415

        query = str(body.get("q") or body.get("query") or "").strip()
        if not query:
            return self.send_json({"error": "missing q"}, 400)
        raw_stores = body.get("stores") or ""
        if isinstance(raw_stores, str):
            wanted = [s.strip() for s in raw_stores.split(",") if s.strip() in STORES]
        else:
            wanted = [s for s in raw_stores if s in STORES]
        try:
            limit = min(12, max(1, int(body.get("limit") or body.get("per_store") or 8)))
        except (TypeError, ValueError):
            limit = 8
        try:
            payload = search_all(query, stores=wanted or None, per_store=limit)
        except Exception as exc:  # noqa: BLE001
            return self.send_json({"error": str(exc)[:200]}, 502)
        self.send_json(payload)

    def api_job_stream(self) -> None:
        if _job is None:
            return self.send_json({"error": "no job"}, 404)
        sink = _job.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_cors()
        self.end_headers()
        try:
            while True:
                try:
                    line = sink.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                if line is None:
                    self.wfile.write(b"event: done\ndata: {}\n\n")
                    self.wfile.flush()
                    break
                self.wfile.write(f"data: {json.dumps(line)}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            _job.unsubscribe(sink)


def _similarity(a: dict, b: dict) -> float:
    from webapp.compare import similarity

    return similarity(a, b)


def main() -> int:
    import os as _os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(_os.environ.get("PORT", 8770)))
    parser.add_argument("--host", default=_os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--open", action="store_true", help="open the browser on start")
    args = parser.parse_args()

    if not DATA_FILE.exists():
        print("No catalogue yet. Start the site and press “Fetch”, or run:\n  python3 main.py")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    url = f"http://{args.host}:{args.port}"
    print(f"\n  Catalog comparison site → {url}\n  Sourcing page → {url}/sourcing\n  (ctrl-c to stop)\n", flush=True)
    if args.open:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())