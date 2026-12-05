/* Atlas — cross-store catalog compare (vanilla JS, no build step).
 *
 * Runs against the local Python server, or — inside the exported single-file
 * build — against the embedded offline engine (local_api.js). Same UI either way.
 */
'use strict';

const remoteApi = {
  async get(path) {
    const res = await fetch(path);
    if (!res.ok) throw new Error(`${res.status} ${path}`);
    return res.json();
  },
  async post(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `${res.status}`);
    return data;
  },
  base: '',
};

const api = window.LOCAL_API || remoteApi;

const state = {
  q: '',
  store: '',
  stock: '',
  category: '',
  brand: '',
  maxPrice: Infinity,
  sort: 'relevance',
  onlyDupes: false,
  page: 1,
  perPage: 50,
  view: 'table',
  rate: 10.0,
  picked: new Map(),   // key -> product
  products: [],
  meta: null,
};

const $ = (sel) => document.querySelector(sel);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const money = (v, cur) => (v == null ? '—'
  : new Intl.NumberFormat('en-US', { maximumFractionDigits: v < 100 ? 2 : 0 }).format(v) + (cur ? ' ' + cur : ''));
const esc = (s) => String(s == null ? '' : s);

/* ------------------------------------------------------------- bootstrap */

async function boot() {
  wireControls();
  try {
    await refreshState();
    await loadProducts();
  } catch (err) {
    showBanner(`Could not load catalogue: ${err.message}. Press “Fetch all” to build it.`, false);
  }
  const job = await api.get('/api/job').catch(() => null);
  if (job && job.status === 'running') attachStream(job);
}

async function refreshState() {
  const meta = await api.get('/api/state');
  state.meta = meta;
  state.rate = meta.rate;
  $('#rate').value = meta.rate;

  $('#stats').innerHTML = '';
  const total = el('div', 'stat');
  total.innerHTML = `<b>${meta.total}</b><span>products indexed</span>`;
  $('#stats').append(total);
  for (const store of meta.stores) {
    const node = el('div', 'stat store');
    node.innerHTML = `<b>${store.count}</b><span>${esc(store.store_name || store.store)}</span>`;
    node.onclick = () => {
      state.store = state.store === store.store ? '' : store.store;
      syncChips();
      state.page = 1;
      loadProducts();
    };
    $('#stats').append(node);
  }
  const dupes = el('div', 'stat');
  dupes.innerHTML = `<b>${meta.products_with_matches}</b><span>cross-store matches</span>`;
  dupes.onclick = () => {
    state.onlyDupes = !state.onlyDupes;
    $('#only-dupes').classList.toggle('sel', state.onlyDupes);
    state.page = 1;
    loadProducts();
  };
  $('#stats').append(dupes);
  const updated = el('div', 'stat');
  updated.innerHTML = `<b style="font-size:15px">${esc(meta.updated || '—')}</b><span>last fetch</span>`;
  $('#stats').append(updated);

  const chips = $('#store-filters');
  chips.innerHTML = '';
  chips.append(chip('All stores', '', state.store === '', () => { state.store = ''; }));
  for (const store of meta.stores) {
    chips.append(chip(store.store_name || store.store, store.store, state.store === store.store, () => {
      state.store = state.store === store.store ? '' : store.store;
    }, store.count));
  }

  fillSelect($('#category'), ['', 'All categories'], meta.facets.categories.map((c) => [c.name, `${c.name} (${c.count})`]));
  fillSelect($('#brand'), ['', 'All brands'], meta.facets.brands.map((b) => [b.name, `${b.name} (${b.count})`]));
}

function chip(label, value, active, onClick, count) {
  const node = el('button', `chip${active ? ' active' : ''}`);
  node.innerHTML = `${esc(label)}${count != null ? `<span class="n">${count}</span>` : ''}`;
  node.onclick = () => { onClick(); syncChips(); state.page = 1; loadProducts(); };
  return node;
}

function fillSelect(select, [firstValue, firstLabel], pairs) {
  const current = select.value;
  select.innerHTML = '';
  const first = el('option', null, firstLabel);
  first.value = firstValue;
  select.append(first);
  for (const [value, label] of pairs) {
    const option = el('option', null, label);
    option.value = value;
    select.append(option);
  }
  select.value = pairs.some(([v]) => v === current) ? current : firstValue;
}

