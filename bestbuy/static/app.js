"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => v == null ? "—" : "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const money0 = (v) => v == null ? "—" : "$" + Math.round(v).toLocaleString();
const ago = (ts) => {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
};
const KIND = { new: "🆕 New", drop: "📉 Price drop", back: "🔁 Back in stock", low: "🏆 All-time low", test: "🧪 Test" };
const COND_COLORS = { excellent: "#2fd67b", certified: "#5aa0ff", good: "#ffd23f", fair: "#ff9f1a" };
const scoreClass = (s) => s >= 85 ? "s-insane" : s >= 70 ? "s-great" : s >= 50 ? "s-good" : s > 0 ? "s-meh" : "s-bad";

async function api(path, opts = {}) {
  const o = { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } };
  if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
  const r = await fetch(path, o);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}

const state = { settings: {}, status: {}, watches: [], deals: [], dealsTotal: 0, offset: 0, unread: 0, tab: "deals" };

/* ---------------- tabs ---------------- */
function showTab(name) {
  state.tab = name;
  $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  history.replaceState(null, "", "#" + name);
  if (name === "deals") loadDeals();
  if (name === "alerts") loadAlerts();
  if (name === "watches") loadWatches();
  if (name === "settings") loadSettings();
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

/* ---------------- toasts / notifications ---------------- */
function toast(html, { img, hot, onclick, timeout = 7000 } = {}) {
  const el = document.createElement("div");
  el.className = "toast" + (hot ? " hot" : "") + (img ? "" : " plain");
  el.innerHTML = (img ? `<img src="${esc(img)}" alt="">` : "") + `<div>${html}</div>`;
  el.onclick = () => { onclick?.(); el.remove(); };
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), timeout);
}
const note = (msg, ok = true) => toast(`<b class="${ok ? "ok" : "bad"}">${esc(msg)}</b>`, { timeout: 4500 });

let audioCtx;
function beep(hot) {
  try {
    audioCtx = audioCtx || new AudioContext();
    const notes = hot ? [880, 1175, 1568] : [660, 990];
    notes.forEach((f, i) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.type = "sine"; o.frequency.value = f;
      const t = audioCtx.currentTime + i * 0.12;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);
      o.connect(g).connect(audioCtx.destination);
      o.start(t); o.stop(t + 0.2);
    });
  } catch {}
}

function onAlert(a) {
  const hot = a.score >= 85;
  if (a.kind !== "test") { state.unread++; renderUnread(); }
  const s = state.settings;
  if (s.notify_browser !== false) {
    toast(`<b>${esc(KIND[a.kind] || a.kind)} · ${money(a.price)} <span class="off">-${Math.round(a.pct)}%</span> · score ${Math.round(a.score)}</b><div class="t">${esc(a.name)}</div>`,
      { img: a.image, hot, timeout: 12000, onclick: () => window.open(a.url, "_blank") });
    if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
      const n = new Notification(`${KIND[a.kind] || a.kind}: ${money(a.price)} (-${Math.round(a.pct)}%)`, {
        body: `${a.name}\nScore ${Math.round(a.score)} · save ${money(a.savings)}`, icon: a.image || undefined, tag: `${a.sku}-${a.condition}`,
      });
      n.onclick = () => { window.open(a.url, "_blank"); n.close(); };
    }
  }
  if (s.notify_sound !== false) beep(hot);
}

function renderUnread() {
  const b = $("#c-unread");
  b.textContent = state.unread;
  b.classList.toggle("hidden", !state.unread);
  document.title = (state.unread ? `(${state.unread}) ` : "") + "OpenBox Hunter";
}

