"""Cross-store product matching, price normalisation and comparison logic.

The three stores describe the same hardware very differently:

    PC Master   "AMD Ryzen 7 9800X3D Tray"      (Arabic category names, LYD)
    Shop MMI    "AMD RYZEN 7 9800X3D BOX"        (English categories, USD)
    Crown       "AMD Ryzen 7 9800X3D"            (Arabic categories, LYD + USD)

So matching happens on three normalised keys instead of raw titles:

1. canonical category  (mapped across Arabic and English labels)
2. canonical brand
3. model signature      (the alphanumeric model tokens, e.g. "9800x3d")
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import defaultdict
from typing import Any, Iterable

DEFAULT_USD_LYD = 10.0  # overridable from the UI (10 LYD = 1 USD)


def _r2(value: float) -> float:
    """Round half up to 2 decimals (matches the JS engine's Math.round)."""
    return math.floor(value * 100 + 0.5) / 100


def _r1(value: float) -> float:
    """Round half up to 1 decimal (matches the JS engine)."""
    return math.floor(value * 10 + 0.5) / 10


def _ri(value: float) -> int:
    """Round half up to an integer (matches the JS engine)."""
    return int(math.floor(value + 0.5))

# ---------------------------------------------------------------- categories

CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("cpu", ("processor", "cpu", "معالج", "معالجات", "ryzen", "core i", "threadripper")),
    ("gpu", ("graphics card", "gpu", "كرت شاشة", "كروت شاشة", "كرت شاشه", "videocard", "rtx", "geforce", "radeon rx")),
    ("motherboard", ("motherboard", "mainboard", "لوحات ام", "لوحه", "لوحات", "mobo", "b650", "x670", "z790")),
    ("ram", ("ram", "memory", "ذاكرة", "ذواكر", "رامات", "ddr4", "ddr5")),
    ("storage", ("ssd", "hdd", "nvme", "storage", "تخزين", "هارد")),
    ("psu", ("power supply", "psu", "مزودات الطاقة", "باور", "منظم")),
    ("case", ("case", "chassis", "كيس", "كيسات", "صندوق")),
    ("cooling", ("cooler", "cooling", "مبرد", "تبريد", "fan", "مراوح", "مبردات")),
    ("monitor", ("monitor", "display", "شاشة", "شاشات", "screen")),
    ("laptop", ("laptop", "notebook", "لابتوب", "لاب توب")),
    ("keyboard", ("keyboard", "كيبورد", "كيبوردات")),
    ("mouse", ("mouse", "ماوس", "ماوسات")),
    ("headset", ("headset", "headphone", "earphone", "سماعات", "سماعة")),
    ("webcam", ("webcam", "camera", "كاميرا", "ويب كام")),
    ("microphone", ("microphone", "mic", "مايك", "مايكروفون")),
    ("gamepad", ("controller", "gamepad", "يد تحكم", "يد تحكم")),
    ("mousepad", ("mousepad", "desk mat", "ماوس باد", "ماوس باد")),
    ("thermal", ("thermal paste", "معجون", "معجون حراري")),
    ("accessory", ("accessor", "accessories", "اكسسوار", "اكسسوارات", "إكسسوار", "kit", "combo")),
    ("chair", ("chair", "كرسي", "كراسي")),
    ("service", ("service", "assembly", "build", "خدمات", "تجميع", "صيانة")),
    ("other", ()),
]

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKD", str(value)).translate(_AR_DIGITS)
    text = text.lower().replace("™", "").replace("®", "")
    return re.sub(r"\s+", " ", text).strip()


def canonical_category(*hints: str | None) -> str:
    haystack = " ".join(normalize_text(h) for h in hints if h)
    for key, words in CATEGORY_KEYWORDS:
        for word in words:
            if word in haystack:
                return key
    return "other"


# ------------------------------------------------------------------- brands

