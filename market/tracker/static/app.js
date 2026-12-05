/* Sourcing Tracker — single-page dashboard (vanilla JS + Chart.js). */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = {
  usdRate: 0.27,
  categories: {},
  overview: null,
  status: null,
  lastJobKey: null,
  view: null,
  dash: { cat: "all", q: "", sort: "order" },
  item: { range: "7d", mode: "stores", showGone: false },
  changes: { type: "" },
  deals: { tier: "hot", cat: "all", bestOnly: false, stockOnly: false, sort: "score", days: 30 },
  charts: [],
  timers: [],
};

/* ---------------------------------------------------------------- theme */
const themeKey = "tracker-theme";
function applyTheme(t) { document.documentElement.dataset.theme = t; }
(function initTheme() {
  let t = null;
  try { t = localStorage.getItem(themeKey); } catch (_) { /* storage blocked */ }
  if (!t) t = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  applyTheme(t);
})();
$("#theme").onclick = () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(t);
  try { localStorage.setItem(themeKey, t); } catch (_) { /* ignore */ }
  route();
};
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const SERIES = () => [1, 2, 3, 4, 5, 6, 7, 8].map((i) => css(`--s${i}`));

/* ---------------------------------------------------------------- api */
async function api(path, opts = {}) {
  const init = { headers: {}, ...opts };
  if (opts.body && typeof opts.body !== "string") {
    init.body = JSON.stringify(opts.body);
    init.headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  if (res.status === 401) { showLogin(); throw new Error("login required"); }
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
  return data;
}

function toast(msg, isErr = false) {
  const el = document.createElement("div");
  el.className = "toast" + (isErr ? " err" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), isErr ? 6000 : 3500);
}

/* ---------------------------------------------------------------- format */
const fmtAED = (v, dp = 0) => v == null ? "—" : `${Number(v).toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp })} AED`;
const fmtUSD = (v) => v == null ? "" : `$${(v * state.usdRate).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
function priceCell(v) {
  return v == null ? `<span class="muted">—</span>` : `<div class="price">${fmtAED(v)}</div><div class="usd">≈ ${fmtUSD(v)}</div>`;
}
function chg(p) {
  if (p == null) return `<span class="chg flat">—</span>`;
  if (Math.abs(p) < 0.05) return `<span class="chg flat">0%</span>`;
  const down = p < 0;
  return `<span class="chg ${down ? "down" : "up"}" title="${down ? "cheaper" : "dearer"}">${down ? "▼" : "▲"} ${Math.abs(p).toFixed(1)}%</span>`;
}
function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
function until(ts) {
  if (!ts) return "—";
  const s = ts - Date.now() / 1000;
  if (s <= 30) return "due now";
  if (s < 3600) return `in ${Math.ceil(s / 60)}m`;
  return `in ${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
}
const dt = (ts) => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
const stockPill = (v) => v === 1 ? `<span class="pill good">✓ In stock</span>` : v === 0 ? `<span class="pill bad">✕ Out of stock</span>` : `<span class="pill">? Unknown</span>`;

/* deal verdicts — computed server-side in tracker/deals.py */
const DEAL_ICO = { mind: "🤯", crazy: "🔥", great: "★", good: "▼", normal: "≈", high: "▲", over: "▲▲" };
const RANKS = ["mind", "crazy", "great", "good", "normal", "high", "over"];
const atLeast = (v, tier) => !!v && RANKS.indexOf(v.tier) <= RANKS.indexOf(tier);
const isHotDeal = (v) => atLeast(v, "great");
function dealTitle(d) {
  const parts = d.parts.map((p) => `${p.label} ${fmtAED(p.ref)}: ${p.pct > 0 ? "+" : ""}${p.pct}%`);
  if (d.vs_used != null) parts.push(`Used (eBay) median: ${d.vs_used > 0 ? "+" : ""}${d.vs_used}%${d.below_used ? " — new, yet cheaper than used" : ""}`);
  if (d.msrp_ignored) parts.push("MSRP left out: used ones sell above it");
  (d.reasons || []).forEach((r) => parts.push(r));
  if (d.confidence === "low") parts.push("only one reference — low confidence");
  return `${d.score > 0 ? "+" : ""}${d.score}% vs usual price\n` + parts.join("\n");
}
function dealPill(d, big = false) {
  if (!d) return `<span class="muted" title="Not enough reference data yet">—</span>`;
  return `<span class="deal t-${d.tier}${big ? " big" : ""}" title="${esc(dealTitle(d))}">${DEAL_ICO[d.tier] || ""} ${esc(d.label)}</span>`;
}
const pctTxt = (p) => p == null ? "—" : `${p > 0 ? "+" : ""}${p.toFixed(1)}%`;

const EVENT_META = {
  hot_deal: { ico: "🔥", cls: "hot", label: "Hot deal" },
  price_drop: { ico: "▼", cls: "good", label: "Price drop" },
  price_rise: { ico: "▲", cls: "bad", label: "Price rise" },
  new_low: { ico: "★", cls: "good", label: "New low" },
  target_hit: { ico: "◎", cls: "good", label: "Target hit" },
  new_listing: { ico: "+", cls: "acc", label: "New listing" },
  back_in_stock: { ico: "✓", cls: "good", label: "Back in stock" },
  out_of_stock: { ico: "✕", cls: "warn", label: "Out of stock" },
  gone: { ico: "−", cls: "warn", label: "Disappeared" },
  returned: { ico: "↺", cls: "acc", label: "Returned" },
};
function eventsHtml(events, withItem = true) {
  if (!events.length) return `<div class="empty">No changes recorded yet — they appear after the second check.</div>`;
  return `<div class="events">${events.map((e) => {
    const m = EVENT_META[e.type] || { ico: "•", cls: "", label: e.type };
    const item = withItem && e.item_name ? `<a href="#/item/${e.item_id}"><b>${esc(e.item_name)}</b></a> · ` : "";
    const link = e.url ? ` <a href="${esc(e.url)}" target="_blank" rel="noopener">open ↗</a>` : "";
    return `<div class="ev" data-key="e${e.id}"><div class="ev-ico ${m.cls}" title="${m.label}">${m.ico}</div>
      <div class="ev-msg">${item}${esc(e.message)}${link}</div><div class="ev-time" title="${dt(e.ts)}">${ago(e.ts)}</div></div>`;
  }).join("")}</div>`;
}