function syncChips() {
  $('#store-filters').innerHTML = '';
  const chips = el('div', 'chips');
  chips.append(chip('All stores', '', state.store === '', () => { state.store = ''; }));
  for (const store of (state.meta?.stores || [])) {
    chips.append(chip(store.store_name || store.store, store.store, state.store === store.store, () => {
      state.store = state.store === store.store ? '' : store.store;
    }, store.count));
  }
  $('#store-filters').replaceWith(chips);
  chips.id = 'store-filters';
  document.querySelectorAll('[data-stock]').forEach((node) => {
    node.classList.toggle('active', node.dataset.stock === state.stock);
  });
}

/* -------------------------------------------------------------- products */

async function loadProducts() {
  const params = new URLSearchParams({
    q: state.q,
    store: state.store,
    category: state.category,
    brand: state.brand,
    stock: state.stock,
    sort: state.sort,
    page: String(state.page),
    per_page: String(state.perPage),
  });
  if (state.onlyDupes) params.set('only', 'duplicates');

  let data;
  try {
    data = await api.get(`/api/products?${params}`);
  } catch (err) {
    showBanner(err.message, false);
    return;
  }
  state.products = data.results;
  const shown = data.results.filter((p) => p.usd == null || p.usd <= state.maxPrice);
  $('#count').textContent = data.total.toLocaleString();
  $('#active-filters').textContent = [
    state.store && state.meta?.stores.find((s) => s.store === state.store)?.store_name,
    state.category, state.brand,
    state.stock === 'in' ? 'in stock' : state.stock === 'out' ? 'out of stock' : null,
    state.onlyDupes ? 'cross-store only' : null,
  ].filter(Boolean).join(' · ');

  renderGrid(shown);
  renderTable(shown);
  renderPager(data);
}

function stockPill(p) {
  if (p.in_stock === true) return '<span class="pill ok">in stock</span>';
  if (p.in_stock === false) return '<span class="pill bad">out of stock</span>';
  return '<span class="pill">stock n/a</span>';
}

function renderGrid(items) {
  const grid = $('#grid');
  grid.innerHTML = '';
  if (!items.length) {
    grid.innerHTML = '<div class="empty-state">No products match these filters.</div>';
    return;
  }
  for (const p of items) grid.append(card(p));
}

function card(p) {
  const node = el('article', `card${state.picked.has(p.key) ? ' picked' : ''}`);
  const best = cheapestInGroup(p);
  node.innerHTML = `
    ${best ? '<span class="badge-best">cheapest here</span>' : ''}
    <div class="body">
      <div class="name linklike" dir="auto" title="${esc(p.name)}">${esc(p.name)}</div>
      <div class="meta">
        <span class="pill">${esc(p.store_name || p.store)}</span>
        ${p.category ? `<span class="pill" dir="auto">${esc(p.category)}</span>` : ''}
        ${p.matches ? `<span class="pill dupe act-group" title="Auto-compare this product across stores">★ ${p.matches} match${p.matches > 1 ? 'es' : ''}</span>` : ''}
        ${stockPill(p)}
      </div>
      <div class="price-row">
        <span class="price">${money(p.usd, 'USD')}</span>
        ${p.price != null && p.currency !== 'USD'
          ? `<span class="native">${money(p.price, p.currency)}</span>` : ''}
      </div>
      <div class="foot">
        <button class="btn tiny act-pick">${state.picked.has(p.key) ? '✓ Added' : '+ Compare'}</button>
        <button class="btn tiny ghost act-detail">Details</button>
      </div>
    </div>`;
  node.querySelector('.name').onclick = () => openProduct(p.key);
  node.querySelector('.act-detail').onclick = () => openProduct(p.key);
  node.querySelector('.act-pick').onclick = () => togglePick(p);
  const group = node.querySelector('.act-group');
  if (group) group.onclick = () => autoCompareGroup(p);
  return node;
}

