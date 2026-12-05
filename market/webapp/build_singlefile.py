#!/usr/bin/env python3
"""Export the whole site as ONE self-contained HTML file.

    python3 webapp/build_singlefile.py [-o catalog.html] [--strip]

The result opens straight from disk (file://) — no server, no build step — with
all 533 products embedded, the full comparison engine, and live fetch buttons
that delegate to the local server when it happens to be running.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
STATIC = ROOT / "static"
DATA = PROJECT / "out" / "all_products.json"
SUMMARY = PROJECT / "out" / "summary.json"


def strip_field(value):
    """Drop the heavy per-listing fields the UI never reads."""
    if isinstance(value, dict):
        return {k: strip_field(v) for k, v in value.items() if k not in {"description_html"}}
    if isinstance(value, list):
        return [strip_field(v) for v in value]
    return value


def build(output: Path, light: bool) -> None:
    if not DATA.exists():
        sys.exit("No catalogue yet — run `python3 main.py` first.")

    products = json.loads(DATA.read_text(encoding="utf-8"))
    if light:
        products = [strip_field(p) for p in products]
    payload = json.dumps(products, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    summary = {}
    if SUMMARY.exists():
        summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    html = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    local_api = (STATIC / "local_api.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")

    built_at = summary.get("generated_at") or time.strftime("%Y-%m-%d %H:%M")

    def script(code: str) -> str:
        # keep </script> sequences from terminating the inline block early
        return "<script>\n" + code.replace("</script>", "<\\/script>") + "\n</script>"

    out = html.replace(
        '<link rel="stylesheet" href="/static/styles.css">',
        f"<style>\n{css}\n</style>",
    )
    out = out.replace("<title>Atlas — cross-store catalog compare</title>",
                      f"<title>Atlas — catalog compare ({len(products)} products)</title>")
    # embed data + engine before the app boots
    out = out.replace(
        '<script src="/static/app.js"></script>',
        "\n".join(
            [
                script(f"window.__BUILT_AT__ = {json.dumps(built_at)};"),
                script(f"window.__PROJECT_DIR__ = {json.dumps(str(PROJECT))};"),
                script("window.__SERVER_URL__ = 'http://127.0.0.1:8770';"),
                script(f"window.__CATALOG_DATA__ = {payload};"),
                script(local_api),
                script(app),
            ]
        ),
    )
    # a note in the header that this is the offline snapshot
    out = out.replace(
        "<div class=\"search\">",
        "<div class=\"offline-tag\" title=\"This file has the catalogue baked in. "
        "Fetch buttons use the local server when it is running.\">offline snapshot · "
        f"{built_at}</div>\n  <div class=\"search\">",
    )

    output.write_text(out, encoding="utf-8")
    size = output.stat().st_size / 1024 / 1024
    print(
        f"wrote {output}  ({size:.1f} MB)\n"
        f"  {len(products)} products · {len(groups_note(products))} match groups\n"
        f"  built at {built_at}\n"
        "  open it by double-clicking the file"
    )


def groups_note(products: list[dict]) -> list[str]:
    sys.path.insert(0, str(PROJECT))
    from webapp.compare import CatalogIndex  # noqa: PLC0415

    return [str(len(g)) for g in CatalogIndex(products).duplicates()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default=str(PROJECT / "catalog.html"))
    parser.add_argument("--strip", action="store_true", help="drop description_html to shrink the file")
    args = parser.parse_args()
    build(Path(args.output), args.strip)
    return 0


if __name__ == "__main__":
    sys.exit(main())