/* inline SVG sparkline — one series, no axes */
function spark(points, w = 120, h = 30) {
  if (!points || points.length < 2) return `<span class="muted" style="font-size:12px">collecting…</span>`;
  const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const sx = (x) => x1 === x0 ? w : ((x - x0) / (x1 - x0)) * (w - 4) + 2;
  const sy = (y) => y1 === y0 ? h / 2 : h - 3 - ((y - y0) / (y1 - y0)) * (h - 6);
  let d = `M${sx(xs[0]).toFixed(1)},${sy(ys[0]).toFixed(1)}`;
  for (let i = 1; i < points.length; i++) d += ` H${sx(xs[i]).toFixed(1)} V${sy(ys[i]).toFixed(1)}`;
  const last = ys[ys.length - 1], first = ys[0];
  const color = last < first ? css("--good") : last > first ? css("--bad") : css("--muted");
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="7-day best price trend">
    <path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    <circle cx="${sx(xs[xs.length - 1]).toFixed(1)}" cy="${sy(last).toFixed(1)}" r="2.5" fill="${color}"/></svg>`;
}

/* ---------------------------------------------------------------- auth */
function showLogin() {
  $("#shell").hidden = true;
  $("#login").hidden = false;
  $("#login-pw").focus();
}
$("#login-form").onsubmit = async (ev) => {
  ev.preventDefault();
  $("#login-err").hidden = true;
  try {
    await api("/api/login", { method: "POST", body: { password: $("#login-pw").value } });
    $("#login").hidden = true;
    boot();
  } catch (e) {
    $("#login-err").textContent = e.message;
    $("#login-err").hidden = false;
  }
};
$("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }); location.reload(); };

/* ---------------------------------------------------------------- scheduler bar */
async function refreshStatus() {
  try {
    state.status = await api("/api/status");
  } catch (_) { return; }
  const s = state.status;
  const busy = !!s.current;
  onAlerts(s.alerts);
  paint($("#sched"), `
    <span class="dot ${s.paused ? "paused" : busy ? "busy" : ""}"></span>
    <b>${s.paused ? "Paused" : busy ? "Working" : "Idle"}</b>
    <span class="muted">·</span> next price check <b>${s.paused ? "—" : until(s.next_track)}</b>
    <span class="muted">·</span> next discovery <b>${s.paused ? "—" : until(s.next_discover)}</b>
    ${s.queue.length ? `<span class="pill acc">${s.queue.length} queued</span>` : ""}`);
  const job = $("#job");
  if (s.current) {
    const c = s.current;
    const pct = c.total ? Math.round((c.done / c.total) * 100) : 0;
    const label = c.kind === "discover" ? "Discovering listings" : "Checking prices";
    job.hidden = false;
    paint(job, `<div class="job-row">
        <div><b>${label}</b> <span class="muted">(${c.trigger})</span> — ${c.done}/${c.total} items
          ${c.current.length ? `<span class="muted">· now: ${esc(c.current.slice(0, 3).join(", "))}</span>` : ""}
          ${c.stats && c.stats.changes ? `<span class="pill acc">${c.stats.changes} changes</span>` : ""}
          ${c.stats && c.stats.new ? `<span class="pill acc">${c.stats.new} new</span>` : ""}</div>
        <button class="btn sm ghost" id="job-cancel">Stop</button></div>
      <div class="bar"><div style="width:${pct}%"></div></div>`);
    $("#job-cancel").onclick = async () => { await api("/api/cancel", { method: "POST", body: { job_id: c.id } }); toast("Stopping after the current items…"); };
  } else {
    job.hidden = true;
  }
  // a job finished → refresh whatever is on screen
  const key = s.recent.length ? `${s.recent[0].id}:${s.recent[0].status}` : null;
  if (state.lastJobKey && key && key !== state.lastJobKey) {
    const r = s.recent[0];
    if (r.stats && (r.stats.changes || r.stats.new)) {
      toast(`${r.kind === "discover" ? "Discovery" : "Price check"} finished: ${r.stats.changes || 0} changes, ${r.stats.new || 0} new listings`);
    }
    if ($("#modal").hidden) route(true);   // never repaint under an open dialog
  }
  state.lastJobKey = key;
}

async function runNow(kind, extra = {}) {
  try {
    await api("/api/run", { method: "POST", body: { kind, ...extra } });
    toast(kind === "discover" ? "Discovery queued — searching every store" : "Price check queued");
    refreshStatus();
  } catch (e) { toast(e.message, true); }
}
$("#btn-track").onclick = () => runNow("track");
$("#btn-discover").onclick = () => runNow("discover");

/* ---------------------------------------------------------------- live rendering
   Background refreshes (a scan finished) patch the page in place instead of
   replacing it: scroll, focus, typed text, open <details> and charts survive,
   and only values that really changed glow for a moment. Rows carry
   data-key so a new row slides in without disturbing its neighbours. */
function paint(el, html) {
  if (!el) return;
  if (!state.soft || !el.firstChild) { el.innerHTML = html; return; }
  const tpl = document.createElement("template");
  tpl.innerHTML = html;
  patchChildren(el, tpl.content);
}
const keyOf = (n) => n.nodeType === 1 ? n.getAttribute("data-key") : null;
function sameNode(a, b) {
  return a.nodeType === b.nodeType && a.nodeName === b.nodeName && !keyOf(a) && !keyOf(b)
    && (a.nodeType !== 1 || (a.id || "") === (b.id || ""));
}
function patchChildren(parent, src) {
  const next = [...src.childNodes];
  const keyed = new Map();
  for (const c of parent.children) if (keyOf(c)) keyed.set(keyOf(c), c);
  let cur = parent.firstChild;
  for (const n of next) {
    const k = keyOf(n);
    if (k && keyed.has(k)) {
      const m = keyed.get(k);
      keyed.delete(k);
      if (m === cur) cur = cur.nextSibling; else parent.insertBefore(m, cur);
      patchNode(m, n);
    } else if (cur && sameNode(cur, n)) {
      patchNode(cur, n);
      cur = cur.nextSibling;
    } else {
      parent.insertBefore(n, cur);
      if (k && n.nodeType === 1) n.classList.add("row-in");
    }
  }
  while (cur) { const after = cur.nextSibling; cur.remove(); cur = after; }
}
const KEEP_ATTRS = new Set(["open"]);   // user-controlled state
function patchNode(a, b) {
  if (a.nodeType !== 1) {
    if (a.nodeValue !== b.nodeValue) { a.nodeValue = b.nodeValue; flash(a.parentElement); }
    return;
  }
  if (a.nodeName === "CANVAS") return;  // Chart.js owns it
  for (const { name, value } of [...b.attributes]) {
    if (!KEEP_ATTRS.has(name) && a.getAttribute(name) !== value) a.setAttribute(name, value);
  }
  for (const { name } of [...a.attributes]) {
    if (!KEEP_ATTRS.has(name) && !b.hasAttribute(name)) a.removeAttribute(name);
  }
  // an empty element with an id is a slot a second render fills (#items-tbl…): leave its content
  if (a.id && !b.firstChild && a.firstChild) return;
  if (a === document.activeElement) return;   // never fight the user's typing
  if (a.nodeName === "INPUT") {
    if (a.type === "checkbox" || a.type === "radio") a.checked = b.hasAttribute("checked");
    else if (a.value !== (b.getAttribute("value") ?? "")) a.value = b.getAttribute("value") ?? "";
    return;
  }
  if (a.nodeName === "SELECT") {
    patchChildren(a, b);
    const sel = b.querySelector("option[selected]");
    if (sel) a.value = sel.value;
    return;
  }
  if (a.nodeName === "TEXTAREA") return;
  patchChildren(a, b);
}
function flash(el) {
  const target = el && el.closest(".price, .num, .deal, .chg, .v");
  if (!target || !state.soft) return;
  target.classList.remove("flash");
  void target.offsetWidth;   // restart the animation
  target.classList.add("flash");
}

/* ---------------------------------------------------------------- router */
function clearCharts() {
  if (state.soft) return;   // a live refresh updates the charts in place (chartOn)
  new Set(state.charts).forEach((c) => c.destroy());
  state.charts = [];
}
/* new Chart(), except that a chart already on this canvas (a live refresh kept
   the canvas) just takes the new data — no blank frame, no redraw from scratch. */
function chartOn(canvas, cfg) {
  const old = canvas ? Chart.getChart(canvas) : null;
  if (old) {
    old.data = cfg.data;
    old.options = cfg.options;
    old.update("none");
    return old;
  }
  return new Chart(canvas, cfg);
}

async function route(soft = false) {
  const hash = location.hash || "#/";
  const [, view, arg] = hash.split("/");
  const name = view || "dash";
  $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.view === (name === "item" ? "dash" : name)));
  const scrollY = window.scrollY;
  state.soft = soft;
  try {
    if (name === "item") await viewItem(Number(arg));
    else if (name === "deals") await viewDeals();
    else if (name === "alerts") await viewAlerts();
    else if (name === "changes") await viewChanges();
    else if (name === "charts") await viewCharts();
    else if (name === "search") { if (!soft) viewSearch(); }
    else if (name === "stores") await viewStores();
    else if (name === "runs") await viewRuns();
    else if (name === "settings") await viewSettings();
    else await viewDash();
  } catch (e) {
    if (e.message !== "login required") paint($("#view"), `<div class="card err">Could not load: ${esc(e.message)}</div>`);
  }
  state.soft = false;
  if (soft) window.scrollTo(0, scrollY);
}
window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });

/* ---------------------------------------------------------------- dashboard */
async function viewDash() {
  const data = await api("/api/overview");
  clearCharts();
  state.overview = data;
  state.usdRate = data.usd_rate;
  navDeals(data.kpis.hot_deals);
  state.categories = data.categories;
  const k = data.kpis, ev = k.events_24h || {};
  const cats = [["all", "All"], ...Object.entries(data.categories).filter(([c]) => data.items.some((i) => i.category === c))];
  const lr = data.last_run;
  paint($("#view"), `
    <div class="page-head"><div><h1>Dashboard</h1>
      <div class="muted">${k.items} models tracked across ${k.stores_enabled} stores · prices in AED (≈ USD at ${data.usd_rate})</div></div>
      <a class="btn" href="/api/export.csv">⤓ Export CSV</a></div>
    <div class="card" id="pulse-card" ${state.soft ? "" : "hidden"}><div class="card-head"><h2>Portfolio pulse · 7d</h2><span class="muted" id="pulse-sub"></span></div>
      <div class="chart-box sm"><canvas id="pulse"></canvas></div></div>
    <div class="tiles">
      <div class="tile click" id="tile-deals" title="Sort the table by best deal"><div class="k">Hot deals now</div><div class="v num" style="color:var(--hot)">${k.hot_deals || 0}</div><div class="s">great, crazy or mind-blowing</div></div>
      <div class="tile"><div class="k">Active listings</div><div class="v num">${k.listings.toLocaleString()}</div><div class="s">in ${k.stores_with_listings} stores</div></div>
      <div class="tile"><div class="k">Price drops · 24h</div><div class="v num" style="color:var(--good)">${ev.price_drop || 0}</div><div class="s">${ev.new_low || 0} new all-time lows</div></div>
      <div class="tile"><div class="k">Price rises · 24h</div><div class="v num" style="color:var(--bad)">${ev.price_rise || 0}</div><div class="s">${ev.out_of_stock || 0} went out of stock</div></div>
      <div class="tile"><div class="k">New listings · 24h</div><div class="v num">${ev.new_listing || 0}</div><div class="s">${ev.gone || 0} disappeared</div></div>
      <div class="tile"><div class="k">Last run</div><div class="v" style="font-size:18px">${lr ? ago(lr.finished_at) : "—"}</div>
        <div class="s">${lr ? `${lr.kind === "discover" ? "discovery" : "price check"} · ${lr.status} · ${lr.stats.duration_s ?? "?"}s` : "no runs yet"}</div></div>
    </div>
    <div class="grid2">
      <div class="card">
        <div class="card-head"><h2>Tracked models</h2>
          <div class="seg" id="cat-seg">${cats.map(([c, l]) => `<button data-c="${c}" class="${state.dash.cat === c ? "on" : ""}">${esc(l)}</button>`).join("")}</div></div>
        <div class="toolbar" style="margin-top:0">
          <input class="grow" id="dash-q" type="search" placeholder="Filter models…" value="${esc(state.dash.q)}">
          <select id="dash-sort">
            ${[["order", "List order"], ["deal", "Best deal"], ["best", "Best price"], ["chg_24h", "Biggest 24h move"], ["chg_7d", "Biggest 7d move"], ["listings", "Most listings"], ["name", "Name"]]
              .map(([v, l]) => `<option value="${v}" ${state.dash.sort === v ? "selected" : ""}>${l}</option>`).join("")}
          </select>
        </div>
        <div class="tbl-wrap"><table id="items-tbl"></table></div>
      </div>
      <div class="card"><div class="card-head"><h2>Latest changes</h2><a href="#/changes">all →</a></div>${eventsHtml(data.events)}</div>
    </div>`);
  $$("#cat-seg button").forEach((b) => b.onclick = () => { state.dash.cat = b.dataset.c; viewDash(); });
  $("#dash-q").oninput = (e) => { state.dash.q = e.target.value; renderItems(); };
  $("#dash-sort").onchange = (e) => { state.dash.sort = e.target.value; renderItems(); };
  $("#tile-deals").onclick = () => { state.dash.sort = "deal"; $("#dash-sort").value = "deal"; renderItems(); $("#items-tbl").scrollIntoView({ behavior: "smooth", block: "start" }); };
  renderItems();
  dashPulse();
}

function renderItems() {
  const data = state.overview;
  const q = state.dash.q.trim().toLowerCase();
  let items = data.items.filter((i) => (state.dash.cat === "all" || i.category === state.dash.cat) && (!q || i.name.toLowerCase().includes(q)));
  const by = state.dash.sort;
  const abs = (v) => v == null ? -1 : Math.abs(v);
  if (by === "deal") items.sort((a, b) => (a.deal ? a.deal.score : 1e9) - (b.deal ? b.deal.score : 1e9));
  else if (by === "best") items.sort((a, b) => (a.best ?? 1e12) - (b.best ?? 1e12));
  else if (by === "chg_24h" || by === "chg_7d") items.sort((a, b) => abs(b[by]) - abs(a[by]));
  else if (by === "listings") items.sort((a, b) => b.n_listings - a.n_listings);
  else if (by === "name") items.sort((a, b) => a.name.localeCompare(b.name));
  else {
    const rank = Object.keys(data.categories);
    items.sort((a, b) => rank.indexOf(a.category) - rank.indexOf(b.category)); // stable: keeps list order inside a category
  }
  const showCat = state.dash.cat === "all";
  let lastCat = null;
  const rows = items.map((i) => {
    let head = "";
    if (showCat && by === "order" && i.category !== lastCat) {
      lastCat = i.category;
      head = `<tr data-key="h-${i.category}"><td colspan="9" style="padding-top:16px"><h3>${esc(data.categories[i.category] || i.category)}</h3></td></tr>`;
    }
    const pending = !i.last_discovery_at;
    const lowTag = i.best != null && i.low != null && i.best <= i.low + 0.01 && i.n_listings ? ` <span class="pill good" title="at its lowest recorded price">low</span>` : "";
    return head + `<tr class="click ${i.enabled ? "" : "dim"}" data-id="${i.id}" data-key="i${i.id}">
      <td><b>${esc(i.name)}</b>${lowTag}<div class="usd">${pending ? "waiting for first discovery" : `checked ${ago(i.last_checked_at)}`}</div></td>
      <td class="r">${priceCell(i.best)}</td>
      <td>${dealPill(i.deal)}${i.used_median ? `<div class="usd" title="median eBay sold price, used (PCPrice.Watch)">used ≈ ${fmtAED(i.used_median)}</div>` : ""}</td>
      <td><span class="ellipsis" style="max-width:150px">${esc(i.best_store || "—")}</span></td>
      <td class="r">${chg(i.chg_24h)}</td>
      <td class="r">${chg(i.chg_7d)}</td>
      <td class="r num">${i.n_listings}<div class="usd">${i.n_in_stock} in stock · ${i.n_stores} stores</div></td>
      <td>${spark(i.spark)}</td>
      <td class="r"><button class="btn sm ghost" data-check="${i.id}" title="Check prices for this model now">↻</button></td></tr>`;
  }).join("");
  paint($("#items-tbl"), `<thead><tr><th>Model</th><th class="r">Best price</th><th>Deal?</th><th>At</th><th class="r">24h</th><th class="r">7d</th>
    <th class="r">Listings</th><th>7-day trend</th><th></th></tr></thead><tbody>${rows || `<tr><td colspan="9" class="empty">No models match.</td></tr>`}</tbody>`);
  $$("#items-tbl tr.click").forEach((tr) => tr.onclick = (e) => {
    if (e.target.closest("[data-check]")) return;
    location.hash = `#/item/${tr.dataset.id}`;
  });
  $$("#items-tbl [data-check]").forEach((b) => b.onclick = () => {
    const item = state.overview.items.find((i) => i.id === Number(b.dataset.check));
    runNow(item && item.last_discovery_at ? "track" : "discover", { item_ids: [Number(b.dataset.check)] });
  });
}

/* ---------------------------------------------------------------- item */
async function viewItem(id) {
  const st = state.item;
  const d = await api(`/api/items/${id}?range=${st.range}&show_excluded=false`);
  state.usdRate = d.usd_rate;
  state.categories = d.categories;
  const it = d.item, cur = d.current;
  const active = d.listings.filter((l) => l.status === "active" && !l.ignored);
  const prices = active.map((l) => l.price).filter((p) => p != null);
  const spread = prices.length > 1 ? Math.max(...prices) - Math.min(...prices) : null;
  const shown = d.listings.filter((l) => st.showGone || (l.status === "active" && !l.ignored));
  const hidden = d.listings.length - shown.length;
  clearCharts();
  paint($("#view"), `
    <a class="crumb" href="#/">← Dashboard</a>
    <div class="page-head"><div><h1>${esc(it.name)}</h1>
      <div class="row muted" style="margin-top:4px"><span class="pill">${esc(state.categories[it.category] || it.category)}</span>
        search “${esc(it.query)}” · checked ${ago(it.last_checked_at)} · discovered ${ago(it.last_discovery_at)}
        ${it.enabled ? "" : `<span class="pill warn">paused</span>`}</div></div>
      <div class="row">
        <button class="btn" id="i-track">↻ Check now</button>
        <button class="btn" id="i-disc">⌕ Discover now</button>
        <button class="btn" id="i-rule">✎ Match rule</button>
        <a class="btn" href="/api/export.csv?item_id=${it.id}">⤓ CSV</a>
      </div></div>
    <div class="tiles">
      <div class="tile"><div class="k">Best price now</div><div class="v num">${fmtAED(cur.best)}</div><div class="s">${cur.best != null ? `≈ ${fmtUSD(cur.best)} · ${esc(cur.best_store)}` : "no buyable listing"}</div></div>
      <div class="tile"><div class="k">Average</div><div class="v num">${fmtAED(cur.avg)}</div><div class="s">${cur.n_listings} listings · ${cur.n_stores} stores</div></div>
      <div class="tile"><div class="k">All-time low</div><div class="v num" style="color:var(--good)">${fmtAED(d.all_time_low)}</div><div class="s">high ${fmtAED(d.all_time_high)}</div></div>
      <div class="tile"><div class="k">Spread now</div><div class="v num">${fmtAED(spread)}</div><div class="s">${spread != null && prices.length ? `dearest is ${((spread / Math.min(...prices)) * 100).toFixed(0)}% above cheapest` : "—"}</div></div>
      <div class="tile"><div class="k">In stock</div><div class="v num">${cur.n_in_stock}<span class="muted" style="font-size:15px"> / ${cur.n_listings}</span></div><div class="s">others: unknown or out</div></div>
      ${it.target_price ? `<div class="tile"><div class="k">Your target</div><div class="v num">${fmtAED(it.target_price)}</div><div class="s">${cur.best != null && cur.best <= it.target_price ? "✓ reached" : cur.best != null ? `${fmtAED(cur.best - it.target_price)} to go` : ""}</div></div>` : ""}
    </div>
    ${dealCard(d, cur)}
    <div class="card">
      <div class="card-head"><h2>Price history</h2>
        <div class="row">
          <div class="seg" id="mode-seg">${[["stores", "Per store"], ["best", "Best & average"]].map(([v, l]) => `<button data-v="${v}" class="${st.mode === v ? "on" : ""}">${l}</button>`).join("")}</div>
          <div class="seg" id="range-seg">${["24h", "7d", "30d", "90d", "all"].map((r) => `<button data-r="${r}" class="${st.range === r ? "on" : ""}">${r === "all" ? "All" : r}</button>`).join("")}</div>
        </div></div>
      <div class="chart-box"><canvas id="chart"></canvas></div>
      <div class="legend" id="legend"></div>
    </div>
    <div class="card">
      <div class="card-head"><h2>Listings <span class="muted" style="font-weight:400">(${active.length} active)</span></h2>
        <label class="chk muted"><input type="checkbox" id="show-gone" ${st.showGone ? "checked" : ""}> show disappeared &amp; muted${hidden && !st.showGone ? ` (${hidden})` : ""}</label></div>
      <div class="tbl-wrap"><table>
        <thead><tr><th>Store</th><th>Listing</th><th class="r">Price</th><th>Deal?</th><th class="r">24h</th><th class="r">Since first seen</th>
          <th class="r">Low / high</th><th>Stock</th><th>Trend</th><th>Seen</th><th></th></tr></thead>
        <tbody>${shown.map((l) => listingRow(l)).join("") || `<tr><td colspan="11" class="empty">${it.last_discovery_at ? "No listing matches this model's rule right now. Open “Match rule” to see what the stores returned." : "Waiting for the first discovery…"}</td></tr>`}</tbody>
      </table></div>
    </div>
    <div class="card"><div class="card-head"><h2>History of changes</h2></div>${eventsHtml(d.events, false)}</div>`);

  $("#i-track").onclick = () => runNow("track", { item_ids: [id] });
  $("#i-disc").onclick = () => runNow("discover", { item_ids: [id] });
  $("#i-rule").onclick = () => ruleEditor(d);
  $$("#range-seg button").forEach((b) => b.onclick = () => { st.range = b.dataset.r; viewItem(id); });
  $$("#mode-seg button").forEach((b) => b.onclick = () => { st.mode = b.dataset.v; viewItem(id); });
  $("#show-gone").onchange = (e) => { st.showGone = e.target.checked; viewItem(id); };
  $$("[data-mute]").forEach((b) => b.onclick = async () => {
    await api(`/api/listings/${b.dataset.mute}`, { method: "POST", body: { ignored: b.dataset.state !== "1" } });
    toast(b.dataset.state === "1" ? "Listing un-muted" : "Listing muted — excluded from best price and alerts");
    viewItem(id);
  });
  drawItemChart(d);
}

