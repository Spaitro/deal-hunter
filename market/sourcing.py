#!/usr/bin/env python3
"""Live UAE sourcing — best price for a product across 40 gaming stores.

Usage:
    python3 sourcing.py "RTX 4060"
    python3 sourcing.py "Ryzen 7 9800X3D" --stores vektra amazon_ae anigma --limit 5
    python3 sourcing.py "RTX 4060" --json
    python3 sourcing.py --list-stores
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scraper.uae_sourcing import AED_TO_USD, STORES, search_all  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="", help="product name to source")
    parser.add_argument("--stores", nargs="*", default=None, choices=list(STORES),
                        help="subset of stores (default: all 40)")
    parser.add_argument("--limit", type=int, default=8, help="results per store (default: 8)")
    parser.add_argument("--json", action="store_true", help="print the full JSON payload")
    parser.add_argument("--list-stores", action="store_true", help="list the 40 stores and exit")
    args = parser.parse_args(argv)

    if args.list_stores:
        for key, entry in STORES.items():
            mode = {"link": "browser link"}.get(entry["kind"], "live search")
            print(f"  {key:<14} {entry['name']:<22} {entry['home']}  [{mode}]")
        return 0

    if not args.query.strip():
        parser.error("give me a product name, e.g.  python3 sourcing.py \"RTX 4060\"")

    result = search_all(args.query, stores=args.stores, per_store=args.limit)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"\n  Sourcing: {result['query']}  (1 AED = {AED_TO_USD} USD)")
    print("  " + "=" * 66)
    for line in result["verdict"]["lines"]:
        print(f"  • {line}")
    print("  " + "-" * 66)
    for hit in result["hits"]:
        if hit.get("price"):
            stock = " ✓" if hit.get("in_stock") is True else (" ✗" if hit.get("in_stock") is False else "")
            print(f"  AED {hit['price']:>10,.2f}  (${hit['usd']:>9,.2f}){stock}  {hit['store_name']:<22}  {hit['name'][:52]}")
            if hit.get("note"):
                print(f"  {'':<24}  [{hit['note']}]")
            print(f"  {'':<20}  {hit['url'][:78]}")
    print("  " + "-" * 66)
    print("  Also check in your browser (bot-protected stores):")
    for key, info in result["stores"].items():
        if not info["priced"]:
            print(f"    {info['name']:<20}  {info['search_page']}")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
