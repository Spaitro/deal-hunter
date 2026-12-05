#!/usr/bin/env python3
"""Archive the full product catalog of pcmaster.ly, shopmmi.com, crown.ly and gamearena.ly.

Usage:
    python3 main.py                      # scrape everything into ./out
    python3 main.py --stores crown       # a single store
    python3 main.py --images            # also download product images
    python3 main.py --delay 0.8 --workers 4
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

from scraper import SOURCES, fetch
from scraper.http import HttpClient
from scraper.models import Product
from scraper.report import (
    build_summary,
    build_verification,
    write_categories,
    write_csv,
    write_html,
    write_json,
)

log = logging.getLogger("catalog")


def download_images(products: list[Product], out_dir: Path, client: HttpClient, workers: int = 8) -> int:
    jobs: list[tuple[Product, str]] = []
    for product in products:
        folder = out_dir / product.store / (product.id or product.slug or "item")
        for index, url in enumerate(product.images):
            jobs.append((folder / f"{index:02d}{Path(url.split('?')[0]).suffix or '.jpg'}", url))
    saved = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for path, url in jobs:
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            futures[pool.submit(_download, client, url, path)] = path
        for future in concurrent.futures.as_completed(futures):
            if future.result():
                saved += 1
    log.info("images: %s/%s downloaded", saved, len(futures))
    return saved


def _download(client: HttpClient, url: str, path: Path) -> bool:
    try:
        response = client.get(url)
        response.raise_for_status()
        path.write_bytes(response.content)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("image failed %s (%s)", url, exc)
        return False


def localise_image_paths(products: list[Product], out_dir: Path) -> None:
    """Rewrite remote image URLs to local files once they exist."""
    for product in products:
        folder = out_dir / product.store / (product.id or product.slug or "item")
        local = []
        for index, url in enumerate(product.images):
            suffix = Path(url.split("?")[0]).suffix or ".jpg"
            candidate = folder / f"{index:02d}{suffix}"
            if candidate.exists():
                local.append(candidate.relative_to(out_dir).as_posix())
        if local:
            product.extra["local_images"] = local


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stores", nargs="*", default=list(SOURCES), choices=list(SOURCES))
    parser.add_argument("--out", default="out", help="output directory (default: ./out)")
    parser.add_argument("--delay", type=float, default=0.4, help="min seconds between requests per host")
    parser.add_argument("--workers", type=int, default=6, help="parallel page fetches")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--images", action="store_true", help="download product images too")
    parser.add_argument("--title", default="PC Master · Shop MMI · Crown")
    parser.add_argument("--no-site", action="store_true", help="skip rebuilding catalog.html")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-9s %(message)s",
        datefmt="%H:%M:%S",
    )

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    client = HttpClient(min_interval=args.delay, timeout=args.timeout, retries=args.retries)

    all_products: list[Product] = []
    all_meta: dict[str, object] = {}
    failures: list[str] = []

    for store in args.stores:
        label = SOURCES[store]["label"]
        log.info("=== %s", label)
        started = time.time()
        try:
            products, meta = fetch(store, client, workers=args.workers)
        except Exception as exc:  # noqa: BLE001 - keep going with other stores
            log.error("%s failed: %s", store, exc)
            failures.append(store)
            continue
        extra = SOURCES[store]["extras"]
        if extra:
            meta["extras"] = extra(client)

        local = [p for p in products if p.name]
        missing = len(products) - len(local)
        log.info(
            "%s: %s products in %.1fs (missing name: %s)",
            store,
            len(local),
            time.time() - started,
            missing,
        )
        all_products += local
        all_meta[store] = meta
        write_json(out_dir / f"{store}_products.json", [p.to_dict() for p in local])
        write_csv(out_dir / f"{store}_products.csv", local)
        write_categories(out_dir / f"{store}_categories.csv", meta, store)

    # Reuse the previous snapshot for stores that were not part of this run, so a
    # single-store fetch never shrinks the merged catalogue.
    previous_meta: dict[str, object] = {}
    summary_path = out_dir / "summary.json"
    if summary_path.exists():
        try:
            previous_meta = json.loads(summary_path.read_text(encoding="utf-8")).get("sources", {})
        except (ValueError, OSError):
            previous_meta = {}
    reused: list[str] = []
    for store in SOURCES:
        if store in all_meta:
            continue
        cache = out_dir / f"{store}_products.json"
        if not cache.exists():
            continue
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        cached = [Product(**item) for item in cached if isinstance(item, dict)]
        if not cached:
            continue
        all_products += cached
        reused.append(f"{store} ({len(cached)})")
        if store in previous_meta:
            all_meta[store] = previous_meta[store]
    if reused:
        log.info("reused cached snapshots for: %s", ", ".join(reused))

    if args.images and all_products:
        download_images(all_products, out_dir / "images", client)
        localise_image_paths(all_products, out_dir)

    all_products.sort(key=lambda p: (p.store, p.category or "", p.name))
    write_json(out_dir / "all_products.json", [p.to_dict() for p in all_products])
    write_csv(out_dir / "all_products.csv", all_products)
    summary = build_summary(all_products)
    summary["sources"] = all_meta
    summary["failed_sources"] = failures
    summary["fetched_this_run"] = list(args.stores)
    summary["reused_from_cache"] = reused
    summary["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    write_json(out_dir / "summary.json", summary)
    verification = build_verification(all_products, all_meta, failures)
    write_json(out_dir / "verification.json", verification)
    write_html(out_dir / "catalog.html", all_products, args.title)

    print("\n" + "=" * 62)
    print(f"TOTAL: {len(all_products)} products -> {out_dir.resolve()}")
    for store_info in summary["stores"]:
        print(
            f"  - {store_info['store_name']:<22} {store_info['products']:>4} products"
            f" | in stock {store_info['in_stock']:>4} | images {store_info['images']:>5}"
            f" | categories {len(store_info['categories']):>3}"
        )
    print("  files: all_products.json / all_products.csv / catalog.html / summary.json")
    print("  verification:")
    for store, check in verification["checks"].items():
        status = "OK" if check["complete"] else "CHECK"
        detail = "" if check["complete"] else " -> " + "; ".join(check["issues"])
        print(f"    [{status}] {store}: {check['products_scraped']} products{detail}")
    if failures:
        print(f"  !! failed sources: {', '.join(failures)}")
    print("=" * 62)

    builder = Path(__file__).resolve().parent / "webapp" / "build_singlefile.py"
    if builder.exists() and not args.no_site:
        log.info("rebuilding the single-file site (catalog.html)")
        result = subprocess.run(
            [sys.executable, str(builder)],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            print(result.stdout.strip().splitlines()[0])
        else:
            log.warning("single-file build failed: %s", result.stderr.strip()[:200])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())