function dealCard(d, cur) {
  const deal = d.deal, v = deal.verdict, c = deal.context;
  const used = c.used;
  const head = v
    ? `<div class="deal-head">${dealPill(v, true)}
        <div><div class="deal-score">${Math.abs(v.score).toFixed(1)}% ${v.score <= 0 ? "under" : "over"} the usual price</div>
        <div class="muted">${v.below_used ? "New, yet at or under what used ones sell for. " : ""}${v.confidence === "low" ? "Only one reference so far, so treat this as a hint." : `Blended from ${v.parts.length} references.`}</div></div></div>`
    : `<div class="deal-head"><span class="deal t-none big">… Not rated yet</span><div class="muted">${cur.best == null ? "No buyable listing right now." : "Needs 3+ live listings, 3 days of history or a PCPrice.Watch reference."}</div></div>`;

  // when was it last this cheap?
  let lowLine = "";
  if (cur.best != null && deal.tracked_since) {
    const days = (t) => Math.max(1, Math.round((d.now - t) / 86400));
    lowLine = deal.cheaper_at
      ? (days(deal.cheaper_at) >= 2 ? `<li><b>Lowest in ${days(deal.cheaper_at)} days</b>: last cheaper ${ago(deal.cheaper_at)}.</li>` : "")
      : `<li><b>Lowest price since tracking began</b> (${days(deal.tracked_since)} day${days(deal.tracked_since) === 1 ? "" : "s"} ago).</li>`;
  }
  const reasons = (v ? v.parts : []).map((p) => `<li>${esc(p.label)} <b>${fmtAED(p.ref)}</b>: this is <span class="chg ${p.pct <= 0 ? "down" : "up"}">${pctTxt(p.pct)}</span>${p.key === "market" ? ` <span class="muted">(median of ${c.market_n} listings)</span>` : p.key === "history" ? ` <span class="muted">(${c.history_days} days of data)</span>` : ""}</li>`).join("");
  const usedLine = used ? `<li>Used on eBay: median <b>${fmtAED(used.median)}</b> <span class="muted">(${used.sales} sales, last ${used.window}; most between ${fmtAED(used.p25)} and ${fmtAED(used.p75)})</span>.${cur.best != null ? ` New here costs <span class="chg ${cur.best <= used.median ? "down" : "flat"}">${pctTxt((cur.best - used.median) / used.median * 100)}</span> vs used.` : ""}${used.trend_pct != null ? ` <span class="muted">Used prices are ${used.trend_pct > 1 ? "rising" : used.trend_pct < -1 ? "falling" : "flat"} (${pctTxt(used.trend_pct)} vs 90-day).</span>` : ""}</li>` : "";
  const msrpLine = c.msrp && !(v && v.parts.some((p) => p.key === "msrp")) ? `<li class="muted">Launch MSRP ${fmtAED(c.msrp)}${v && v.msrp_ignored ? ". Left out of the score because used ones sell above it" : ""}.</li>` : "";

  // price ruler
  const marks = [
    { k: "now", label: "Best now", v: cur.best },
    { k: "market", label: "UAE median", v: c.market },
    { k: "history", label: "30-day typical", v: c.history },
    { k: "msrp", label: "MSRP", v: c.msrp },
    { k: "used", label: "Used median", v: used && used.median },
  ].filter((m) => m.v);
  let ruler = "";
  if (cur.best != null && marks.length > 1) {
    const vals = marks.map((m) => m.v).concat(used ? [used.p25, used.p75].filter(Boolean) : []);
    const lo = Math.min(...vals) * 0.95, hi = Math.max(...vals) * 1.04;
    const pos = (x) => ((x - lo) / (hi - lo) * 100).toFixed(2);
    const band = used && used.p25 && used.p75 ? `<div class="r-band" style="left:${pos(used.p25)}%;width:${(pos(used.p75) - pos(used.p25)).toFixed(2)}%" title="Used: middle 50% of eBay sales"></div>` : "";
    ruler = `<div class="ruler" role="img" aria-label="Where the best price sits against the references">
      <div class="r-track">${band}${marks.map((m, i) => `<div class="r-mark m-${m.k}" style="left:${pos(m.v)}%" title="${m.label}: ${fmtAED(m.v)}"><span class="r-lbl ${i % 2 ? "lo" : ""}">${m.label}<b>${fmtAED(m.v)}</b></span></div>`).join("")}</div></div>`;
  }
  const refTxt = c.ref_id
    ? `Market reference <code>${esc(c.ref_id)}</code> from <a href="${esc(deal.source)}" target="_blank" rel="noopener">PCPrice.Watch</a>${deal.ref_fetched_at ? `, fetched ${ago(deal.ref_fetched_at)}` : ", fetching…"}`
    : `No PCPrice.Watch reference for this model. Set one in “Match rule”`;
  return `<div class="card deal-card">
    <div class="card-head"><h2>Deal check</h2><span class="muted" style="font-size:12px">${refTxt}</span></div>
    ${head}${ruler}
    <ul class="deal-why">${lowLine}${reasons}${usedLine}${msrpLine}</ul></div>`;
}

function listingRow(l) {
  const status = l.ignored ? `<span class="pill">muted</span>` : l.suspect ? `<span class="pill warn" title="far below this model's median price — likely a store error or an accessory; not counted as best price">suspect price</span>` : l.status === "gone" ? `<span class="pill warn" title="not returned by the store for ${l.miss_count} checks">gone</span>` : "";
  const sparkPts = (l.series || []).filter((p) => p[1] != null).map((p) => [p[0], p[1]]);
  const discount = l.compare_at && l.compare_at > l.price ? `<div class="usd">was ${fmtAED(l.compare_at)}</div>` : "";
  return `<tr class="${l.status !== "active" || l.ignored ? "dim" : ""}" data-key="l${l.id}">
    <td><b>${esc(l.store_name)}</b> ${status}</td>
    <td class="title-cell"><a class="ellipsis" href="${esc(l.url)}" target="_blank" rel="noopener" title="${esc(l.name)}">${esc(l.name)}</a></td>
    <td class="r">${priceCell(l.price)}${discount}</td>
    <td>${l.deal ? dealPill(l.deal) : ""}</td>
    <td class="r">${chg(l.chg_24h)}</td>
    <td class="r">${chg(l.chg_first)}<div class="usd">${l.changes} change${l.changes === 1 ? "" : "s"}</div></td>
    <td class="r usd">${fmtAED(l.low)}<br>${fmtAED(l.high)}</td>
    <td>${stockPill(l.in_stock)}</td>
    <td>${spark(sparkPts, 90, 26)}</td>
    <td class="usd" title="first seen ${dt(l.first_seen)}">${ago(l.last_seen)}</td>
    <td><button class="btn sm ghost" data-mute="${l.id}" data-state="${l.ignored ? 1 : 0}" title="${l.ignored ? "Include again" : "Not this product? Mute it"}">${l.ignored ? "unmute" : "mute"}</button></td></tr>`;
}

function chartTheme() {
  return { grid: css("--line"), text: css("--muted"), surface: css("--surface") };
}

function drawItemChart(d) {
  const canvas = $("#chart");
  if (!canvas) return;
  if (typeof Chart === "undefined") {
    // Vendor bundle (or CDN fallback) still loading — retry briefly, then
    // degrade to a notice instead of throwing (which would wipe the page).
    if (!canvas.isConnected) return;
    const tries = Number(canvas.dataset.tries || 0);
    if (tries < 20) {
      canvas.dataset.tries = String(tries + 1);
      setTimeout(() => drawItemChart(d), 250);
      return;
    }
    canvas.parentElement.innerHTML = `<div class="empty">Chart library failed to load (expected at <code>/static/vendor/chart.umd.min.js</code>). The table below is unaffected — reload the page, or check the server ships the <code>tracker/static/vendor/</code> bundle.</div>`;
    return;
  }
  const t = chartTheme();
  const st = state.item;
  const palette = SERIES();
  let datasets = [];
  if (st.mode === "best") {
    const pts = d.best_line.filter((p) => p.best != null);
    datasets = [
      { label: "Best price", data: pts.map((p) => ({ x: p.ts * 1000, y: p.best, store: p.best_store })), borderColor: palette[0], backgroundColor: palette[0] },
      { label: "Average", data: d.best_line.filter((p) => p.avg != null).map((p) => ({ x: p.ts * 1000, y: p.avg })), borderColor: css("--muted"), backgroundColor: css("--muted"), borderDash: [5, 4] },
    ];
    const usedPts = (d.deal.used_history || []).filter((p) => p[1] != null);
    if (usedPts.length > 1) {
      const last = usedPts[usedPts.length - 1];
      datasets.push({ label: "Used on eBay (median)", data: [...usedPts, [d.now, last[1]]].map((p) => ({ x: p[0] * 1000, y: p[1] })), borderColor: palette[1], backgroundColor: palette[1], borderDash: [2, 3] });
    }
    const msrp = d.deal.context.msrp;
    if (msrp && pts.length) {
      datasets.push({ label: "Launch MSRP", data: [{ x: (d.since || pts[0].ts) * 1000, y: msrp }, { x: d.now * 1000, y: msrp }], borderColor: palette[7], backgroundColor: palette[7], borderDash: [8, 5], borderWidth: 1 });
    }
  } else {
    // cheapest active listing per store; at most 8 stores (fixed colour per store, alphabetical)
    const perStore = new Map();
    d.listings.filter((l) => l.status === "active" && !l.ignored && l.price != null).forEach((l) => {
      const cur = perStore.get(l.store);
      if (!cur || l.price < cur.price) perStore.set(l.store, l);
    });
    const cheapest = [...perStore.values()].sort((a, b) => a.price - b.price).slice(0, 8);
    cheapest.sort((a, b) => a.store_name.localeCompare(b.store_name));
    datasets = cheapest.map((l, i) => ({
      label: l.store_name,
      data: l.series.filter((p) => p[1] != null).map((p) => ({ x: p[0] * 1000, y: p[1], stock: p[2], title: l.name })),
      borderColor: palette[i], backgroundColor: palette[i],
    }));
    if (perStore.size > 8) $("#legend").dataset.more = String(perStore.size - 8);
  }
  datasets.forEach((ds) => Object.assign(ds, { stepped: "before", borderWidth: ds.borderWidth || 2, pointRadius: 0, pointHoverRadius: 5, pointHitRadius: 8, fill: false, spanGaps: false }));
  if (!datasets.some((ds) => ds.data.length)) {
    canvas.parentElement.innerHTML = `<div class="empty">No price history in this range yet. Every check adds to it — come back after the next run.</div>`;
    return;
  }
  const chart = chartOn(canvas, {
    type: "line",
    data: { datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      scales: {
        x: { type: "linear", min: d.since ? d.since * 1000 : undefined, max: d.now * 1000,
          grid: { color: t.grid, drawTicks: false }, border: { display: false },
          ticks: { color: t.text, maxTicksLimit: 7, padding: 6, callback: (v) => {
            const dte = new Date(v);
            return st.range === "24h" ? dte.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : dte.toLocaleDateString([], { month: "short", day: "numeric" });
          } } },
        y: { grid: { color: t.grid, drawTicks: false }, border: { display: false },
          ticks: { color: t.text, padding: 8, callback: (v) => Number(v).toLocaleString("en-US") } },
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: css("--surface"), titleColor: css("--text"), bodyColor: css("--text-2"),
          borderColor: css("--line"), borderWidth: 1, padding: 10, boxPadding: 4, usePointStyle: true,
          callbacks: {
            title: (items) => new Date(items[0].parsed.x).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }),
            label: (c) => {
              const raw = c.raw;
              const stock = raw.stock === 0 ? " · out of stock" : "";
              const where = raw.store ? ` · ${raw.store}` : "";
              return ` ${c.dataset.label}: ${fmtAED(c.parsed.y)} (≈ ${fmtUSD(c.parsed.y)})${where}${stock}`;
            },
          },
        },
      },
    },
  });
  state.charts.push(chart);
  const more = $("#legend").dataset.more;
  $("#legend").innerHTML = datasets.map((ds, i) => `<button data-i="${i}"><span class="swatch" style="background:${ds.borderColor}"></span>${esc(ds.label)}</button>`).join("")
    + (more ? `<span class="muted">+${more} more stores in the table below</span>` : "");
  $$("#legend button").forEach((b) => b.onclick = () => {
    const i = Number(b.dataset.i);
    const vis = chart.isDatasetVisible(i);
    chart.setDatasetVisibility(i, !vis);
    b.classList.toggle("off", vis);
    chart.update();
  });
}

