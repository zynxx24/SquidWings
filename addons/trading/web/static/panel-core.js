/* Shared helpers for the AI trading page: DOM building, formatting, the API call and the token.
   Text from the server only reaches the page through h(), which sets it as text, never as HTML. */
(() => {
  "use strict";

  const T = (window.TradePanel = {});
  const TOKEN_KEY = "mt5-trade-token";
  const LOCALE = "id-ID";
  const $ = (id) => document.getElementById(id);

  T.$ = $;
  T.SIDE = { buy: "Beli", sell: "Jual", none: "Tunggu" };
  T.CAUSE = { tren: "Tren", momentum: "Momentum", level: "Level harga", berita: "Berita", makro: "Makro", waktu: "Waktu", jarak: "Jarak SL/TP",
    kebetulan: "Kebetulan", "luar lensa": "Di luar lensanya" };
  T.END = { sl: "kena SL", tp: "kena TP", time: "habis waktu" };

  T.h = (tag, attrs, ...children) => {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") el.className = value;
      else el.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : String(child));
    }
    return el;
  };

  const missing = (v) => v === null || v === undefined || Number.isNaN(Number(v));
  T.missing = missing;
  T.fixed = (v, digits = 2) => (missing(v) ? "-" : (Number(v) + 0).toFixed(digits));
  T.inR = (v) => (missing(v) ? "-" : `${v > 0 ? "+" : ""}${T.fixed(v)} R`);
  T.sentence = (text) => (text ? text[0].toUpperCase() + text.slice(1).replace(/\.?$/, ".") : "");
  T.percent = (v) => (missing(v) ? "-" : `${Math.round(v * 100)}%`);
  T.tone = (v) => (v > 0 ? "good" : v < 0 ? "bad" : "");
  T.when = (t) => (t ? new Date(t * 1000).toLocaleString(LOCALE, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "-");

  /* Redraw a part only when its data changed, so a poll never closes a menu or restarts an animation. A button that had the focus
     gives it to the one drawn in its place. */
  const drawn = new Map();
  T.redraw = (id, data, build) => {
    const key = JSON.stringify(data);
    if (drawn.get(id) === key) return;
    drawn.set(id, key);
    const part = $(id), at = [...part.querySelectorAll("button")].indexOf(document.activeElement);
    part.replaceChildren(...[build()].flat(Infinity).filter(Boolean));
    const again = at >= 0 && part.querySelectorAll("button")[at];
    if (again) again.focus({ preventScroll: true });
  };

  T.say = (text) => {
    $("banner").textContent = text || "";
    $("banner").hidden = !text;
  };

  // ---------------------------------------------------------------- the API
  const token = () => sessionStorage.getItem(TOKEN_KEY) || "";

  /* A guarded action was refused: ask for the token, and say why in the server's own words. */
  function askToken(why) {
    $("token-why").textContent = why;
    if (!$("tokenbox").open) $("tokenbox").showModal();
    $("token").focus();
  }
  $("token-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sessionStorage.setItem(TOKEN_KEY, $("token").value.trim());
    $("token").value = "";
    $("tokenbox").close();
    T.say("Token tersimpan untuk tab ini. Ulangi tombol yang tadi.");
  });
  $("token-cancel").onclick = () => $("tokenbox").close();

  T.api = async (path, opts = {}) => {
    const headers = { "Content-Type": "application/json" };
    if (token()) headers["X-MT5-Token"] = token();
    let res;
    try {
      res = await fetch(path, { method: opts.method || "GET", headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
    } catch {
      throw new Error("Server trading tidak bisa dijangkau.");
    }
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      const why = data && data.detail;
      if (res.status === 401 && typeof why === "string") askToken(why);
      throw new Error(typeof why === "string" ? why : `Server menjawab error ${res.status}.`);
    }
    return data;
  };

  /* The page comes from disk on every load, the server's Python is what it was when it started: say so when they differ. */
  async function checkServer() {
    const el = $("server-stale");
    try {
      const r = await T.api("/api/quant/server");
      el.textContent = r.stale ? `Kode berubah sejak server trading jalan (${r.changed.slice(0, 3).join(", ")}). Restart servernya supaya perubahan itu aktif.` : "";
    } catch { return; }            // unreachable: the status line already says so
    el.hidden = !el.textContent;
  }
  checkServer();
  setInterval(() => { if (!document.hidden) checkServer(); }, 60000);
})();
