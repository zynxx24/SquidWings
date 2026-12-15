/* Dewan 12 analis: twelve LLM seats vote on every closed bar, each from its own part of the evidence.

   The card holds the switch (one symbol on one timeframe, a round on each closed bar), the last round with the net vote
   and every seat's vote, weight and record, the council's simulated record beside chance, the 10/3 gate that real orders
   wait for, and the model calls spent today. Text from the server reaches the page only through h(), as text. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, S, h } = T;
  const SIDE = { buy: "BELI", sell: "JUAL", none: "TUNGGU" };
  const num = (v, d = 2) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "-" : (Number(v) + 0).toFixed(d));   // + 0: never "-0.00"
  const signed = (v, d = 2) => (v === null || v === undefined ? "-" : `${v > 0 ? "+" : ""}${(Number(v) + 0).toFixed(d)}`);
  const when = (t) => (t ? new Date(t * 1000).toLocaleString("id-ID", { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "-");
  const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
  const stat = (label, value, cls) => h("span", { class: `anstat ${cls || ""}` }, h("small", null, label), h("b", null, String(value ?? "-")));
  const level = (label, value, cls) => h("div", { class: `anlevel ${cls || ""}` }, h("small", null, label), h("b", null, value));
  let timer = 0;
  let view = null;

  try { const v = localStorage.getItem("trade:council-tf"); if (v) $("council-tf").value = v; } catch { /* default H1 */ }

  // Polls briskly while a round sits, every half minute while the card is open and in view, slowly while folded.
  const isOpen = () => $("council-pane").open && !$("council-pane").closest("[hidden]");
  const later = (ms) => { clearTimeout(timer); timer = setTimeout(load, ms); };

  async function load() {
    clearTimeout(timer);
    if (S.symbol && !document.hidden) {
      try { show(await T.api(`/api/quant/council?symbol=${encodeURIComponent(S.symbol)}&timeframe=${$("council-tf").value}`)); }
      catch (e) { $("council-note").textContent = e.message; }
    }
    later(view && view.sitting ? 4000 : isOpen() ? 30000 : 120000);
  }

  async function save(body) {
    try {
      await T.api("/api/quant/council/config", { method: "POST", body });
      $("council-note").textContent = "";
    } catch (e) { T.setBanner(e.message); }
    load();
  }

  async function run() {
    if (!S.symbol) return;
    $("council-run").disabled = true;
    $("council-note").textContent = "Dewan bersidang: 12 panggilan model, biasanya kurang dari satu menit.";
    try {
      await T.api("/api/quant/council/run", { method: "POST", body: { symbol: S.symbol, timeframe: $("council-tf").value } });
      later(3000);
    } catch (e) { $("council-note").textContent = e.message; $("council-run").disabled = false; }
  }

  function netBar(net, threshold) {
    const v = Math.max(-1, Math.min(1, Number(net) || 0));
    const w = Math.abs(v) * 50;
    return h("div", { class: "pushbar councilnet", role: "img", "aria-label": `suara bersih ${signed(net)}, ambang plus minus ${num(threshold)}` },
      h("i", { class: v >= 0 ? "up" : "down", style: `width:${w}%;${v >= 0 ? "left:50%" : `left:${50 - w}%`}` }),
      h("b", { class: "tick", style: `left:${50 - threshold * 50}%` }), h("b", { class: "tick", style: `left:${50 + threshold * 50}%` }));
  }

  function outcome(last) {
    if (!last.scored) return "berjalan";
    return last.council_r === null || last.council_r === undefined ? "tidak transaksi" : `${signed(last.council_r)} R`;
  }

  function showCard(r) {
    const last = r.last;
    const card = $("council-card");
    card.hidden = !last;
    if (!last) return;
    const side = last.decision;
    const counts = last.counts || {};
    const pick = (last.virtual || {})[side];
    const d = last.digits ?? T.digits();
    card.className = `ancard ${side === "buy" || side === "sell" ? side : ""}`;
    card.replaceChildren(
      h("div", { class: "anhead" }, h("span", { class: `anside ${side}` }, SIDE[side] || side), h("b", null, `suara bersih ${signed(last.net)}`),
        h("span", { class: "hint" }, `Ditanya ${when(last.asked_at)} · ${last.answered} dari 12 kursi menjawab (${counts.buy || 0} beli, ` +
          `${counts.sell || 0} jual, ${counts.none || 0} tunggu) · ambang ${num(r.threshold)} · ${last.calls} panggilan` +
          `${last.cost_usd ? `, $${num(last.cost_usd, 4)}` : ""}${last.model ? ` · ${last.model}` : ""}`)),
      netBar(last.net, r.threshold),
      pick ? h("div", { class: "anlevels" }, level("Entry", T.fmtPx(pick.entry, d)), level("SL", T.fmtPx(pick.stop, d), "sell"),
        level("TP", T.fmtPx(pick.target, d), "buy"), level("Hasil simulasi", outcome(last), tone(last.council_r)))
        : h("p", { class: "anwhy" }, last.why || ""));
  }

  function showSeats(r) {
    const last = r.last;
    const votes = new Map(((last && last.votes) || []).map((v) => [v.seat, v]));
    const records = new Map((((r.record || {}).seats) || []).map((s) => [s.key, s]));
    $("council-seats").replaceChildren(...(r.seats || []).map((seat) => {
      const v = votes.get(seat.key) || {};
      const s = records.get(seat.key) || {};
      const side = v.side || "";
      const weight = Number((r.weights || {})[seat.key] ?? 1);
      const said = !side ? "diam" : side === "none" ? SIDE.none
        : `${SIDE[side]}${v.confidence === null || v.confidence === undefined ? "" : ` ${Math.round(v.confidence * 100)}%`}`;
      return h("article", { class: `seat ${side === "buy" || side === "sell" ? side : side === "none" ? "wait" : "silent"}` },
        h("header", null, h("b", null, seat.label), h("span", { class: "vote" }, said)),
        h("small", null, `bobot ${num(weight)} · ${s.trades ? `${s.trades} transaksi, ${s.wins} untung, ${signed(s.avg_r)} R` : "belum ada transaksi"}`),
        h("div", { class: "wbar", title: `bobot ${num(weight)}, rata-rata semua kursi 1` }, h("i", { style: `width:${Math.min(100, weight * 50)}%` })),
        h("p", null, v.why || v.error || (last ? "" : "Belum ada ronde.")));
    }));
  }

  function showRecord(r) {
    const rec = r.record || {};
    const c = rec.council || {};
    const gate = rec.gate || {};
    const box = $("council-record");
    box.hidden = !rec.rounds;
    box.replaceChildren(
      stat("Transaksi simulasi", `${c.trades || 0} · ${c.wins || 0} untung`),
      stat("Rata-rata", c.avg_r === null || c.avg_r === undefined ? "-" : `${signed(c.avg_r)} R`, tone(c.avg_r)),
      stat("Gerbang 10/3", gate.passed ? "lolos" : "belum", gate.passed ? "pos" : ""),
      stat("10 terakhir", gate.trades ? `${gate.losses_last} rugi, batas ${gate.max_losses}` : "-", gate.trades >= gate.needed && !gate.passed ? "neg" : ""),
      stat("Ronde selesai", `${rec.scored || 0} dari ${rec.rounds || 0}`),
      stat("Panggilan hari ini", `${r.calls_today} / ${r.max_calls_day}`));
    const same = rec.baseline_same || {};
    const note = $("council-baseline");
    note.hidden = !rec.rounds;
    note.textContent = (same.rounds ? `Pembanding di ${same.rounds} ronde yang sama, per transaksi: arah acak ${signed(same.coin)} R, ` +
      `selalu beli ${signed(same.always_buy)} R, selalu jual ${signed(same.always_sell)} R` +
      `${c.t_stat === null || c.t_stat === undefined ? "" : `. Uji t dewan ${num(c.t_stat)}`}. ` : "") + `Gerbang: ${gate.why || "-"}.`;
  }

  function showRounds(r) {
    const cell = (v) => (v === null || v === undefined ? "..." : signed(v));
    $("council-rounds").replaceChildren(h("table", { class: "simrank" },
      h("thead", null, h("tr", null, ["Ditanya", "Putusan", "Suara", "Beli / jual", "Dewan"].map((t, i) => h("th", { class: i > 1 ? "num" : null }, t)))),
      h("tbody", null, (r.rounds || []).map((x) => h("tr", { title: x.why || "" },
        h("td", null, when(x.asked_at)),
        h("td", { class: x.decision === "buy" ? "pos" : x.decision === "sell" ? "neg" : "" }, SIDE[x.decision] || x.decision),
        h("td", { class: "num" }, signed(x.net)),
        h("td", { class: "num" }, `${cell(x.buy_r)} / ${cell(x.sell_r)}`),
        h("td", { class: `num ${tone(x.council_r)}` }, x.council_r === null || x.council_r === undefined ? (x.scored ? "-" : "berjalan") : signed(x.council_r)))))));
  }

  function show(r) {
    view = r;
    const cfg = r.config || {};
    if (cfg.enabled && cfg.symbol === S.symbol && cfg.timeframe !== $("council-tf").value) {   // the card follows what is watched
      $("council-tf").value = cfg.timeframe;
      later(0);
      return;
    }
    const gate = (r.record || {}).gate || {};
    const pill = $("council-pill");
    pill.textContent = r.sitting ? "bersidang" : r.watching ? `${gate.passed ? "lolos 10/3" : "jalan"} · ${r.timeframe}`
      : cfg.enabled ? `jalan · ${cfg.symbol} ${cfg.timeframe}` : "mati";
    pill.className = "pill " + (r.sitting || cfg.enabled ? "demo" : "off");
    $("council-on").checked = !!r.watching;
    if (document.activeElement !== $("council-max")) $("council-max").value = r.max_calls_day;
    $("council-run").disabled = !S.symbol || !!r.sitting;
    const loop = r.loop || {};
    $("council-note").textContent = r.sitting ? "Dewan bersidang..." : loop.error ? `Terakhir (${when(loop.at)}): ${loop.error}`
      : r.watching && loop.note ? `${loop.note} (${when(loop.at)})` : "";
    showCard(r);
    showSeats(r);
    showRecord(r);
    showRounds(r);
  }

  $("council-on").addEventListener("change", () => {
    if (!S.symbol) { $("council-on").checked = false; T.setBanner("Pilih simbol dulu."); return; }
    save({ enabled: $("council-on").checked, symbol: S.symbol, timeframe: $("council-tf").value });
  });
  $("council-tf").addEventListener("change", () => {
    try { localStorage.setItem("trade:council-tf", $("council-tf").value); } catch { /* not remembered */ }
    if (view && view.watching) save({ enabled: true, symbol: S.symbol, timeframe: $("council-tf").value });
    else load();
  });
  $("council-max").addEventListener("change", () => {
    const n = Math.round(Number($("council-max").value));
    if (!Number.isFinite(n) || n < 12 || n > 2000) { $("council-note").textContent = "Panggilan per hari: 12 sampai 2000."; return; }
    save({ max_calls_day: n });
  });
  $("council-run").onclick = run;
  $("council-pane").addEventListener("toggle", () => { if (isOpen()) load(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  T.councilSymbolChanged = () => { view = null; $("council-run").disabled = !S.symbol; load(); };
  load();
})();