/* ---------------------------------------------------------------- rule editor */
function openModal(html) {
  $("#modal-body").innerHTML = html;
  $("#modal").hidden = false;
}
function closeModal() { $("#modal").hidden = true; $("#modal-body").innerHTML = ""; }
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal" || e.target.closest("[data-close]")) closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").hidden) closeModal(); });

function ruleEditor(d) {
  const it = d.item;
  openModal(`
    <h2>Match rule — ${esc(it.name)}</h2>
    <p class="muted">Store searches are loose. The rule decides which results really are this model. Terms match whole words;
      letters and digits are split, so <code>4060 ti</code> also catches “4060Ti”. One term per line; <code>a|b</code> means either.</p>
    <div class="form-grid">
      <label class="f">Name<input id="r-name" value="${esc(it.name)}"></label>
      <label class="f">Search query sent to stores<input id="r-query" value="${esc(it.query)}"></label>
      <label class="f">Category<select id="r-cat">${Object.entries(state.categories).map(([c, l]) => `<option value="${c}" ${c === it.category ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
    </div>
    <div class="form-grid">
      <label class="f">Must contain (all lines)<textarea id="r-must">${esc(it.must.join("\n"))}</textarea></label>
      <label class="f">Must NOT contain (any line)<textarea id="r-not">${esc(it.must_not.join("\n"))}</textarea></label>
    </div>
    <label class="chk"><input type="checkbox" id="r-presets" ${it.use_presets ? "checked" : ""}> Also apply the category filter
      <span class="muted">(${d.presets.length} terms: laptops, gaming PCs, accessories…)</span></label>
    <details style="margin:6px 0 0"><summary class="muted" style="cursor:pointer">show category filter terms</summary>
      <div class="muted" style="font-size:12px;margin-top:6px">${d.presets.map((p) => `<code>${esc(p)}</code>`).join(" ")}</div></details>
    <div class="form-grid">
      <label class="f">Min price (AED)<input id="r-min" type="number" value="${it.min_price ?? ""}" placeholder="none"></label>
      <label class="f">Max price (AED)<input id="r-max" type="number" value="${it.max_price ?? ""}" placeholder="none"></label>
      <label class="f">Target price alert (AED)<input id="r-target" type="number" value="${it.target_price ?? ""}" placeholder="none"></label>
      <label class="f">Check every (min)<input id="r-ti" type="number" min="1" value="${it.track_interval ?? ""}" placeholder="global default"></label>
      <label class="f">Discover every (min)<input id="r-di" type="number" min="5" value="${it.discover_interval ?? ""}" placeholder="global default"></label>
      <label class="f" title="PCPrice.Watch model id used for MSRP and used-market prices. Leave empty for automatic, '-' for none.">Market reference<input id="r-ref" value="${esc(it.ref_id ?? "")}" placeholder="${esc(d.deal.auto_ref ? `auto: ${d.deal.auto_ref}` : "none (e.g. rtx4060)")}"></label>
    </div>
    <label class="chk"><input type="checkbox" id="r-enabled" ${it.enabled ? "checked" : ""}> Tracking enabled</label>
    <div class="row" style="margin:16px 0">
      <button class="btn" id="r-preview">Preview against last discovery</button>
      <span class="spacer"></span>
      <button class="btn danger" id="r-delete">Delete model</button>
      <button class="btn primary" id="r-save">Save</button>
    </div>
    <div id="r-out" class="muted">${d.raw_at ? `Last discovery ${ago(d.raw_at)} — preview shows which store results the rule keeps and why the rest are dropped.` : "No discovery yet — run one to get store results to preview."}</div>`);
  const payload = () => ({
    name: $("#r-name").value, query: $("#r-query").value, category: $("#r-cat").value,
    must: $("#r-must").value, must_not: $("#r-not").value, use_presets: $("#r-presets").checked,
    min_price: $("#r-min").value, max_price: $("#r-max").value, target_price: $("#r-target").value,
    track_interval: $("#r-ti").value, discover_interval: $("#r-di").value, enabled: $("#r-enabled").checked,
    ref_id: $("#r-ref").value,
  });
  $("#r-preview").onclick = async () => {
    try {
      const p = payload();
      const res = await api(`/api/items/${it.id}/preview`, { method: "POST", body: { must: p.must, must_not: p.must_not, use_presets: p.use_presets, min_price: p.min_price, max_price: p.max_price, category: p.category } });
      $("#r-out").innerHTML = `<p><b>${res.accepted}</b> of ${res.total} store results kept.</p>
        <div class="preview-list"><table><tbody>${res.hits.map((h) => `<tr class="${h.ok ? "" : "dim"}">
          <td>${h.ok ? `<span class="pill good">keep</span>` : `<span class="pill">drop</span>`}</td>
          <td class="usd">${esc(h.ok ? "" : h.why)}</td><td><b>${esc(h.store_name)}</b></td>
          <td><a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.name)}</a></td><td class="r price">${fmtAED(h.price)}</td></tr>`).join("")}</tbody></table></div>`;
    } catch (e) { toast(e.message, true); }
  };
  $("#r-save").onclick = async () => {
    try {
      const res = await api(`/api/items/${it.id}`, { method: "PUT", body: payload() });
      const r = res.reapplied;
      toast(r ? `Saved — ${r.excluded} listings excluded, ${r.restored + r.added} added` : "Saved");
      if (res.rediscover) toast("Search query changed — rediscovering now");
      closeModal();
      route(true);
    } catch (e) { toast(e.message, true); }
  };
  $("#r-delete").onclick = async () => {
    const b = $("#r-delete");
    if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = "Click again to delete with all history"; return; }
    await api(`/api/items/${it.id}`, { method: "DELETE" });
    closeModal();
    toast("Model deleted");
    location.hash = "#/";
  };
}

/* ---------------------------------------------------------------- deals */
function navDeals(n) {
  const b = $("#nav-deals");
  if (!b) return;
  b.hidden = !n;
  b.textContent = n || "";
}
const STATUS_PILL = {
  live: `<span class="pill good">live</span>`,
  out: `<span class="pill warn">out of stock</span>`,
  gone: `<span class="pill bad">gone</span>`,
  muted: `<span class="pill">muted</span>`,
};
const starBtn = (e) => `<button class="star ${e.watched ? "on" : ""}" data-star="${e.listing_id}" data-tier="${e.deal ? e.deal.tier : ""}" title="${e.watched ? "Stop watching" : "Watch this deal"}" aria-label="${e.watched ? "Stop watching" : "Watch this deal"}">${e.watched ? "★" : "☆"}</button>`;

async function viewDeals() {
  const st = state.deals;
  const d = await api(`/api/deals?days=${st.days}`);
  clearCharts();
  state.usdRate = d.usd_rate;
  state.categories = d.categories;
  state.dealsData = d;
  const s = d.summary;
  navDeals(s.mind + s.crazy + s.great);
  const cats = [["all", "All"], ...Object.entries(d.categories).filter(([c]) => d.live.some((e) => e.category === c))];
  paint($("#view"), `
    <div class="page-head"><div><h1>Deals</h1>
      <div class="muted">Every live listing rated against what a new one usually costs in the UAE, its launch MSRP and the used market. Star a deal to keep following it.</div></div></div>
    <div class="tiles">
      <div class="tile tile-mind"><div class="k">🤯 Mind-blowing</div><div class="v num">${s.mind}</div><div class="s">35%+ under, or cheaper than most used ones</div></div>
      <div class="tile"><div class="k">🔥 Crazy deals</div><div class="v num" style="color:var(--hot)">${s.crazy}</div><div class="s">22%+ under, or at the used price</div></div>
      <div class="tile"><div class="k">★ Great deals</div><div class="v num" style="color:var(--good)">${s.great}</div><div class="s">12–22% under the usual price</div></div>
      <div class="tile"><div class="k">Good prices</div><div class="v num">${s.good}</div><div class="s">5–12% under</div></div>
      <div class="tile"><div class="k">Savings on the table</div><div class="v num">${fmtAED(s.hot_saving)}</div><div class="s">great and better vs usual, ${s.models_with_hot} models</div></div>
      <div class="tile"><div class="k">Deals fired · ${st.days}d</div><div class="v num">${s.fired}</div><div class="s">${s.watched} on your watchlist</div></div>
    </div>
    <div class="card" id="watch-card"></div>
    <div class="card">
      <div class="card-head"><h2>Live deals</h2>
        <div class="seg" id="dl-tier">${[["crazy", "🤯 🔥 Crazy+"], ["hot", "★ Great+"], ["good", "Good+"]].map(([v, l]) => `<button data-v="${v}" class="${st.tier === v ? "on" : ""}">${l}</button>`).join("")}</div></div>
      <div class="toolbar" style="margin-top:0">
        <div class="seg" id="dl-cat">${cats.map(([c, l]) => `<button data-c="${c}" class="${st.cat === c ? "on" : ""}">${esc(l)}</button>`).join("")}</div>
        <label class="chk muted"><input type="checkbox" id="dl-best" ${st.bestOnly ? "checked" : ""}> cheapest per model only</label>
        <label class="chk muted"><input type="checkbox" id="dl-stock" ${st.stockOnly ? "checked" : ""}> confirmed in stock</label>
        <span class="spacer"></span>
        <select id="dl-sort">${[["score", "Biggest discount %"], ["saving", "Biggest saving (AED)"], ["price", "Cheapest"], ["fresh", "Newest price"]]
          .map(([v, l]) => `<option value="${v}" ${st.sort === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      </div>
      <div class="tbl-wrap"><table id="deals-tbl"></table></div>
    </div>
    <div class="card">
      <div class="card-head"><h2>Deal history</h2>
        <div class="seg" id="dl-days">${[7, 30, 90].map((n) => `<button data-n="${n}" class="${st.days === n ? "on" : ""}">${n}d</button>`).join("")}</div></div>
      <div class="chart-box sm" id="dl-chart-box"><canvas id="dl-chart"></canvas></div>
      <div class="tbl-wrap"><table id="hist-tbl"></table></div>
    </div>`);
  $$("#dl-tier button").forEach((b) => b.onclick = () => { st.tier = b.dataset.v; $$("#dl-tier button").forEach((x) => x.classList.toggle("on", x === b)); renderLiveDeals(); });
  $$("#dl-cat button").forEach((b) => b.onclick = () => { st.cat = b.dataset.c; $$("#dl-cat button").forEach((x) => x.classList.toggle("on", x === b)); renderLiveDeals(); });
  $("#dl-best").onchange = (e) => { st.bestOnly = e.target.checked; renderLiveDeals(); };
  $("#dl-stock").onchange = (e) => { st.stockOnly = e.target.checked; renderLiveDeals(); };
  $("#dl-sort").onchange = (e) => { st.sort = e.target.value; renderLiveDeals(); };
  $$("#dl-days button").forEach((b) => b.onclick = () => { st.days = Number(b.dataset.n); viewDeals(); });
  renderWatchlist();
  renderLiveDeals();
  renderDealHistory();
}

async function toggleWatch(btn) {
  const on = !btn.classList.contains("on");
  try {
    await api("/api/deals/watch", { method: "POST", body: { listing_id: Number(btn.dataset.star), on, tier: btn.dataset.tier || null } });
    toast(on ? "Added to your watchlist, you'll see every price move here" : "Removed from your watchlist");
    route(true);
  } catch (e) { toast(e.message, true); }
}

function renderWatchlist() {
  const w = state.dealsData.watched;
  const card = $("#watch-card");
  if (!w.length) {
    paint(card, `<div class="card-head"><h2>Watchlist</h2></div><div class="empty">Nothing watched yet. Tap ☆ on any deal below to follow its price, stock and rating from here.</div>`);
    return;
  }
  paint(card, `<div class="card-head"><h2>Watchlist <span class="muted" style="font-weight:400">(${w.length})</span></h2></div>
    <div class="tbl-wrap"><table><thead><tr><th></th><th>Model · store</th><th class="r">When saved</th><th class="r">Now</th><th class="r">Change</th><th>Rating now</th><th>Status</th><th></th></tr></thead><tbody>
    ${w.map((e) => `<tr class="${e.status === "live" ? "" : "dim"}" data-key="w${e.listing_id}">
      <td>${starBtn(e)}</td>
      <td><a href="#/item/${e.item_id}"><b>${esc(e.item)}</b></a><div class="usd ellipsis" style="max-width:320px" title="${esc(e.name)}">${esc(e.store_name)} · ${esc(e.name)}</div></td>
      <td class="r">${priceCell(e.saved_price)}<div class="usd">${ago(e.saved_at)}</div></td>
      <td class="r">${priceCell(e.price)}</td>
      <td class="r">${chg(e.chg_saved)}</td>
      <td>${e.status === "live" ? dealPill(e.deal) : `<span class="muted">—</span>`}</td>
      <td>${STATUS_PILL[e.status] || ""}</td>
      <td><a class="btn sm ghost" href="${esc(e.url)}" target="_blank" rel="noopener">open ↗</a></td></tr>`).join("")}
    </tbody></table></div>`);
  $$("#watch-card [data-star]").forEach((b) => b.onclick = () => toggleWatch(b));
}

function renderLiveDeals() {
  const st = state.deals, d = state.dealsData;
  const floor = { crazy: "crazy", hot: "great", good: "good" }[st.tier] || "great";
  let rows = d.live.filter((e) => atLeast(e.deal, floor)
    && (st.cat === "all" || e.category === st.cat)
    && (!st.bestOnly || e.is_best)
    && (!st.stockOnly || e.in_stock === 1));
  const by = st.sort;
  if (by === "saving") rows.sort((a, b) => (b.saving || 0) - (a.saving || 0));
  else if (by === "price") rows.sort((a, b) => a.price - b.price);
  else if (by === "fresh") rows.sort((a, b) => (b.price_since || 0) - (a.price_since || 0));
  else rows.sort((a, b) => a.deal.score - b.deal.score);
  paint($("#deals-tbl"), `<thead><tr><th></th><th>Rating</th><th>Model</th><th>Store · listing</th><th class="r">Price</th>
    <th class="r">Usual</th><th class="r">You save</th><th class="r">vs used</th><th>At this price</th><th></th></tr></thead>
    <tbody>${rows.map((e) => `<tr data-key="d${e.listing_id}">
      <td>${starBtn(e)}</td>
      <td>${dealPill(e.deal)}</td>
      <td><a href="#/item/${e.item_id}"><b>${esc(e.item)}</b></a>${e.is_best ? ` <span class="pill acc" title="cheapest buyable listing for this model">best</span>` : ""}<div class="usd">${esc(d.categories[e.category] || e.category)}</div></td>
      <td class="title-cell"><b>${esc(e.store_name)}</b> ${e.in_stock === 1 ? "" : `<span class="pill" title="the store does not say">stock ?</span>`}
        <a class="ellipsis" href="${esc(e.url)}" target="_blank" rel="noopener" title="${esc(e.name)}">${esc(e.name)}</a></td>
      <td class="r">${priceCell(e.price)}${e.compare_at && e.compare_at > e.price ? `<div class="usd">was ${fmtAED(e.compare_at)}</div>` : ""}</td>
      <td class="r usd">${fmtAED(e.usual)}</td>
      <td class="r"><b class="num" style="color:var(--good)">${e.saving != null ? fmtAED(e.saving) : "—"}</b><div class="usd">${pctTxt(e.deal.score)}</div></td>
      <td class="r">${e.deal.vs_used != null ? `<span class="chg ${e.deal.below_used ? "down" : "flat"}">${pctTxt(e.deal.vs_used)}</span>` : `<span class="muted">—</span>`}</td>
      <td class="usd" title="${dt(e.price_since)}">since ${ago(e.price_since).replace(" ago", "")}</td>
      <td><a class="btn sm ghost" href="${esc(e.url)}" target="_blank" rel="noopener">open ↗</a></td></tr>`).join("")
      || `<tr><td colspan="10" class="empty">${d.live.length ? "No deals match these filters." : "No deals right now. Ratings need 3+ live listings, a few days of history or a PCPrice.Watch reference, so they fill in as the tracker runs."}</td></tr>`}</tbody>`);
  $$("#deals-tbl [data-star]").forEach((b) => b.onclick = () => toggleWatch(b));
}

function renderDealHistory() {
  const d = state.dealsData;
  const box = $("#dl-chart-box");
  if (d.per_day.length && typeof Chart !== "undefined") {
    const t = chartTheme();
    state.charts.push(chartOn($("#dl-chart"), {
      type: "bar",
      data: {
        labels: d.per_day.map((p) => new Date(p[0] * 1000).toLocaleDateString([], { month: "short", day: "numeric" })),
        datasets: [{ label: "Hot deals", data: d.per_day.map((p) => p[1]), backgroundColor: css("--hot"), borderWidth: 0, borderRadius: 2, maxBarThickness: 28 }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        scales: {
          x: { grid: { display: false }, border: { display: false }, ticks: { color: t.text, maxTicksLimit: 10 } },
          y: { grid: { color: t.grid, drawTicks: false }, border: { display: false }, ticks: { color: t.text, precision: 0, maxTicksLimit: 4 } },
        },
        plugins: { legend: { display: false }, tooltip: { backgroundColor: t.surface, titleColor: css("--text"), bodyColor: css("--text-2"), borderColor: css("--line"), borderWidth: 1, padding: 10 } },
      },
    }));
  } else box.hidden = true;
  const now = (h) => {
    if (h.now_status !== "live") return STATUS_PILL[h.now_status] || STATUS_PILL.gone;
    if (h.now_price == null) return "—";
    const diff = h.now_price - h.price;
    const tag = Math.abs(diff) < 0.5 ? `<span class="pill good">still on</span>` : diff > 0 ? `<span class="pill warn">price up</span>` : `<span class="pill good">even cheaper</span>`;
    return `${tag} <span class="usd">${fmtAED(h.now_price)}</span>`;
  };
  paint($("#hist-tbl"), `<thead><tr><th>When</th><th>Model</th><th>Store</th><th class="r">Deal price</th><th class="r">vs usual</th><th>Now</th><th></th></tr></thead>
    <tbody>${d.history.map((h) => `<tr data-key="h${h.id}">
      <td class="usd" title="${dt(h.ts)}">${ago(h.ts)}</td>
      <td><a href="#/item/${h.item_id}"><b>${esc(h.item || "—")}</b></a></td>
      <td>${esc(h.store_name || "—")}</td>
      <td class="r">${priceCell(h.price)}</td>
      <td class="r"><span class="chg down">${pctTxt(h.score)}</span></td>
      <td>${now(h)}</td>
      <td>${h.url ? `<a class="btn sm ghost" href="${esc(h.url)}" target="_blank" rel="noopener">open ↗</a>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="7" class="empty">No hot deals fired in the last ${d.days} days yet. They're recorded as the tracker finds them.</td></tr>`}</tbody>`);
}

/* ---------------------------------------------------------------- alerts */
const prefs = {
  get(k, d) { try { const v = localStorage.getItem(`tracker-${k}`); return v == null ? d : JSON.parse(v); } catch (_) { return d; } },
  set(k, v) { try { localStorage.setItem(`tracker-${k}`, JSON.stringify(v)); } catch (_) { /* storage blocked */ } },
};

function chime() {
  if (!prefs.get("alert-sound", true)) return;
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    [880, 1320].forEach((f, i) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = f; o.type = "sine";
      g.gain.setValueAtTime(0.0001, ctx.currentTime + i * 0.14);
      g.gain.exponentialRampToValueAtTime(0.18, ctx.currentTime + i * 0.14 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + i * 0.14 + 0.35);
      o.connect(g).connect(ctx.destination);
      o.start(ctx.currentTime + i * 0.14); o.stop(ctx.currentTime + i * 0.14 + 0.4);
    });
  } catch (_) { /* audio blocked until the user interacts — fine */ }
}

/* called on every status poll: badge, and a ping when a new alert lands */
function onAlerts(a) {
  if (!a) return;
  const b = $("#nav-alerts");
  b.hidden = !a.unread;
  b.textContent = a.unread > 99 ? "99+" : a.unread || "";
  const latest = a.latest ? a.latest.id : 0;
  if (state.alertLatest != null && latest > state.alertLatest) {
    const msg = a.latest.message;
    toast(`${DEAL_ICO[a.latest.tier] || "🔥"} ${msg}`);
    chime();
    if (prefs.get("alert-desktop", false) && "Notification" in window && Notification.permission === "granted") {
      try {
        const n = new Notification(`${DEAL_ICO[a.latest.tier] || ""} New deal alert`, { body: msg, tag: `deal-${latest}` });
        n.onclick = () => { window.focus(); location.hash = "#/alerts"; };
      } catch (_) { /* some browsers only allow notifications from a service worker */ }
    }
    if ((location.hash || "") === "#/alerts") route(true);
  }
  state.alertLatest = latest;
}

const NOW_PILL = {
  live: `<span class="pill good">● still on</span>`,
  cheaper: `<span class="pill good">▼ even cheaper now</span>`,
  up: `<span class="pill warn">▲ price went up</span>`,
  out: `<span class="pill warn">out of stock</span>`,
  gone: `<span class="pill bad">gone</span>`,
};

async function viewAlerts() {
  const d = await api("/api/alerts?limit=150");
  state.usdRate = d.usd_rate;
  const unread = d.alerts.filter((a) => a.unread);
  const desktopOn = prefs.get("alert-desktop", false) && "Notification" in window && Notification.permission === "granted";
  const card = (a) => `<article class="alert-card t-${a.tier}${a.unread ? " unread" : ""}${a.now === "gone" || a.now === "out" ? " stale" : ""}" data-key="a${a.id}">
      <div class="ac-top">${dealPill({ tier: a.tier, label: a.label, parts: [], score: a.score }, true)}
        ${a.unread ? `<span class="ac-new">NEW</span>` : ""}<span class="spacer"></span>
        <span class="usd" title="${dt(a.ts)}">${ago(a.ts)}</span></div>
      <div class="ac-body">
        ${a.image ? `<img class="ac-img" src="${esc(a.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<div class="ac-img ph">${DEAL_ICO[a.tier] || "◆"}</div>`}
        <div class="ac-main">
          <a class="ac-model" href="#/item/${a.item_id}">${esc(a.item || "—")}</a>
          <div class="usd ellipsis" title="${esc(a.listing_name || "")}">${esc(a.store_name || "")}${a.listing_name ? ` · ${esc(a.listing_name)}` : ""}</div>
          <div class="ac-price"><span class="price big">${fmtAED(a.price)}</span><span class="usd">≈ ${fmtUSD(a.price)}</span></div>
          <div class="ac-save">${a.usual ? `usual <s>${fmtAED(a.usual)}</s> · <b>save ${fmtAED(a.saving)}</b> (${pctTxt(a.score)})` : esc(a.message)}</div>
        </div></div>
      <div class="ac-foot">${NOW_PILL[a.now] || ""}${a.now === "cheaper" || a.now === "up" ? ` <span class="usd">${fmtAED(a.now_price)}</span>` : ""}
        <span class="spacer"></span>
        <a class="btn sm ghost" href="#/item/${a.item_id}">model</a>
        ${a.url ? `<a class="btn sm" href="${esc(a.url)}" target="_blank" rel="noopener">open deal ↗</a>` : ""}</div>
    </article>`;
  paint($("#view"), `
    <div class="page-head"><div><h1>Deal alerts</h1>
      <div class="muted">The best deals the tracker catches, the moment it catches them. Keep this tab open for a sound and a desktop notification.</div></div>
      <div class="row">
        <button class="btn" id="al-desktop">${desktopOn ? "🔔 Desktop alerts on" : "🔕 Enable desktop alerts"}</button>
        <button class="btn" id="al-sound">${prefs.get("alert-sound", true) ? "🔊 Sound on" : "🔇 Sound off"}</button>
        <button class="btn" id="al-read" ${unread.length ? "" : "disabled"}>✓ Mark all read</button>
      </div></div>
    <div class="card"><div class="card-head"><h2>Alert me for</h2>
        <div class="seg" id="al-floor">${[["mind", "🤯 Mind-blowing only"], ["crazy", "🔥 Crazy and better"], ["great", "★ Great and better"]]
          .map(([v, l]) => `<button data-v="${v}" class="${d.min_tier === v ? "on" : ""}">${l}</button>`).join("")}</div></div>
      <p class="muted" style="margin:0">Mind-blowing: 35%+ under the usual price, or cheaper than 3 in 4 used ones sell for. Crazy: 22%+ under, or new at the used price.
        Each model alerts at most once a day, unless it climbs a rank or gets cheaper still.</p></div>
    ${d.alerts.length ? `
      ${unread.length ? `<h3 class="al-sec">New · ${unread.length}</h3><div class="alert-grid">${unread.map(card).join("")}</div>` : ""}
      ${d.alerts.length > unread.length ? `<h3 class="al-sec">Earlier</h3><div class="alert-grid">${d.alerts.filter((a) => !a.unread).map(card).join("")}</div>` : ""}`
      : `<div class="card empty alert-empty"><div class="radar"><i></i></div>No ${d.min_tier === "mind" ? "mind-blowing" : d.min_tier === "crazy" ? "crazy or mind-blowing" : "great-or-better"} deals caught yet.
        The tracker checks every listing on its schedule; the first one will ping here.</div>`}`);

  $$("#al-floor button").forEach((b) => b.onclick = async () => {
    await api("/api/settings", { method: "PUT", body: { alert_min_tier: b.dataset.v } });
    refreshStatus();
    viewAlerts();
  });
  $("#al-sound").onclick = () => { prefs.set("alert-sound", !prefs.get("alert-sound", true)); if (prefs.get("alert-sound", true)) chime(); viewAlerts(); };
  $("#al-desktop").onclick = async () => {
    if (!("Notification" in window)) { toast("This browser has no desktop notifications", true); return; }
    if (desktopOn) { prefs.set("alert-desktop", false); viewAlerts(); return; }
    const perm = await Notification.requestPermission();
    prefs.set("alert-desktop", perm === "granted");
    toast(perm === "granted" ? "Desktop alerts on — you'll get one for every new deal while this tab is open" : "Notifications were blocked in the browser settings", perm !== "granted");
    viewAlerts();
  };
  $("#al-read").onclick = async () => { onAlerts(await api("/api/alerts/seen", { method: "POST", body: {} })); viewAlerts(); };
  // opening the page counts as seeing them: the badge clears, the cards keep their NEW mark for this visit
  if (unread.length) api("/api/alerts/seen", { method: "POST", body: { id: unread[0].id } }).then(onAlerts).catch(() => {});
}

/* ---------------------------------------------------------------- changes */
/* five event groups — colours validated for colour-blind separation in both themes */
const EV_GROUPS = [
  { key: "drops", label: "Drops & lows", ico: "▼", types: ["price_drop", "new_low", "target_hit"], color: "--ev-drop" },
  { key: "new", label: "New listings", ico: "+", types: ["new_listing", "returned"], color: "--ev-new" },
  { key: "rises", label: "Rises", ico: "▲", types: ["price_rise"], color: "--ev-rise" },
  { key: "deals", label: "Deals", ico: "🔥", types: ["hot_deal"], color: "--ev-deal" },
  { key: "stock", label: "Stock & gone", ico: "◐", types: ["out_of_stock", "back_in_stock", "gone"], color: "--ev-stock" },
];
const groupOf = (type) => EV_GROUPS.find((g) => g.types.includes(type)) || EV_GROUPS[4];

async function viewChanges() {
  const st = state.changes;
  st.range = st.range || "7d";
  st.groups = st.groups || EV_GROUPS.map((g) => g.key);
  st.q = st.q || "";
  const d = await api(`/api/events?range=${st.range}&limit=3000`);
  state.changesData = d;
  const counts = Object.fromEntries(EV_GROUPS.map((g) => [g.key, 0]));
  d.events.forEach((e) => { counts[groupOf(e.type).key] += 1; });
  paint($("#view"), `
    <div class="page-head"><div><h1>Changes <span class="live-dot" title="updates by itself after every scan">LIVE</span></h1>
      <div class="muted">Everything the tracker noticed: when it happened, how big the moves were, and the full feed.</div></div>
      <div class="seg" id="chg-range">${["24h", "7d", "30d"].map((r) => `<button data-r="${r}" class="${st.range === r ? "on" : ""}">${r}</button>`).join("")}</div></div>
    <div class="ev-tiles" role="group" aria-label="Filter by event type">${EV_GROUPS.map((g) => `
      <button class="ev-tile ${st.groups.includes(g.key) ? "on" : ""}" data-g="${g.key}" style="--c:var(${g.color})" aria-pressed="${st.groups.includes(g.key)}">
        <span class="sw"></span><span class="k">${g.ico} ${g.label}</span><span class="v num">${counts[g.key]}</span></button>`).join("")}</div>
    <div class="chart-grid">
      <div class="card"><div class="card-head"><h2>Activity timeline</h2><span class="muted" style="font-size:12px">click a bar to see just that ${st.range === "24h" ? "hour" : st.range === "7d" ? "6 hours" : "day"}</span></div>
        <div class="chart-box sm"><canvas id="chg-timeline" aria-label="Events over time, stacked by type"></canvas></div></div>
      <div class="card"><div class="card-head"><h2>Price-move radar</h2><span class="muted" style="font-size:12px">each dot is one price change · click to open the model</span></div>
        <div class="chart-box sm"><canvas id="chg-radar" aria-label="Price changes by size and time"></canvas></div></div>
    </div>
    <div class="card">
      <div class="card-head"><h2>Feed</h2>
        <div class="row"><span id="chg-bucket"></span>
          <input type="search" id="chg-q" placeholder="Filter by model or store…" value="${esc(st.q)}"></div></div>
      <div id="chg-feed"></div>
      ${d.capped ? `<p class="muted" style="font-size:12px">Showing the latest ${d.events.length.toLocaleString()} events in this range.</p>` : ""}
    </div>`);
  $$("#chg-range button").forEach((b) => b.onclick = () => { st.range = b.dataset.r; st.bucket = null; viewChanges(); });
  $$(".ev-tile").forEach((b) => b.onclick = () => {
    const k = b.dataset.g;
    // first click isolates a group; clicking the only active group shows all again
    if (st.groups.length === 1 && st.groups[0] === k) st.groups = EV_GROUPS.map((g) => g.key);
    else if (st.groups.length === EV_GROUPS.length) st.groups = [k];
    else st.groups = st.groups.includes(k) ? st.groups.filter((x) => x !== k) : [...st.groups, k];
    if (!st.groups.length) st.groups = EV_GROUPS.map((g) => g.key);
    viewChanges();
  });
  $("#chg-q").oninput = (e) => { st.q = e.target.value; renderFeed(); };
  drawChangeCharts();
  renderFeed();
}

function changeStep(range) { return range === "24h" ? 3600 : range === "7d" ? 6 * 3600 : 86400; }

function filteredEvents(withBucket = true) {
  const st = state.changes, d = state.changesData;
  const q = st.q.trim().toLowerCase();
  const step = changeStep(st.range);
  return [...d.events].sort((a, b) => b.ts - a.ts || b.id - a.id).filter((e) => st.groups.includes(groupOf(e.type).key)
    && (!q || `${e.item_name || ""} ${e.store_name || ""} ${e.listing_name || ""}`.toLowerCase().includes(q))
    && (!withBucket || st.bucket == null || (e.ts >= st.bucket && e.ts < st.bucket + step)));
}

function drawChangeCharts() {
  if (typeof Chart === "undefined") return;
  const st = state.changes, d = state.changesData;
  const t = chartTheme();
  const step = changeStep(st.range);
  const start = Math.floor(d.since / step) * step, end = d.now;
  const edges = [];
  for (let x = start; x <= end; x += step) edges.push(x);
  const events = filteredEvents(false);
  const groups = EV_GROUPS.filter((g) => st.groups.includes(g.key));
  const label = (x) => {
    const dte = new Date(x * 1000);
    return st.range === "24h" ? dte.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : st.range === "7d" ? dte.toLocaleString([], { weekday: "short", hour: "2-digit" })
      : dte.toLocaleDateString([], { month: "short", day: "numeric" });
  };
  const tip = { backgroundColor: t.surface, titleColor: css("--text"), bodyColor: css("--text-2"), borderColor: css("--line"), borderWidth: 1, padding: 10, usePointStyle: true };
  const timeline = chartOn($("#chg-timeline"), {
    type: "bar",
    data: {
      labels: edges.map(label),
      datasets: groups.map((g) => ({
        label: g.label,
        data: edges.map((x) => events.filter((e) => groupOf(e.type) === g && e.ts >= x && e.ts < x + step).length),
        backgroundColor: edges.map((x) => (st.bucket == null || st.bucket === x) ? css(g.color) : alpha(css(g.color), "40")),
        borderColor: t.surface, borderWidth: { top: 2 }, borderSkipped: "bottom", borderRadius: 3, maxBarThickness: 26,
      })),
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      scales: {
        x: { stacked: true, grid: { display: false }, border: { display: false }, ticks: { color: t.text, maxTicksLimit: 8, maxRotation: 0 } },
        y: { stacked: true, grid: { color: t.grid, drawTicks: false }, border: { display: false }, ticks: { color: t.text, precision: 0, maxTicksLimit: 4 } },
      },
      plugins: { legend: { display: false }, tooltip: { ...tip, filter: (c) => c.parsed.y > 0 } },
      onClick: (_, els) => {
        if (!els.length) return;
        const x = edges[els[0].index];
        st.bucket = st.bucket === x ? null : x;
        drawChangeCharts();
        renderFeed();
      },
      onHover: (ev, els) => { ev.native.target.style.cursor = els.length ? "pointer" : "default"; },
    },
  });
  state.charts.push(timeline);

  // radar: one dot per price change, sized by the move
  const moves = events.filter((e) => e.pct != null && (e.type === "price_drop" || e.type === "price_rise"));
  const clamp = (v) => Math.max(-40, Math.min(40, v));
  const dot = (type, g) => ({
    label: g.label,
    data: moves.filter((e) => e.type === type).map((e) => ({ x: e.ts * 1000, y: clamp(e.pct), r: 3 + Math.min(7, Math.abs(e.pct) / 3), e })),
    backgroundColor: css(g.color), borderColor: t.surface, borderWidth: 2, hoverBorderWidth: 2,
  });
  const radarSets = [];
  if (st.groups.includes("drops")) radarSets.push(dot("price_drop", EV_GROUPS[0]));
  if (st.groups.includes("rises")) radarSets.push(dot("price_rise", EV_GROUPS[2]));
  const radar = chartOn($("#chg-radar"), {
    type: "bubble",
    data: { datasets: radarSets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      scales: {
        x: { type: "linear", min: d.since * 1000, max: d.now * 1000, grid: { color: t.grid, drawTicks: false }, border: { display: false },
          ticks: { color: t.text, maxTicksLimit: 6, callback: timeTickFmt(st.range) } },
        y: { suggestedMin: -10, suggestedMax: 10, border: { display: false },
          grid: { color: (c) => c.tick.value === 0 ? css("--muted") : t.grid, drawTicks: false },
          ticks: { color: t.text, maxTicksLimit: 5, callback: (v) => `${v > 0 ? "+" : ""}${v}%` } },
      },
      plugins: {
        legend: { display: false },
        tooltip: { ...tip, callbacks: {
          title: (items) => items[0].raw.e.item_name || "",
          label: (c) => { const e = c.raw.e; return ` ${e.store_name || ""}: ${fmtAED(e.old)} → ${fmtAED(e.new)} (${pctTxt(e.pct)})`; },
          afterLabel: (c) => ` ${dt(c.raw.e.ts)}`,
        } },
      },
      onClick: (_, els) => { if (els.length) location.hash = `#/item/${radarSets[els[0].datasetIndex].data[els[0].index].e.item_id}`; },
      onHover: (ev, els) => { ev.native.target.style.cursor = els.length ? "pointer" : "default"; },
    },
  });
  state.charts.push(radar);
  if (!moves.length && $("#chg-radar")) $("#chg-radar").setAttribute("aria-description", "no price moves in this range");
}

function renderFeed() {
  const st = state.changes;
  const step = changeStep(st.range);
  const shown = filteredEvents(true);
  $("#chg-bucket").innerHTML = st.bucket == null ? "" :
    `<button class="chip on" id="chg-bucket-x" title="Show the whole range again">${new Date(st.bucket * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
      – ${new Date((st.bucket + step) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} ✕</button>`;
  if ($("#chg-bucket-x")) $("#chg-bucket-x").onclick = () => { st.bucket = null; drawChangeCharts(); renderFeed(); };
  const limit = state.changes.limit || 250;
  let lastDay = null;
  const rows = shown.slice(0, limit).map((e) => {
    const g = groupOf(e.type);
    const m = EVENT_META[e.type] || { ico: "•", label: e.type };
    const day = new Date(e.ts * 1000).toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
    const head = day !== lastDay ? `<div class="feed-day" data-key="day-${day}">${day}</div>` : "";
    lastDay = day;
    const move = e.old != null && e.new != null && e.type !== "hot_deal"
      ? `<span class="feed-move">${fmtAED(e.old)} → <b>${fmtAED(e.new)}</b>${e.pct != null ? ` ${chg(e.pct)}` : ""}</span>` : "";
    return `${head}<div class="feed-row" data-key="e${e.id}" style="--c:var(${g.color})">
      <span class="feed-ico" title="${m.label}">${m.ico}</span>
      <div class="feed-main"><div>${e.item_name ? `<a href="#/item/${e.item_id}"><b>${esc(e.item_name)}</b></a> · ` : ""}<span class="muted">${esc(m.label)}</span>${e.store_name ? ` · ${esc(e.store_name)}` : ""}</div>
        <div class="feed-msg">${esc(e.message)}</div></div>
      ${move}
      <span class="feed-time" title="${dt(e.ts)}">${new Date(e.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
      ${e.url ? `<a class="btn sm ghost" href="${esc(e.url)}" target="_blank" rel="noopener">open ↗</a>` : "<span></span>"}</div>`;
  }).join("");
  paint($("#chg-feed"), rows ? `<div class="feed">${rows}</div>${shown.length > limit ? `<button class="btn" id="chg-more" style="margin-top:12px">Show ${Math.min(250, shown.length - limit)} more (${shown.length - limit} left)</button>` : ""}`
    : `<div class="empty">Nothing matches. ${state.changesData.events.length ? "Try another type, or clear the search." : "Changes show up after the second check of a model."}</div>`);
  if ($("#chg-more")) $("#chg-more").onclick = () => { state.changes.limit = limit + 250; renderFeed(); };
}

/* ---------------------------------------------------------------- charts */
function alpha(color, hexA) {
  return /^#[0-9a-fA-F]{6}$/.test(color || "") ? color + hexA : color;
}
function timeTickFmt(range) {
  return (v) => {
    const dte = new Date(v);
    return range === "24h"
      ? dte.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : dte.toLocaleDateString([], { month: "short", day: "numeric" });
  };
}
function baseLineOpts(d, range) {
  const t = chartTheme();
  return {
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: { mode: "nearest", axis: "x", intersect: false },
    scales: {
      x: {
        type: "linear", min: d.since ? d.since * 1000 : undefined, max: d.now * 1000,
        grid: { color: t.grid, drawTicks: false }, border: { display: false },
        ticks: { color: t.text, maxTicksLimit: 7, padding: 6, callback: timeTickFmt(range) },
      },
      y: {
        grid: { color: t.grid, drawTicks: false }, border: { display: false },
        ticks: { color: t.text, padding: 8, maxTicksLimit: 6, callback: (v) => Number(v).toLocaleString("en-US") },
      },
    },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: t.surface, titleColor: css("--text"), bodyColor: css("--text-2"),
        borderColor: css("--line"), borderWidth: 1, padding: 10, boxPadding: 4, usePointStyle: true,
        callbacks: {
          title: (items) => new Date(items[0].parsed.x).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }),
          label: (c) => ` ${c.dataset.label}: ${fmtAED(c.parsed.y)}`,
        },
      },
    },
  };
}
const LINE_DEFAULTS = { stepped: "before", borderWidth: 2, pointRadius: 0, pointHoverRadius: 5, pointHitRadius: 8, fill: false, spanGaps: false };

