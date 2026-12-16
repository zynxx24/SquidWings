/* The AI trading page: the price feed, the chart, and the one button. It sends no order itself: Start and Stop are all it can change,
   and the server decides on every closed bar. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, h } = T;
  const { aggregate, TIMEFRAME_SECONDS } = window.TradeChart;
  const THEME_KEY = "theme";
  const THEME_LABELS = { system: "Sistem", light: "Terang", dark: "Gelap" };
  const VIEW_KEY = "trade-view";
  const CHAT_PORT = 8080;
  const MT4_BARS = 6000, OTHER_BARS = 1000, SLOW_BARS = 400, NEW_BARS = 24, SYMBOLS_MAX = 300;
  const SLOW = ["D1", "W1"];             // the terminal's M5 bars reach only weeks back: the server builds these from every day it knows
  const STATUS_MS = 5000, TICK_MS = 1000, BARS_MS = 30000;

  const S = { account: null, bridge: null, ai: null, spec: null, raw: [], rawKey: "", price: null, symbols: "" };
  const stored = (store, key) => { try { return store.getItem(key); } catch { return null; } };

  const chart = new window.TradeChart($("chart"), {
    hover: (b) => {
      $("ohlc").textContent = b ? `O ${px(b.o)}  H ${px(b.h)}  L ${px(b.l)}  C ${px(b.c)}` : "";
    },
    view: (following) => { $("z-latest").hidden = following; },
  });
  const px = (v) => T.fixed(v, S.spec ? S.spec.digits : 2);

  // ---------------------------------------------------------------- the account and the EA
  async function loadAccount() {
    [S.account, S.bridge] = await Promise.all([T.api("/api/mt5/status"), T.api("/api/quant/bridge")]);
    const a = S.account, pill = $("account");
    pill.textContent = !a.connected ? "Belum tersambung" : a.live ? "Akun sungguhan" : a.backend === "sim" ? "Simulasi" : "Akun demo";
    pill.className = `pill ${!a.connected ? "" : a.live ? "live" : "demo"}`;
    $("connect").hidden = a.connected;
    if (!a.connected) { drawConnect(); return; }
    await loadSymbols();
  }

  function feedNote() {
    const a = S.account, b = S.bridge;
    if (!a || !a.connected) return "";
    if (a.view_only) return `Hanya melihat: ${a.view_only}`;
    if (a.backend !== "mt4") return "";
    if (!b.ea_online) return "EA MT4 berhenti mengirim data. Buka MetaTrader 4 dan pastikan EA Mt4Bridge aktif di chart.";
    if (b.ea_outdated) return "EA di MT4 versi lama. Compile ulang Mt4Bridge.mq4 lalu pasang lagi.";
    return b.data.market_closed ? `Pasar tutup. Bar terakhir ${b.data.last_bar || "-"} waktu broker.` : "";
  }

  /* Shown over the empty chart only while no account is connected. */
  function drawConnect() {
    const b = S.bridge;
    const steps = h("ol", { hidden: true });
    T.redraw("connect", [b.paired, b.ea_online, S.account.held], () => {
      const go = h("button", { type: "button", class: "btn primary" }, b.ea_online ? "Sambungkan MT4" : "Unduh preset EA");
      go.onclick = () => act(go, b.ea_online ? connectMt4 : () => downloadPreset(steps));
      return [h("h2", null, "Belum ada data harga"),
        h("p", null, b.ea_online ? "EA MT4 sedang mengirim data, tetapi koneksinya diputus dari sini."
          : "Data datang dari MetaTrader 4 lewat EA Mt4Bridge. Buka MT4 dengan EA terpasang dan halaman ini tersambung sendiri."),
        go, steps];
    });
  }

  const connectMt4 = () => T.api("/api/mt5/connect", { method: "POST", body: { backend: "mt4" } }).then(loadAccount);

  async function downloadPreset(steps) {
    const r = await T.api("/api/quant/bridge/pair", { method: "POST" });
    const url = URL.createObjectURL(new Blob([r.preset], { type: "text/plain" }));
    h("a", { href: url, download: r.preset_name }).click();
    URL.revokeObjectURL(url);
    steps.replaceChildren(...r.steps.map((s) => h("li", null, s)));
    steps.hidden = false;
  }

  /* Run a button's action: no second press while it runs, and a failure is said on the page. */
  async function act(button, run) {
    button.disabled = true;
    try { T.say(""); await run(); } catch (e) { T.say(e.message); }
    button.disabled = false;
  }

  // ---------------------------------------------------------------- symbol and bars
  async function loadSymbols() {
    const found = (await T.api("/api/mt5/symbols?q=")).symbols.slice(0, SYMBOLS_MAX);
    const used = (S.ai && S.ai.symbol) || "";
    if (used && !found.includes(used)) found.unshift(used);
    if (S.symbols === found.join()) return;
    S.symbols = found.join();
    const before = $("symbol").value;
    $("symbol").replaceChildren(...found.map((s) => h("option", { value: s }, s)));
    $("symbol").value = used || (found.includes(before) && before) || found.find((s) => s.startsWith("XAUUSD")) || found[0] || "";
    drawButton();
    await pickSymbol();
  }

  async function pickSymbol() {
    S.spec = null; S.price = null;
    chart.price = null;
    if (!$("symbol").value) return;
    await tick();
    await loadBars();
  }

  /* All bars once, then only the newest ones laid over them: the page stays light on a phone's connection. */
  async function loadBars() {
    const symbol = $("symbol").value;
    if (!symbol || !S.account || !S.account.connected) return;
    const slow = SLOW.includes(T.view), mt4 = S.account.backend === "mt4" && !slow;
    // the bridge streams M5 and the higher timeframes are built from it; no terminal serves 45 minutes
    const tf = mt4 ? "M5" : T.view === "M45" ? "M15" : T.view, view = T.view;
    const key = `${symbol}/${tf}`, again = key === S.rawKey;
    const count = again ? NEW_BARS : mt4 ? MT4_BARS : slow ? SLOW_BARS : OTHER_BARS;
    const { bars } = await T.api(`${slow ? "/api/quant/bars" : "/api/mt5/rates"}?symbol=${encodeURIComponent(symbol)}&tf=${tf}&count=${count}`);
    if (symbol !== $("symbol").value || (view !== T.view && (slow || SLOW.includes(T.view) || !mt4))) return;
    const gap = again && bars.length && S.raw.length && bars[0].t > S.raw[S.raw.length - 1].t;
    if (gap) { S.rawKey = ""; await loadBars(); return; }        // away longer than the overlap: read them all again
    S.raw = again && bars.length ? [...S.raw.filter((b) => b.t < bars[0].t), ...bars] : bars;
    S.rawKey = key;
    drawBars(again);
  }

  function drawBars(keepView) {
    const shown = S.rawKey.endsWith(`/${T.view}`) ? S.raw.map((b) => ({ ...b })) : aggregate(S.raw, TIMEFRAME_SECONDS[T.view]);
    chart.setBars(shown, keepView);
    $("chart").setAttribute("aria-label", `Grafik harga ${$("symbol").value} ${T.view}, ${shown.length} bar`);
    drawTrades();
  }

  async function tick() {
    const symbol = $("symbol").value;
    if (!symbol || !S.account || !S.account.connected) return;
    const r = await T.api(`/api/mt5/symbol?symbol=${encodeURIComponent(symbol)}`);
    if (symbol !== $("symbol").value) return;
    if (!S.spec || S.spec.digits !== r.spec.digits) chart.setDigits(r.spec.digits);
    S.spec = r.spec;
    const up = S.price === null ? "" : r.tick.bid > S.price ? "good" : r.tick.bid < S.price ? "bad" : $("price").className;
    S.price = r.tick.bid;
    $("price").textContent = px(S.price);
    $("price").className = up;
    if (!SLOW.includes(T.view)) {                      // a daily bar cannot tell the price of 24 hours ago
      const last = S.raw[S.raw.length - 1];
      const before = last && S.raw.find((b) => b.t >= last.t - 86400);
      const change = before && before.o ? ((S.price - before.o) / before.o) * 100 : null;
      $("change").textContent = change === null ? "" : `${change >= 0 ? "+" : ""}${change.toFixed(2)}%`;
      $("change").className = T.tone(change || 0);
    }
    document.title = `${px(S.price)} ${symbol}`;
    if (S.raw.length) chart.applyTick(S.price, r.tick.time, TIMEFRAME_SECONDS[T.view]);
  }

  /* The test trades of this symbol on the timeframe shown: the open one with its stop and target, and the ended ones from entry to exit. */
  function drawTrades() {
    const ai = S.ai, shown = ai && ai.symbol === $("symbol").value;
    const frame = shown ? T.frameOf(ai) : null, open = frame ? frame.open : null;
    const marker = (t) => ({ side: t.side, entry: t.entry, opened: t.opened_bar, exit: t.exit, closed: t.exit_bar, win: t.r > 0,
      label: `${T.SIDE[t.side]} ${T.missing(t.r_now) ? "" : T.inR(t.r_now)}`.trim() });
    chart.setMarkers(frame ? [...ai.trades.filter((t) => t.timeframe === T.view), ...(open ? [open] : [])].map(marker) : []);
    chart.setLines(open ? [{ price: open.sl, color: "sell", dash: [4, 4], label: `SL ${px(open.sl)}` },
      { price: open.tp, color: "buy", dash: [4, 4], label: `TP ${px(open.tp)}` }] : []);
  }

  // ---------------------------------------------------------------- the run
  async function loadAi(answer) {
    S.ai = answer || await T.api("/api/quant/ai/status");
    chart.setClockOffset(S.ai.clock_offset);
    drawAi();
  }

  function drawAi() {
    drawButton();
    T.drawCouncil(S.ai);             // first: it brings the seats' names
    T.drawNow(S.ai, feedNote());
    T.drawResults(S.ai);
    T.drawRust(S.ai);
    if (S.raw.length) drawTrades();
  }

  function drawButton() {
    const running = !!(S.ai && S.ai.config.running);
    const ready = !!(S.ai && S.account && (running || (S.account.connected && $("symbol").value)));
    $("run").textContent = running ? "Stop" : "Start";
    $("run").classList.toggle("stop", running);
    $("run").disabled = !ready;
    $("symbol").disabled = running || !$("symbol").value;
  }

  $("run").onclick = () => act($("run"), async () => {
    const running = S.ai.config.running;
    await loadAi(await T.api(`/api/quant/ai/${running ? "stop" : "start"}`,
      { method: "POST", body: running ? undefined : { symbol: $("symbol").value } }));
  }).then(drawButton);

  // ---------------------------------------------------------------- controls
  // The same setting and order as the chat page, so the two always match.
  function setTheme(theme) {
    if (theme === "system") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.dataset.theme = theme;
    localStorage.setItem(THEME_KEY, theme);
    $("themebtn").textContent = THEME_LABELS[theme];
    $("themebtn").setAttribute("aria-label", `Tema: ${THEME_LABELS[theme].toLowerCase()}. Ganti tema.`);
    chart.readTheme();
  }
  $("themebtn").onclick = () => {
    const names = Object.keys(THEME_LABELS);
    setTheme(names[(names.indexOf(localStorage.getItem(THEME_KEY) || "system") + 1) % names.length]);
  };
  // Inside the chat page, the chat page's theme switch drives this one.
  window.addEventListener("sq-theme", (e) => { if (THEME_LABELS[e.detail]) setTheme(e.detail); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => chart.readTheme());

  function setView(view, draw) {
    T.view = view;
    localStorage.setItem(VIEW_KEY, view);
    document.querySelectorAll("#views button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
    if (!draw) return;
    if (S.ai) drawAi();
    if (S.rawKey.endsWith("/M5") && !SLOW.includes(view)) drawBars(false); else loadBars().catch((e) => T.say(e.message));
  }
  T.pickView = (view) => setView(view, true);
  document.querySelectorAll("#views button").forEach((b) => { b.onclick = () => setView(b.dataset.view, true); });
  $("symbol").onchange = () => pickSymbol().catch((e) => T.say(e.message));
  $("z-in").onclick = () => chart.zoom(1.25);
  $("z-out").onclick = () => chart.zoom(0.8);
  $("z-latest").onclick = () => chart.resetView();
  $("z-ema").onclick = () => $("z-ema").setAttribute("aria-pressed", String(chart.toggleEma()));
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]") || ["INPUT", "SELECT"].includes(document.activeElement.tagName)) return;
    const keys = { "+": () => chart.zoom(1.25), "=": () => chart.zoom(1.25), "-": () => chart.zoom(0.8), 0: () => chart.resetView(),
      ArrowLeft: () => chart.pan(-10), ArrowRight: () => chart.pan(10) };
    if (keys[e.key]) keys[e.key]();
  });

  // ---------------------------------------------------------------- polling: one request of a kind at a time, none while hidden
  function every(ms, run) {
    let busy = false;
    const go = async () => {
      if (busy || document.hidden) return;
      busy = true;
      try { await run(); } catch (e) { offline(e); }
      busy = false;
    };
    setInterval(go, ms);
    document.addEventListener("visibilitychange", go);
  }
  function offline(e) { $("account").textContent = "Tidak terhubung"; $("account").className = "pill live"; $("account").title = e.message; }

  // This server runs apart from the chat. Its address is the same host on the chat's port.
  if (!location.port) $("to-chat").href = `http://${location.hostname}:${CHAT_PORT}/`;
  setTheme(THEME_LABELS[stored(localStorage, THEME_KEY)] ? stored(localStorage, THEME_KEY) : "system");
  const views = [...document.querySelectorAll("#views button")].map((b) => b.dataset.view);
  setView(views.includes(stored(localStorage, VIEW_KEY)) ? stored(localStorage, VIEW_KEY) : "H1", false);
  loadAi().then(loadAccount).then(() => loadAi()).catch((e) => { offline(e); T.say(e.message); });
  every(STATUS_MS, async () => { await loadAccount(); await loadAi(); });
  every(TICK_MS, tick);
  every(BARS_MS, loadBars);
})();
