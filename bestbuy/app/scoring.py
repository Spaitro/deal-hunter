"""Deal score 0-100.

  discount vs. the cheapest NEW price (regular or current sale) ..... up to 50
  absolute dollars saved (log scale, $1000+ = max) .................. up to 25
  customer rating, weighted by review count ......................... up to 15
  at / below the lowest price we've ever tracked for this offer ..... +10
An open-box priced at or above the new item's sale price scores 0.
"""
from __future__ import annotations

import math


def reference_price(regular: float | None, new_price: float | None, offer_regular: float | None) -> float | None:
    cands = [p for p in (regular, offer_regular, new_price) if p and p > 0]
    return min(cands) if cands else None


def deal_metrics(price: float, regular: float | None, new_price: float | None,
                 offer_regular: float | None) -> dict:
    """Discount and savings computed against the best price you could pay for it new."""
    ref = reference_price(regular, new_price, offer_regular)
    list_price = max([p for p in (regular, offer_regular) if p] or [ref or price])
    if not ref:
        return {"ref": None, "list": list_price, "savings": 0.0, "pct": 0.0, "worse_than_new": False}
    savings = ref - price
    return {
        "ref": ref,
        "list": list_price,
        "savings": round(savings, 2),
        "pct": round(savings / ref * 100, 1) if ref else 0.0,
        "worse_than_new": savings <= 0,
    }


def score(price: float, regular: float | None, new_price: float | None, offer_regular: float | None,
          rating: float | None, reviews: int | None, lowest_seen: float | None, history_points: int) -> float:
    m = deal_metrics(price, regular, new_price, offer_regular)
    if m["worse_than_new"] or m["savings"] <= 0:
        return 0.0
    s = min(m["pct"] / 50.0, 1.0) * 50
    s += min(math.log10(1 + m["savings"]) / math.log10(1001), 1.0) * 25
    if rating and reviews and reviews >= 3:
        confidence = min(1.0, math.log10(reviews + 1) / 2)          # 100+ reviews = full weight
        s += max(0.0, min(1.0, (float(rating) - 3.0) / 2.0)) * 15 * confidence + 7.5 * (1 - confidence)
    else:
        s += 7.5                                                       # unknown → neutral
    if lowest_seen is not None and history_points > 1 and price <= lowest_seen + 0.001:
        s += 10
    return round(min(100.0, s), 1)


def label(sc: float) -> str:
    if sc >= 85:
        return "🔥 Insane"
    if sc >= 70:
        return "Great"
    if sc >= 50:
        return "Good"
    if sc > 0:
        return "Meh"
    return "Bad"