async function viewCharts(tries = 0) {
  if (typeof Chart === "undefined") {
    if (tries < 20) {
      paint($("#view"), `<div class="card empty">Warming up the chart array…</div>`);
      setTimeout(() => { if ((location.hash || "") === "#/charts") viewCharts(tries + 1); }, 300);
      return;
    }
    paint($("#view"), `<div class="card empty">Chart library failed to load (expected at <code>/static/vendor/chart.umd.min.js</code>). Tables and tracking are unaffected — reload the page.</div>`);
    return;
  }
  const range = state.chartRange || "30d";
  clearCharts();
  if (!state.soft) paint($("#view"), `<div class="page-head"><div><h1>Charts</h1>
      <div class="muted">The whole market at a glance — portfolio, categories, stores, pulse.</div></div>
      <div class="seg" id="ch-range-seg">${["7d", "30d", "90d", "all"].map((r) => `<button data-r="${r}" class="${range === r ? "on" : ""}">${r === "all" ? "All" : r}</button>`).join("")}</div></div>
    <div class="card empty">Sweeping price history…</div>`);
  $$("#ch-range-seg button").forEach((b) => b.onclick = () => { state.chartRange = b.dataset.r; viewCharts(); });
  let d;
  try {
    d = await api(`/api/charts?range=${range}`);
  } catch (e) {
    paint($("#view"), `<div class="card err">Could not load charts: ${esc(e.message)}</div>`);
    return;
  }
  if ((location.hash || "") !== "#/charts") return; // user moved on while loading
  const s = d.summary;
  const pts = d.portfolio.filter((p) => p[1] != null);
  paint($("#view"), `<div class="page-head"><div><h1>Charts</h1>
      <div class="muted">${d.n_items} models · ${range === "all" ? "full history" : `last ${range}`} · prices in AED</div></div>
      <div class="seg" id="ch-range-seg">${["7d", "30d", "90d", "all"].map((r) => `<button data-r="${r}" class="${range === r ? "on" : ""}">${r === "all" ? "All" : r}</button>`).join("")}</div></div>
    <div class="tiles">
      <div class="tile"><div class="k">Portfolio best now</div><div class="v num">${fmtAED(s.total_now)}</div><div class="s">${s.chg != null ? `vs window start: ${chg(s.chg)}` : "no history yet"}</div></div>
      <div class="tile"><div class="k">Price drops</div><div class="v num" style="color:var(--good)">${s.drops}</div><div class="s">${s.lows} new all-time lows</div></div>
      <div class="tile"><div class="k">Price rises</div><div class="v num" style="color:var(--bad)">${s.rises}</div><div class="s">${s.new} new listings</div></div>
      <div class="tile"><div class="k">Coverage now</div><div class="v num">${d.coverage.length ? d.coverage[d.coverage.length - 1][1] : 0}<span class="muted" style="font-size:15px"> listings</span></div><div class="s">across ${d.stores.length} stores</div></div>
    </div>
    <div class="card"><div class="card-head"><h2>Portfolio value — sum of best prices</h2><span class="muted">buying one of everything, cheapest store each</span></div>
      <div class="chart-box"><canvas id="ch-portfolio"></canvas></div></div>
    <div class="card"><div class="card-head"><h2>Categories — median best price</h2></div>
      <div class="chart-box"><canvas id="ch-cats"></canvas></div><div class="legend" id="ch-cats-legend"></div></div>
    <div class="chart-grid">
      <div class="card"><div class="card-head"><h2>Store positions — median listing</h2></div>
        <div class="chart-box sm"><canvas id="ch-stores"></canvas></div></div>
      <div class="card"><div class="card-head"><h2>Market pulse — events per day</h2></div>
        <div class="chart-box sm"><canvas id="ch-pulse"></canvas></div></div>
    </div>
    <div class="card"><div class="card-head"><h2>Biggest movers</h2><span class="muted">by % move in range</span></div>
      ${d.movers.length ? `<div class="tbl-wrap"><table><thead><tr><th>Model</th><th>Store</th><th class="r">Was</th><th class="r">Now</th><th class="r">Move</th><th>When</th></tr></thead><tbody>
        ${d.movers.map((m) => `<tr><td><b>${esc(m.item_name || "—")}</b></td><td class="usd">${esc(m.store_name || "—")}</td>
          <td class="r usd">${fmtAED(m.old)}</td><td class="r">${priceCell(m.new)}</td><td class="r">${chg(m.pct)}</td><td class="usd">${ago(m.ts)}</td></tr>`).join("")}
      </tbody></table></div>` : `<div class="empty">No price moves recorded in this range yet.</div>`}</div>`);
  $$("#ch-range-seg button").forEach((b) => b.onclick = () => { state.chartRange = b.dataset.r; viewCharts(); });

  const palette = SERIES();
  const emptyBox = (id, msg) => { const c = $(id); if (c) c.parentElement.innerHTML = `<div class="empty">${msg}</div>`; };

  // 1 · portfolio
  if (pts.length > 1) {
    const c0 = palette[0];
    state.charts.push(chartOn($("#ch-portfolio"), {
      type: "line",
      data: { datasets: [Object.assign({ label: "Portfolio best", data: pts.map((p) => ({ x: p[0] * 1000, y: p[1] })), borderColor: c0, backgroundColor: alpha(c0, "26"), fill: true }, LINE_DEFAULTS)] },
      options: baseLineOpts(d, range),
    }));
  } else emptyBox("#ch-portfolio", "Not enough history yet — every check adds to it.");

  // 2 · categories
  const catSets = d.categories.filter((c) => c.series.length > 1);
  if (catSets.length) {
    const datasets = catSets.map((c, i) => Object.assign({
      label: c.label, data: c.series.map((p) => ({ x: p[0] * 1000, y: p[1] })),
      borderColor: palette[i % palette.length], backgroundColor: palette[i % palette.length],
    }, LINE_DEFAULTS));
    state.charts.push(chartOn($("#ch-cats"), { type: "line", data: { datasets }, options: baseLineOpts(d, range) }));
    $("#ch-cats-legend").innerHTML = datasets.map((ds, i) => `<button data-i="${i}"><span class="swatch" style="background:${ds.borderColor}"></span>${esc(ds.label)}</button>`).join("");
    const catChart = state.charts[state.charts.length - 1];
    $$("#ch-cats-legend button").forEach((b) => b.onclick = () => {
      const i = Number(b.dataset.i);
      const vis = catChart.isDatasetVisible(i);
      catChart.setDatasetVisibility(i, !vis);
      b.classList.toggle("off", vis);
      catChart.update();
    });
  } else emptyBox("#ch-cats", "No category history in this range yet.");

  // 3 · stores
  if (d.stores.length) {
    const t = chartTheme();
    const storeChart = chartOn($("#ch-stores"), {
      type: "bar",
      data: {
        labels: d.stores.map((x) => x.store_name),
        datasets: [{ data: d.stores.map((x) => x.median), backgroundColor: d.stores.map((_, i) => palette[i % palette.length]), borderWidth: 0, borderRadius: 2 }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false, indexAxis: "y",
        scales: {
          x: { grid: { color: t.grid, drawTicks: false }, border: { display: false }, ticks: { color: t.text, maxTicksLimit: 5, callback: (v) => Number(v).toLocaleString("en-US") } },
          y: { grid: { display: false }, border: { display: false }, ticks: { color: t.text, autoSkip: false } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: t.surface, titleColor: css("--text"), bodyColor: css("--text-2"),
            borderColor: css("--line"), borderWidth: 1, padding: 10,
            callbacks: {
              label: (c) => {
                const st = d.stores[c.dataIndex];
                return [` median ${fmtAED(st.median)} · ${st.listings} listings`,
                  st.cheapest ? ` cheapest: ${fmtAED(st.cheapest.price)} · ${(st.cheapest.item || "").slice(0, 44)}` : ""];
              },
            },
          },
        },
      },
    });
    state.charts.push(storeChart);
  } else emptyBox("#ch-stores", "No active priced listings right now.");

  // 4 · pulse
  if (d.pulse.length) {
    const t = chartTheme();
    state.charts.push(chartOn($("#ch-pulse"), {
      type: "bar",
      data: {
        labels: d.pulse.map((p) => new Date(p.t * 1000).toLocaleDateString([], { month: "short", day: "numeric" })),
        datasets: [
          { label: "Drops", data: d.pulse.map((p) => p.drops), backgroundColor: css("--good"), borderWidth: 0, borderRadius: 2 },
          { label: "Rises", data: d.pulse.map((p) => p.rises), backgroundColor: css("--bad"), borderWidth: 0, borderRadius: 2 },
          { label: "New", data: d.pulse.map((p) => p.new), backgroundColor: css("--muted"), borderWidth: 0, borderRadius: 2 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          x: { grid: { display: false }, border: { display: false }, ticks: { color: t.text, maxTicksLimit: 8 } },
          y: { grid: { color: t.grid, drawTicks: false }, border: { display: false }, ticks: { color: t.text, precision: 0, maxTicksLimit: 5 } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: t.surface, titleColor: css("--text"), bodyColor: css("--text-2"),
            borderColor: css("--line"), borderWidth: 1, padding: 10, usePointStyle: true,
          },
        },
      },
    }));
  } else emptyBox("#ch-pulse", "No events recorded in this range yet.");
}

async function dashPulse() {
  const card = $("#pulse-card");
  if (!card || typeof Chart === "undefined") return;
  let d;
  try {
    d = await api("/api/charts?range=7d");
  } catch (_) { return; }
  if (!$("#pulse") || !$("#pulse").isConnected) return;
  const pts = d.portfolio.filter((p) => p[1] != null);
  if (pts.length < 2) return;
  card.hidden = false;
  const c0 = SERIES()[0];
  state.charts.push(chartOn($("#pulse"), {
    type: "line",
    data: { datasets: [Object.assign({ label: "Portfolio best", data: pts.map((p) => ({ x: p[0] * 1000, y: p[1] })), borderColor: c0, backgroundColor: alpha(c0, "26"), fill: true }, LINE_DEFAULTS)] },
    options: baseLineOpts(d, "7d"),
  }));
  const s = d.summary;
  $("#pulse-sub").textContent = `${fmtAED(s.total_now)} across ${d.n_items} models${s.chg != null ? ` · ${s.chg > 0 ? "+" : ""}${s.chg}% vs 7d ago` : ""}`;
}

/* ---------------------------------------------------------------- quick search */
function viewSearch() {
  paint($("#view"), `<div class="page-head"><div><h1>Quick search</h1>
      <div class="muted">One-off live search across the enabled stores. Nothing is saved unless you track it.</div></div></div>
    <div class="card"><form id="qs" class="row">
      <input id="qs-q" class="grow" style="flex:1;min-width:200px" placeholder="e.g. RTX 5070 Ti, Ryzen 7 9800X3D" required>
      <label class="chk muted"><input type="checkbox" id="qs-all"> include browser-only stores (slow)</label>
      <button class="btn primary">Search</button></form></div>
    <div id="qs-out"></div>`);
  $("#qs").onsubmit = async (e) => {
    e.preventDefault();
    const q = $("#qs-q").value.trim();
    $("#qs-out").innerHTML = `<div class="card empty">Searching every store for “${esc(q)}”… this takes 10–60 seconds.</div>`;
    try {
      const r = await api(`/api/search?q=${encodeURIComponent(q)}&all_stores=${$("#qs-all").checked}`);
      const hits = r.hits.filter((h) => h.price);
      $("#qs-out").innerHTML = `<div class="card"><div class="card-head"><h2>${hits.length} priced results</h2>
          <button class="btn primary" id="qs-track">+ Track “${esc(q)}”</button></div>
        <ul style="margin:0 0 12px;padding-left:18px">${r.verdict.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>
        <div class="tbl-wrap"><table><thead><tr><th>Store</th><th>Listing</th><th class="r">Price</th><th>Stock</th><th class="r">Match</th></tr></thead><tbody>
        ${hits.map((h) => `<tr><td><b>${esc(h.store_name)}</b></td><td class="title-cell"><a class="ellipsis" href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.name)}</a></td>
          <td class="r">${priceCell(h.price)}</td><td>${stockPill(h.in_stock === true ? 1 : h.in_stock === false ? 0 : null)}</td><td class="r usd">${Math.round((h.relevance || 0) * 100)}%</td></tr>`).join("")}
        </tbody></table></div></div>`;
      $("#qs-track").onclick = () => addItemDialog(q);
    } catch (err) { $("#qs-out").innerHTML = `<div class="card err">${esc(err.message)}</div>`; }
  };
}