BRAND_ALIASES = {
    "asus": "asus", "asustek": "asus", "msi": "msi", "gigabyte": "gigabyte", "gabyte": "gigabyte",
    "aigo": "aigo", "anz": "anz", "asrock": "asrock", "acer": "acer", "razer": "razer",
    "logitech": "logitech", "logi": "logitech", "steelseries": "steelseries", "corsair": "corsair",
    "amd": "amd", "intel": "intel", "nvidia": "nvidia", "kingston": "kingston", "crucial": "crucial",
    "wd": "wd", "western digital": "wd", "seagate": "seagate", "samsung": "samsung", "ssd": "ssd",
    "zotac": "zotac", "gainward": "gainward", "palit": "palit", "msi geforce": "msi",
    "darkflash": "darkflash", "antec": "antec", "thermaltake": "thermaltake", "deepcool": "deepcool",
    "cougar": "cougar", "lian li": "lian li", "lianli": "lian li", "nZXT": "nzxt", "nzxt": "nzxt",
    "cooler master": "cooler master", "coolermaster": "cooler master", "arctic": "arctic",
    "xiaomi": "xiaomi", "redragon": "redragon", "havit": "havit", "fantech": "fantech",
    "bloodbat": "bloodbat", "e-yoooo": "e-yoooso", "e-yoooso": "e-yoooso", "royal kludge": "royal kludge",
    "eurogram": "eurogram", "havit": "havit", "jaga": "jaga", "microlab": "microlab", "thunderx3": "thunderx3",
    "game arena": "gamearena", "gamearena": "gamearena",
    "lexar": "lexar", "adata": "adata", "teamgroup": "teamgroup", "t-force": "teamgroup",
    "pny": "pny", "sandisk": "sandisk", "toshiba": "toshiba", "hitachi": "hitachi", "crucial ct": "crucial",
}

GENERIC_BRAND_WORDS = {"box", "tray", "oem", "new", "original", "genuine", "kit", "pro", "plus", "max"}


def canonical_brand(name: str | None, brand: str | None = None) -> str | None:
    """Prefer the explicit brand field, otherwise sniff the leading word(s)."""
    explicit = normalize_text(brand)
    if explicit:
        for alias, canonical in BRAND_ALIASES.items():
            if explicit == alias or explicit.startswith(alias + " ") or alias in explicit:
                return canonical
        return explicit.split()[0] if explicit else None
    words = normalize_text(name).split()
    for size in (2, 1):
        if len(words) >= size:
            candidate = " ".join(words[:size])
            for alias, canonical in BRAND_ALIASES.items():
                if candidate == alias or candidate.startswith(alias):
                    return canonical
            head = words[0]
            if head.isalpha() and head not in GENERIC_BRAND_WORDS:
                return head
    return None


# ------------------------------------------------------- model signature

TOKEN_RE = re.compile(r"[a-z]{1,12}[- ]?\d{2,6}[a-z0-9\-]*|\d{2,6}[a-z]{0,4}\d?[a-z0-9\-]*")
NOISE_TOKENS = {"2gb", "1tb", "3d", "4k", "rgb", "argb", "usb", "ii", "iii", "v2", "v3", "pro"}

# tokens that distinguish variants of the same model rather than identify it
COLOR_TOKENS = {"black", "white", "blue", "red", "grey", "gray", "silver", "green", "pink"}
FEATURE_TOKENS = {"rgb", "argb", "wifi", "wifib", "wireless", "wired", "lcd", "oled", "air", "plus", "pro", "ti", "super"}
CAPACITY_RE = re.compile(r"\b(\d{1,4})\s*(gb|tb|mb)\b")


def model_tokens(name: str | None) -> list[str]:
    """Alphanumeric tokens that identify the model (capacity/colours excluded)."""
    text = normalize_text(name).replace("/", " ")
    tokens: list[str] = []
    for match in TOKEN_RE.finditer(text):
        token = match.group(0).strip("- ")
        if len(token) < 2 or token in NOISE_TOKENS:
            continue
        if any(ch.isdigit() for ch in token):
            tokens.append(token.replace(" ", ""))
    return sorted(set(tokens), key=lambda t: (-len(t), t))


