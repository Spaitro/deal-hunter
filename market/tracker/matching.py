"""Listing matcher: decides whether a store hit really is the tracked model.

Store search engines are loose — "RTX 4060" also returns laptops, prebuilt
PCs, "4060 Ti" cards and backplates. Every tracked item therefore carries an
explicit rule:

    must      every group must appear; a group is "alt1|alt2|alt3"
    must_not  any of these rejects the listing
    presets   category-wide excludes (laptops, gaming PCs, accessories …)

Matching runs on a normalised token stream where letters and digits are split
apart, so "RTX4060Ti", "rtx-4060 ti" and "RTX 4060 TI" all become
" rtx 4060 ti ". A term matches only on whole tokens: " 7900 xt " is not found
inside " 7900 xtx ", and " 13600 k " is not found inside " 13600 kf ".
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

CATEGORIES = {
    "gpu": "Graphics Cards",
    "ram": "RAM",
    "motherboard": "Motherboards",
    "cpu": "CPUs / Processors",
    "other": "Other",
}

# Complete systems and laptops: never a component listing.
_SYSTEMS = [
    "laptop", "notebook", "gaming pc", "gaming desktop", "desktop pc", "desktop computer",
    "gaming computer", "pc build", "prebuilt", "pre built", "workstation", "tower pc",
    "all in one", "mini pc", "used pc", "macbook", "chromebook", "handheld", "rog ally",
    "legion go", "steam deck", "nuc", "victus", "cyborg", "fhd", "qhd", "512 gb", "1 tb", "2 tb",
]
# Bundles of a CPU + board + RAM, or a full PC spelled out by its parts.
_PARTS = ["core i 3", "core i 5", "core i 7", "core i 9", "core ultra", "ultra 5", "ultra 7", "ultra 9",
          "ryzen 3", "ryzen 5", "ryzen 7", "ryzen 9", "xeon", "threadripper"]
# Things that share a model number with a component.
_PERIPHERALS = ["headset", "headphone", "earbuds", "mouse", "keyboard", "speaker", "microphone",
                "mixer", "madi", "soundcraft", "monitor", "chair", "gamepad"]
_SERVER = ["nas", "server", "rdimm", "registered", "rack", "rackmount", "synology", "qnap",
           "poweredge", "proliant"]

PRESETS: dict[str, list[str]] = {
    "gpu": _SYSTEMS + [
        "core i", "i 3", "i 5", "i 7", "i 9", "ryzen", "ddr 4", "ddr 5", "ssd", "nvme", "hdd",
        "used", "open box", "refurbished", "water block", "waterblock", "backplate", "bracket",
        "riser", "cable", "holder", "sag", "thermal pad", "egpu", "dock", "housing", "shroud",
        "ekwb", "ek quantum", "water cooling", "heatsink", "replacement", "pc", "ultra 7", "ultra 9",
    ] + _PERIPHERALS,
    "cpu": _SYSTEMS + [
        "rtx", "gtx", "radeon rx", "motherboard", "bundle", "combo", "used", "refurbished",
        "delid", "contact frame", "bracket", "ram", "ssd",
    ] + _PERIPHERALS,
    "motherboard": _SYSTEMS + _PARTS + _PERIPHERALS + [
        "rtx", "gtx", "radeon", "ssd", "bundle", "combo", "used", "refurbished",
    ],
    "ram": [
        "gaming pc", "gaming desktop", "desktop pc", "desktop computer", "gaming computer",
        "pc build", "prebuilt", "mini pc", "macbook", "rtx", "gtx", "ssd", "nvme", "gddr",
        "graphics", "used", "refurbished", "core i", "i 5", "i 7", "i 9", "radeon",
    ] + _PARTS + _SERVER,
    "other": [],
}

# Default lower price bounds (AED): anything cheaper is an accessory or a typo.
MIN_PRICE = {"gpu": 300.0, "cpu": 150.0, "motherboard": 150.0, "ram": 40.0, "other": None}

_SPLIT_RE = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])")
_NON_WORD_RE = re.compile(r"[^a-z0-9؀-ۿ]+")


def normalize(text: str | None) -> str:
    """' rtx 4060 ti ' — lowercase tokens, letters/digits split, space padded."""
    value = html.unescape(text or "").lower().replace("×", "x")
    value = _NON_WORD_RE.sub(" ", value)
    value = _SPLIT_RE.sub(" ", value)
    return " " + " ".join(value.split()) + " "


def _term(term: str) -> str:
    return normalize(term)


@dataclass
class Rule:
    must: list[str] = field(default_factory=list)
    must_not: list[str] = field(default_factory=list)
    category: str = "other"
    use_presets: bool = True
    min_price: float | None = None
    max_price: float | None = None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> "Rule":
        return cls(
            must=list(item.get("must") or []),
            must_not=list(item.get("must_not") or []),
            category=item.get("category") or "other",
            use_presets=bool(item.get("use_presets", True)),
            min_price=item.get("min_price"),
            max_price=item.get("max_price"),
        )

    def check(self, name: str | None, price: float | None = None) -> tuple[bool, str]:
        """(accepted, reason) — the reason names the first failing term."""
        text = normalize(name)
        for group in self.must:
            alts = [a for a in (part.strip() for part in group.split("|")) if a]
            if alts and not any(_term(alt) in text for alt in alts):
                return False, f"missing “{group}”"
        excludes = list(self.must_not)
        if self.use_presets:
            excludes += PRESETS.get(self.category, [])
        for bad in excludes:
            bad = bad.strip()
            if bad and _term(bad) in text:
                return False, f"excluded “{bad}”"
        if price is not None:
            if self.min_price is not None and price < self.min_price:
                return False, f"below {self.min_price:g} AED"
            if self.max_price is not None and price > self.max_price:
                return False, f"above {self.max_price:g} AED"
        return True, "match"


# ------------------------------------------------------------------ rule builder

_GPU_SUFFIXES = ("ti", "super", "xt", "xtx", "gre")


def _gpu(name: str) -> dict[str, Any]:
    tokens = normalize(name).split()
    # find the model: first all-digit token of 3-4 chars, or Arc's a750/b580
    model_idx = next((i for i, t in enumerate(tokens) if t.isdigit() and len(t) in (3, 4)), None)
    if model_idx is None:
        return {"query": name, "must": [name], "must_not": []}
    number = tokens[model_idx]
    prefix = tokens[model_idx - 1] if model_idx > 0 else ""
    suffix = []
    for tok in tokens[model_idx + 1:]:
        if tok in _GPU_SUFFIXES:
            suffix.append(tok)
        else:
            break
    must: list[str]
    must_not: list[str] = []
    if prefix in ("a", "b") and "arc" in tokens:  # Intel Arc A750 / B580
        model = f"{prefix}{number}"
        query = f"Arc {model.upper()}"
        must = [f"{prefix} {number}"]
    else:
        series = {"rtx": "RTX", "gtx": "GTX", "rx": "RX"}.get(prefix, prefix.upper())
        model = " ".join([number] + suffix)
        names = {"ti": "Ti", "super": "Super", "xt": "XT", "xtx": "XTX", "gre": "GRE"}
        query = " ".join([series, number] + [names.get(s, s.upper()) for s in suffix])
        # series and number as one phrase: "rtx 2070" must not match an
        # RTX 5050 whose SKU code happens to contain "GB2070F"
        must = [f"{prefix} {model}"] if prefix else [model]
        # everything else in the family is a different card: 4060 vs 4060 Ti,
        # 9070 vs 9070 XT, 7900 XT vs 7900 XT + GRE …
        family = ("xt", "xtx", "gre") if prefix == "rx" else ("ti", "super")
        if not suffix:
            must_not = [f"{model} {extra}" for extra in family]
        elif suffix == ["ti"]:
            must_not = [f"{model} super"]  # 4070 Ti vs 4070 Ti Super
    return {"query": query, "must": must, "must_not": must_not}


def _cpu(name: str) -> dict[str, Any]:
    raw = name.strip()
    low = raw.lower()
    # Intel: Core i5-12400F → model "12400F"
    intel = re.search(r"\b(\d{4,5}[a-z]{0,2})\b", low.replace("-", " "))
    if "ryzen" in low:
        match = re.search(r"\b(\d{4})([a-z0-9]*)\b", low)
        number, suffix = (match.group(1), match.group(2)) if match else ("", "")
        # bare 5800/5900/5950 are OEM-only parts — the retail chips are the X models
        if not suffix and number in ("5800", "5900", "5950"):
            suffix = "x"
        model = " ".join(normalize(number + suffix).split())  # "5800 x"
        if suffix:
            must_not = [f"{model} 3 d"]  # 5800X must not pick up 5800X3D
        else:
            must_not = [f"{model} {extra}" for extra in ("x", "xt", "g", "gt", "t", "f")]
        tier = re.search(r"ryzen\s*(\d)\b", low)
        phrase = f"ryzen {tier.group(1)} {model}|ryzen {model}" if tier else f"ryzen {model}"
        return {"query": f"Ryzen {(number + suffix).upper()}", "must": [phrase], "must_not": must_not}
    if intel:
        model = intel.group(1)
        return {"query": model.upper(), "must": [" ".join(normalize(model).split())], "must_not": []}
    return {"query": raw, "must": [raw], "must_not": []}


def _motherboard(name: str) -> dict[str, Any]:
    chip = " ".join(normalize(name).split())  # "b 650 e"
    # AM5 chipsets ship as plain and "E" (PCIe 5 everywhere) variants
    must_not = [f"{chip} e"] if chip in ("x 670", "b 650", "x 870", "b 850") else []
    return {"query": name.strip().upper(), "must": [chip], "must_not": must_not}


_KIT_ALTS = "{n} x {s} gb|{s} gb x {n}|{n} x {s} g|{s} g x {n}|{n} x {s}"


def _ram(name: str) -> dict[str, Any]:
    low = name.lower().replace("×", "x")
    gen = "ddr5" if "ddr5" in low else "ddr4"
    gen_term = "ddr 5" if gen == "ddr5" else "ddr 4"
    total_m = re.search(r"(\d+)\s*gb", low)
    total = int(total_m.group(1)) if total_m else 0
    kit = re.search(r"(\d)\s*x\s*(\d+)\s*gb", low)
    sticks, size = (int(kit.group(1)), int(kit.group(2))) if kit else (1, total)
    sodimm = "so-dimm" in low or "sodimm" in low
    must = [gen_term]
    must_not: list[str] = []
    if sticks > 1:
        must.append(_KIT_ALTS.format(n=sticks, s=size))
    else:
        must.append(f"{size} gb|{size} g")
        must_not += ["2 x", "x 2", "4 x", "x 4", "kit", "dual channel", "dual kit"]
    if sodimm:
        must.append("so dimm|sodimm|laptop|notebook")
        query = f"{gen.upper()} {size}GB SODIMM"
    else:
        must_not += ["so dimm", "sodimm", "laptop", "notebook"]
        query = f"{gen.upper()} {total}GB"
    if sodimm:
        # store search engines rarely agree on "SO-DIMM" vs "SODIMM": search wide,
        # let the rule narrow it down
        query = f"{gen.upper()} {size}GB"
    return {"query": query, "must": must, "must_not": must_not}


def build_rule(name: str, category: str) -> dict[str, Any]:
    """Sensible default query + rule for a model name in a category."""
    builder = {"gpu": _gpu, "cpu": _cpu, "motherboard": _motherboard, "ram": _ram}.get(category)
    spec = builder(name) if builder else {"query": name, "must": [name], "must_not": []}
    spec["min_price"] = MIN_PRICE.get(category)
    spec["use_presets"] = True
    return spec


# ------------------------------------------------------------------ list import

_HEADER_HINTS = {
    "gpu": ("graphics", "gpu", "video"),
    "ram": ("ram", "memory"),
    "motherboard": ("motherboard", "mainboard"),
    "cpu": ("cpu", "processor"),
}


def parse_track_list(text: str) -> list[dict[str, str]]:
    """Parse the TRACK_IT.txt layout: category headers, then "<n><tab>Model" rows.

    Also accepts a plain one-model-per-line list (category guessed per line).
    """
    items: list[dict[str, str]] = []
    category = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        row = re.match(r"^\d+[\s.)]+(.+)$", line)
        if not row:
            low = line.lower()
            header = next((cat for cat, hints in _HEADER_HINTS.items()
                           if any(h in low for h in hints)), None)
            if header:
                category = header
                continue
        name = (row.group(1) if row else line).strip()
        items.append({"name": name, "category": category or guess_category(name)})
    return items


def guess_category(name: str) -> str:
    low = name.lower()
    if re.search(r"\b(rtx|gtx|rx|arc)\b", low) or "geforce" in low or "radeon" in low:
        return "gpu"
    if "ddr" in low:
        return "ram"
    if "ryzen" in low or "core i" in low:
        return "cpu"
    if re.fullmatch(r"[a-z]\d{3}[a-z]?", low.strip()):
        return "motherboard"
    return "other"