async function addItemDialog(name = "", category = "") {
  if (!Object.keys(state.categories).length) state.categories = (await api("/api/overview")).categories;
  openModal(`<h2>Track a new model</h2>
    <p class="muted">Pick the category; a search query and match rule are suggested automatically (you can refine them after the first discovery).</p>
    <div class="form-grid">
      <label class="f">Model name<input id="n-name" value="${esc(name)}" placeholder="e.g. GeForce RTX 5070 Ti"></label>
      <label class="f">Category<select id="n-cat">${Object.entries(state.categories).map(([c, l]) => `<option value="${c}" ${c === category ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
      <label class="f">Target price alert (AED)<input id="n-target" type="number" placeholder="optional"></label>
    </div>
    <div id="n-suggest" class="muted"></div>
    <div class="row" style="margin-top:16px"><span class="spacer"></span><button class="btn primary" id="n-save">Track &amp; discover now</button></div>`);
  const guess = () => {
    const n = $("#n-name").value.toLowerCase();
    if (category) return;
    $("#n-cat").value = /rtx|gtx|radeon|\brx\b|arc /.test(n) ? "gpu" : /ddr/.test(n) ? "ram" : /ryzen|core i|\bi[3579]-/.test(n) ? "cpu" : /^[abhxz]\d{3}e?$/.test(n.trim()) ? "motherboard" : $("#n-cat").value;
  };
  const suggest = async () => {
    guess();
    const n = $("#n-name").value.trim();
    if (!n) { $("#n-suggest").textContent = ""; return; }
    const s = await api("/api/items/suggest", { method: "POST", body: { name: n, category: $("#n-cat").value } });
    $("#n-suggest").innerHTML = `Search: <code>${esc(s.query)}</code> · must contain: ${s.must.map((m) => `<code>${esc(m)}</code>`).join(" ")}
      ${s.must_not.length ? ` · excludes: ${s.must_not.map((m) => `<code>${esc(m)}</code>`).join(" ")}` : ""}`;
  };
  $("#n-name").oninput = suggest;
  $("#n-cat").onchange = () => { category = $("#n-cat").value; suggest(); };
  suggest();
  $("#n-save").onclick = async () => {
    try {
      const res = await api("/api/items", { method: "POST", body: { name: $("#n-name").value, category: $("#n-cat").value, target_price: $("#n-target").value } });
      closeModal();
      toast("Tracking started — first discovery queued");
      location.hash = `#/item/${res.id}`;
    } catch (e) { toast(e.message, true); }
  };
}