/* ---------------- status / live events ---------------- */
function renderStatus(st) {
  state.status = { ...state.status, ...st };
  st = state.status;
  $("#demo-pill").classList.toggle("hidden", !st.demo_mode);
  $("#calls").textContent = st.demo_mode ? "" : `${(st.calls_today || 0).toLocaleString()} API calls today`;
  const btn = $("#scan-btn");
  btn.disabled = !!st.running;
  btn.innerHTML = st.running ? '<span class="spin">⟳</span> Scanning' : "⟳ Scan now";
  let txt;
  if (st.running) txt = st.progress || "Scanning…";
  else if (st.quiet) txt = "🌙 Quiet hours · last scan " + ago(st.last_end);
  else txt = `Last scan ${ago(st.last_end)}` + (st.next_scan ? ` · next in ${fmtIn(st.next_scan)}` : "");
  $("#status-text").textContent = txt;
  const ban = $("#banner");
  if (!st.has_key && !st.demo_mode) {
    ban.className = "banner";
    ban.innerHTML = `🔑 <b>Add your Best Buy API key</b> to start hunting — or try it out first with demo data.
      <button class="btn yellow sm" onclick="showTab('settings');setTimeout(()=>document.querySelector('[name=api_key]').focus(),50)">Add API key</button>
      <button class="btn sm" onclick="enableDemo()">Try demo mode</button>`;
  } else if (st.last_error) {
    ban.className = "banner err";
    ban.innerHTML = "⚠ " + esc(st.last_error);
  } else ban.className = "banner hidden";
}
function fmtIn(ts) {
  const s = Math.max(0, Math.round(ts - Date.now() / 1000));
  return s >= 60 ? Math.floor(s / 60) + "m " + (s % 60) + "s" : s + "s";
}
setInterval(() => !state.status.running && renderStatus({}), 1000);

async function enableDemo() {
  await api("/api/settings", { method: "PUT", body: { demo_mode: true } });
  state.settings.demo_mode = true;
  note("Demo mode on — first scan builds a baseline, then alerts start flowing on later scans.");
  refreshStatus();
}
window.enableDemo = enableDemo;
window.showTab = showTab;

async function refreshStatus() {
  const st = await api("/api/status");
  renderStatus(st);
  const c = st.counts || {};
  $("#c-watches").textContent = c.watches || "";
  state.unread = c.unread || 0;
  renderUnread();
}

function connect() {
  const es = new EventSource("/api/events");
  es.addEventListener("status", (e) => renderStatus(JSON.parse(e.data)));
  es.addEventListener("alert", (e) => onAlert(JSON.parse(e.data)));
  es.addEventListener("scan", (e) => {
    const s = JSON.parse(e.data);
    refreshStatus();
    if (state.tab === "deals") loadDeals(false, true);
    if (state.tab === "watches") loadWatches();
    if (state.tab === "alerts") loadAlerts();
    if (s.alerts) toast(`<b>Scan done</b><div class="t">${s.offers} offers · ${s.alerts} new alerts · ${s.seconds}s</div>`, { timeout: 4000 });
  });
  es.onerror = () => { $("#status-text").textContent = "Disconnected — reconnecting…"; };
}

$("#scan-btn").addEventListener("click", async () => {
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
  const r = await api("/api/scan", { method: "POST", body: {} });
  if (!r.ok) note(r.message, false);
});

/* ---------------- deals ---------------- */
const F = { q: "#f-q", condition: "#f-cond", min_pct: "#f-pct", min_score: "#f-score", max_price: "#f-max", watch: "#f-watch", sort: "#f-sort" };
function dealParams() {
  const p = new URLSearchParams();
  for (const [k, sel] of Object.entries(F)) { const v = $(sel).value; if (v && v !== "0") p.set(k, v); }
  if ($("#f-new").checked) p.set("new_hours", 24);
  if ($("#f-star").checked) p.set("starred", "true");
  if ($("#f-sold").checked) p.set("inactive", "true");
  if ($("#f-hidden").checked) p.set("hidden", "true");
  return p;
}
function saveFilters() {
  const f = {}; for (const [k, sel] of Object.entries(F)) f[k] = $(sel).value;
  ["f-new", "f-star", "f-sold", "f-hidden"].forEach((id) => (f[id] = $("#" + id).checked));
  localStorage.setItem("filters", JSON.stringify(f));
}
function restoreFilters() {
  try {
    const f = JSON.parse(localStorage.getItem("filters") || "{}");
    for (const [k, sel] of Object.entries(F)) if (f[k] != null && k !== "watch" && k !== "condition") $(sel).value = f[k];
    ["f-new", "f-star", "f-sold", "f-hidden"].forEach((id) => ($("#" + id).checked = !!f[id]));
    state.pendingFilters = f;
  } catch {}
}

let dealsTimer;
Object.values(F).concat(["#f-new", "#f-star", "#f-sold", "#f-hidden"]).forEach((sel) =>
  $(sel).addEventListener(sel === "#f-q" ? "input" : "change", () => { clearTimeout(dealsTimer); dealsTimer = setTimeout(() => { saveFilters(); loadDeals(); }, 200); }));