def core_token(name: str | None) -> str | None:
    """The single most identifying token, e.g. 9800x3d / b860m / 5060ti / ds900."""
    tokens = [
        t
        for t in model_tokens(name)
        if not CAPACITY_RE.fullmatch(t) and t not in FEATURE_TOKENS and t not in COLOR_TOKENS
    ]
    return tokens[0] if tokens else None


def capacities(name: str | None) -> set[str]:
    """Storage/memory capacities mentioned in the name, normalised to GB."""
    text = normalize_text(name)
    found: set[str] = set()
    for amount, unit in CAPACITY_RE.findall(text):
        value = int(amount) * (1024 if unit == "tb" else 1)
        found.add(f"{value}gb")
    return found


def colors(name: str | None) -> set[str]:
    words = set(normalize_text(name).split())
    return {w for w in words if w in COLOR_TOKENS}


def features(name: str | None) -> set[str]:
    words = set(normalize_text(name).split())
    return {w for w in words if w in FEATURE_TOKENS}


def signature(product: dict[str, Any]) -> tuple[str, str, str]:
    category = canonical_category(product.get("category"), product.get("name"))
    brand = canonical_brand(product.get("name"), product.get("brand")) or ""
    tokens = model_tokens(product.get("name"))
    signature_part = "|".join(tokens[:3]) if tokens else normalize_text(product.get("name"))[:40]
    return category, brand, signature_part


def similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    """0..1 score describing how likely two products are the same item."""
    cat_a, brand_a, _ = signature(a)
    cat_b, brand_b, _ = signature(b)
    if cat_a != cat_b or cat_a == "other":
        return 0.0
    if brand_a and brand_b and brand_a != brand_b:
        return 0.0

    core_a, core_b = core_token(a.get("name")), core_token(b.get("name"))
    tokens_a, tokens_b = set(model_tokens(a.get("name"))), set(model_tokens(b.get("name")))
    if not tokens_a or not tokens_b:
        return 0.0

    if core_a and core_b:
        if core_a != core_b:
            return 0.0
        base = 0.7
    else:
        shared = tokens_a & tokens_b
        if not shared or max(len(t) for t in shared) < 4:
            return 0.0
        base = len(shared) / len(tokens_a | tokens_b)

    # a capacity mismatch means a different SKU (16GB vs 32GB, 1TB vs 2TB)
    cap_a, cap_b = capacities(a.get("name")), capacities(b.get("name"))
    if cap_a and cap_b and cap_a != cap_b:
        return 0.0

    score = base
    score += 0.15 * len(tokens_a & tokens_b) / max(1, len(tokens_a | tokens_b))
    if brand_a and brand_a == brand_b:
        score += 0.15
    if colors(a.get("name")) == colors(b.get("name")):
        score += 0.05
    return min(score, 1.0)


