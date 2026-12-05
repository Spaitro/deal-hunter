"""Small helpers shared by every source scraper."""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<\s*(br|/p|/div|/li|/tr|/h[1-6])\s*/?>", re.I)
_WS_RE = re.compile(r"[ \t ]+")
_NL_RE = re.compile(r"\n{3,}")


def html_to_text(raw: str | None) -> str:
    """Convert an HTML fragment to readable plain text."""
    if not raw:
        return ""
    text = _BR_RE.sub("\n", raw)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _NL_RE.sub("\n\n", text)
    return text.strip()


def clean_str(value: Any) -> str | None:
    """Normalise a scalar from JSON/HTML into a trimmed string.

    Keeps HTML intact (use html_to_text when you need plain text).
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
        if value is None:
            return None
    if isinstance(value, dict):
        value = value.get("name") or value.get("title") or value.get("value")
    if value is None:
        return None
    text = str(value).replace("\xa0", " ").strip()
    return text or None


def to_number(value: Any) -> float | int | None:
    """Best effort numeric conversion (handles '1,400 د.ل', '52900', '$52')."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = html_to_text(str(value)) or str(value)
    text = text.replace("٫", ".").replace("٬", "")
    match = re.search(r"-?\d[\d,]*\.?\d*", text)
    if not match:
        return None
    raw = match.group(0).replace(",", "")
    try:
        number = float(raw)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def slugify(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "").strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return re.sub(r"[-\s]+", "-", text).strip("-")


def absolute(url: str | None, base: str) -> str | None:
    if not url:
        return None
    if url.startswith("//"):
        return "https:" + url
    if url.startswith(("http://", "https://")):
        return url
    return base.rstrip("/") + "/" + url.lstrip("/")


def unique(values: list[Any]) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for value in values:
        if not value:
            continue
        key = str(value).strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def bullets(text: str | None) -> list[str]:
    """Return bullet lines ("• x", "- x", "* x") from a description."""
    if not text:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line[:1] in {"•", "-", "*", "–"} and len(line) > 2:
            out.append(line[1:].strip())
    return out


def extract_specs(html_fragment: str | None) -> dict[str, Any]:
    """Turn spec tables / "Key: value" list items of a description into a dict.

    Parsed with Scrapling's Selector (no BeautifulSoup).
    """
    if not html_fragment or "<" not in html_fragment:
        return {}
    from scrapling.parser import Selector

    soup = Selector(html_fragment)
    specs: dict[str, Any] = {}

    for table in soup.css("table"):
        for row in table.css("tr"):
            cells = [c.get_all_text(strip=True) for c in row.css("th, td")]
            cells = [c for c in cells if c]
            if len(cells) >= 2 and len(cells[0]) <= 80:
                specs[cells[0]] = " | ".join(cells[1:])
            elif len(cells) == 1 and cells[0]:
                specs.setdefault("specs", [])
                if isinstance(specs.get("specs"), list):
                    specs["specs"].append(cells[0])  # type: ignore[union-attr]

    for item in soup.css("li"):
        text = item.get_all_text(strip=True)
        if ":" in text:
            key, _, value = text.partition(":")
            key, value = key.strip(), value.strip()
            if key and value and len(key) <= 60:
                specs.setdefault(key, value)
    return specs