$("#more").addEventListener("click", () => loadDeals(true));
$("#export").addEventListener("click", () => { location.href = "/api/deals.csv?" + dealParams(); });

let knownKeys = new Set();
async function loadDeals(append = false, live = false) {
  const p = dealParams();
  const limit = 60;
  if (!append) state.offset = 0;
  p.set("limit", live ? Math.max(limit, state.offset + limit) : limit);
  p.set("offset", live ? 0 : state.offset);
  const r = await api("/api/deals?" + p);
  state.dealsTotal = r.total;
  const conds = $("#f-cond");
  const cur = conds.value || state.pendingFilters?.condition || "";
  conds.innerHTML = '<option value="">Any condition</option>' + r.conditions.map((c) => `<option value="${esc(c)}">${esc(c[0].toUpperCase() + c.slice(1))}</option>`).join("");
  conds.value = r.conditions.includes(cur) ? cur : "";
  state.deals = append ? state.deals.concat(r.items) : r.items;
  if (!live) state.offset += r.items.length; else state.offset = state.deals.length;
  $("#c-deals").textContent = r.total ? r.total.toLocaleString() : "";
  renderDeals(live);
  $("#more").classList.toggle("hidden", state.deals.length >= r.total);
}

function sparkline(points, low) {
  if (!points || points.length < 2) return "";
  const w = 260, h = 34, pad = 3;
  const xs = points.map((p) => p[1]), ys = points.map((p) => p[0]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const X = (x) => pad + ((x - x0) / (x1 - x0 || 1)) * (w - pad * 2);
  const Y = (y) => h - pad - ((y - y0) / (y1 - y0 || 1)) * (h - pad * 2);
  let d = "";
  points.forEach((p, i) => { const x = X(p[1]), y = Y(p[0]); d += i ? ` H${x.toFixed(1)} V${y.toFixed(1)}` : `M${x.toFixed(1)} ${y.toFixed(1)}`; });
  d += ` H${w - pad}`;
  const last = ys[ys.length - 1];
  const color = last <= y0 + 0.01 ? "#2fd67b" : last >= y1 - 0.01 ? "#ff5a52" : "#5aa0ff";
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><path d="${d}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
}

function dealCard(d, isNewToView) {
  const fresh = Date.now() / 1000 - d.first_seen < 86400;
  const tags = [
    !d.active ? '<span class="tag sold">Sold</span>' : "",
    fresh && d.active ? '<span class="tag new">New</span>' : "",
    d.at_low && d.active ? '<span class="tag low">All-time low</span>' : "",
    d.worse_than_new ? '<span class="tag warn">Worse than new</span>' : "",
  ].join("");
  const dropped = d.prev_price && d.prev_price > d.price ? `<span class="save">↓ was ${money(d.prev_price)}</span>` : "";
  return `<article class="card ${d.score >= 85 && d.active ? "hot" : ""} ${d.active ? "" : "sold"} ${isNewToView ? "flash" : ""}" data-sku="${esc(d.sku)}">
    <div class="img">
      ${d.image ? `<img loading="lazy" src="${esc(d.image)}" alt="">` : '<span style="font-size:48px">📦</span>'}
      <div class="score ${scoreClass(d.score)}">${Math.round(d.score)}<small>${esc(d.label.replace("🔥 ", "🔥"))}</small></div>
      <div class="tags">${tags}</div>
    </div>
    <div class="body">
      <a class="title" href="${esc(d.url)}" target="_blank" rel="noopener" title="${esc(d.name)}">${esc(d.name)}</a>
      <div class="meta"><span class="cond ${esc(d.condition)}">${esc(d.condition)}</span>
        ${d.rating ? `<span>★ ${Number(d.rating).toFixed(1)} (${(d.review_count || 0).toLocaleString()})</span>` : ""}
        <span>SKU ${esc(d.sku)}</span></div>
      <div class="prices"><span class="price">${money(d.price)}</span>
        ${d.ref ? `<span class="was">${money(d.ref)}</span>` : ""}
        <span class="off">${d.pct > 0 ? "-" + Math.round(d.pct) + "%" : ""}</span></div>
      <div class="meta"><span class="save">${d.savings > 0 ? "Save " + money(d.savings) : ""}</span>${dropped}
        <span class="low-note">low ${money0(d.lowest_price)} · seen ${ago(d.first_seen)}</span></div>
      ${sparkline(d.spark, d.lowest_price)}
      <div class="actions">
        <a class="btn primary" href="${esc(d.url)}" target="_blank" rel="noopener">View</a>
        ${d.cart_url ? `<a class="btn" href="${esc(d.cart_url)}" target="_blank" rel="noopener">🛒 Cart</a>` : ""}
        <button class="icon-btn" data-act="hist" title="Price history">📈</button>
        <button class="icon-btn ${d.starred ? "on" : ""}" data-act="star" title="Star">★</button>
        <button class="icon-btn" data-act="watch" title="Watch this SKU (alerts for every change)">👁 Watch</button>
        <button class="icon-btn" data-act="hide" title="${d.hidden ? "Unhide" : "Hide this product"}">${d.hidden ? "↺" : "✕"}</button>
      </div>
    </div></article>`;
}

function renderDeals(live) {
  const el = $("#deals");
  if (!state.deals.length) {
    const st = state.status;
    el.innerHTML = `<div class="empty"><h3>${st.running ? "Scanning…" : "No deals match yet"}</h3>
      <p>${!st.has_key && !st.demo_mode ? "Add your API key in Settings (or try demo mode) and the hunt begins." :
        "Loosen the filters, add more watches, or hit Scan now."}</p></div>`;
    return;
  }
  const keys = new Set(state.deals.map((d) => d.sku + d.condition));
  el.innerHTML = state.deals.map((d) => dealCard(d, live && knownKeys.size && !knownKeys.has(d.sku + d.condition))).join("");
  knownKeys = keys;
}

$("#deals").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const card = b.closest(".card"), sku = card.dataset.sku;
  const d = state.deals.find((x) => x.sku === sku);
  const act = b.dataset.act;
  if (act === "hist") return openHistory(sku);
  if (act === "star") {
    const v = !b.classList.contains("on");
    await api(`/api/products/${sku}/starred`, { method: "POST", body: { value: v } });
    $$(`.card[data-sku="${sku}"] [data-act=star]`).forEach((x) => x.classList.toggle("on", v));
    state.deals.filter((x) => x.sku === sku).forEach((x) => (x.starred = v));
  }
  if (act === "hide") {
    await api(`/api/products/${sku}/hidden`, { method: "POST", body: { value: !d.hidden } });
    $$(`.card[data-sku="${sku}"]`).forEach((x) => x.remove());
    state.deals = state.deals.filter((x) => x.sku !== sku);
    note(d.hidden ? "Unhidden" : "Hidden — no more alerts for this product. Tick “Hidden” filter to undo.");
  }
  if (act === "watch") {
    await api(`/api/watch-sku/${sku}`, { method: "POST" });
    note("Added to “★ My SKUs” watch — you'll be alerted on every change.");
  }
});