def variant_warnings(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    """Differences that mean "same model, different variant"."""
    warnings: list[str] = []
    cap_a, cap_b = capacities(a.get("name")), capacities(b.get("name"))
    if cap_a and cap_b and cap_a != cap_b:
        warnings.append("different capacity: " + "/".join(sorted(cap_a)) + " vs " + "/".join(sorted(cap_b)))
    color_a, color_b = colors(a.get("name")), colors(b.get("name"))
    if color_a != color_b and (color_a or color_b):
        warnings.append("different colour: " + ("/".join(sorted(color_a)) or "unspecified") + " vs " + ("/".join(sorted(color_b)) or "unspecified"))
    feat_a, feat_b = features(a.get("name")), features(b.get("name"))
    if feat_a != feat_b and (feat_a - {"pro"} or feat_b - {"pro"}):
        only_a = "/".join(sorted(feat_a - feat_b)) or "—"
        only_b = "/".join(sorted(feat_b - feat_a)) or "—"
        warnings.append(f"different variant features: {only_a} vs {only_b}")
    return warnings


# ------------------------------------------------------------- price model

def price_usd(product: dict[str, Any], rate: float = DEFAULT_USD_LYD) -> float | None:
    """Normalise any price to USD (PC Master only publishes LYD)."""
    extra = product.get("extra") or {}
    for key in ("price_usd",):
        value = extra.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    prices = extra.get("prices") or {}
    if isinstance(prices, dict):
        for key, value in prices.items():
            if "usd" in key.lower() and isinstance(value, (int, float)):
                return float(value)
    price = product.get("price")
    if price is None:
        return None
    currency = (product.get("currency") or "").upper()
    if currency == "USD":
        return float(price)
    if currency == "LYD":
        return float(price) / (rate or DEFAULT_USD_LYD)
    return None


def display_prices(product: dict[str, Any], rate: float = DEFAULT_USD_LYD) -> dict[str, Any]:
    usd = price_usd(product, rate)
    out: dict[str, Any] = {"usd": _r2(usd) if usd is not None else None}
    extra = product.get("extra") or {}
    if isinstance(extra.get("price_cash_lyd"), (int, float)):
        out["lyd_cash"] = extra["price_cash_lyd"]
    if isinstance(extra.get("price_bank_lyd"), (int, float)):
        out["lyd_bank"] = extra["price_bank_lyd"]
    if usd is not None:
        out["lyd_estimate"] = _r2(usd * rate)
    out["native"] = product.get("price")
    out["native_currency"] = product.get("currency")
    return out


# ------------------------------------------------------------- comparisons

NUMERIC_BEST_HIGH = re.compile(
    r"capacity|core|thread|cache|ghz|mhz|size|watt|power|size|speed|version|generation|"
    r"count|length|inch|refresh|hz|fps|lumens|ma|gb\b",
    re.I,
)
NUMERIC_BEST_LOW = re.compile(r"price|latency|weight|noise|temperature|consumption|warranty|length", re.I)


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"\d[\d,]*\.?\d*", str(value).replace("٫", "."))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def compare_products(products: list[dict[str, Any]], rate: float = DEFAULT_USD_LYD) -> dict[str, Any]:
    """Full auto-comparison: prices, price deltas, spec matrix and a verdict."""
    cards = []
    for product in products:
        prices = display_prices(product, rate)
        specs = {str(k): v for k, v in (product.get("specs") or {}).items()}
        cards.append(
            {
                "key": f"{product.get('store')}::{product.get('id')}",
                "store": product.get("store"),
                "store_name": product.get("store_name"),
                "id": product.get("id"),
                "name": product.get("name"),
                "url": product.get("url"),
                "image": (product.get("images") or [""])[0],
                "images": product.get("images") or [],
                "category": product.get("category"),
                "brand": product.get("brand"),
                "sku": product.get("sku"),
                "in_stock": product.get("in_stock"),
                "stock": product.get("stock"),
                "description": product.get("description"),
                "tags": product.get("tags") or [],
                "specs": specs,
                "prices": prices,
                "score": similarity(products[0], product) if products else 1.0,
            }
        )

    usd_prices = [c["prices"]["usd"] for c in cards if c["prices"]["usd"] is not None]
    cheapest = min(usd_prices) if usd_prices else None
    dearest = max(usd_prices) if usd_prices else None

    for card in cards:
        usd = card["prices"]["usd"]
        card["is_cheapest"] = cheapest is not None and usd is not None and usd == cheapest
        card["delta_usd"] = _r2(usd - cheapest) if (usd is not None and cheapest is not None) else None
        card["delta_pct"] = (
            _r1((usd - cheapest) / cheapest * 100)
            if (usd is not None and cheapest not in (None, 0))
            else None
        )

    # spec matrix: union of all keys, values aligned per product
    all_keys: list[str] = []
    for card in cards:
        for key in card["specs"]:
            if key not in all_keys:
                all_keys.append(key)

    rows = []
    for key in all_keys:
        values = [card["specs"].get(key) for card in cards]
        numbers = [_numeric(v) for v in values]
        present = [n for n in numbers if n is not None]
        best_index = None
        if len(present) >= 2 and len(set(present)) > 1:
            high = bool(NUMERIC_BEST_HIGH.search(key))
            low = bool(NUMERIC_BEST_LOW.search(key))
            if high != low:
                target = max(present) if high else min(present)
                best_index = next(i for i, n in enumerate(numbers) if n == target)
        distinct = len({str(v).strip().lower() for v in values if v not in (None, "")}) > 1
        rows.append(
            {
                "key": key,
                "values": values,
                "best": best_index,
                "distinct": distinct,
                "filled": sum(1 for v in values if v not in (None, "")),
            }
        )
    rows.sort(key=lambda r: (not r["distinct"], -r["filled"]))

    stores = sorted({c["store_name"] or c["store"] for c in cards})
    same_model = len(stores) > 1 and cards[0]["score"] >= 0.8
    verdict_parts: list[str] = []
    if cheapest is not None:
        winner = next(c for c in cards if c["prices"]["usd"] == cheapest)
        verdict_parts.append(
            f"Cheapest: {winner['store_name']} at ${cheapest:,.2f}"
            + (f" (~{cheapest * rate:,.0f} LYD)" if rate else "")
        )
        if dearest is not None and dearest != cheapest and cheapest > 0:
            verdict_parts.append(
                f"the dearest listing costs {_ri((dearest - cheapest) / cheapest * 100)}% more than the cheapest"
            )
    in_stock = [c["store_name"] for c in cards if c["in_stock"] is True]
    out_stock = [c["store_name"] for c in cards if c["in_stock"] is False]
    if in_stock:
        verdict_parts.append("in stock at " + ", ".join(in_stock))
    if out_stock:
        verdict_parts.append("out of stock at " + ", ".join(out_stock))
    matched_specs = sum(1 for r in rows if r["filled"] == len(cards))
    verdict_parts.append(f"{matched_specs} specifications shared across all listings")

    return {
        "cards": cards,
        "rows": rows,
        "verdict": {
            "same_model": same_model,
            "stores": stores,
            "lines": verdict_parts,
            "cheapest_store": next(
                (c["store_name"] for c in cards if c["prices"]["usd"] == cheapest), None
            ),
            "spread_pct": (
                _r1((dearest - cheapest) / cheapest * 100)
                if (cheapest not in (None, 0) and dearest is not None)
                else None
            ),
            "shared_specs": matched_specs,
            "total_specs": len(rows),
        },
    }