/* ---------------------------------------------------------------- stores */
async function viewStores() {
  const d = await api("/api/stores");
  paint($("#view"), `<div class="page-head"><div><h1>Stores</h1>
      <div class="muted">Which stores are searched, and how each one has been answering.</div></div>
      <button class="btn primary" id="st-save">Save store selection</button></div>
    <div class="card"><div class="tbl-wrap"><table>
      <thead><tr><th>On</th><th>Store</th><th>Channel</th><th class="r">Listings</th><th class="r">Models</th><th>Last OK</th>
        <th class="r">OK / empty / errors</th><th class="r">Avg time</th><th>Last error</th></tr></thead>
      <tbody>${d.stores.map((s) => {
        const h = s.health || {};
        const errRecent = h.last_error_at && (!h.last_ok_at || h.last_error_at > h.last_ok_at);
        return `<tr class="${s.enabled ? "" : "dim"}">
          <td><input type="checkbox" data-store="${s.key}" ${s.enabled ? "checked" : ""}></td>
          <td><b><a href="${esc(s.home)}" target="_blank" rel="noopener">${esc(s.name)}</a></b>${s.note ? `<div class="usd" style="max-width:300px">${esc(s.note)}</div>` : ""}</td>
          <td>${s.browser_only ? `<span class="pill warn">browser only</span>` : `<span class="pill">${esc(s.kind)}</span>`}${s.default_on ? "" : ` <span class="pill">off by default</span>`}</td>
          <td class="r num">${s.listings}</td><td class="r num">${s.items}</td>
          <td class="usd">${h.last_ok_at ? ago(h.last_ok_at) : "—"}</td>
          <td class="r num">${h.ok_count ?? 0} / ${h.empty_count ?? 0} / ${h.error_count ? `<span style="color:var(--bad)">${h.error_count}</span>` : 0}</td>
          <td class="r usd">${h.avg_ms ? (h.avg_ms / 1000).toFixed(1) + "s" : "—"}</td>
          <td class="usd" style="max-width:260px">${errRecent ? `<span style="color:var(--bad)">${esc((h.last_error || "").slice(0, 120))}</span>` : h.last_error ? `<span title="${esc(h.last_error)}">recovered</span>` : ""}</td></tr>`;
      }).join("")}</tbody></table></div></div>
    <p class="muted">“Browser only” stores sit behind bot walls. They need a stealth browser, are slow, and rarely clear from a datacenter IP, so they are off by default.
      “Empty” means the store answered but had nothing for that search; listings are only marked gone after a store answers without them.</p>`);
  $("#st-save").onclick = async () => {
    const stores = $$("[data-store]").filter((c) => c.checked).map((c) => c.dataset.store);
    await api("/api/settings", { method: "PUT", body: { stores } });
    toast(`Saved — ${stores.length} stores enabled`);
    viewStores();
  };
}