/* ---------------- price history modal ---------------- */
async function openHistory(sku) {
  const r = await api("/api/history/" + sku);
  const p = r.product;
  const series = {};
  r.history.forEach((h) => (series[h.condition] = series[h.condition] || []).push([h.price, h.ts]));
  const now = Date.now() / 1000;
  const all = r.history;
  let chart = "<p class='muted'>Not enough history yet.</p>";
  if (all.length) {
    const W = 900, H = 260, L = 64, R = 16, T = 14, B = 28;
    const t0 = Math.min(...all.map((h) => h.ts)), t1 = Math.max(now, ...all.map((h) => h.ts));
    const refs = [p.regular_price, p.new_price].filter(Boolean);
    const y0 = Math.min(...all.map((h) => h.price)) * 0.95, y1 = Math.max(...all.map((h) => h.price), ...refs) * 1.03;
    const X = (t) => L + ((t - t0) / (t1 - t0 || 1)) * (W - L - R);
    const Y = (v) => T + (1 - (v - y0) / (y1 - y0 || 1)) * (H - T - B);
    let g = "";
    for (let i = 0; i <= 4; i++) {
      const v = y0 + ((y1 - y0) * i) / 4;
      g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#263142"/><text x="${L - 6}" y="${Y(v) + 4}" fill="#8a99ad" font-size="11" text-anchor="end">${money0(v)}</text>`;
    }
    [[p.regular_price, "regular"], [p.new_price, "new now"]].forEach(([v, lab]) => {
      if (v && v !== (lab === "new now" ? p.regular_price : null))
        g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#ff5a52" stroke-dasharray="4 4" opacity=".6"/><text x="${W - R}" y="${Y(v) - 4}" fill="#ff8a84" font-size="11" text-anchor="end">${lab} ${money0(v)}</text>`;
    });
    g += `<text x="${L}" y="${H - 8}" fill="#8a99ad" font-size="11">${new Date(t0 * 1000).toLocaleString()}</text><text x="${W - R}" y="${H - 8}" fill="#8a99ad" font-size="11" text-anchor="end">now</text>`;
    const offerActive = Object.fromEntries(r.offers.map((o) => [o.condition, o]));
    for (const [cond, pts] of Object.entries(series)) {
      const col = COND_COLORS[cond] || "#a77bff";
      let d = "";
      pts.forEach(([v, t], i) => (d += i ? ` H${X(t)} V${Y(v)}` : `M${X(t)} ${Y(v)}`));
      const end = offerActive[cond]?.active ? now : offerActive[cond]?.last_seen || now;
      d += ` H${X(end)}`;
      g += `<path d="${d}" fill="none" stroke="${col}" stroke-width="2.5"/>`;
      pts.forEach(([v, t]) => (g += `<circle cx="${X(t)}" cy="${Y(v)}" r="3" fill="${col}"><title>${cond} ${money(v)} · ${new Date(t * 1000).toLocaleString()}</title></circle>`));
    }
    chart = `<svg class="hist-chart" viewBox="0 0 ${W} ${H}">${g}</svg>
      <div class="legend">${Object.keys(series).map((c) => `<span><i style="background:${COND_COLORS[c] || "#a77bff"}"></i>${esc(c)}</span>`).join("")}</div>`;
  }
  $("#hist-body").innerHTML = `
    <div class="hist-head">${p.image ? `<img src="${esc(p.image)}">` : ""}
      <div><h3 style="margin:0 0 6px">${esc(p.name)}</h3>
      <div class="meta">SKU ${esc(p.sku)} · regular ${money(p.regular_price)} · new now ${money(p.new_price)}
        ${p.rating ? ` · ★ ${p.rating} (${p.review_count})` : ""} · <a href="${esc(p.web_url)}" target="_blank">Open on Best Buy ↗</a></div></div></div>
    ${chart}
    <table><tr><th>Condition</th><th>Now</th><th>Lowest</th><th>Highest</th><th>Score</th><th>Status</th><th>First seen</th></tr>
      ${r.offers.map((o) => `<tr><td><span class="cond ${esc(o.condition)}">${esc(o.condition)}</span></td><td><b>${money(o.price)}</b></td>
        <td>${money(o.lowest_price)}</td><td>${money(o.highest_price)}</td><td>${Math.round(o.score)}</td>
        <td>${o.active ? '<span class="ok">Available</span>' : `<span class="muted">Gone ${ago(o.last_seen)}</span>`}</td><td>${ago(o.first_seen)}</td></tr>`).join("")}
    </table>
    ${r.alerts.length ? `<h4>Alerts</h4><table>${r.alerts.map((a) => `<tr><td>${KIND[a.kind] || a.kind}</td><td>${esc(a.condition)}</td><td>${money(a.price)}</td><td>${ago(a.ts)}</td></tr>`).join("")}</table>` : ""}`;
  $("#hist-dlg").showModal();
}

