/* Turns a dashboard into a read-only static snapshot.
 *
 * Loaded before the app's own script. Every `fetch("/api/...")` is answered from the
 * JSON files `cloud/freeze.py` wrote next to the page (data/<name>.json); writes are
 * refused politely; the live event stream is stubbed out.
 */
(function () {
  "use strict";
  const S = window.STATIC_SNAPSHOT || {};
  const fname = (u) => u.replace(/^\/api\//, "").replace(/[^A-Za-z0-9._-]/g, "_") + ".json";
  const base = new URL("data/", document.baseURI);
  const cache = new Map();
  const realFetch = window.fetch.bind(window);
  const load = (name) => {
    if (!cache.has(name)) {
      cache.set(name, realFetch(new URL(name, base), { cache: "no-cache" }).then((r) => (r.ok ? r.json() : null)).catch(() => null));
    }
    return cache.get(name);
  };
  const reply = (obj, status = 200) =>
    new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } });
  window.STATIC_HANDLERS = window.STATIC_HANDLERS || {};
  window.STATIC_LOAD = load;

  window.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.startsWith("/api/")) return realFetch(input, init);
    const method = (init.method || "GET").toUpperCase();
    if (method !== "GET") {
      return reply({ ok: false, detail: "Read-only cloud snapshot — run the app locally to change things.",
                     message: "Read-only cloud snapshot" }, 403);
    }
    const [path, qs] = url.split("?");
    const handler = window.STATIC_HANDLERS[path];
    if (handler) return reply(await handler(new URLSearchParams(qs || ""), load));
    const data = await load(fname(url));
    return data == null ? reply({ detail: "Not part of this snapshot" }, 404) : reply(data);
  };

  // no live server → no event stream
  window.EventSource = class { constructor() {} addEventListener() {} close() {} };

  const ago = (ts) => {
    const s = Math.max(0, Date.now() / 1000 - ts);
    return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 172800 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " days ago";
  };
  document.addEventListener("DOMContentLoaded", () => {
    document.body.classList.add("static-snapshot");
    const bar = document.createElement("div");
    bar.id = "snapshot-bar";
    bar.innerHTML = `<a href="../">← Deal Hunter</a> · cloud snapshot, updated <b id="snap-ago"></b> · refreshes automatically · read-only`;
    bar.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:9999;padding:5px 12px;font:12px system-ui,sans-serif;" +
      "background:rgba(10,14,20,.92);color:#9fb0c4;border-top:1px solid #263142;text-align:center";
    bar.querySelector("a").style.color = "#7fb2ff";
    document.body.appendChild(bar);
    const tick = () => (document.getElementById("snap-ago").textContent = S.built_at ? ago(S.built_at) : "—");
    tick();
    setInterval(tick, 30000);
  });
})();
