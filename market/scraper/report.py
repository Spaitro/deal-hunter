"""Export normalised products to JSON, CSV and a self-contained HTML catalog."""

from __future__ import annotations

import csv
import html
import json
import logging
from pathlib import Path
from typing import Any

from .models import CSV_COLUMNS, Product

log = logging.getLogger("report")


def build_verification(products: list[Product], meta: dict[str, Any], failures: list[str]) -> dict[str, Any]:
    """Cross-check discovered product URLs against successfully parsed products."""
    checks: dict[str, Any] = {}
    by_store: dict[str, list[Product]] = {}
    for product in products:
        by_store.setdefault(product.store, []).append(product)

    for store, source_meta in (meta or {}).items():
        items = by_store.get(store, [])
        discovered = source_meta.get("discovered_product_urls") or source_meta.get(
            "sitemap_product_urls"
        )
        reported = source_meta.get("api_product_total") or source_meta.get("products")
        duplicates = len(items) - len({f"{p.store}::{p.id}" for p in items})
        issues: list[str] = []
        if reported and reported != len(items):
            issues.append(f"source reported {reported} products, scraped {len(items)}")
        if discovered and discovered != len(items):
            issues.append(f"discovered {discovered} product urls, parsed {len(items)}")
        if duplicates:
            issues.append(f"{duplicates} duplicate products")
        for label, predicate in (
            ("missing name", lambda p: not p.name),
            ("missing price", lambda p: p.price is None),
            ("missing image", lambda p: not p.images),
            ("missing category", lambda p: not p.category),
            ("unknown stock", lambda p: p.in_stock is None),
        ):
            count = sum(1 for p in items if predicate(p))
            if count:
                issues.append(f"{count} {label}")
        checks[store] = {
            "products_scraped": len(items),
            "products_reported_by_source": reported,
            "product_urls_discovered": discovered,
            "duplicate_urls": duplicates,
            "images_collected": sum(len(p.images) for p in items),
            "complete": not issues,
            "issues": issues,
        }
    return {
        "all_sources_parsed": not failures,
        "failed_sources": failures,
        "total_products": len(products),
        "checks": checks,
    }