/* ---------------- alerts ---------------- */
$("#a-kind").addEventListener("change", loadAlerts);
$("#a-read").addEventListener("click", async () => { await api("/api/alerts/read", { method: "POST" }); state.unread = 0; renderUnread(); loadAlerts(); });
$("#a-clear").addEventListener("click", async () => {
  if (!confirm("Delete all alert history? (Cooldowns reset too.)")) return;
  await api("/api/alerts", { method: "DELETE" }); state.unread = 0; renderUnread(); loadAlerts();
});
async function loadAlerts() {
  const k = $("#a-kind").value;
  const r = await api("/api/alerts?limit=200" + (k ? "&kind=" + k : ""));
  const el = $("#alerts");
  if (!r.items.length) { el.innerHTML = `<div class="empty"><h3>No alerts yet</h3><p>When a watch finds a deal that passes its rules, it shows up here and gets pushed to your channels.</p></div>`; return; }
  el.innerHTML = r.items.map((a) => {
    const ch = a.channels ? Object.entries(a.channels).map(([c, v]) => v === "ok" ? `✓ ${c}` : `<span class="bad" title="${esc(v)}">✗ ${c}</span>`).join(" · ") : "";
    const change = a.prev_price && a.prev_price !== a.price ? ` <span class="muted">(was ${money(a.prev_price)})</span>` : "";
    return `<div class="alert-row ${a.read ? "" : "unread"}">
      ${a.image ? `<img src="${esc(a.image)}" alt="">` : "<span style='font-size:30px;text-align:center'>📦</span>"}
      <div><div class="k">${KIND[a.kind] || a.kind} · <span class="cond ${esc(a.condition)}">${esc(a.condition)}</span> · ${money(a.price)}${change}
        ${a.pct > 0 ? `<span class="off">-${Math.round(a.pct)}%</span>` : '<span class="bad small">now ≥ new price</span>'}</div>
        <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.name)}</a>
        <div class="chan">${esc(a.watches.join(", "))} ${ch ? " · " + ch : ""}</div></div>
      <div class="right"><div class="score ${scoreClass(a.score)}" style="position:static;display:inline-block">${Math.round(a.score)}</div>
        <div class="muted small">${ago(a.ts)}</div>
        <button class="icon-btn" onclick="openHistory('${esc(a.sku)}')">📈</button></div></div>`;
  }).join("");
}
window.openHistory = openHistory;

