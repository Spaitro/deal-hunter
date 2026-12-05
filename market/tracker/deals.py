"""Deal rating — from mind-blowing to overpriced, with the reasons.

A price is judged against up to four reference points, so the verdict holds
even when one of them is thin or missing:

  Market now       lower quartile of the model's live, buyable listings —
                   what the cheaper stores charge (our data)
  30-day typical   median of the model's daily best price, last 30 days (our data)
  Launch MSRP      from PCPrice.Watch (USD, converted at the AED peg)
  Used market      eBay *sold* prices from PCPrice.Watch (EUR -> AED)

The first three are "what a new one normally costs" and blend into one score
(% vs usual; weights below, missing ones drop out). The score picks the rank:

  Mind-blowing  <= -35%     Crazy deal  <= -22%    Great deal <= -12%
  Good price    <=  -5%     Normal      <   +5%    Above market <= +15%
  Overpriced    beyond

The used market then overrides upward: a NEW part at or under the used median
is at least a Crazy deal, and at or under the used lower quartile (cheaper
than three in four used sales) it is Mind-blowing. That only applies when used
ones really are cheaper than new (not for shortage parts like the RTX 5090),
and the top two ranks need at least two of our references to agree.

PCPrice.Watch publishes one small static JSON per model, refreshed daily; we
fetch each at most every REFRESH_HOURS and keep it in `market_refs` (db.py).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from . import db

log = logging.getLogger("tracker.deals")

SOURCE = "https://www.pcprice.watch"
REFRESH_HOURS = 12
USD_TO_AED = 3.6725            # pegged
EUR_TO_USD_FALLBACK = 1.12     # used only when the FX lookup fails
FX_URL = "https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD"
MIN_SALES = 8                  # fewer sold listings than this is not a market price

WEIGHTS = {"market": 0.35, "history": 0.45, "msrp": 0.2}

# (max % vs usual, key, label) — first match wins; best rank first
TIERS = [
    (-35.0, "mind", "Mind-blowing"),
    (-22.0, "crazy", "Crazy deal"),
    (-12.0, "great", "Great deal"),
    (-5.0, "good", "Good price"),
    (5.0, "normal", "Normal price"),
    (15.0, "high", "Above market"),
    (float("inf"), "over", "Overpriced"),
]

# ------------------------------------------------------------------ model mapping

_REF_ID = re.compile(r"^[a-z0-9_]{2,40}$")


def auto_ref(name: str, category: str) -> str | None:
    """PCPrice.Watch model id for a tracked model, or None when it has no
    equivalent (SO-DIMM, single sticks, Ti/Super variants are checked live)."""
    low = name.lower().replace("×", "x")
    if category == "gpu":
        low = re.sub(r"\b(geforce|radeon|nvidia|amd|intel)\b", " ", low)
        arc = re.search(r"\barc\s*([ab]\d{3})\b", low)
        if arc:
            return f"arc_{arc.group(1)}"
        m = re.search(r"\b(gtx|rtx|rx)\s*(\d{3,4})\s*(ti|super|xtx|xt|gre)?\b", low)
        if m:
            return "".join(p for p in m.groups() if p)
        return None
    if category == "cpu":
        m = re.search(r"core\s*(i[3579])\s*-?\s*(\d{4,5}[a-z]*)", low)
        if m:
            return f"core_{m.group(1)}_{m.group(2)}"
        m = re.search(r"ryzen\s*([3579])\s*(\d{4})([a-z0-9]*)", low)
        if m:
            tier, number, suffix = m.groups()
            # the matcher tracks the X chip for bare 5800/5900/5950 (OEM-only otherwise)
            if not suffix and number in ("5800", "5900", "5950"):
                suffix = "x"
            return f"ryzen_{tier}_{number}{suffix}"
        return None
    if category == "motherboard":
        m = re.fullmatch(r"\s*([abhxz]\d{3}e?)\s*", low)
        return m.group(1) if m else None
    if category == "ram":
        # PCPrice.Watch tracks desktop kits ("16GB (2x8GB)") only
        if "so-dimm" in low or "sodimm" in low:
            return None
        m = re.search(r"(\d+)\s*gb\s*(ddr[45])\s*\(\s*2\s*x", low)
        return f"{m.group(2)}_{m.group(1)}gb" if m else None
    return None


def ref_for(item: dict[str, Any]) -> str | None:
    """The item's override wins: a valid id, or "-" to switch the reference off."""
    override = (item.get("ref_id") or "").strip().lower()
    if override == "-":
        return None
    if override and _REF_ID.match(override):
        return override
    return auto_ref(item["name"], item["category"])