# ------------------------------------------------------------------ indexing

class CatalogIndex:
    """Holds every product and pre-computes cross-store match groups."""

    def __init__(self, products: Iterable[dict[str, Any]], rate: float = DEFAULT_USD_LYD):
        self.rate = rate
        self.products: list[dict[str, Any]] = []
        for product in products:
            enriched = dict(product)
            # A source may pin the canonical category (e.g. manual snapshots);
            # otherwise it is detected from the category + name.
            category_key = (
                product.get("category_key")
                or (product.get("extra") or {}).get("category_key")
                or canonical_category(product.get("category"), product.get("name"))
            )
            brand_key = canonical_brand(product.get("name"), product.get("brand"))
            enriched["category_key"] = category_key
            enriched["brand_key"] = brand_key
            enriched["model_tokens"] = model_tokens(product.get("name"))
            enriched["core_token"] = core_token(product.get("name"))
            enriched["usd"] = price_usd(product, rate)
            self.products.append(enriched)
        self._keys = {f"{p['store']}::{p['id']}": p for p in self.products}
        self._buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for product in self.products:
            core = product.get("core_token")
            if core and len(core) >= 4:
                self._buckets[f"{product['category_key']}|{core}"].append(product)
            else:
                for token in product["model_tokens"][:2]:
                    if len(token) >= 5:
                        self._buckets[f"{product['category_key']}|{token}"].append(product)
        self._groups = self._build_groups()

    # -- lookups
    def get(self, key: str) -> dict[str, Any] | None:
        return self._keys.get(key)

    def _build_groups(self) -> dict[str, list[str]]:
        """Union-find over same-category candidates that share a model token."""
        parent: dict[str, str] = {f"{p['store']}::{p['id']}": f"{p['store']}::{p['id']}" for p in self.products}

        def find(node: str) -> str:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        seen_pairs: set[tuple[str, str]] = set()
        for bucket in self._buckets.values():
            for i, left in enumerate(bucket):
                for right in bucket[i + 1 :]:
                    pair = tuple(sorted((f"{left['store']}::{left['id']}", f"{right['store']}::{right['id']}")))
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    if left["store"] == right["store"]:
                        continue
                    if similarity(left, right) >= 0.6:
                        union(*pair)

        groups: dict[str, list[str]] = defaultdict(list)
        for product in self.products:
            key = f"{product['store']}::{product['id']}"
            groups[find(key)].append(key)
        return {
            root: keys
            for root, keys in groups.items()
            if len({self._keys[k]["store"] for k in keys}) > 1
        }

    def group_of(self, key: str) -> list[str]:
        product = self._keys.get(key)
        if product is None:
            return []
        for keys in self._groups.values():
            if key in keys:
                return keys
        return [key]

    def matches(self, key: str) -> list[dict[str, Any]]:
        """Other-store products considered the same item, best match first."""
        product = self._keys.get(key)
        if product is None:
            return []
        others = [self._keys[k] for k in self.group_of(key) if k != key]
        others.sort(key=lambda p: -similarity(product, p))
        return others

    def duplicates(self) -> list[list[dict[str, Any]]]:
        return [[self._keys[k] for k in keys] for keys in self._groups.values()]

    def facets(self) -> dict[str, Any]:
        stores: dict[str, dict[str, Any]] = {}
        categories: dict[str, int] = defaultdict(int)
        brands: dict[str, int] = defaultdict(int)
        for product in self.products:
            store = stores.setdefault(
                product["store"],
                {"store": product["store"], "store_name": product.get("store_name"), "count": 0},
            )
            store["count"] += 1
            categories[product.get("category") or "—"] += 1
            if product.get("brand"):
                brands[product["brand"]] += 1
        return {
            "stores": sorted(stores.values(), key=lambda s: s["store"]),
            "categories": [{"name": k, "count": v} for k, v in sorted(categories.items())],
            "brands": [{"name": k, "count": v} for k, v in sorted(brands.items(), key=lambda kv: -kv[1])],
        }