/* ---------------- watches ---------------- */
const PRESETS = [
  { label: "🔥 Insane deals only", w: { name: "🔥 Insane deals (score 85+)", type: "all", min_score: 85 } },
  { label: "📺 OLED TVs 25%+", w: { name: "OLED TVs 25%+", type: "category", query: "abcat0101000", include_words: "oled", min_discount_pct: 25 } },
  { label: "💻 Gaming laptops ≤ $1500", w: { name: "Gaming laptops ≤ $1500", type: "category", query: "abcat0502000", include_words: "rtx|gaming", max_price: 1500, min_discount_pct: 15 } },
  { label: "🍎 Apple 20%+", w: { name: "Apple 20%+", type: "all", include_words: "apple", min_discount_pct: 20 } },
  { label: "🎧 Headphones 30%+", w: { name: "Headphones 30%+", type: "category", query: "abcat0204000", min_discount_pct: 30, min_rating: 4.3 } },
  { label: "🖥 Monitors ≥ $100 off", w: { name: "Monitors $100+ off", type: "category", query: "abcat0509000", min_savings: 100 } },
];
$("#presets").innerHTML = PRESETS.map((p, i) => `<button class="btn ghost sm" data-preset="${i}">${p.label}</button>`).join("");
api("/api/packs").then((packs) => {
  $("#presets").insertAdjacentHTML("afterbegin", packs.map((p) =>
    `<button class="btn yellow sm" data-pack="${esc(p.id)}" title="Adds ${p.count} ready-made watches">＋ ${esc(p.title)} pack (${p.count})</button>`).join(""));
});
$("#presets").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pack]"); if (!b) return;
  const r = await api("/api/packs/" + b.dataset.pack, { method: "POST" });
  note(r.added.length ? `Added ${r.added.length} watches — scanning now` : "All of this pack's watches already exist");
  loadWatches();
});
$("#presets").addEventListener("click", (e) => { const b = e.target.closest("[data-preset]"); if (b) openWatch(PRESETS[+b.dataset.preset].w); });
$("#w-new").addEventListener("click", () => openWatch());