# ------------------------------------------------------------------ fetching

_refresh_lock = threading.Lock()


def _client():
    from scraper.http import HttpClient

    return HttpClient(min_interval=0.6, timeout=20, retries=2, stealth="fast")


def _eur_rate(client) -> float:
    try:
        rate = float(client.get_json(FX_URL)["rates"]["USD"])
        if 0.5 < rate < 2.5:
            return rate
    except Exception as exc:  # noqa: BLE001
        log.warning("EUR rate lookup failed (%s) — using %.2f", exc, EUR_TO_USD_FALLBACK)
    return EUR_TO_USD_FALLBACK


def _pick_period(periods: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Freshest window with enough sales to call it a market price."""
    for key in ("30days", "90days"):
        period = periods.get(key) or {}
        if (period.get("total_sales") or 0) >= MIN_SALES and period.get("median_price"):
            return key, period
    return None


def summarize(sales: dict[str, Any], msrp_usd: float | None, eur_usd: float) -> dict[str, Any]:
    """Compact, AED-converted reference record from a `<id>_sales_data.json`."""
    eur_aed = eur_usd * USD_TO_AED
    aed = lambda v: round(v * eur_aed, 2) if v is not None else None  # noqa: E731
    periods = sales.get("periods") or {}
    out: dict[str, Any] = {
        "msrp_usd": msrp_usd,
        "msrp": round(msrp_usd * USD_TO_AED, 2) if msrp_usd else None,
        "eur_aed": round(eur_aed, 4),
        "updated": sales.get("last_updated"),
        "used": None,
        "history": [],
    }
    picked = _pick_period(periods)
    if picked:
        key, p = picked
        pct = p.get("percentiles") or {}
        out["used"] = {
            "window": key.replace("days", "d"),
            "median": aed(p["median_price"]),
            "p25": aed(pct.get("p25")),
            "p75": aed(pct.get("p75")),
            "sales": p.get("total_sales"),
        }
        month = periods.get("30days") or {}
        quarter = periods.get("90days") or {}
        if (month.get("total_sales") or 0) >= MIN_SALES and (quarter.get("total_sales") or 0) >= MIN_SALES:
            out["used"]["trend_pct"] = round((month["median_price"] - quarter["median_price"])
                                             / quarter["median_price"] * 100, 1)
    hist = (periods.get("all") or {}).get("price_history") or []
    for point in hist[-400:]:
        try:
            ts = int(time.mktime(time.strptime(point["date"], "%Y-%m-%d")))
            out["history"].append([ts, aed(point["price"])])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def refresh(force: bool = False, ref_ids: list[str] | None = None) -> dict[str, int]:
    """Fetch the references that are missing or older than REFRESH_HOURS."""
    if not _refresh_lock.acquire(blocking=False):
        return {"busy": 1}
    try:
        wanted = set(ref_ids or [])
        if not ref_ids:
            for item in db.list_items(enabled_only=True):
                ref = ref_for(item)
                if ref:
                    wanted.add(ref)
        cutoff = db.now() - REFRESH_HOURS * 3600
        fresh = {r["ref_id"] for r in db.rows("SELECT ref_id FROM market_refs WHERE fetched_at >= ?", (cutoff,))}
        todo = sorted(wanted if force else wanted - fresh)
        if not todo:
            return {"fetched": 0, "missing": 0, "failed": 0}
        client = _client()
        eur_usd = _eur_rate(client)
        try:
            msrp_table = client.get_json(f"{SOURCE}/msrp_data.json")
        except Exception as exc:  # noqa: BLE001
            log.warning("MSRP table unavailable: %s", exc)
            msrp_table = {}
        stats = {"fetched": 0, "missing": 0, "failed": 0}
        for ref in todo:
            try:
                response = client.get(f"{SOURCE}/data/{ref}_sales_data.json")
                if response.status_code == 404:
                    record, ok = {"msrp_usd": msrp_table.get(ref)}, 0
                    stats["missing"] += 1
                else:
                    response.raise_for_status()
                    record, ok = summarize(response.json(), msrp_table.get(ref), eur_usd), 1
                    stats["fetched"] += 1
            except Exception as exc:  # noqa: BLE001 - keep the previous record on errors
                log.warning("market ref %s failed: %s", ref, exc)
                stats["failed"] += 1
                continue
            with db.tx() as con:
                con.execute(
                    "INSERT INTO market_refs(ref_id, fetched_at, ok, data) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(ref_id) DO UPDATE SET fetched_at = excluded.fetched_at, "
                    "ok = excluded.ok, data = excluded.data",
                    (ref, db.now(), ok, json.dumps(record)),
                )
        log.info("market references refreshed: %s", stats)
        return stats
    finally:
        _refresh_lock.release()


def refresh_async(**kwargs: Any) -> None:
    threading.Thread(target=refresh, kwargs=kwargs, name="market-refs", daemon=True).start()


def load_refs(ref_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    sql = "SELECT * FROM market_refs WHERE ok = 1"
    params: tuple = ()
    if ref_ids is not None:
        if not ref_ids:
            return {}
        sql += f" AND ref_id IN ({','.join('?' * len(ref_ids))})"
        params = tuple(ref_ids)
    return {r["ref_id"]: {**json.loads(r["data"]), "fetched_at": r["fetched_at"]} for r in db.rows(sql, params)}


# ------------------------------------------------------------------ scoring

def _median(values: list[float]) -> float | None:
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    mid = len(clean) // 2
    return clean[mid] if len(clean) % 2 else (clean[mid - 1] + clean[mid]) / 2


def _quartile(values: list[float]) -> float | None:
    """Lower quartile (linear interpolation) — what the cheaper stores charge."""
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    pos = (len(clean) - 1) * 0.25
    lo = int(pos)
    hi = min(lo + 1, len(clean) - 1)
    return clean[lo] + (clean[hi] - clean[lo]) * (pos - lo)


def history_typical(con, item_id: int, days: int = 30) -> tuple[float | None, int]:
    """Median of the daily-best price over `days`, and how many days it covers."""
    since = db.now() - days * 86400
    daily: dict[int, list[float]] = {}
    for r in con.execute("SELECT ts, best FROM item_snapshots WHERE item_id = ? AND ts >= ? "
                         "AND best IS NOT NULL", (item_id, since)):
        daily.setdefault(r["ts"] // 86400, []).append(r["best"])
    lows = [min(v) for v in daily.values()]
    return _median(lows), len(lows)


def context(con, item: dict[str, Any], refs: dict[str, dict[str, Any]] | None = None,
            prices: list[float] | None = None) -> dict[str, Any]:
    """The reference points for one model; `prices` are its live buyable prices."""
    from .engine import suspect_floor

    if prices is None:
        active = [r["price"] for r in con.execute(
            "SELECT price, in_stock FROM listings WHERE item_id = ? AND status = 'active' "
            "AND ignored = 0 AND price IS NOT NULL", (item["id"],)) if r["in_stock"] != 0]
        floor = suspect_floor(active)
        prices = [p for p in active if p >= floor]
    ref_id = ref_for(item)
    if refs is None:
        refs = load_refs([ref_id] if ref_id else [])
    ref = refs.get(ref_id) if ref_id else None
    typical, days = history_typical(con, item["id"])
    return {
        "ref_id": ref_id,
        "market": _quartile(prices) if len(prices) >= 3 else None,
        "market_median": _median(prices) if len(prices) >= 3 else None,
        "market_n": len(prices),
        "history": typical if days >= 3 else None,
        "history_days": days,
        "msrp": (ref or {}).get("msrp"),
        "used": (ref or {}).get("used"),
        "source_updated": (ref or {}).get("updated"),
    }


def usual_price(ctx: dict[str, Any]) -> float | None:
    """What a new one normally costs (for "you save X AED"): the mean of the
    market and the 30-day typical, else MSRP."""
    refs = [ctx[k] for k in ("market", "history") if ctx.get(k)]
    if refs:
        return round(sum(refs) / len(refs), 2)
    return round(ctx["msrp"], 2) if ctx.get("msrp") else None


TIER_KEYS = [t[1] for t in TIERS]
TIER_LABEL = {t[1]: t[2] for t in TIERS}
RANK = {key: i for i, key in enumerate(TIER_KEYS)}   # 0 = best


def better(a: str, b: str) -> bool:
    """Is rank `a` better than rank `b`?"""
    return RANK.get(a, 99) < RANK.get(b, 99)


def _by_score(pct: float) -> str:
    for limit, key, _ in TIERS:
        if pct <= limit:
            return key
    return TIERS[-1][1]


def rate(price: float | None, ctx: dict[str, Any]) -> dict[str, Any] | None:
    """Verdict for one price, with every reason that went into it."""
    if price is None or price <= 0:
        return None
    used = ctx.get("used") or {}
    # when even used ones sell above MSRP (shortage, discontinued), MSRP is no anchor
    msrp_stale = bool(ctx.get("msrp") and used.get("median") and used["median"] > ctx["msrp"])
    parts = []
    for key, label in (("market", "Market now"), ("history", "30-day typical"), ("msrp", "Launch MSRP")):
        ref = ctx.get(key)
        if ref and not (key == "msrp" and msrp_stale):
            parts.append({"key": key, "label": label, "ref": round(ref, 2),
                          "pct": round((price - ref) / ref * 100, 1), "weight": WEIGHTS[key]})
    if not parts:
        return None
    total = sum(p["weight"] for p in parts)
    score = round(sum(p["pct"] * p["weight"] for p in parts) / total, 1)
    tier = _by_score(score)
    reasons = []

    # the used market overrides upward — only where used really is cheaper than new
    usual = usual_price(ctx)
    used_med, used_low = used.get("median"), used.get("p25")
    used_counts = bool(used_med and usual and used_med < usual * 0.97)
    below_used = bool(used_counts and price <= used_med)
    below_used_low = bool(used_counts and used_low and price <= used_low)
    if below_used_low and better("mind", tier):
        tier = "mind"
        reasons.append("cheaper than 3 in 4 used ones sell for")
    elif below_used and better("crazy", tier):
        tier = "crazy"
        reasons.append("new, yet at or under the used price")

    # our own data must back the top ranks: one reference alone is a hint
    ours = sum(1 for p in parts if p["key"] in ("market", "history"))
    confidence = "high" if len(parts) >= 2 and ours >= 1 else "low"
    if confidence == "low" and better(tier, "great"):
        tier = "great"
        reasons.append("capped at Great: not enough of our own data yet")
    return {
        "tier": tier, "label": TIER_LABEL[tier], "score": score, "parts": parts,
        "below_used": below_used, "below_used_low": below_used_low,
        "vs_used": round((price - used_med) / used_med * 100, 1) if used_med else None,
        "usual": usual, "confidence": confidence, "msrp_ignored": msrp_stale,
        "reasons": reasons,
    }


HOT = ("mind", "crazy", "great")


def is_hot(verdict: dict[str, Any] | None) -> bool:
    return bool(verdict and verdict["tier"] in HOT)


def at_least(verdict: dict[str, Any] | None, tier: str) -> bool:
    return bool(verdict) and RANK[verdict["tier"]] <= RANK.get(tier, 0)