/** One click: pull every listing of the same model into the compare view. */
async function autoCompareGroup(product) {
  const keys = product.group && product.group.length ? product.group : [product.key];
  toast(`Auto-comparing ${keys.length} listings of the same model…`);
  const details = await Promise.all(keys.map((key) => {
    const cached = state.picked.get(key);
    if (cached) return cached;
    const known = state.products.find((p) => p.key === key);
    return known || api.get(`/api/product/${key.replace('::', '/')}`).catch(() => null);
  }));
  state.picked.clear();
  for (const detail of details) if (detail) state.picked.set(detail.key, detail);
  renderTray();
  openCompare();
}

function cheapestInGroup(p) {
  const group = state.products.filter((o) => o.core_token && o.core_token === p.core_token
    && o.category_key === p.category_key);
  if (group.length < 2 || !p.usd) return false;
  return Math.min(...group.map((o) => o.usd ?? Infinity)) === p.usd;
}

function renderTable(items) {
  const wrap = $('#table-wrap');
  if (!items.length) { wrap.innerHTML = '<div class="empty-state">No products match these filters.</div>'; return; }
  const rows = items.map((p) => {
    const best = cheapestInGroup(p);
    const picked = state.picked.has(p.key);
    return `
    <tr class="${picked ? 'row-picked' : ''}">
      <td class="pick"><input type="checkbox" data-key="${esc(p.key)}" ${picked ? 'checked' : ''} title="Add to compare"></td>
      <td dir="auto"><span class="linklike" data-open="${esc(p.key)}">${esc(p.name)}</span>
        ${p.matches ? `<button class="pill dupe act-group" data-key="${esc(p.key)}" title="Auto-compare this model across stores">★ ${p.matches}</button>` : ''}
      </td>
      <td>${esc(p.store_name || p.store)}</td>
      <td dir="auto">${esc(p.category || '—')}</td>
      <td>${esc(p.brand || '—')}</td>
      <td class="num ${best ? 'usd-best' : ''}">${p.usd == null ? '—' : '$' + p.usd.toFixed(2)}${best ? ' <span class="pill ok">cheapest</span>' : ''}</td>
      <td class="num">${p.price == null ? '—' : money(p.price, p.currency)}</td>
      <td>${p.in_stock === true ? '<span class="pill ok">in stock</span>' : p.in_stock === false ? '<span class="pill bad">out</span>' : '<span class="pill">n/a</span>'}</td>
      <td class="actions">
        <button class="btn tiny act-pick" data-key="${esc(p.key)}">${picked ? '✓' : '+'}</button>
        <button class="btn tiny ghost act-detail" data-key="${esc(p.key)}">Details</button>
      </td>
    </tr>`;
  }).join('');
  wrap.innerHTML = `<table class="compare-table"><thead><tr>
      <th class="pick" title="Compare">☐</th><th>Product</th><th>Store</th><th>Category</th><th>Brand</th>
      <th style="text-align:right">USD</th><th style="text-align:right">Native</th>
      <th>Stock</th><th>Compare</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
  wrap.querySelectorAll('input[data-key]').forEach((box) => {
    box.onchange = () => {
      const product = state.products.find((q) => q.key === box.dataset.key);
      if (product) togglePick(product);
    };
  });
  wrap.querySelectorAll('[data-open]').forEach((node) => {
    node.onclick = () => openProduct(node.dataset.open);
  });
  wrap.querySelectorAll('.act-group').forEach((pill) => {
    pill.onclick = (e) => {
      e.stopPropagation();
      const product = state.products.find((q) => q.key === pill.dataset.key);
      if (product) autoCompareGroup(product);
    };
  });
  wrap.querySelectorAll('.act-pick').forEach((button) => {
    button.onclick = () => {
      const product = state.products.find((q) => q.key === button.dataset.key);
      if (product) togglePick(product);
    };
  });
  wrap.querySelectorAll('.act-detail').forEach((button) => {
    button.onclick = () => openProduct(button.dataset.key);
  });
}

/* ------------------------------------------------------------ hero kings */

async function renderKings() {
  const wrap = $('#kings');
  wrap.innerHTML = '<div class="empty-state">Crowning the kings…</div>';
  let data;
  try {
    data = await api.get(`/api/kings?rate=${state.rate}`);
  } catch (err) {
    wrap.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    return;
  }
  const names = {};
  for (const cat of data.categories) {
    for (const s of cat.stores) names[s.store] = s.store_name;
  }
  const crownOf = (store) => (data.overall.crowns || {})[store] || 0;
  const overallStores = Object.keys(names).sort(
    (a, b) => crownOf(b) - crownOf(a) || ((data.overall.median_usd || {})[a] ?? Infinity) - ((data.overall.median_usd || {})[b] ?? Infinity),
  );

  const banner = `
    <div class="kings-hero">
      <div class="kings-crown">👑</div>
      <div>
        <h2>${esc(names[data.overall.king] || data.overall.king || '—')}</h2>
        <p>overall price king — cheapest in ${crownOf(data.overall.king)} of ${data.categories.length} categories</p>
        <div class="chips">${overallStores.map((s) => `
          <span class="chip${s === data.overall.king ? ' active' : ''}">${esc(names[s])} · ${crownOf(s)} 👑${data.overall.median_usd && data.overall.median_usd[s] != null ? ` · $${data.overall.median_usd[s]} med` : ''}</span>`).join('')}</div>
      </div>
    </div>`;

  const cards = data.categories.map((cat) => {
    const medians = cat.stores.filter((s) => s.median_usd != null).map((s) => s.median_usd);
    const maxMedian = medians.length ? Math.max(...medians) : 0;
    const rows = [...cat.stores]
      .sort((a, b) => (a.median_usd ?? Infinity) - (b.median_usd ?? Infinity))
      .map((s) => {
        const isKing = s.store === cat.king;
        const width = s.median_usd != null && maxMedian ? Math.max(4, Math.round((s.median_usd / maxMedian) * 100)) : 0;
        return `
        <div class="king-row${isKing ? ' king-winner' : ''}">
          <span class="king-store">${isKing ? '👑 ' : ''}${esc(s.store_name)}</span>
          <div class="king-bar" title="median price"><i style="width:${width}%"></i></div>
          <span class="king-median num">${s.median_usd == null ? '—' : '$' + s.median_usd}</span>
          <span class="king-min" dir="auto">${s.min_product
            ? `from ${money(s.min_usd, 'USD')} · <span class="linklike" data-open="${esc(s.min_product.key)}">${esc(s.min_product.name)}</span>`
            : '<span class="muted">no priced listing</span>'}</span>
          <span class="muted king-count">${s.priced}/${s.count} priced</span>
        </div>`;
      }).join('');
    return `
      <div class="king-card">
        <div class="king-head">
          <div><h3>${esc(cat.label)}</h3><span class="muted">${cat.total} listings</span></div>
          ${cat.king_name ? `<div class="king-badge">👑 ${esc(cat.king_name)}</div>` : ''}
        </div>
        ${rows}
        <div class="king-foot muted">
          ${cat.cheapest ? `single cheapest: ${money(cat.cheapest.usd, 'USD')} · ${esc(cat.cheapest.product.name)} (${esc(cat.cheapest.store_name)})` : ''}
          ${cat.runner_up ? ` · runner-up: ${esc(cat.runner_up)}` : ''}
        </div>
      </div>`;
  }).join('');

  wrap.innerHTML = banner + `<div class="kings-grid">${cards}</div>`;
  wrap.querySelectorAll('[data-open]').forEach((node) => {
    node.onclick = () => openProduct(node.dataset.open);
  });
}

function renderPager(data) {
  const pager = $('#pager');
  pager.innerHTML = '';
  if (data.pages <= 1) return;
  const go = (page) => { state.page = page; loadProducts(); window.scrollTo({ top: 0, behavior: 'smooth' }); };
  const first = el('button', 'btn ghost tiny', '« first');
  const prev = el('button', 'btn ghost tiny', '‹ prev');
  const next = el('button', 'btn ghost tiny', 'next ›');
  const last = el('button', 'btn ghost tiny', 'last »');
  first.onclick = () => go(1);
  prev.onclick = () => go(Math.max(1, state.page - 1));
  next.onclick = () => go(Math.min(data.pages, state.page + 1));
  last.onclick = () => go(data.pages);
  first.disabled = prev.disabled = data.page === 1;
  next.disabled = last.disabled = data.page === data.pages;
  pager.append(first, prev, el('span', 'muted', `page ${data.page} / ${data.pages}`), next, last);
}

/* ------------------------------------------------------------- selection */

function togglePick(product) {
  if (state.picked.has(product.key)) state.picked.delete(product.key);
  else {
    if (state.picked.size >= 6) return toast('Compare up to 6 products at once');
    state.picked.set(product.key, product);
  }
  renderTray();
  renderGrid(state.products.filter((p) => p.usd == null || p.usd <= state.maxPrice));
  renderTable(state.products.filter((p) => p.usd == null || p.usd <= state.maxPrice));
}

function renderTray() {
  const tray = $('#tray');
  tray.hidden = state.picked.size === 0;
  $('#tray-count').textContent = state.picked.size;
  const items = $('#tray-items');
  items.innerHTML = '';
  for (const [key, p] of state.picked) {
    const node = el('div', 'tray-item');
    node.innerHTML = `
      <div class="t"><b dir="auto">${esc(p.name)}</b>
      <span>${esc(p.store_name || p.store)} · ${
        p.usd == null ? '—' : '$' + p.usd.toFixed(2)}</span></div>
      <button title="remove">×</button>`;
    node.querySelector('button').onclick = () => togglePick(p);
    items.append(node);
  }
}

/* -------------------------------------------------------------- drawer */

async function openProduct(key) {
  const drawer = $('#drawer');
  const panel = $('#drawer-panel');
  drawer.hidden = false;
  panel.innerHTML = '<div class="panel-body muted">Loading…</div>';
  const p = await api.get(`/api/product/${key.replace('::', '/')}`).catch(() => null);
  if (!p) { panel.innerHTML = '<div class="panel-body">Not found.</div>'; return; }

  const warnings = (p.matches_list || []).filter((m) => m.warnings.length);
  panel.innerHTML = `
    <div class="panel-head">
      <h2>Product</h2>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="btn tiny" id="d-pick">${state.picked.has(p.key) ? '✓ In compare' : '+ Compare'}</button>
        <button class="icon-btn" id="d-close">×</button>
      </div>
    </div>
    <div class="panel-body">
      <div class="hero noimg">
        <div>
          <h2 dir="auto">${esc(p.name)}</h2>
          <div class="meta">
            <span class="pill">${esc(p.store_name)}</span>
            ${p.category ? `<span class="pill" dir="auto">${esc(p.category)}</span>` : ''}
            ${p.brand ? `<span class="pill">${esc(p.brand)}</span>` : ''}
            ${p.sku ? `<span class="pill">SKU ${esc(p.sku)}</span>` : ''}
            ${stockPill(p)}
          </div>
          <div class="price-hero">
            <span class="price">${money(p.usd, 'USD')}</span>
            ${p.price != null ? `<span class="native">${money(p.price, p.currency)}</span>` : ''}
          </div>
          <div class="muted" style="font-size:12px">≈ ${money(p.prices.lyd_estimate, 'LYD')} at ${state.rate} LYD/USD</div>
          ${p.url ? `<a class="btn tiny ghost" style="margin-top:10px;display:inline-block" href="${esc(p.url)}" target="_blank" rel="noopener">Open in store ↗</a>` : ''}
        </div>
      </div>

      ${p.description ? `<div class="section-title">Description</div>
        <div class="muted" style="white-space:pre-line;font-size:13px" dir="auto">${esc(p.description)}</div>` : ''}

      ${Object.keys(p.specs || {}).length ? `<div class="section-title">Specifications (${Object.keys(p.specs).length})</div>
        <table>${Object.entries(p.specs).map(([k, v]) => `<tr><td class="rowkey">${esc(k)}</td><td dir="auto">${esc(v)}</td></tr>`).join('')}</table>` : ''}

      ${(p.tags || []).length ? `<div class="section-title">Highlights</div>
        <div class="chips">${p.tags.map((t) => `<span class="chip" dir="auto">${esc(t)}</span>`).join('')}</div>` : ''}

      ${(p.matches_list || []).length ? `
        <div class="section-title">Same product in other stores (${p.matches_list.length})</div>
        ${warnings.length ? `<div class="warnings" style="margin-bottom:8px">⚠ variant differences detected: ${esc(warnings[0].warnings.join('; '))}</div>` : ''}
        ${p.matches_list.map((m) => `
          <div class="match">
            <div class="m">
              <b dir="auto">${esc(m.name)}</b>
              <div class="sub">${esc(m.store_name)} · match ${Math.round(m.similarity * 100)}%${m.warnings.length ? ' · ' + esc(m.warnings[0]) : ''}</div>
            </div>
            <div style="text-align:right">
              <div class="price">${money(m.usd, 'USD')}</div>
              <button class="btn tiny act-add" data-key="${esc(m.key)}">+ add</button>
            </div>
          </div>`).join('')}
        <button class="btn primary wide" id="d-compare-all">Compare all ${p.matches_list.length + 1} listings</button>
      ` : ''}
    </div>`;

  panel.querySelector('#d-close').onclick = () => { drawer.hidden = true; };
  panel.querySelector('#d-pick').onclick = () => togglePick(p);
  panel.querySelectorAll('.act-add').forEach((button) => {
    button.onclick = () => {
      const product = p.matches_list.find((m) => m.key === button.dataset.key);
      state.picked.set(product.key, product);
      renderTray();
      button.textContent = '✓ added';
      button.classList.add('sel');
    };
  });
  const all = panel.querySelector('#d-compare-all');
  if (all) all.onclick = () => {
    state.picked.clear();
    state.picked.set(p.key, p);
    p.matches_list.forEach((m) => state.picked.set(m.key, m));
    renderTray();
    drawer.hidden = true;
    openCompare();
  };
}

/* -------------------------------------------------------------- compare */

async function openCompare() {
  const keys = [...state.picked.keys()];
  if (!keys.length) return;
  const modal = $('#modal');
  const panel = $('#modal-panel');
  modal.hidden = false;
  panel.innerHTML = '<div class="panel-body muted">Comparing…</div>';

  let data;
  try {
    data = await api.post('/api/compare', { keys, rate: state.rate });
  } catch (err) {
    panel.innerHTML = `<div class="panel-body">${esc(err.message)}</div>`;
    return;
  }

  const v = data.verdict;
  const cards = data.cards;
  const rows = data.rows.filter((r) => r.filled > 0).slice(0, 40);
  const cardHeaders = cards.map((c) => `
    <th>
      <div class="col-head noimg">
        <div>
          <div dir="auto" style="font-weight:650;font-size:12.5px;text-transform:none;letter-spacing:0;color:var(--text)">${esc(c.name)}</div>
          <div class="muted" style="font-size:11px;text-transform:none">${esc(c.store_name)}</div>
        </div>
      </div>
    </th>`).join('');

  panel.innerHTML = `
    <div class="panel-head">
      <h2>Comparing ${cards.length} listings${v.same_model ? ' · same model' : ''}</h2>
      <button class="icon-btn" id="m-close">×</button>
    </div>
    <div class="panel-body">
      <div class="verdict">
        <h3>Auto verdict</h3>
        <ul>
          ${v.lines.map((line) => `<li>${line.includes('Cheapest')
            ? line.replace('Cheapest:', '<span class="win">Cheapest:</span>') : esc(line)}</li>`).join('')}
          ${v.spread_pct != null ? `<li>Buying at the dearest store costs <b>${v.spread_pct}%</b> more than the cheapest</li>` : ''}
        </ul>
      </div>

      <div style="display:flex;gap:14px;align-items:flex-end;flex-wrap:wrap;margin-bottom:18px">
        ${cards.map((c) => `
          <div style="min-width:170px;flex:1">
            <div class="muted" style="font-size:11.5px">${esc(c.store_name)}${c.is_cheapest ? ' · cheapest' : ''}</div>
            <div class="price ${c.is_cheapest ? 'cheapest' : ''}" style="font-size:24px">${money(c.prices.usd, 'USD')}</div>
            <div class="muted" style="font-size:11.5px">
              ${c.prices.native != null ? money(c.prices.native, c.prices.native_currency) + ' · ' : ''}
              ≈ ${money(c.prices.lyd_estimate, 'LYD')}
            </div>
            ${c.delta_pct != null && c.delta_pct > 0 ? `<div class="native" style="color:var(--bad)">+${c.delta_pct}% vs cheapest</div>` : ''}
            ${c.warnings.length ? `<div class="warnings">⚠ ${esc(c.warnings.join('; '))}</div>` : ''}
            <div style="margin-top:6px">${c.in_stock === true ? '<span class="pill ok">in stock</span>' : c.in_stock === false ? '<span class="pill bad">out of stock</span>' : '<span class="pill">stock n/a</span>'}</div>
          </div>`).join('')}
      </div>

      <table class="compare">
        <thead><tr><th class="rowkey">Specification</th>${cardHeaders}</tr></thead>
        <tbody>
          <tr>
            <td class="rowkey">Native price</td>
            ${cards.map((c) => `<td>${c.prices.native == null ? '—' : money(c.prices.native, c.prices.native_currency)}</td>`).join('')}
          </tr>
          <tr>
            <td class="rowkey">Price (USD)</td>
            ${cards.map((c) => `<td class="num ${c.is_cheapest ? 'cheapest' : ''}">${c.prices.usd == null ? '—' : '$' + c.prices.usd.toFixed(2)}</td>`).join('')}
          </tr>
          <tr>
            <td class="rowkey">Stock</td>
            ${cards.map((c) => `<td>${c.stock == null ? '—' : c.stock} units</td>`).join('')}
          </tr>
          ${rows.map((r) => `
            <tr${r.distinct ? '' : ' class="same"'}>
              <td class="rowkey">${esc(r.key)}</td>
              ${r.values.map((value, i) => `<td dir="auto" class="${r.best === i ? 'best' : ''}">${value == null || value === '' ? '<span class="muted">—</span>' : esc(String(value).slice(0, 120))}</td>`).join('')}
            </tr>`).join('')}
        </tbody>
      </table>
      ${rows.length === 0 ? '<p class="muted">No structured specs on these listings — the shops describe them in free text only.</p>' : ''}
    </div>`;

  panel.querySelector('#m-close').onclick = () => { modal.hidden = true; };
}

/* ---------------------------------------------------------------- fetch */

async function startFetch(stores) {
  try {
    const job = await api.post('/api/fetch', { stores });
    $('#console').hidden = false;
    $('#console-title').textContent = `Fetching ${stores.join(', ') || 'all stores'}…`;
    $('#console-log').textContent = '';
    attachStream(job);
  } catch (err) {
    if (api.kind === 'offline') {
      $('#console').hidden = false;
      $('#console-title').textContent = 'Fetch needs the local server';
      $('#console-log').textContent = [
        err.message,
        '',
        'The data shown here is a snapshot embedded in this file.',
        '',
        'To refresh it:',
        `  cd "${window.__PROJECT_DIR__ || '.'}"`,
        '  python3 main.py',
        '  python3 webapp/build_singlefile.py',
        '',
        'Or run the live site, where fetching works from the browser:',
        '  ./start.sh',
      ].join('\n');
      return;
    }
    toast(err.message);
  }
}

function attachStream(job) {
  const base = api.base || '';
  $('#console').hidden = false;
  $('#console-title').textContent = `Fetching ${job.stores.join(', ')}…`;
  const log = $('#console-log');
  const source = new EventSource(`${base}/api/job/stream`);
  source.onmessage = (event) => {
    log.textContent += event.data + '\n';
    log.scrollTop = log.scrollHeight;
  };
  source.addEventListener('done', async () => {
    source.close();
    $('#console-title').textContent = 'Fetch complete';
    await refreshState();
    await loadProducts();
    showBanner('Catalogue refreshed from all stores.', true);
  });
  source.onerror = () => {
    source.close();
    const job2 = api.get('/api/job').then((data) => {
      $('#console-title').textContent = data.status === 'ok' ? 'Fetch complete' : 'Fetch failed';
      refreshState().then(loadProducts);
    });
    return job2;
  };
}

function wireControls() {
  let timer;
  $('#q').addEventListener('input', (event) => {
    clearTimeout(timer);
    timer = setTimeout(() => { state.q = event.target.value.trim(); state.page = 1; loadProducts(); }, 220);
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === '/' && document.activeElement.tagName !== 'INPUT') {
      event.preventDefault();
      $('#q').focus();
    }
    if (event.key === 'Escape') {
      $('#drawer').hidden = true;
      $('#modal').hidden = true;
    }
  });

  $('#sort').onchange = (e) => { state.sort = e.target.value; loadProducts(); };
  $('#category').onchange = (e) => { state.category = e.target.value; state.page = 1; loadProducts(); };
  $('#brand').onchange = (e) => { state.brand = e.target.value; state.page = 1; loadProducts(); };
  $('#max-price').oninput = (e) => {
    const value = Number(e.target.value);
    state.maxPrice = value >= 3000 ? Infinity : value;
    $('#max-price-out').textContent = `$${e.target.value}`;
    clearTimeout(timer);
    timer = setTimeout(() => {
      const shown = state.products.filter((p) => p.usd == null || p.usd <= state.maxPrice);
      renderGrid(shown);
      renderTable(shown);
    }, 60);
  };
  document.querySelectorAll('[data-stock]').forEach((node) => {
    node.onclick = () => {
      state.stock = node.dataset.stock;
      document.querySelectorAll('[data-stock]').forEach((n) => n.classList.toggle('active', n === node));
      state.page = 1;
      loadProducts();
    };
  });
  document.querySelectorAll('[data-view]').forEach((node) => {
    node.onclick = () => {
      state.view = node.dataset.view;
      document.querySelectorAll('[data-view]').forEach((n) => n.classList.toggle('active', n === node));
      $('#grid').hidden = state.view !== 'grid';
      $('#table-wrap').hidden = state.view !== 'table';
      $('#kings').hidden = state.view !== 'kings';
      $('#pager').style.display = state.view === 'kings' ? 'none' : '';
      if (state.view === 'kings') renderKings();
    };
  });
  $('#only-dupes').onclick = () => {
    state.onlyDupes = !state.onlyDupes;
    $('#only-dupes').classList.toggle('sel', state.onlyDupes);
    state.page = 1;
    loadProducts();
  };
  $('#reset').onclick = () => {
    Object.assign(state, { q: '', store: '', stock: '', category: '', brand: '', maxPrice: Infinity, sort: 'relevance', onlyDupes: false, page: 1 });
    $('#q').value = '';
    $('#category').value = '';
    $('#brand').value = '';
    $('#max-price').value = 3000;
    $('#max-price-out').textContent = '$3000';
    $('#sort').value = 'relevance';
    $('#only-dupes').classList.remove('sel');
    syncChips();
    loadProducts();
  };

  $('#rate').onchange = (e) => {
    const value = Number(e.target.value);
    if (!value) return;
    state.rate = value;
    api.post('/api/rate', { rate: value }).catch((err) => toast(err.message));
    if (state.view === 'kings') renderKings();
    else loadProducts();
  };

  $('#fetch-all').onclick = () => startFetch(['pcmaster', 'shopmmi', 'crown', 'gamearena']);
  document.querySelectorAll('[data-fetch]').forEach((node) => {
    node.onclick = () => startFetch([node.dataset.fetch]);
  });
  $('#console-close').onclick = () => { $('#console').hidden = true; };
  $('#tray-clear').onclick = () => { state.picked.clear(); renderTray(); loadProducts(); };
  $('#tray-compare').onclick = openCompare;
  $('#drawer').onclick = (e) => { if (e.target.id === 'drawer') $('#drawer').hidden = true; };
  $('#modal').onclick = (e) => { if (e.target.id === 'modal') $('#modal').hidden = true; };
}

/* ---------------------------------------------------------------- utils */

let toastTimer;
function toast(message) {
  const node = $('#toast');
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 2600);
}

function showBanner(message, ok) {
  const node = $('#banner');
  node.textContent = message;
  node.classList.toggle('ok', !!ok);
  node.hidden = false;
  if (ok) setTimeout(() => { node.hidden = true; }, 6000);
}

boot();