const TYPE_LABEL = { all: "Everything", category: "Category", sku: "SKUs", search: "Keywords" };
async function loadWatches() {
  state.watches = await api("/api/watches");
  $("#c-watches").textContent = state.watches.filter((w) => w.enabled).length || "";
  const sel = $("#f-watch"), cur = sel.value || state.pendingFilters?.watch || "0";
  sel.innerHTML = '<option value="0">All watches</option>' + state.watches.map((w) => `<option value="${w.id}">${esc(w.name)}</option>`).join("");
  sel.value = state.watches.some((w) => String(w.id) === String(cur)) ? cur : "0";
  const el = $("#watches");
  if (!state.watches.length) { el.innerHTML = `<div class="empty"><h3>No watches</h3><p>Create one or pick a quick-start preset above.</p></div>`; return; }
  el.innerHTML = state.watches.map((w) => {
    const rules = [
      w.conditions && `cond: ${w.conditions}`, w.min_discount_pct && `≥ ${w.min_discount_pct}% off`, w.min_savings && `save ≥ ${money0(w.min_savings)}`,
      w.min_price && `≥ ${money0(w.min_price)}`, w.max_price && `≤ ${money0(w.max_price)}`, w.min_rating && `★ ≥ ${w.min_rating}`,
      w.min_score && `score ≥ ${w.min_score}`, w.include_words && `has: ${w.include_words}`, w.exclude_words && `not: ${w.exclude_words}`,
    ].filter(Boolean);
    const q = w.type === "sku" ? `${w.query.split(/[\s,]+/).filter(Boolean).length} SKUs` : w.query;
    return `<div class="watch ${w.enabled ? "" : "off"}" data-id="${w.id}">
      <h3>${esc(w.name)} <span class="type">${TYPE_LABEL[w.type]}</span></h3>
      ${q ? `<div class="muted small">${esc(q)}</div>` : ""}
      <div class="chips">${rules.map((r) => `<span class="chip">${esc(r)}</span>`).join("") || '<span class="chip">every deal</span>'}</div>
      <div class="muted small">${w.active_offers} active offers · last run ${ago(w.last_run)} ${w.alert ? "" : "· 🔕 alerts off"}</div>
      ${w.last_error ? `<div class="err">⚠ ${esc(w.last_error)}</div>` : ""}
      <div class="actions">
        <label class="switch"><input type="checkbox" data-act="enabled" ${w.enabled ? "checked" : ""}><span></span>On</label>
        <label class="switch"><input type="checkbox" data-act="alert" ${w.alert ? "checked" : ""}><span></span>Alerts</label>
        <span class="spacer"></span>
        <button class="btn sm ghost" data-act="deals">Deals</button>
        <button class="btn sm ghost" data-act="scan">Scan</button>
        <button class="btn sm" data-act="edit">Edit</button>
        <button class="btn sm ghost danger" data-act="del">Delete</button>
      </div></div>`;
  }).join("");
}
$("#watches").addEventListener("change", async (e) => {
  const t = e.target.closest("[data-act]"); if (!t) return;
  const id = t.closest(".watch").dataset.id;
  await api("/api/watches/" + id, { method: "PUT", body: { [t.dataset.act]: t.checked } });
  loadWatches();
});
$("#watches").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]"); if (!b) return;
  const id = +b.closest(".watch").dataset.id, w = state.watches.find((x) => x.id === id);
  if (b.dataset.act === "edit") openWatch(w);
  if (b.dataset.act === "del" && confirm(`Delete watch “${w.name}”?`)) { await api("/api/watches/" + id, { method: "DELETE" }); loadWatches(); }
  if (b.dataset.act === "scan") { const r = await api("/api/scan", { method: "POST", body: { watch_id: id } }); note(r.ok ? "Scanning " + w.name : r.message, r.ok); }
  if (b.dataset.act === "deals") { $("#f-watch").value = id; saveFilters(); showTab("deals"); }
});

let editing = null;
function setType(t) {
  $$("#wd-type input").forEach((i) => (i.checked = i.value === t));
  $$(".wq").forEach((d) => d.classList.toggle("hidden", d.id !== "wd-q-" + t));
}
$("#wd-type").addEventListener("change", (e) => setType(e.target.value));
function openWatch(w = {}) {
  editing = w.id || null;
  const f = $("#watch-form");
  f.reset();
  $("#wd-title").textContent = editing ? "Edit watch" : "New watch";
  $("#wd-save").textContent = editing ? "Save" : "Save & scan";
  f.name.value = w.name || "";
  setType(w.type || "category");
  f.query_category.value = w.type === "category" ? w.query || "" : "";
  f.query_search.value = w.type === "search" ? w.query || "" : "";
  f.query_sku.value = w.type === "sku" ? w.query || "" : "";
  const conds = (w.conditions || "").split(",");
  $$(".conds input").forEach((c) => (c.checked = conds.includes(c.value)));
  for (const k of ["include_words", "exclude_words", "min_discount_pct", "min_savings", "min_price", "max_price", "min_rating", "min_score"]) f[k].value = w[k] ?? (k.endsWith("words") ? "" : 0);
  f.alert.checked = w.alert ?? true;
  f.enabled.checked = w.enabled ?? true;
  $("#cat-search").value = "";
  catSearch("");
  $("#watch-dlg").showModal();
}
$("#watch-form").addEventListener("submit", async (e) => {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const f = e.target, type = $("#wd-type input:checked").value;
  const body = {
    name: f.name.value, type, query: type === "all" ? "" : f["query_" + type].value,
    conditions: $$(".conds input:checked").map((c) => c.value).join(","),
    alert: f.alert.checked, enabled: f.enabled.checked,
  };
  for (const k of ["include_words", "exclude_words"]) body[k] = f[k].value;
  for (const k of ["min_discount_pct", "min_savings", "min_price", "max_price", "min_rating", "min_score"]) body[k] = +f[k].value || 0;
  if (type !== "all" && !body.query.trim()) return note(type === "category" ? "Pick a category" : "Fill in what to watch", false);
  try {
    await api(editing ? "/api/watches/" + editing : "/api/watches", { method: editing ? "PUT" : "POST", body });
    $("#watch-dlg").close();
    note(editing ? "Watch saved" : "Watch created — scanning now (first scan builds a baseline)");
    loadWatches();
  } catch (err) { note(err.message, false); }
});

