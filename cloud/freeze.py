"""Freeze a FastAPI dashboard into static files for Cloudflare Pages.

Every API URL the dashboard reads is requested in-process (FastAPI TestClient) and its
JSON written to ``<out>/data/<name>.json``; ``static_shim.js`` answers the browser's
``fetch("/api/...")`` calls from those files. The page and its assets are copied with
absolute ``/static/`` paths made relative, so the site works under any sub-path.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Iterable

CLOUD = Path(__file__).resolve().parent


def fname(url: str) -> str:
    """Must match static_shim.js."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", url.removeprefix("/api/")) + ".json"


def write_json(out: Path, name: str, data: Any) -> None:
    path = out / "data" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":"), default=str), encoding="utf-8")


def freeze_urls(client: Any, urls: Iterable[str], out: Path) -> dict[str, int]:
    ok = failed = 0
    for url in urls:
        r = client.get(url)
        if r.status_code == 200:
            write_json(out, fname(url), r.json())
            ok += 1
        else:
            failed += 1
            print(f"  freeze: {url} -> HTTP {r.status_code}")
    return {"ok": ok, "failed": failed}


def copy_page(static_dir: Path, out: Path, index_name: str = "index.html",
              extra_scripts: list[str] | None = None, extra_css: str = "", meta: dict | None = None) -> None:
    """Copy the dashboard's static folder + index, injecting the snapshot shim."""
    dest = out / "static"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(static_dir, dest, ignore=shutil.ignore_patterns(index_name))
    shutil.copy(CLOUD / "static_shim.js", out / "static_shim.js")
    html = (static_dir / index_name).read_text(encoding="utf-8")
    html = html.replace('"/static/', '"static/').replace("'/static/", "'static/")
    snapshot = {"built_at": time.time(), **(meta or {})}
    inject = (f"<script>window.STATIC_SNAPSHOT = {json.dumps(snapshot)};</script>\n"
              '<script src="static_shim.js"></script>\n'
              + "".join(f'<script src="{s}"></script>\n' for s in (extra_scripts or []))
              + (f"<style>{extra_css}</style>\n" if extra_css else ""))
    # before the first <script> so the shim wins over the app's fetch calls
    pos = html.find("<script")
    html = html[:pos] + inject + html[pos:] if pos >= 0 else html.replace("</head>", inject + "</head>")
    (out / "index.html").write_text(html, encoding="utf-8")
