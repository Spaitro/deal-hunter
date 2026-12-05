"""One scheduled cloud pass: run whatever is due, then build the site.

    python cloud/run_all.py [--state state] [--force market,catalog]

  Best Buy open-box   every pass   (workflow runs every 15 min)
  UAE / Libya tracker every ~hour
  Libya catalog       every ~6 hours (full store catalogs)

Everything lives under state/ (restored/saved by the workflow cache);
the deployable site is state/site/.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVERY = {"bestbuy": 0, "market": 55 * 60, "catalog": 6 * 3600 - 300}
TIMEOUT = {"bestbuy": 8 * 60, "market": 35 * 60, "catalog": 25 * 60}


def run(cmd: list[str], timeout: int, cwd: Path = ROOT) -> bool:
    print(f"\n$ {' '.join(cmd)}", flush=True)
    try:
        return subprocess.run(cmd, cwd=cwd, timeout=timeout).returncode == 0
    except subprocess.TimeoutExpired:
        print(f"!! timed out after {timeout}s")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state")
    ap.add_argument("--force", default="", help="comma list of parts to run regardless of schedule")
    args = ap.parse_args()
    state = (ROOT / args.state).resolve()
    site = state / "site"
    site.mkdir(parents=True, exist_ok=True)
    stamps_file = state / "stamps.json"
    stamps = json.loads(stamps_file.read_text()) if stamps_file.exists() else {}
    forced = {p for p in args.force.split(",") if p}
    py = sys.executable
    # the archiver writes market/out and the single-file builder reads it; keep it in state/
    # so a store that errors in one run falls back to its previous data instead of vanishing
    keep = state / "catalog_out"
    keep.mkdir(exist_ok=True)
    link = ROOT / "market" / "out"
    if not link.is_symlink():
        if link.exists():
            import shutil
            shutil.rmtree(link)
        link.symlink_to(keep, target_is_directory=True)

    def due(part: str) -> bool:
        return part in forced or time.time() - stamps.get(part, {}).get("at", 0) >= EVERY[part]

    jobs = {
        "bestbuy": lambda: run([py, "cloud/run_bestbuy.py", "--state", str(state), "--out", str(site / "bestbuy")],
                               TIMEOUT["bestbuy"]),
        "market": lambda: run([py, "cloud/run_market.py", "--state", str(state), "--out", str(site / "market")],
                              TIMEOUT["market"]),
        "catalog": lambda: (
            # a single failing store makes the archiver exit non-zero; build from whatever it saved
            (run([py, "main.py", "--out", "out", "--no-site"], TIMEOUT["catalog"], cwd=ROOT / "market")
             or (keep / "all_products.json").exists())
            and run([py, "webapp/build_singlefile.py", "-o", str(site / "catalog" / "index.html"), "--strip"],
                    300, cwd=ROOT / "market")),
    }
    for part, job in jobs.items():
        if not due(part):
            continue
        (site / part).mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        ok = job()
        prev = stamps.get(part, {})
        stamps[part] = {"at": time.time() if ok else prev.get("at", 0), "ok": ok,
                        "tried": time.time(), "seconds": round(time.time() - t0),
                        "last_ok": time.time() if ok else prev.get("last_ok")}
        stamps_file.write_text(json.dumps(stamps, indent=1))
    build_landing(site, stamps)
    return 0


CARDS = [
    ("bestbuy", "🛒 Best Buy open-box", "PC parts & gaming monitors — open-box deals scored against the new price, "
     "price history, all-time lows. Scanned every 15 minutes."),
    ("market", "📈 UAE & Libya market tracker", "79 GPU / CPU / RAM / board models across the UAE and Libyan stores "
     "(+ Best Buy) — best price per model, 24h/7d moves, deal ranks vs. market, 30-day typical and used eBay prices."),
    ("catalog", "📚 Libya catalog compare", "Full catalogs of PC Master, Shop MMI, Crown, Game Arena and Best Buy "
     "open-box, matched across stores. Rebuilt every 6 hours."),
]


def build_landing(site: Path, stamps: dict) -> None:
    def when(part: str) -> str:
        ts = stamps.get(part, {}).get("last_ok")
        return f'<span class="when" data-ts="{ts}"></span>' if ts else '<span class="when">first run pending…</span>'

    cards = "".join(
        f'<a class="card" href="{key}/"><h2>{html.escape(title)}</h2><p>{html.escape(desc)}</p>'
        f'<div class="foot">Updated {when(key)}{"" if stamps.get(key, {}).get("ok", True) else " · ⚠ last run failed, showing previous data"}</div></a>'
        for key, title, desc in CARDS if (site / key / "index.html").exists() or key in stamps)
    (site / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Deal Hunter</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🎯</text></svg>">
<style>
body{{margin:0;background:#0b0f16;color:#e6edf5;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}}
main{{max-width:1050px;margin:0 auto;padding:48px 20px}}
h1{{font-size:34px;margin:0}} h1 b{{color:#ffd23f}} .sub{{color:#8a99ad;margin:6px 0 34px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:16px}}
.card{{display:flex;flex-direction:column;background:#141a24;border:1px solid #263142;border-radius:14px;padding:22px;
color:inherit;text-decoration:none;transition:.15s}}
.card:hover{{border-color:#ffd23f;transform:translateY(-3px)}}
.card h2{{margin:0 0 8px;font-size:19px}} .card p{{color:#9fb0c4;margin:0 0 18px;flex:1}}
.foot{{font-size:13px;color:#8a99ad}} .when{{color:#2fd67b;font-weight:600}}
footer{{margin-top:40px;color:#5d6b7e;font-size:12px}}
</style></head><body><main>
<h1>🎯 Deal <b>Hunter</b></h1>
<p class="sub">Open-box & market price watcher — US · UAE · Libya. Updates itself in the cloud; phone alerts via ntfy.</p>
<div class="grid">{cards}</div>
<footer>Prices are snapshots from the stores' public listings and the Best Buy API — always confirm on the store's site before buying.</footer>
</main><script>
for (const el of document.querySelectorAll(".when[data-ts]")) {{
  const s = Date.now() / 1000 - Number(el.dataset.ts);
  el.textContent = s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 172800 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " days ago";
}}
</script></body></html>""", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
