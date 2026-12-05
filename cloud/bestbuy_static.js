/* Static-snapshot version of GET /api/deals for the Best Buy dashboard:
 * the same filters / sorts as app/main.py deal_rows(), run over data/deals_all.json. */
(function () {
  "use strict";
  const SORTS = {
    score: (a, b) => b.score - a.score,
    pct: (a, b) => b.pct - a.pct,
    savings: (a, b) => b.savings - a.savings,
    price: (a, b) => a.price - b.price,
    price_desc: (a, b) => b.price - a.price,
    newest: (a, b) => b.first_seen - a.first_seen,
    changed: (a, b) => b.last_change - a.last_change,
  };
  window.STATIC_HANDLERS = window.STATIC_HANDLERS || {};
  window.STATIC_HANDLERS["/api/deals"] = async (p, load) => {
    const all = (await load("deals_all.json")) || { items: [], conditions: [] };
    const num = (k) => Number(p.get(k) || 0);
    const yes = (k) => p.get(k) === "true";
    const words = (p.get("q") || "").toLowerCase().split(/\s+/).filter(Boolean);
    const cond = p.get("condition") || "";
    const watch = String(num("watch") || "");
    const newSince = num("new_hours") ? Date.now() / 1000 - num("new_hours") * 3600 : 0;
    const rows = all.items.filter((r) =>
      (yes("inactive") || r.active) &&
      !!r.hidden === yes("hidden") &&
      (!cond || r.condition === cond) &&
      (!yes("starred") || r.starred) &&
      (!watch || String(r.watch_ids || "").split(",").includes(watch)) &&
      (!newSince || r.first_seen >= newSince) &&
      words.every((w) => r.name.toLowerCase().includes(w) || r.sku === w) &&
      r.pct >= num("min_pct") && r.score >= num("min_score") &&
      (!num("max_price") || r.price <= num("max_price")));
    rows.sort(SORTS[p.get("sort")] || SORTS.score);
    const offset = num("offset"), limit = num("limit") || 60;
    return { total: rows.length, items: rows.slice(offset, offset + limit), conditions: all.conditions };
  };
})();