/* ---------------------------------------------------------------- runs */
async function viewRuns() {
  const [r, logs] = await Promise.all([api("/api/runs?limit=60"), api("/api/logs?limit=250")]);
  paint($("#view"), `<div class="page-head"><div><h1>Runs &amp; logs</h1><div class="muted">Every discovery and price check the scheduler ran.</div></div></div>
    <div class="card"><div class="tbl-wrap"><table>
      <thead><tr><th>#</th><th>Kind</th><th>Trigger</th><th>Started</th><th class="r">Duration</th><th>Status</th>
        <th class="r">Models</th><th class="r">Listings seen</th><th class="r">New</th><th class="r">Changes</th><th class="r">Gone</th><th>Store errors</th></tr></thead>
      <tbody>${r.runs.map((x) => {
        const s = x.stats || {};
        const errs = Object.entries(s.store_errors || {});
        const cls = x.status === "done" ? "good" : x.status === "running" ? "acc" : "warn";
        return `<tr><td class="usd">${x.id}</td><td>${x.kind === "discover" ? "Discovery" : "Price check"}</td><td class="usd">${x.trigger}</td>
          <td class="usd">${dt(x.started_at)}</td><td class="r usd">${x.finished_at ? `${x.finished_at - x.started_at}s` : "…"}</td>
          <td><span class="pill ${cls}">${x.status}</span></td><td class="r num">${x.items}</td><td class="r num">${s.seen ?? "—"}</td>
          <td class="r num">${s.new ?? "—"}</td><td class="r num">${s.changes ?? "—"}</td><td class="r num">${s.gone ?? "—"}</td>
          <td class="usd">${errs.length ? errs.map(([k, n]) => `${esc(k)}×${n}`).join(", ") : ""}</td></tr>`;
      }).join("") || `<tr><td colspan="12" class="empty">No runs yet.</td></tr>`}</tbody></table></div></div>
    <div class="card"><div class="card-head"><h2>Server log</h2><button class="btn sm" id="log-refresh">Refresh</button></div>
      <div class="log" id="log">${logs.lines.map((l) => `<div class="${l.level}">${new Date(l.ts * 1000).toLocaleTimeString()} ${l.level.padEnd(7)} ${esc(l.name)}: ${esc(l.msg)}</div>`).join("") || "empty"}</div></div>`);
  const log = $("#log");
  log.scrollTop = log.scrollHeight;
  $("#log-refresh").onclick = () => viewRuns();
}

/* ---------------------------------------------------------------- settings */
async function viewSettings() {
  const [s, ov, mk] = await Promise.all([api("/api/settings"), api("/api/overview"), api("/api/market")]);
  state.categories = ov.categories;
  const v = s.settings;
  paint($("#view"), `<div class="page-head"><div><h1>Items &amp; settings</h1></div>
      <div class="row"><button class="btn" id="add-item">+ Track a model</button></div></div>
    <div class="card"><div class="card-head"><h2>Schedule</h2>
        <label class="chk"><input type="checkbox" id="s-paused" ${v.paused ? "checked" : ""}> Pause the automatic schedule</label></div>
      <div class="form-grid">
        <label class="f">Discover new listings every (minutes)<input id="s-di" type="number" min="5" value="${v.discover_interval}"></label>
        <label class="f">Check prices every (minutes)<input id="s-ti" type="number" min="1" value="${v.track_interval}"></label>
        <label class="f">Mark a listing gone after N misses<input id="s-miss" type="number" min="1" value="${v.miss_threshold}"></label>
        <label class="f">Flag price moves from (%)<input id="s-alert" type="number" step="0.1" min="0" value="${v.alert_min_pct}"></label>
        <label class="f">Models in parallel<input id="s-conc" type="number" min="1" max="8" value="${v.concurrency}"></label>
        <label class="f">Stores in parallel per model<input id="s-sw" type="number" min="1" max="16" value="${v.store_workers}"></label>
        <label class="f">Results per store &amp; search<input id="s-lim" type="number" min="5" max="50" value="${v.per_store_limit}"></label>
      </div>
      <p class="muted">Per-model overrides live in each model's “Match rule” dialog. Keep the parallelism modest: the stores are real shops, and hammering them gets the server's IP blocked.</p>
      <button class="btn primary" id="s-save">Save settings</button></div>
    <div class="card"><div class="card-head"><h2>Tracked models (${ov.items.length})</h2></div>
      <div class="tbl-wrap"><table><thead><tr><th>On</th><th>Model</th><th>Category</th><th>Search query</th><th class="r">Listings</th><th>Last discovery</th><th></th></tr></thead>
      <tbody>${ov.items.map((i) => `<tr class="${i.enabled ? "" : "dim"}"><td><input type="checkbox" data-en="${i.id}" ${i.enabled ? "checked" : ""}></td>
        <td><a href="#/item/${i.id}"><b>${esc(i.name)}</b></a></td><td class="usd">${esc(ov.categories[i.category] || i.category)}</td>
        <td><code>${esc(i.query)}</code></td><td class="r num">${i.n_listings}</td><td class="usd">${ago(i.last_discovery_at)}</td>
        <td><a class="btn sm ghost" href="#/item/${i.id}">open</a></td></tr>`).join("")}</tbody></table></div></div>
    <div class="card"><div class="card-head"><h2>Deal references</h2>
        <button class="btn sm" id="mk-refresh">↻ Refresh now</button></div>
      <p class="muted">Each model is rated against the UAE market now, its own 30-day typical price, its launch MSRP and the used eBay market,
        from <a href="${esc(mk.source)}" target="_blank" rel="noopener">PCPrice.Watch</a> (refreshed every ${mk.refresh_hours}h).
        ${mk.items.filter((i) => i.status === "ok").length} of ${mk.items.length} models have a reference. Change one in the model's “Match rule”.</p>
      <details><summary class="muted" style="cursor:pointer">show per-model references</summary>
      <div class="tbl-wrap"><table><thead><tr><th>Model</th><th>Reference</th><th class="r">MSRP</th><th class="r">Used median</th><th>Status</th></tr></thead>
      <tbody>${mk.items.map((i) => `<tr><td><a href="#/item/${i.id}">${esc(i.name)}</a></td><td><code>${esc(i.ref_id || "—")}</code>${i.override ? ` <span class="pill">manual</span>` : ""}</td>
        <td class="r usd">${fmtAED(i.msrp)}</td><td class="r usd">${i.used ? `${fmtAED(i.used.median)} · ${i.used.sales} sales` : "—"}</td>
        <td>${{ ok: `<span class="pill good">ok · ${ago(i.fetched_at)}</span>`, missing: `<span class="pill warn">not on PCPrice.Watch</span>`, pending: `<span class="pill">pending</span>`, off: `<span class="pill">none</span>` }[i.status]}</td></tr>`).join("")}</tbody></table></div></details></div>
    <div class="card"><div class="card-head"><h2>Import a list</h2></div>
      <p class="muted">Paste models one per line, optionally under category headers like “Graphics Cards”, “RAM”, “Motherboards”, “CPUs” (the TRACK_IT.txt layout). Models already tracked are skipped.</p>
      <textarea id="imp" placeholder="Graphics Cards&#10;1	GeForce RTX 5070 Ti&#10;CPUs&#10;1	Ryzen 7 9800X3D"></textarea>
      <div class="row" style="margin-top:10px"><button class="btn primary" id="imp-go">Import &amp; discover</button></div></div>`);
  $("#add-item").onclick = () => addItemDialog();
  $("#mk-refresh").onclick = async () => { await api("/api/market/refresh", { method: "POST" }); toast("Refreshing deal references in the background…"); };
  $("#s-save").onclick = async () => {
    await api("/api/settings", { method: "PUT", body: {
      discover_interval: $("#s-di").value, track_interval: $("#s-ti").value, miss_threshold: $("#s-miss").value,
      alert_min_pct: $("#s-alert").value, concurrency: $("#s-conc").value, store_workers: $("#s-sw").value,
      per_store_limit: $("#s-lim").value, paused: $("#s-paused").checked } });
    toast("Settings saved");
    refreshStatus();
    viewSettings();
  };
  $("#s-paused").onchange = async (e) => {
    await api("/api/settings", { method: "PUT", body: { paused: e.target.checked } });
    toast(e.target.checked ? "Schedule paused — manual runs still work" : "Schedule resumed");
    refreshStatus();
  };
  $$("[data-en]").forEach((c) => c.onchange = async () => {
    await api(`/api/items/${c.dataset.en}`, { method: "PUT", body: { enabled: c.checked } });
    c.closest("tr").classList.toggle("dim", !c.checked);
  });
  $("#imp-go").onclick = async () => {
    const r = await api("/api/import", { method: "POST", body: { text: $("#imp").value } });
    toast(`Imported ${r.added} models (${r.skipped} already tracked)`);
    viewSettings();
  };
}

/* ---------------------------------------------------------------- boot */
async function boot() {
  let me;
  try { me = await api("/api/me"); } catch (_) { return; }
  if (me.auth_required && !me.logged_in) { showLogin(); return; }
  $("#logout").hidden = !me.auth_required;
  $("#shell").hidden = false;
  await refreshStatus();
  await route();
  state.timers.forEach(clearInterval);
  state.timers = [
    setInterval(refreshStatus, 3000),
    // keep the dashboard's "x min ago" and numbers fresh without user action
    setInterval(() => { const typing = document.activeElement && /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName);
      if (["#/", "#/deals", "#/alerts"].includes(location.hash || "#/") && $("#modal").hidden && !typing) route(true); }, 60000),
  ];
}
boot();