def write_json(path: Path, payload: Any) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_csv(path: Path, products: list[Product]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for product in products:
            writer.writerow(product.to_row())
    return path


def build_summary(products: list[Product]) -> dict[str, Any]:
    by_store: dict[str, dict[str, Any]] = {}
    for product in products:
        store = by_store.setdefault(
            product.store,
            {
                "store": product.store,
                "store_name": product.store_name,
                "products": 0,
                "with_price": 0,
                "in_stock": 0,
                "out_of_stock": 0,
                "unknown_stock": 0,
                "with_image": 0,
                "with_description": 0,
                "with_brand": 0,
                "with_sku": 0,
                "images": 0,
                "categories": set(),
                "price_min": None,
                "price_max": None,
            },
        )
        store["products"] += 1
        store["images"] += len(product.images)
        store["with_price"] += product.price is not None
        store["with_image"] += bool(product.images)
        store["with_description"] += bool(product.description)
        store["with_brand"] += bool(product.brand)
        store["with_sku"] += bool(product.sku)
        if product.in_stock is True:
            store["in_stock"] += 1
        elif product.in_stock is False:
            store["out_of_stock"] += 1
        else:
            store["unknown_stock"] += 1
        if product.category:
            store["categories"].add(product.category)
        if product.price is not None:
            store["price_min"] = (
                product.price if store["price_min"] is None else min(store["price_min"], product.price)
            )
            store["price_max"] = (
                product.price if store["price_max"] is None else max(store["price_max"], product.price)
            )
    for store in by_store.values():
        store["categories"] = sorted(store["categories"])
    return {"stores": list(by_store.values()), "total_products": len(products)}


def _json_for_html(products: list[Product]) -> str:
    data = [
        {
            "store": p.store,
            "storeName": p.store_name,
            "id": p.id,
            "name": p.name,
            "brand": p.brand or "",
            "sku": p.sku or "",
            "category": p.category or "",
            "price": p.price,
            "currency": p.currency or "",
            "compareAt": p.compare_at_price,
            "inStock": p.in_stock,
            "stock": p.stock,
            "url": p.url,
            "image": p.images[0] if p.images else "",
            "images": p.images,
            "description": p.description,
            "specs": p.specs,
            "tags": p.tags,
        }
        for p in products
    ]
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


HTML_TEMPLATE = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>كتالوج المنتجات — {title}</title>
<style>
  :root {{
    --bg:#0e1116; --panel:#161b22; --panel-2:#1c2330; --line:#2a3140;
    --text:#e6edf3; --muted:#8b98a9; --accent:#4f9cf9; --ok:#3fb950;
    --bad:#f85149; --warn:#d29922; --radius:14px;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text);
    font-family:"Segoe UI",Tahoma,system-ui,sans-serif; }}
  header {{ padding:28px 24px 18px; border-bottom:1px solid var(--line);
    background:linear-gradient(180deg,#131923,#0e1116); }}
  h1 {{ margin:0 0 6px; font-size:24px; }}
  .sub {{ color:var(--muted); font-size:14px; }}
  .stats {{ display:flex; flex-wrap:wrap; gap:10px; margin-top:16px; }}
  .stat {{ background:var(--panel); border:1px solid var(--line); border-radius:12px;
    padding:10px 14px; font-size:13px; }}
  .stat b {{ display:block; font-size:18px; }}
  .controls {{ position:sticky; top:0; z-index:20; display:flex; flex-wrap:wrap; gap:10px;
    padding:12px 24px; background:rgba(14,17,22,.92); backdrop-filter:blur(8px);
    border-bottom:1px solid var(--line); }}
  input,select,button {{ background:var(--panel-2); color:var(--text);
    border:1px solid var(--line); border-radius:10px; padding:10px 12px; font-size:14px; }}
  input {{ flex:1 1 260px; }}
  button {{ cursor:pointer; }}
  button:hover {{ border-color:var(--accent); }}
  main {{ padding:20px 24px 60px; }}
  .grid {{ display:grid; gap:16px;
    grid-template-columns:repeat(auto-fill,minmax(260px,1fr)); }}
  .card {{ background:var(--panel); border:1px solid var(--line); border-radius:var(--radius);
    overflow:hidden; display:flex; flex-direction:column; }}
  .card .thumb {{ aspect-ratio:4/3; background:#0b0e13; display:flex; align-items:center;
    justify-content:center; overflow:hidden; }}
  .card .thumb img {{ width:100%; height:100%; object-fit:contain; }}
  .card .body {{ padding:12px 14px 14px; display:flex; flex-direction:column; gap:8px;
    flex:1; }}
  .name {{ font-size:15px; font-weight:600; line-height:1.4; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .pill {{ font-size:11px; padding:3px 8px; border-radius:999px; border:1px solid var(--line);
    background:var(--panel-2); color:var(--muted); }}
  .pill.ok {{ color:var(--ok); border-color:#1d4429; }}
  .pill.bad {{ color:var(--bad); border-color:#4a1f1f; }}
  .pill.warn {{ color:var(--warn); border-color:#4a3c15; }}
  .price {{ font-size:18px; font-weight:700; color:var(--accent); }}
  .compare {{ color:var(--muted); text-decoration:line-through; font-size:13px; }}
  .desc {{ color:var(--muted); font-size:12.5px; max-height:5.4em; overflow:auto;
    white-space:pre-line; }}
  details summary {{ cursor:pointer; font-size:12.5px; color:var(--muted); }}
  table.specs {{ width:100%; border-collapse:collapse; margin-top:6px; font-size:12.5px; }}
  table.specs td {{ border-top:1px solid var(--line); padding:4px 0; vertical-align:top; }}
  table.specs td:first-child {{ color:var(--muted); width:40%; }}
  .links {{ display:flex; gap:8px; margin-top:auto; padding-top:6px; }}
  .links a {{ color:var(--accent); text-decoration:none; font-size:13px; }}
  .links a:hover {{ text-decoration:underline; }}
  .empty {{ color:var(--muted); padding:40px 0; text-align:center; }}
</style>
</head>
<body>
<header>
  <h1>كتالوج المنتجات — {title}</h1>
  <div class="sub">أرشيف كامل للمنتجات مع الأسعار والصور والمواصفات، مجمّع من المتاجر الثلاثة.</div>
  <div class="stats" id="stats"></div>
</header>
<div class="controls">
  <input id="q" type="search" placeholder="ابحث بالاسم، الماركة، التصنيف، SKU…">
  <select id="store"><option value="">كل المتاجر</option></select>
  <select id="cat"><option value="">كل التصنيفات</option></select>
  <select id="stock">
    <option value="">كل الحالات</option>
    <option value="in">متوفر</option>
    <option value="out">غير متوفر</option>
  </select>
  <select id="sort">
    <option value="store">الترتيب: المتجر</option>
    <option value="name">الاسم</option>
    <option value="price-asc">السعر: من الأقل</option>
    <option value="price-desc">السعر: من الأعلى</option>
  </select>
  <button id="reset">تصفير</button>
</div>
<main><div class="grid" id="grid"></div><div class="empty" id="empty" hidden>لا نتائج</div></main>
<script>
const DATA = {data};
const STORE_LABELS = {labels};
const esc = (s) => (s == null ? '' : String(s).replace(/[&<>"]/g, c => (
  {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c])));
const fmt = (v, cur) => {{
  if (v == null) return '—';
  const n = Number(v);
  const s = new Intl.NumberFormat('en-US', {{maximumFractionDigits: 2}}).format(n);
  return cur ? `${{s}} ${{cur}}` : s;
}};
const state = {{ q:'', store:'', cat:'', stock:'', sort:'store' }};
const stores = [...new Set(DATA.map(p => p.store))];
const cats = [...new Set(DATA.map(p => p.category).filter(Boolean))]
  .sort((a, b) => a.localeCompare(b, 'ar'));
const storeSel = document.getElementById('store');
stores.forEach(s => storeSel.add(new Option(STORE_LABELS[s] || s, s)));
const catSel = document.getElementById('cat');
cats.forEach(c => catSel.add(new Option(c, c)));

document.getElementById('stats').innerHTML = [
  ['إجمالي المنتجات', DATA.length],
  ...stores.map(s => [STORE_LABELS[s] || s, DATA.filter(p => p.store === s).length]),
  ['التصنيفات', cats.length],
  ['متوفر', DATA.filter(p => p.inStock === true).length],
  ['له صور', DATA.filter(p => p.image).length],
].map(([label, n]) => `<div class="stat">${{label}}<b>${{n}}</b></div>`).join('');

function match(p) {{
  if (state.store && p.store !== state.store) return false;
  if (state.cat && p.category !== state.cat) return false;
  if (state.stock === 'in' && p.inStock !== true) return false;
  if (state.stock === 'out' && p.inStock !== false) return false;
  if (state.q) {{
    const q = state.q.toLowerCase();
    const hay = [p.name, p.brand, p.category, p.sku, p.storeName, p.description,
      Object.keys(p.specs || {{}}).join(' ')].join(' ').toLowerCase();
    if (!hay.includes(q)) return false;
  }}
  return true;
}}
function card(p) {{
  const stock = p.inStock === true
    ? '<span class="pill ok">متوفر</span>'
    : p.inStock === false ? '<span class="pill bad">غير متوفر</span>'
    : '<span class="pill warn">غير محدد</span>';
  const specs = Object.entries(p.specs || {{}}).filter(([, v]) => v !== null && v !== undefined && v !== '');
  const specsHtml = specs.length
    ? `<details><summary>المواصفات (${{specs.length}})</summary><table class="specs">${{specs
        .map(([k, v]) => `<tr><td>${{esc(k)}}</td><td>${{esc(v)}}</td></tr>`).join('')}}</table></details>`
    : '';
  return `<article class="card">
    <div class="thumb">${{p.image ? `<img loading="lazy" src="${{esc(p.image)}}" alt="${{esc(p.name)}}">` : ''}}</div>
    <div class="body">
      <div class="name">${{esc(p.name)}}</div>
      <div class="meta">
        <span class="pill">${{esc(STORE_LABELS[p.store] || p.store)}}</span>
        ${{p.category ? `<span class="pill">${{esc(p.category)}}</span>` : ''}}
        ${{p.brand ? `<span class="pill">${{esc(p.brand)}}</span>` : ''}}
        ${{p.sku ? `<span class="pill">SKU: ${{esc(p.sku)}}</span>` : ''}}
        ${{stock}}
      </div>
      <div><span class="price">${{fmt(p.price, p.currency)}}</span>
        ${{p.compareAt && p.compareAt !== p.price ? `<span class="compare">${{fmt(p.compareAt, p.currency)}}</span>` : ''}}</div>
      ${{p.description ? `<div class="desc">${{esc(p.description.slice(0, 400))}}</div>` : ''}}
      ${{specsHtml}}
      <div class="links">
        ${{p.url ? `<a href="${{esc(p.url)}}" target="_blank" rel="noopener">عرض في المتجر ↗</a>` : ''}}
        ${{p.images.length > 1 ? `<span class="pill">${{p.images.length}} صور</span>` : ''}}
      </div>
    </div>
  </article>`;
}}
function render() {{
  const items = DATA.filter(match);
  const cmp = {{
    'store': (a, b) => a.store.localeCompare(b.store) || a.name.localeCompare(b.name, 'ar'),
    'name': (a, b) => a.name.localeCompare(b.name, 'ar'),
    'price-asc': (a, b) => (a.price ?? 1e12) - (b.price ?? 1e12),
    'price-desc': (a, b) => (b.price ?? -1) - (a.price ?? -1),
  }}[state.sort];
  items.sort(cmp);
  document.getElementById('grid').innerHTML = items.map(card).join('');
  document.getElementById('empty').hidden = items.length > 0;
}}
['q', 'store', 'cat', 'stock', 'sort'].forEach(id => {{
  const el = document.getElementById(id);
  el.addEventListener('input', () => {{
    state[{{q:'q',store:'store',cat:'cat',stock:'stock',sort:'sort'}}[id]] = el.value;
    render();
  }});
}});
document.getElementById('reset').addEventListener('click', () => {{
  state.q = state.store = state.cat = state.stock = ''; state.sort = 'store';
  ['q','store','cat','stock'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('sort').value = 'store';
  render();
}});
render();
</script>
</body>
</html>
"""


def write_html(path: Path, products: list[Product], title: str) -> Path:
    labels = {p.store: p.store_name for p in products}
    path.write_text(
        HTML_TEMPLATE.format(
            title=html.escape(title), data=_json_for_html(products), labels=json.dumps(labels, ensure_ascii=False)
        ),
        encoding="utf-8",
    )
    return path


def write_categories(path: Path, meta: dict[str, Any], store: str) -> Path:
    rows = []
    for cat_id, cat in sorted((meta.get("categories") or {}).items(), key=lambda kv: str(kv[0])):
        rows.append({"store": store, "id": cat_id, **cat})
    if not rows:
        return path
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=sorted({k for r in rows for k in r}))
        writer.writeheader()
        writer.writerows(rows)
    return path