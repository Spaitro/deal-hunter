#!/usr/bin/env python3
"""Smoke test for the UAE sourcing API (no browser needed).

    python3 webapp/test_sourcing.py [--port 8772]

Starts the server if needed, then checks /api/sourcing/* end to end.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent

# A cold search pays one serialised stealth-browser render per walled store
# (Noon / Gear-Up / Geekay / Newegg / HCOM / Tradeling / Gegroup), so the
# first query is slow.
TIMEOUT = int(os.environ.get("SOURCING_TEST_TIMEOUT", "420"))


def call(base: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    url = f"{base}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read().decode()
            ctype = response.headers.get("Content-Type", "")
            return response.status, (json.loads(body) if "json" in ctype else body)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:200]
    except (urllib.error.URLError, OSError):
        return 0, "server not reachable"


def check(name: str, condition: bool, detail: str = "") -> bool:
    print(f"  {'PASS' if condition else 'FAIL'}  {name}{'' if condition else '  → ' + detail}")
    return condition


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8772)
    parser.add_argument("--query", default="RTX 4060")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"

    status, _ = call(base, "/api/sourcing/stores")
    server = None
    if status != 200:
        print(f"starting server on {base} …")
        server = subprocess.Popen(
            [sys.executable, str(ROOT / "serve.py"), "--port", str(args.port)],
            cwd=str(PROJECT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(20):
            try:
                if call(base, "/api/sourcing/stores")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)

    failures = 0
    try:
        print("\n/sourcing page")
        code, body = call(base, "/sourcing")
        failures += not check("page served", code == 200 and "UAE Sourcing" in str(body), f"code {code}")

        print("\n/api/sourcing/stores")
        code, data = call(base, "/api/sourcing/stores")
        failures += not check("status 200", code == 200)
        failures += not check("40 stores", len(data.get("stores", [])) == 40, str(data)[:150])
        live = [s for s in data["stores"] if s["live"]]
        failures += not check("29 live search stores", len(live) == 29, str(len(live)))
        failures += not check("store has home", all(s.get("home", "").startswith("http") for s in data["stores"]))

        print(f"\n/api/sourcing/search?q={args.query} (live, ~30s)")
        import urllib.parse as _up

        code, result = call(base, f"/api/sourcing/search?q={_up.quote(args.query)}&limit=4")
        failures += not check("status 200", code == 200, str(result)[:150])
        failures += not check("has verdict lines", bool(result.get("verdict", {}).get("lines")))
        failures += not check("has ranked hits", len(result.get("hits", [])) > 5, str(len(result.get("hits", []))))
        priced = [h for h in result["hits"] if h.get("price")]
        failures += not check("live prices found", len(priced) >= 8, str(len(priced)))
        failures += not check("8+ stores priced",
                              sum(1 for s in result["stores"].values() if s["priced"]) >= 8)
        for field in ("store", "store_name", "name", "price", "currency", "url", "relevance"):
            failures += not check(f"hit has {field}", field in priced[0])
        failures += not check("currency is AED", all(h["currency"] == "AED" for h in priced))
        failures += not check("hit has usd conversion",
                              all(h.get("usd") == round(h["price"] * result["usd_rate"], 2) for h in priced),
                              str(priced[0])[:160])
        failures += not check("usd_rate is 0.27", result.get("usd_rate") == 0.27, str(result.get("usd_rate")))
        cheapest = result["verdict"].get("cheapest") or {}
        failures += not check("verdict names a cheapest store", bool(cheapest.get("store_name")),
                              str(cheapest)[:120])
        failures += not check("cheapest price matches a hit",
                              any(h["price"] == cheapest.get("price") for h in priced))
        links = [s for s in result["stores"].values() if not s["priced"]]
        failures += not check("blocked stores still give browser links",
                              all("http" in s["search_page"] for s in links))

        print("\nPOST /api/sourcing/search + store filter")
        code, filtered = call(base, "/api/sourcing/search",
                              {"q": args.query, "stores": ["vektra", "anigma"], "limit": 2})
        failures += not check("status 200", code == 200)
        failures += not check("only wanted stores queried",
                              set(filtered["stores"]) == {"vektra", "anigma"}, str(list(filtered["stores"])))
        code, bad = call(base, "/api/sourcing/search?q=")
        failures += not check("empty query rejected", code == 400, str(code))
    finally:
        if server:
            server.terminate()

    print(f"\n{'ALL SOURCING CHECKS PASSED' if not failures else str(failures) + ' CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