def load_products(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, list) else data.get("products", [])


# -------------------------------------------------------- category kings

CATEGORY_LABELS = {
    "cpu": "Processors",
    "gpu": "Graphics Cards",
    "motherboard": "Motherboards",
    "ram": "Memory (RAM)",
    "storage": "Storage",
    "psu": "Power Supplies",
    "case": "Cases",
    "cooling": "Cooling",
    "monitor": "Monitors",
    "laptop": "Laptops",
    "keyboard": "Keyboards",
    "mouse": "Mice",
    "headset": "Headsets & Audio",
    "webcam": "Webcams",
    "microphone": "Microphones",
    "gamepad": "Controllers",
    "mousepad": "Mousepads",
    "thermal": "Thermal Paste",
    "accessory": "Accessories",
    "chair": "Gaming Chairs",
    "service": "Services & Builds",
    "desktop": "Desktops & All-in-One",
    "furniture": "Furniture",
    "other": "Other",
}


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def category_kings(
    products: Iterable[dict[str, Any]], rate: float = DEFAULT_USD_LYD
) -> dict[str, Any]:
    """Crown the cheapest store in every category.

    King = lowest median USD price among stores with 2+ priced listings
    (falls back to lowest single price when nobody qualifies). The single
    cheapest listing per category is reported separately.
    """
    by_category: dict[str, list[tuple[dict, float | None]]] = defaultdict(list)
    for product in products:
        key = product.get("category_key") or canonical_category(
            product.get("category"), product.get("name")
        )
        by_category[key].append((product, price_usd(product, rate)))

    categories: list[dict[str, Any]] = []
    crowns: dict[str, int] = defaultdict(int)
    cheapest_crowns: dict[str, int] = defaultdict(int)
    overall_prices: dict[str, list[float]] = defaultdict(list)

    for key, items in by_category.items():
        per_store: dict[str, dict[str, Any]] = {}
        for product, usd in items:
            store = per_store.setdefault(
                product["store"],
                {
                    "store": product["store"],
                    "store_name": product.get("store_name") or product["store"],
                    "count": 0,
                    "prices": [],
                    "min_usd": None,
                    "min_product": None,
                },
            )
            store["count"] += 1
            if usd is not None:
                store["prices"].append(usd)
                overall_prices[product["store"]].append(usd)
                if store["min_usd"] is None or usd < store["min_usd"]:
                    store["min_usd"] = _r2(usd)
                    store["min_product"] = {
                        "key": f"{product['store']}::{product['id']}",
                        "name": product.get("name"),
                        "url": product.get("url"),
                    }

        stores = []
        for store in per_store.values():
            median = _median(store["prices"])
            stores.append(
                {
                    "store": store["store"],
                    "store_name": store["store_name"],
                    "count": store["count"],
                    "priced": len(store["prices"]),
                    "min_usd": store["min_usd"],
                    "min_product": store["min_product"],
                    "median_usd": _r2(median) if median is not None else None,
                }
            )
        stores.sort(key=lambda s: (s["store"]))

        qualified = [s for s in stores if s["priced"] >= 2 and s["median_usd"] is not None]
        pool = qualified or [s for s in stores if s["min_usd"] is not None]
        king = min(pool, key=lambda s: s["median_usd"] if s["median_usd"] is not None else s["min_usd"]) if pool else None
        king_store = king["store"] if king else None
        if king_store:
            crowns[king_store] += 1

        priced_stores = [s for s in stores if s["min_usd"] is not None]
        cheapest = min(priced_stores, key=lambda s: s["min_usd"]) if priced_stores else None
        if cheapest:
            cheapest_crowns[cheapest["store"]] += 1

        runner_up = None
        if king and len(pool) > 1:
            rest = sorted(
                (s for s in pool if s["store"] != king_store),
                key=lambda s: s["median_usd"] if s["median_usd"] is not None else s["min_usd"],
            )
            runner_up = rest[0]["store_name"]
        categories.append(
            {
                "key": key,
                "label": CATEGORY_LABELS.get(key, key.title()),
                "total": len(items),
                "stores": stores,
                "king": king_store,
                "king_name": king["store_name"] if king else None,
                "runner_up": runner_up,
                "cheapest": (
                    {
                        "store": cheapest["store"],
                        "store_name": cheapest["store_name"],
                        "usd": cheapest["min_usd"],
                        "product": cheapest["min_product"],
                    }
                    if cheapest
                    else None
                ),
            }
        )

    categories.sort(key=lambda c: -c["total"])
    overall_median = {
        store: _median(prices) for store, prices in overall_prices.items()
    }
    ranked = sorted(
        set(list(crowns) + list(cheapest_crowns)),
        key=lambda s: (-crowns.get(s, 0), -cheapest_crowns.get(s, 0), overall_median.get(s) or float("inf")),
    )
    return {
        "rate": rate,
        "categories": categories,
        "overall": {
            "king": ranked[0] if ranked else None,
            "crowns": dict(crowns),
            "cheapest_crowns": dict(cheapest_crowns),
            "median_usd": {s: _r2(m) for s, m in overall_median.items() if m is not None},
        },
    }