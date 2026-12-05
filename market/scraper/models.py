"""The normalised product schema every source must produce."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

CSV_COLUMNS = [
    "store",
    "store_name",
    "id",
    "name",
    "brand",
    "sku",
    "category",
    "price",
    "currency",
    "compare_at_price",
    "in_stock",
    "stock",
    "rating",
    "reviews",
    "url",
    "images_count",
    "image",
    "tags",
    "description",
    "specs",
]


@dataclass
class Product:
    store: str = ""
    store_name: str = ""
    id: str = ""
    name: str = ""
    slug: str = ""
    url: str = ""
    brand: str | None = None
    sku: str | None = None
    barcode: str | None = None
    category: str | None = None
    category_id: str | None = None
    price: float | None = None
    currency: str | None = None
    compare_at_price: float | None = None
    in_stock: bool | None = None
    stock: int | None = None
    rating: float | None = None
    reviews: int | None = None
    description: str = ""
    description_html: str | None = None
    specs: dict[str, Any] = field(default_factory=dict)
    images: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_row(self) -> dict[str, Any]:
        specs = "; ".join(f"{k}: {v}" for k, v in self.specs.items()) if self.specs else ""
        return {
            "store": self.store,
            "store_name": self.store_name,
            "id": self.id,
            "name": self.name,
            "brand": self.brand or "",
            "sku": self.sku or "",
            "category": self.category or "",
            "price": "" if self.price is None else self.price,
            "currency": self.currency or "",
            "compare_at_price": "" if self.compare_at_price is None else self.compare_at_price,
            "in_stock": "" if self.in_stock is None else ("yes" if self.in_stock else "no"),
            "stock": "" if self.stock is None else self.stock,
            "rating": "" if self.rating is None else self.rating,
            "reviews": "" if self.reviews is None else self.reviews,
            "url": self.url,
            "images_count": len(self.images),
            "image": self.images[0] if self.images else "",
            "tags": ", ".join(self.tags),
            "description": (self.description or "")[:400],
            "specs": specs[:400],
        }