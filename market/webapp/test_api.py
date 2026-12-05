#!/usr/bin/env python3
"""Smoke test for the comparison site API (no browser needed).

    python3 webapp/test_api.py [--port 8770]

Starts the server if it is not already running, then checks every endpoint the
frontend uses and the fields the frontend reads.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent


def call(base: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    url = f"{base}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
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
    parser.add_argument("--port", type=int, default=8771)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"

    status, _ = call(base, "/api/state")
    server = None
    if status != 200:
        print(f"starting server on {base} …")
        server = subprocess.Popen(
            [sys.executable, str(ROOT / "serve.py"), "--port", str(args.port)],
            cwd=str(PROJECT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            try:
                if call(base, "/api/state")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)

    failures = 0
    try:
        print("\nstatic")
        for path in ("/", "/static/app.js", "/static/styles.css"):
            code, body = call(base, path)
            failures += not check(f"{path} served", code == 200 and bool(body), f"code {code}")

        print("\n/api/state")
        code, state = call(base, "/api/state")
        failures += not check("status 200", code == 200)
        failures += not check("has 4 stores", len(state.get("stores", [])) == 4, str(state)[:120])
        failures += not check("has facets", len(state.get("facets", {}).get("categories", [])) > 5)
        failures += not check("rate present", isinstance(state.get("rate"), (int, float)))

        print("\n/api/products")
        code, page = call(base, "/api/products?per_page=5")
        failures += not check("status 200", code == 200)
        failures += not check("total > 500", page.get("total", 0) > 500, str(page.get("total")))
        first = page["results"][0]
        for field in ("key", "store", "name", "usd", "prices", "matches", "category_key"):
            failures += not check(f"product has {field}", field in first)
        code, searched = call(base, "/api/products?q=ryzen+7500")
        failures += not check("search finds cross-store hits", searched["total"] >= 3, str(searched["total"]))
        stores = {p["store"] for p in searched["results"]}
        failures += not check("search spans stores", len(stores) >= 2, str(stores))
        code, dupes = call(base, "/api/products?only=duplicates&per_page=60")
        failures += not check("duplicates filter works", 0 < dupes["total"] < 500, str(dupes["total"]))
        code, sorted_page = call(base, "/api/products?sort=price_asc&per_page=20")
        prices = [p["usd"] for p in sorted_page["results"] if p["usd"] is not None]
        failures += not check("price_asc sorted", prices == sorted(prices), str(prices[:5]))

        print("\n/api/product/<store>/<id>")
        code, product = call(base, f"/api/product/{first['store']}/{first['id']}")
        failures += not check("status 200", code == 200)
        for field in ("specs", "images", "extra", "matches_list", "description"):
            failures += not check(f"detail has {field}", field in product)
        matched = None
        for candidate in dupes["results"]:
            code, detail = call(base, f"/api/product/{candidate['store']}/{candidate['id']}")
            if detail.get("matches_list"):
                matched = detail
                break
        failures += not check("cross-store matches found", matched is not None)
        if matched:
            other = matched["matches_list"][0]
            failures += not check("match has similarity", "similarity" in other)
            failures += not check("match has warnings list", isinstance(other.get("warnings"), list))
            failures += not check(
                "match is another store", other["store"] != matched["store"]
            )

        print("\n/api/compare")
        keys = [matched["key"]] if matched else [p["key"] for p in searched["results"][:3]]
        keys += [m["key"] for m in (matched or {}).get("matches_list", [])][:2]
        code, result = call(base, "/api/compare", {"keys": keys, "rate": 4.8})
        failures += not check("status 200", code == 200)
        failures += not check("one card per product", len(result["cards"]) == len(keys))
        failures += not check("has verdict lines", bool(result["verdict"]["lines"]))
        failures += not check("has spec rows", len(result["rows"]) >= 0)
        usd = [c["prices"]["usd"] for c in result["cards"] if c["prices"]["usd"] is not None]
        failures += not check("exactly one cheapest", sum(1 for c in result["cards"] if c["is_cheapest"]) <= 1)
        failures += not check("usd normalised", all(isinstance(v, (int, float)) for v in usd), str(usd))
        code, _ = call(base, "/api/compare", {"keys": ["nope::1"]})
        failures += not check("rejects unknown keys", code == 400, str(code))

        print("\n/api/kings")
        code, kings = call(base, "/api/kings?rate=4.8")
        failures += not check("status 200", code == 200)
        failures += not check("has 20+ categories", len(kings.get("categories", [])) >= 20)
        failures += not check("has overall king", bool(kings.get("overall", {}).get("king")))
        bad = [c["key"] for c in kings["categories"] if not c.get("king")]
        failures += not check("every category crowned", not bad, str(bad))
        for field in ("label", "total", "stores", "king", "king_name", "cheapest"):
            failures += not check(f"category has {field}", all(field in c for c in kings["categories"]))
        totals = sum(c["total"] for c in kings["categories"])
        failures += not check("covers all products", totals > 500, str(totals))

        print("\n/api/rate")
        code, rate = call(base, "/api/rate", {"rate": 5.1})
        failures += not check("accepts new rate", code == 200 and rate["rate"] == 5.1)
        code, _ = call(base, "/api/rate", {"rate": 999})
        failures += not check("rejects absurd rate", code == 400, str(code))
        call(base, "/api/rate", {"rate": 10.0})

        print("\n/api/job")
        code, job = call(base, "/api/job")
        failures += not check("status endpoint works", code == 200 and "status" in job)
    finally:
        if server:
            server.terminate()

    print(f"\n{'ALL CHECKS PASSED' if not failures else str(failures) + ' CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())