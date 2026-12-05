/* Local (offline) implementation of the site API.
 *
 * The exact same frontend (app.js) runs either against the live Python server
 * or, inside a single exported HTML file, against this module — so search,
 * filtering and the auto-comparison engine work with no server at all.
 *
 * Ported 1:1 from webapp/compare.py so results are identical.
 */
'use strict';

(function (root) {
  const DATA = root.__CATALOG_DATA__ || [];
  const SERVER = root.__SERVER_URL__ || 'http://127.0.0.1:8770';

  /* ------------------------------------------------------------- text */
  const AR_DIGITS = /[٠-٩]/g;
  const normalize = (value) => String(value == null ? '' : value)
    .normalize('NFKD')
    .replace(AR_DIGITS, (d) => '٠١٢٣٤٥٦٧٨٩'.indexOf(d))
    .toLowerCase()
    .replace(/[™®]/g, '')
    .replace(/\s+/g, ' ')
    .trim();

  const CATEGORY_KEYWORDS = [
    ['cpu', ['processor', 'cpu', 'معالج', 'معالجات', 'ryzen', 'core i', 'threadripper']],
    ['gpu', ['graphics card', 'gpu', 'كرت شاشة', 'كروت شاشة', 'كرت شاشه', 'videocard', 'rtx', 'geforce', 'radeon rx']],
    ['motherboard', ['motherboard', 'mainboard', 'لوحات ام', 'لوحه', 'لوحات', 'mobo', 'b650', 'x670', 'z790']],
    ['psu', ['power supply', 'psu', 'مزودات الطاقة', 'باور', 'منظم']],
    ['ram', ['ram', 'memory', 'ذاكرة', 'ذواكر', 'رامات', 'ddr4', 'ddr5']],
    ['storage', ['ssd', 'hdd', 'nvme', 'storage', 'تخزين', 'هارد']],
    ['case', ['case', 'chassis', 'كيس', 'كيسات', 'صندوق']],
    ['cooling', ['cooler', 'cooling', 'مبرد', 'تبريد', 'fan', 'مراوح', 'مبردات']],
    ['monitor', ['monitor', 'display', 'شاشة', 'شاشات', 'screen']],
    ['laptop', ['laptop', 'notebook', 'لابتوب', 'لاب توب']],
    ['keyboard', ['keyboard', 'كيبورد', 'كيبوردات']],
    ['mouse', ['mouse', 'ماوس', 'ماوسات']],
    ['headset', ['headset', 'headphone', 'earphone', 'سماعات', 'سماعة']],
    ['webcam', ['webcam', 'camera', 'كاميرا', 'ويب كام']],
    ['microphone', ['microphone', 'mic', 'مايك', 'مايكروفون']],
    ['gamepad', ['controller', 'gamepad', 'يد تحكم']],
    ['mousepad', ['mousepad', 'desk mat', 'ماوس باد']],
    ['thermal', ['thermal paste', 'معجون', 'معجون حراري']],
    ['accessory', ['accessor', 'accessories', 'اكسسوار', 'اكسسوارات', 'إكسسوار', 'kit', 'combo']],
    ['chair', ['chair', 'كرسي', 'كراسي']],
    ['service', ['service', 'assembly', 'build', 'خدمات', 'تجميع', 'صيانة']],
    ['other', []],
  ];

  const canonicalCategory = (...hints) => {
    const hay = hints.filter(Boolean).map(normalize).join(' ');
    for (const [key, words] of CATEGORY_KEYWORDS) {
      for (const word of words) if (hay.includes(word)) return key;
    }
    return 'other';
  };

  const BRAND_ALIASES = {
    asus: 'asus', asustek: 'asus', msi: 'msi', gigabyte: 'gigabyte', gabyte: 'gigabyte',
    aigo: 'aigo', anz: 'anz', asrock: 'asrock', acer: 'acer', razer: 'razer',
    logitech: 'logitech', logi: 'logitech', steelseries: 'steelseries', corsair: 'corsair',
    amd: 'amd', intel: 'intel', nvidia: 'nvidia', kingston: 'kingston', crucial: 'crucial',
    wd: 'wd', 'western digital': 'wd', seagate: 'seagate', samsung: 'samsung', ssd: 'ssd',
    zotac: 'zotac', gainward: 'gainward', palit: 'palit', darkflash: 'darkflash', antec: 'antec',
    thermaltake: 'thermaltake', deepcool: 'deepcool', cougar: 'cougar', 'lian li': 'lian li',
    lianli: 'lian li', nzxt: 'nzxt', 'cooler master': 'cooler master', coolermaster: 'cooler master',
    arctic: 'arctic', xiaomi: 'xiaomi', redragon: 'redragon', havit: 'havit', fantech: 'fantech',
    bloodbat: 'bloodbat', 'e-yoooo': 'e-yoooso', 'e-yoooso': 'e-yoooso', 'royal kludge': 'royal kludge',
    eurogram: 'eurogram', jaga: 'jaga', microlab: 'microlab', thunderx3: 'thunderx3',
    'game arena': 'gamearena', gamearena: 'gamearena',
    lexar: 'lexar', adata: 'adata', teamgroup: 'teamgroup', 't-force': 'teamgroup',
    pny: 'pny', sandisk: 'sandisk', toshiba: 'toshiba', hitachi: 'hitachi',
  };

  const GENERIC_BRAND_WORDS = new Set(['box', 'tray', 'oem', 'new', 'original', 'genuine', 'kit', 'pro', 'plus', 'max']);

  const canonicalBrand = (name, brand) => {
    const explicit = normalize(brand);
    if (explicit) {
      for (const [alias, canonical] of Object.entries(BRAND_ALIASES)) {
        if (explicit === alias || explicit.startsWith(alias + ' ') || explicit.includes(alias)) return canonical;
      }
      return explicit.split(' ')[0] || null;
    }
    const words = normalize(name).split(' ');
    for (const size of [2, 1]) {
      if (words.length >= size) {
        const candidate = words.slice(0, size).join(' ');
        for (const [alias, canonical] of Object.entries(BRAND_ALIASES)) {
          if (candidate === alias || candidate.startsWith(alias)) return canonical;
        }
        if (/^[a-z]+$/.test(words[0]) && !GENERIC_BRAND_WORDS.has(words[0])) return words[0];
      }
    }
    return null;
  };

  /* -------------------------------------------------------- model tokens */
  const TOKEN_RE = /[a-z]{1,12}[- ]?\d{2,6}[a-z0-9-]*|\d{2,6}[a-z]{0,4}\d?[a-z0-9-]*/g;
  const NOISE_TOKENS = new Set(['2gb', '1tb', '3d', '4k', 'rgb', 'argb', 'usb', 'ii', 'iii', 'v2', 'v3', 'pro']);
  const COLOR_TOKENS = new Set(['black', 'white', 'blue', 'red', 'grey', 'gray', 'silver', 'green', 'pink']);
  const FEATURE_TOKENS = new Set(['rgb', 'argb', 'wifi', 'wifib', 'wireless', 'wired', 'lcd', 'oled', 'air', 'plus', 'pro', 'ti', 'super']);
  const CAPACITY_RE = /\b(\d{1,4})\s*(gb|tb|mb)\b/g;

  const modelTokens = (name) => {
    const text = normalize(name).replace(/\//g, ' ');
    const tokens = [];
    for (const match of text.matchAll(TOKEN_RE)) {
      const token = match[0].replace(/^[- ]+|[- ]+$/g, '');
      if (token.length < 2 || NOISE_TOKENS.has(token)) continue;
      if (/\d/.test(token)) tokens.push(token.replace(/ /g, ''));
    }
    return [...new Set(tokens)].sort((a, b) => b.length - a.length || a.localeCompare(b));
  };

  const coreToken = (name) => {
    const tokens = modelTokens(name)
      .filter((t) => !/^\d+(gb|tb|mb)$/.test(t) && !FEATURE_TOKENS.has(t) && !COLOR_TOKENS.has(t));
    return tokens[0] || null;
  };

  const capacities = (name) => {
    const found = new Set();
    for (const match of normalize(name).matchAll(CAPACITY_RE)) {
      const value = parseInt(match[1], 10) * (match[2] === 'tb' ? 1024 : 1);
      found.add(`${value}gb`);
    }
    return found;
  };

  const colors = (name) => new Set(normalize(name).split(' ').filter((w) => COLOR_TOKENS.has(w)));
  const features = (name) => new Set(normalize(name).split(' ').filter((w) => FEATURE_TOKENS.has(w)));

  const similarity = (a, b) => {
    const catA = canonicalCategory(a.category, a.name);
    const catB = canonicalCategory(b.category, b.name);
    if (catA !== catB || catA === 'other') return 0;
    const brandA = canonicalBrand(a.name, a.brand) || '';
    const brandB = canonicalBrand(b.name, b.brand) || '';
    if (brandA && brandB && brandA !== brandB) return 0;

    const coreA = coreToken(a.name);
    const coreB = coreToken(b.name);
    const tokensA = new Set(modelTokens(a.name));
    const tokensB = new Set(modelTokens(b.name));
    if (!tokensA.size || !tokensB.size) return 0;

    let base;
    if (coreA && coreB) {
      if (coreA !== coreB) return 0;
      base = 0.7;
    } else {
      const shared = [...tokensA].filter((t) => tokensB.has(t));
      if (!shared.length || Math.max(...shared.map((t) => t.length)) < 4) return 0;
      const union = new Set([...tokensA, ...tokensB]).size;
      base = shared.length / union;
    }
    const capA = capacities(a.name);
    const capB = capacities(b.name);
    if (capA.size && capB.size && [...capA].sort().join() !== [...capB].sort().join()) return 0;

    const sharedCount = [...tokensA].filter((t) => tokensB.has(t)).length;
    const union = new Set([...tokensA, ...tokensB]).size;
    let score = base + 0.15 * (sharedCount / union);
    if (brandA && brandA === brandB) score += 0.15;
    const colA = [...colors(a.name)].sort().join();
    const colB = [...colors(b.name)].sort().join();
    if (colA === colB) score += 0.05;
    return Math.min(score, 1);
  };

  const variantWarnings = (a, b) => {
    const warnings = [];
    const capA = [...capacities(a.name)].sort();
    const capB = [...capacities(b.name)].sort();
    if (capA.length && capB.length && capA.join() !== capB.join()) {
      warnings.push(`different capacity: ${capA.join('/')} vs ${capB.join('/')}`);
    }
    const colA = [...colors(a.name)].sort();
    const colB = [...colors(b.name)].sort();
    if (colA.join() !== colB.join() && (colA.length || colB.length)) {
      warnings.push(`different colour: ${colA.join('/') || 'unspecified'} vs ${colB.join('/') || 'unspecified'}`);
    }
    const featA = new Set([...features(a.name)].filter((f) => f !== 'pro'));
    const featB = new Set([...features(b.name)].filter((f) => f !== 'pro'));
    if ([...featA].sort().join() !== [...featB].sort().join() && (featA.size || featB.size)) {
      const onlyA = [...featA].filter((f) => !featB.has(f)).join('/') || '—';
      const onlyB = [...featB].filter((f) => !featA.has(f)).join('/') || '—';
      warnings.push(`different variant features: ${onlyA} vs ${onlyB}`);
    }
    return warnings;
  };

  /* ------------------------------------------------------------- prices */
  const DEFAULT_RATE = 4.8;
  let rate = DEFAULT_RATE;

  const priceUsd = (product) => {
    const extra = product.extra || {};
    if (typeof extra.price_usd === 'number') return extra.price_usd;
    if (extra.prices && typeof extra.prices.usd === 'number') return extra.prices.usd;
    const price = product.price;
    if (price == null) return null;
    const currency = String(product.currency || '').toUpperCase();
    if (currency === 'USD') return Number(price);
    if (currency === 'LYD') return Number(price) / (rate || DEFAULT_RATE);
    return null;
  };

  const displayPrices = (product) => {
    const usd = priceUsd(product);
    const extra = product.extra || {};
    const out = { usd: usd == null ? null : Math.round(usd * 100) / 100 };
    if (typeof extra.price_cash_lyd === 'number') out.lyd_cash = extra.price_cash_lyd;
    if (typeof extra.price_bank_lyd === 'number') out.lyd_bank = extra.price_bank_lyd;
    if (usd != null) out.lyd_estimate = Math.round(usd * rate * 100) / 100;
    out.native = product.price;
    out.native_currency = product.currency;
    return out;
  };

  /* -------------------------------------------------------------- index */
  const byKey = new Map();
  const products = DATA.map((raw) => {
    const p = { ...raw };
    p.category_key = p.category_key || ((p.extra || {}).category_key)
      || canonicalCategory(p.category, p.name);
    p.brand_key = canonicalBrand(p.name, p.brand);
    p.model_tokens = modelTokens(p.name);
    p.core_token = coreToken(p.name);
    p.usd = priceUsd(p);
    byKey.set(`${p.store}::${p.id}`, p);
    return p;
  });

  // union-find over same-category products that share a core model token
  const parent = new Map();
  const find = (node) => {
    while (parent.get(node) !== node) {
      parent.set(node, parent.get(parent.get(node)));
      return find(parent.get(node));
    }
    return node;
  };
  const buckets = new Map();
  for (const p of products) {
    const key = `${p.store}::${p.id}`;
    parent.set(key, key);
    const token = p.core_token && p.core_token.length >= 4
      ? p.core_token
      : (p.model_tokens.find((t) => t.length >= 5) || p.model_tokens[0]);
    if (!token) continue;
    const bucketKey = `${p.category_key}|${token}`;
    if (!buckets.has(bucketKey)) buckets.set(bucketKey, []);
    buckets.get(bucketKey).push(p);
  }
  for (const bucket of buckets.values()) {
    for (let i = 0; i < bucket.length; i += 1) {
      for (let j = i + 1; j < bucket.length; j += 1) {
        const left = bucket[i];
        const right = bucket[j];
        if (left.store === right.store) continue;
        if (similarity(left, right) < 0.6) continue;
        const a = find(`${left.store}::${left.id}`);
        const b = find(`${right.store}::${right.id}`);
        if (a !== b) parent.set(b, a);
      }
    }
  }
  const groupsByRoot = new Map();
  for (const p of products) {
    const key = `${p.store}::${p.id}`;
    const root = find(key);
    if (!groupsByRoot.has(root)) groupsByRoot.set(root, []);
    groupsByRoot.get(root).push(key);
  }
  const groups = [];
  for (const keys of groupsByRoot.values()) {
    if (new Set(keys.map((k) => k.split('::')[0])).size > 1) groups.push(keys);
  }
  const groupOf = (key) => {
    for (const keys of groups) if (keys.includes(key)) return keys;
    return [key];
  };

  const facets = (() => {
    const stores = new Map();
    const categories = new Map();
    const brands = new Map();
    for (const p of products) {
      const store = stores.get(p.store) || { store: p.store, store_name: p.store_name, count: 0 };
      store.count += 1;
      stores.set(p.store, store);
      const category = p.category || '—';
      categories.set(category, (categories.get(category) || 0) + 1);
      if (p.brand) brands.set(p.brand, (brands.get(p.brand) || 0) + 1);
    }
    const collator = new Intl.Collator('ar');
    return {
      stores: [...stores.values()].sort((a, b) => a.store.localeCompare(b.store)),
      categories: [...categories].sort((a, b) => collator.compare(a[0], b[0]))
        .map(([name, count]) => ({ name, count })),
      brands: [...brands].sort((a, b) => b[1] - a[1]).map(([name, count]) => ({ name, count })),
    };
  })();

  /* ---------------------------------------------------------- filtering */
  const publicProduct = (p, matches = 0) => ({
    key: `${p.store}::${p.id}`,
    store: p.store,
    store_name: p.store_name,
    id: p.id,
    name: p.name,
    url: p.url,
    image: (p.images || [''])[0],
    images: p.images || [],
    category: p.category,
    category_key: p.category_key,
    brand: p.brand,
    sku: p.sku,
    price: p.price,
    currency: p.currency,
    usd: p.usd,
    prices: displayPrices(p),
    in_stock: p.in_stock,
    stock: p.stock,
    description: (p.description || '').slice(0, 600),
    spec_count: Object.keys(p.specs || {}).length,
    tags: p.tags || [],
    matches,
    group: matches ? groupOf(`${p.store}::${p.id}`) : [],
    core_token: p.core_token,
  });

  const dupKeys = new Set(groups.flat());

  const filterProducts = (params) => {
    const read = (key) => (params.get ? (params.get(key) || '') : (params[key] || ''));
    const q = String(read('q')).trim().toLowerCase();
    const tokens = q.split(/[\s,]+/).filter((t) => t.length > 1);
    const store = read('store');
    const category = read('category');
    const brand = read('brand');
    const stock = read('stock');
    const only = read('only');

    let items = products.filter((p) => {
      if (store && p.store !== store) return false;
      if (category && (p.category || '—') !== category) return false;
      if (brand && (p.brand || '') !== brand) return false;
      if (stock === 'in' && p.in_stock !== true) return false;
      if (stock === 'out' && p.in_stock !== false) return false;
      if (only === 'duplicates' && !dupKeys.has(`${p.store}::${p.id}`)) return false;
      if (tokens.length) {
        const haystack = [p.name, p.brand, p.category, p.sku, (p.tags || []).join(' '),
          Object.keys(p.specs || {}).join(' '), Object.values(p.specs || {}).join(' '),
          p.core_token, p.store_name].filter(Boolean).join(' ').toLowerCase();
        if (!tokens.every((t) => haystack.includes(t))) return false;
      }
      return true;
    });
    items = items.map((p) => ({ p, matches: Math.max(0, groupOf(`${p.store}::${p.id}`).length - 1) }));
    return items;
  };

  const nameKey = (p) => String(p.name || '').replace(/\s+/g, ' ').toLowerCase();
  const priceOf = (p) => (p.usd == null ? Infinity : p.usd);

  function sortItems(items, sort) {
    const list = [...items];
    switch (sort) {
      case 'price_asc': return list.sort((a, b) => priceOf(a.p) - priceOf(b.p));
      case 'price_desc': return list.sort((a, b) => priceOf(b.p) - priceOf(a.p));
      case 'name': return list.sort((a, b) => nameKey(a.p).localeCompare(nameKey(b.p)));
      case 'stock': return list.sort((a, b) => (a.p.in_stock === true ? 0 : 1) - (b.p.in_stock === true ? 0 : 1)
        || nameKey(a.p).localeCompare(nameKey(b.p)));
      case 'matches': return list.sort((a, b) => b.matches - a.matches || nameKey(a.p).localeCompare(nameKey(b.p)));
      default: return list;
    }
  }

  /* ---------------------------------------------------------- comparison */
  const NUMERIC_HIGH = /capacity|core|thread|cache|ghz|mhz|size|watt|power|speed|version|generation|count|length|inch|refresh|hz|fps|lumens|ma|gb\b/i;
  const NUMERIC_LOW = /price|latency|weight|noise|temperature|consumption|warranty|length/i;
  const numeric = (value) => {
    if (typeof value === 'number') return value;
    if (value == null) return null;
    const match = String(value).replace(/٫/g, '.').match(/\d[\d,]*\.?\d*/);
    return match ? parseFloat(match[0].replace(/,/g, '')) : null;
  };

  function compareProducts(list) {
    const cards = list.map((product, index) => ({
      key: `${product.store}::${product.id}`,
      store: product.store,
      store_name: product.store_name,
      id: product.id,
      name: product.name,
      url: product.url,
      image: (product.images || [''])[0],
      images: product.images || [],
      category: product.category,
      brand: product.brand,
      sku: product.sku,
      in_stock: product.in_stock,
      stock: product.stock,
      description: product.description,
      tags: product.tags || [],
      specs: product.specs || {},
      prices: displayPrices(product),
      score: list.length ? similarity(list[0], product) : 1,
      index,
    }));

    const usd = cards.map((c) => c.prices.usd).filter((v) => v != null);
    const cheapest = usd.length ? Math.min(...usd) : null;
    const dearest = usd.length ? Math.max(...usd) : null;
    for (const card of cards) {
      const value = card.prices.usd;
      card.is_cheapest = cheapest != null && value != null && value === cheapest;
      card.delta_usd = value != null && cheapest != null ? Math.round((value - cheapest) * 100) / 100 : null;
      card.delta_pct = value != null && cheapest ? Math.round(((value - cheapest) / cheapest) * 1000) / 10 : null;
      card.warnings = variantWarnings(list[0], byKey.get(card.key) || list[0]);
    }

    const keys = [];
    for (const card of cards) {
      for (const key of Object.keys(card.specs)) if (!keys.includes(key)) keys.push(key);
    }
    const rows = keys.map((key) => {
      const values = cards.map((card) => card.specs[key]);
      const numbers = values.map(numeric);
      const present = numbers.filter((n) => n != null);
      let best = null;
      if (present.length >= 2 && new Set(present).size > 1) {
        const high = NUMERIC_HIGH.test(key);
        const low = NUMERIC_LOW.test(key);
        if (high !== low) {
          const target = high ? Math.max(...present) : Math.min(...present);
          best = numbers.findIndex((n) => n === target);
        }
      }
      const distinct = new Set(values.filter((v) => v != null && v !== '').map((v) => String(v).trim().toLowerCase())).size > 1;
      return { key, values, best, distinct, filled: values.filter((v) => v != null && v !== '').length };
    });
    rows.sort((a, b) => Number(a.distinct) - Number(b.distinct) || b.filled - a.filled);

    const storeNames = [...new Set(cards.map((c) => c.store_name || c.store))];
    const lines = [];
    let cheapestStore = null;
    if (cheapest != null) {
      const winner = cards.find((c) => c.prices.usd === cheapest);
      cheapestStore = winner.store_name;
      lines.push(`Cheapest: ${winner.store_name} at $${cheapest.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
        + (rate ? ` (~${Math.round(cheapest * rate).toLocaleString('en-US')} LYD)` : ''));
      if (dearest != null && dearest !== cheapest && cheapest > 0) {
        lines.push(`the dearest listing costs ${Math.round(((dearest - cheapest) / cheapest) * 100)}% more than the cheapest`);
      }
    }
    const inStock = cards.filter((c) => c.in_stock === true).map((c) => c.store_name);
    const outStock = cards.filter((c) => c.in_stock === false).map((c) => c.store_name);
    if (inStock.length) lines.push(`in stock at ${inStock.join(', ')}`);
    if (outStock.length) lines.push(`out of stock at ${outStock.join(', ')}`);
    const shared = rows.filter((r) => r.filled === cards.length).length;
    lines.push(`${shared} specifications shared across all listings`);

    return {
      cards,
      rows,
      verdict: {
        same_model: storeNames.length > 1 && cards[0].score >= 0.8,
        stores: storeNames,
        lines,
        cheapest_store: cheapestStore,
        spread_pct: (cheapest != null && cheapest > 0 && dearest != null)
          ? Math.round(((dearest - cheapest) / cheapest) * 1000) / 10 : null,
        shared_specs: shared,
        total_specs: rows.length,
      },
    };
  }

  /* ----------------------------------------------------- category kings */
  const CATEGORY_LABELS = {
    cpu: 'Processors', gpu: 'Graphics Cards', motherboard: 'Motherboards',
    ram: 'Memory (RAM)', storage: 'Storage', psu: 'Power Supplies',
    case: 'Cases', cooling: 'Cooling', monitor: 'Monitors', laptop: 'Laptops',
    keyboard: 'Keyboards', mouse: 'Mice', headset: 'Headsets & Audio',
    webcam: 'Webcams', microphone: 'Microphones', gamepad: 'Controllers',
    mousepad: 'Mousepads', thermal: 'Thermal Paste', accessory: 'Accessories',
    chair: 'Gaming Chairs', service: 'Services & Builds',
    desktop: 'Desktops & All-in-One', furniture: 'Furniture', other: 'Other',
  };

  const median = (values) => {
    if (!values.length) return null;
    const ordered = [...values].sort((a, b) => a - b);
    const mid = Math.floor(ordered.length / 2);
    return ordered.length % 2 ? ordered[mid] : (ordered[mid - 1] + ordered[mid]) / 2;
  };

  // Same algorithm as category_kings() in webapp/compare.py — keep in sync.
  function categoryKings(list, atRate) {
    const r = atRate || rate;
    const byCat = new Map();
    for (const p of list) {
      const key = p.category_key || canonicalCategory(p.category, p.name);
      if (!byCat.has(key)) byCat.set(key, []);
      const saved = rate;
      rate = r;
      const usd = priceUsd(p);
      rate = saved;
      byCat.get(key).push({ p, usd });
    }
    const categories = [];
    const crowns = {};
    const cheapestCrowns = {};
    const overallPrices = {};
    for (const [key, items] of byCat) {
      const perStore = new Map();
      for (const { p, usd } of items) {
        if (!perStore.has(p.store)) {
          perStore.set(p.store, {
            store: p.store, store_name: p.store_name || p.store,
            count: 0, prices: [], min_usd: null, min_product: null,
          });
        }
        const s = perStore.get(p.store);
        s.count += 1;
        if (usd != null) {
          s.prices.push(usd);
          if (!overallPrices[p.store]) overallPrices[p.store] = [];
          overallPrices[p.store].push(usd);
          if (s.min_usd == null || usd < s.min_usd) {
            s.min_usd = Math.round(usd * 100) / 100;
            s.min_product = { key: `${p.store}::${p.id}`, name: p.name, url: p.url };
          }
        }
      }
      const stores = [...perStore.values()].map((s) => {
        const m = median(s.prices);
        return {
          store: s.store, store_name: s.store_name, count: s.count,
          priced: s.prices.length, min_usd: s.min_usd, min_product: s.min_product,
          median_usd: m == null ? null : Math.round(m * 100) / 100,
        };
      }).sort((a, b) => a.store.localeCompare(b.store));
      const qualified = stores.filter((s) => s.priced >= 2 && s.median_usd != null);
      const pool = qualified.length ? qualified : stores.filter((s) => s.min_usd != null);
      const priceOf = (s) => (s.median_usd != null ? s.median_usd : s.min_usd);
      const king = pool.length ? pool.reduce((a, b) => (priceOf(b) < priceOf(a) ? b : a)) : null;
      if (king) crowns[king.store] = (crowns[king.store] || 0) + 1;
      const priced = stores.filter((s) => s.min_usd != null);
      const cheapest = priced.length ? priced.reduce((a, b) => (b.min_usd < a.min_usd ? b : a)) : null;
      if (cheapest) cheapestCrowns[cheapest.store] = (cheapestCrowns[cheapest.store] || 0) + 1;
      let runnerUp = null;
      if (king && pool.length > 1) {
        const rest = pool.filter((s) => s.store !== king.store)
          .sort((a, b) => priceOf(a) - priceOf(b));
        runnerUp = rest[0].store_name;
      }
      categories.push({
        key,
        label: CATEGORY_LABELS[key] || (key[0].toUpperCase() + key.slice(1)),
        total: items.length,
        stores,
        king: king ? king.store : null,
        king_name: king ? king.store_name : null,
        runner_up: runnerUp,
        cheapest: cheapest ? {
          store: cheapest.store, store_name: cheapest.store_name,
          usd: cheapest.min_usd, product: cheapest.min_product,
        } : null,
      });
    }
    categories.sort((a, b) => b.total - a.total);
    const overallMedian = {};
    for (const [store, prices] of Object.entries(overallPrices)) {
      const m = median(prices);
      if (m != null) overallMedian[store] = Math.round(m * 100) / 100;
    }
    const ranked = [...new Set([...Object.keys(crowns), ...Object.keys(cheapestCrowns)])]
      .sort((a, b) => (crowns[b] || 0) - (crowns[a] || 0)
        || (cheapestCrowns[b] || 0) - (cheapestCrowns[a] || 0)
        || (overallMedian[a] == null ? Infinity : overallMedian[a])
          - (overallMedian[b] == null ? Infinity : overallMedian[b]));
    return {
      rate: r,
      categories,
      overall: {
        king: ranked.length ? ranked[0] : null,
        crowns, cheapest_crowns: cheapestCrowns, median_usd: overallMedian,
      },
    };
  }

  /* ----------------------------------------------------------- API shape */
  const offline = {
    kind: 'offline',
    base: SERVER,
    builtAt: root.__BUILT_AT__ || null,

    async get(path) {
      const url = new URL(path, 'http://local');
      if (url.pathname === '/api/state') {
        return {
          stores: facets.stores,
          facets,
          total: products.length,
          duplicate_groups: groups.length,
          products_with_matches: groups.reduce((n, g) => n + g.length, 0),
          rate,
          updated: root.__BUILT_AT__ || null,
          fetching: false,
          offline: true,
        };
      }
      if (url.pathname === '/api/products') {
        const items = filterProducts(url.searchParams);
        const sorted = sortItems(items, url.searchParams.get('sort') || 'relevance');
        const perPage = Math.min(60, Math.max(1, parseInt(url.searchParams.get('per_page') || '24', 10)));
        const pages = Math.max(1, Math.ceil(sorted.length / perPage));
        const page = Math.min(pages, Math.max(1, parseInt(url.searchParams.get('page') || '1', 10)));
        const window = sorted.slice((page - 1) * perPage, page * perPage);
        return {
          total: sorted.length,
          page,
          per_page: perPage,
          pages,
          results: window.map((item) => publicProduct(item.p, item.matches)),
        };
      }
      if (url.pathname.startsWith('/api/product/')) {
        const [, , , store, id] = url.pathname.split('/');
        const product = byKey.get(`${store}::${id}`);
        if (!product) throw new Error('not found');
        const others = groupOf(`${product.store}::${product.id}`)
          .filter((k) => k !== `${product.store}::${product.id}`)
          .map((k) => byKey.get(k))
          .sort((a, b) => similarity(product, b) - similarity(product, a));
        return {
          ...publicProduct(product, others.length),
          specs: product.specs || {},
          description_html: product.description_html,
          extra: product.extra || {},
          matches_list: others.map((other) => ({
            ...publicProduct(other, groupOf(`${other.store}::${other.id}`).length - 1),
            similarity: Math.round(similarity(product, other) * 100) / 100,
            warnings: variantWarnings(product, other),
          })),
        };
      }
      if (url.pathname === '/api/kings') {
        const atRate = parseFloat(url.searchParams.get('rate'));
        return categoryKings(products, Number.isFinite(atRate) ? atRate : rate);
      }
      if (url.pathname === '/api/job') return { status: 'idle', offline: true };
      throw new Error(`offline mode: ${path} needs the server`);
    },

    async post(path, body) {
      const route = path.replace(/^\/api\//, '');
      if (route === 'compare') {
        const keys = (body.keys || []).filter((k) => byKey.has(k));
        if (!keys.length) throw new Error('no valid products');
        if (typeof body.rate === 'number') rate = body.rate;
        return compareProducts(keys.map((k) => byKey.get(k)));
      }
      if (route === 'rate') {
        const value = Number(body.rate);
        if (!value || value < 0.1 || value > 100) throw new Error('rate out of range');
        rate = value;
        for (const p of products) p.usd = priceUsd(p);
        return { rate };
      }
      if (route === 'fetch') {
        // Delegate to the local server when it happens to be running.
        let alive = false;
        try {
          const response = await fetch(`${SERVER}/api/state`, { cache: 'no-store' });
          alive = response.ok;
        } catch (_) { alive = false; }
        if (!alive) {
          throw new Error('Fetching needs the server running — start it with ./start.sh');
        }
        const response = await fetch(`${SERVER}/api/fetch`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ stores: body.stores || [] }),
        });
        return response.json();
      }
      throw new Error(`offline mode: ${path} needs the server`);
    },
  };

  root.LOCAL_API = offline;
  root.ATLAS = {
    similarity, variantWarnings, compareProducts, groupOf, groups, facets,
    filterProducts, sortItems, publicProduct, modelTokens, coreToken, canonicalCategory,
    categoryKings, CATEGORY_LABELS,
    products, byKey, get rate() { return rate; }, set rate(v) { rate = v; },
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = root.ATLAS;
}(typeof window !== 'undefined' ? window : globalThis));