let catTimer;
$("#cat-search").addEventListener("input", (e) => { clearTimeout(catTimer); catTimer = setTimeout(() => catSearch(e.target.value), 350); });
async function catSearch(q) {
  const el = $("#cat-results");
  try {
    const cats = await api("/api/categories?q=" + encodeURIComponent(q));
    const cur = $("#watch-form").query_category.value;
    el.innerHTML = cats.map((c) => `<button type="button" data-id="${esc(c.id)}" data-name="${esc(c.name)}" title="${esc(c.path || "")} (${esc(c.id)})" class="${c.id === cur ? "sel" : ""}">${esc(c.name)}</button>`).join("") || "<span class='muted small'>No categories found</span>";
  } catch (err) { el.innerHTML = `<span class="err">${esc(err.message)}</span>`; }
}
$("#cat-results").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const f = $("#watch-form");
  f.query_category.value = b.dataset.id;
  if (!f.name.value) f.name.value = b.dataset.name;
  $$("#cat-results button").forEach((x) => x.classList.toggle("sel", x === b));
});

/* ---------------- settings ---------------- */
async function loadSettings() {
  const s = await api("/api/settings");
  state.settings = s;
  const f = $("#settings");
  for (const el of f.elements) {
    if (!el.name || !(el.name in s)) continue;
    if (el.type === "checkbox") el.checked = !!s[el.name];
    else el.value = s[el.name] ?? "";
  }
}
$("#settings").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {};
  for (const el of e.target.elements) {
    if (!el.name) continue;
    body[el.name] = el.type === "checkbox" ? el.checked : el.value;
  }
  try {
    state.settings = await api("/api/settings", { method: "PUT", body });
    $("#save-msg").innerHTML = '<span class="ok">✓ Saved</span>';
    setTimeout(() => ($("#save-msg").textContent = ""), 3000);
    if (body.notify_browser && "Notification" in window && Notification.permission === "default") Notification.requestPermission();
    loadSettings();
    refreshStatus();
  } catch (err) { $("#save-msg").innerHTML = `<span class="bad">${esc(err.message)}</span>`; }
});
$("#key-eye").addEventListener("click", () => { const i = $("[name=api_key]"); i.type = i.type === "password" ? "text" : "password"; });
$("#key-test").addEventListener("click", async () => {
  const out = $("#key-result");
  out.textContent = "Testing…";
  const r = await api("/api/settings/test-key", { method: "POST", body: { api_key: $("[name=api_key]").value } });
  out.innerHTML = `<b class="${r.ok ? "ok" : "bad"}">${esc(r.message)}</b>`;
  if (r.ok) out.innerHTML += " — don't forget to <b>Save settings</b>.";
});
$$(".test").forEach((b) => b.addEventListener("click", async () => {
  const ch = b.dataset.ch;
  if (ch === "browser" && "Notification" in window && Notification.permission === "default") await Notification.requestPermission();
  b.disabled = true;
  try {
    const r = await api("/api/notify/test", { method: "POST", body: { channel: ch } });
    const res = r.results?.[ch];
    if (ch !== "browser") note(res === "ok" ? `✓ ${ch} test sent` : `${ch}: ${res || "not configured — fill it in and Save first"}`, res === "ok");
  } catch (err) { note(err.message, false); }
  b.disabled = false;
}));

/* ---------------- boot ---------------- */
(async function boot() {
  restoreFilters();
  await Promise.all([loadSettings(), refreshStatus(), loadWatches()]);
  connect();
  const tab = location.hash.slice(1);
  showTab(["deals", "alerts", "watches", "settings"].includes(tab) ? tab : "deals");
  setInterval(refreshStatus, 30000);
})();
