/* The training lab on the trading page: the ensemble's weighted vote, the background trainer with the training procedure,
   and the LLM's reading of the user's own trades. Text from the server reaches the page only through h(), as text. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, S, h } = T;
  const pct = (v) => (v === null || v === undefined ? "-" : `${Math.round(v * 100)}%`);
  const num = (v, d = 2) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "-" : (Number(v) + 0).toFixed(d));   // + 0: never "-0.00"
  const signed = (v, d = 2) => (v === null || v === undefined ? "-" : `${v > 0 ? "+" : ""}${(Number(v) + 0).toFixed(d)}`);
  const ago = (t) => {
    if (!t) return "belum pernah";
    const s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? "baru saja" : s < 5400 ? `${Math.round(s / 60)} menit lalu` : s < 172800 ? `${Math.round(s / 3600)} jam lalu` : `${Math.round(s / 86400)} hari lalu`;
  };
  const day = (t) => (t ? new Date(t * 1000).toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "2-digit" }) : "-");
  const stateClass = (ok) => (ok ? "pos" : "neg");
  const timers = {};

  const later = (key, fn, ms) => { clearTimeout(timers[key]); timers[key] = setTimeout(fn, ms); };
  // A pane in a tab that is out of sight counts as folded: switching to its tab loads it at once (panel-tabs.js).
  const isOpen = (id) => $(id).open && !$(id).closest("[hidden]");
  // A pane polls briskly while it is open and in view, slowly while it is folded or its tab is out of sight, and not at all while the browser tab is hidden.
  const wait = (id, openMs, foldedMs) => (isOpen(id) ? openMs : foldedMs);
  const pushBar = (value) => {
    const w = Math.min(50, Math.abs(value) * 50);
    return h("div", { class: "pushbar" }, h("i", { class: value >= 0 ? "up" : "down", style: `width:${w}%;${value >= 0 ? "left:50%" : `left:${50 - w}%`}` }));
  };
  const table = (head, rows) => h("table", { class: "simrank wrap" },
    h("thead", null, h("tr", null, head.map((t, i) => h("th", { class: i ? "num" : null }, t)))),
    h("tbody", null, rows.map((row) => h("tr", null, row.map((c, i) => (c instanceof Node ? c : h("td", { class: i ? "num" : null }, c)))))));

  // ------------------------------------------------------------------ the Rust learner
  const SVG = "http://www.w3.org/2000/svg";
  // Its tables have five or six columns in a pane that can be 316 px wide: the label column keeps a width and the box scrolls instead of squeezing it.
  const rustTable = (head, rows) => h("div", { class: "rusttab" }, table(head, rows));
  const rustQuery = () => `symbol=${encodeURIComponent(S.symbol)}&timeframe=${$("rust-tf").value}`;
  const yesNo = (ok) => h("td", { class: `num ${ok ? "" : "neg"}` }, ok ? "ya" : "tidak");

  async function loadRust() {
    clearTimeout(timers.rust);
    if (!S.symbol) return;
    let next = wait("rust-pane", 30000, 180000);
    if (!document.hidden) {
      try {
        const r = await T.api(`/api/quant/rust?${rustQuery()}`);
        showRust(r);
        if (r.running || (r.view && r.view.pending)) next = 4000;
      } catch (e) { $("rust-note").textContent = e.message; }
    }
    $("rust-train").disabled = $("rust-search").disabled = !S.symbol;
    later("rust", loadRust, next);
  }

  // The running total of the exam in R, on a zero line: a line that ends below zero is a model that lost.
  function curve(points) {
    const w = 320, ht = 72, pad = 4;
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", `0 0 ${w} ${ht}`);
    svg.setAttribute("class", "rustcurve");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Kurva total untung ujian dalam R");
    if (points.length < 2) return svg;
    const xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(0, ...ys), y1 = Math.max(0, ...ys);
    const sx = (t) => pad + ((t - x0) / (x1 - x0 || 1)) * (w - 2 * pad);
    const sy = (v) => ht - pad - ((v - y0) / (y1 - y0 || 1)) * (ht - 2 * pad);
    const zero = document.createElementNS(SVG, "line");
    zero.setAttribute("class", "rczero");
    [["x1", pad], ["x2", w - pad], ["y1", sy(0)], ["y2", sy(0)]].forEach(([k, v]) => zero.setAttribute(k, v.toFixed(1)));
    const line = document.createElementNS(SVG, "polyline");
    line.setAttribute("class", ys[ys.length - 1] >= 0 ? "rcup" : "rcdown");
    line.setAttribute("points", points.map((p) => `${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(" "));
    svg.append(zero, line);
    return svg;
  }

  function statCards(s, usd) {
    const stat = (label, value, cls) => h("span", { class: `anstat ${cls || ""}` }, h("small", null, label), h("b", null, String(value)));
    return h("div", { class: "anstats" },
      stat("Transaksi", s.trades), stat("Total", `${signed(s.sum_r, 1)} R`, s.sum_r > 0 ? "pos" : s.sum_r < 0 ? "neg" : ""),
      stat("Uang", `${signed(s.sum_usd, 0)} USD`, s.sum_usd > 0 ? "pos" : s.sum_usd < 0 ? "neg" : ""),
      stat("Rata-rata", `${signed(s.avg_r, 3)} R`), stat("Menang", pct(s.win_rate)), stat("Faktor laba", num(s.profit_factor)),
      stat("t", num(s.t_stat, 1)), stat("Turun terdalam", `${num(s.max_drawdown_r, 1)} R`), stat("Dengan biaya +0.05 ATR", `${signed(s.stress_sum_r, 1)} R`, s.stress_sum_r > 0 ? "pos" : "neg"));
  }

  function showRust(r) {
    const model = r.model;
    const pill = $("rust-pill");
    pill.textContent = r.running ? "melatih..." : !model ? "belum dilatih" : r.trusted ? "lulus ujian" : "belum lulus";
    pill.className = "pill " + (r.running ? "sim" : !model ? "off" : r.trusted ? "demo" : "sim");
    const last = r.last_try || {};
    $("rust-note").textContent = r.running ? `melatih (${r.running.mode})...` : last.at ? `dicoba ${ago(last.at)}: ${last.note || (last.ok ? "selesai" : "gagal")}` : "";
    showRustAlways(r);
    const card = $("rust-card");
    card.hidden = false;
    if (!model) {
      card.className = "ancard";
      card.replaceChildren(h("p", { class: last.ok === false ? "note-warn" : "hint" },
        last.note || "Belum ada model. Pelatih otomatis memulainya sendiri begitu ada cukup baris dengan hasil, atau tekan Latih sekarang."));
      ["rust-exam", "rust-folds", "rust-forward", "rust-board", "rust-features"].forEach((id) => $(id).replaceChildren());
      return;
    }
    const rep = r.report || {};
    const exam = rep.exam || {};
    const es = exam.stats || {};
    const v = r.view || {};
    const best = v.best;
    card.className = "ancard " + (v.take ? (best.side === "buy" ? "buy" : "sell") : "");
    card.replaceChildren(
      h("p", { class: r.trusted ? "hint" : "note-warn" }, (r.trusted ? "Lulus ujian: " : "Belum lulus ujian: ") + (r.why || "-")),
      es.trades !== undefined ? statCards(es) : "",
      ratioBox(rep, es, model),
      exam.curve ? curve(exam.curve) : "",
      exam.from ? h("p", { class: "hint" }, `Ujian ${exam.from} sampai ${exam.to}, ${exam.rows} baris yang tidak pernah dipakai memilih. Uang dihitung pada ${r.lots} lot.`) : "",
      v.ok && best ? h("p", { class: v.take ? "" : "hint" },
        `Sekarang (bar ${v.decided_at ? new Date(v.decided_at * 1000).toLocaleString("id-ID", { hour12: false }) : "-"}): ${best.name}, edge ${signed(best.edge_atr)} ATR, batas ${num(v.threshold_atr)} ATR. ` +
        (v.take ? "Masuk." : v.take_if_trusted && !v.trusted ? "Lewat batas, tetapi model belum lulus ujian, jadi tidak masuk." : v.trade ? "Menahan diri." : "Tidak masuk: tidak ada batas yang untung di data validasi."))
        : h("p", { class: v.failed ? "note-warn" : "hint" }, v.reason || ""),
      h("p", { class: "hint" }, `Model dari ${model.rows} baris (${model.first} sampai ${model.last}), dilatih ${ago(model.trained_at)}, pencarian penuh ${ago(model.searched_at)}.`));
    showRustExam(rep, es);
    showRustFolds(rep);
    showRustForward(r);
    showRustBoard(rep);
    showRustFeatures(rep);
  }

  // The search that never stops: whether it is on, what its rounds found, and how much more an exam must prove now that many settings were tried.
  function showRustAlways(r) {
    const a = r.always || {}, e = r.explore || {}, rules = r.rules || {};
    const toggle = $("rust-always-toggle");
    if (!r.always) {     // a server that started before this feature existed: say so instead of showing a switch that does nothing
      toggle.disabled = true;
      toggle.dataset.on = "0";
      $("rust-always").replaceChildren(h("p", { class: "hint" }, "Server trading ini belum memuat belajar terus. Mulai ulang servernya supaya putaran otomatis jalan."));
      return;
    }
    toggle.textContent = a.on ? "Jeda belajar terus" : "Lanjutkan belajar terus";
    toggle.disabled = !S.symbol || !!a.env_off;
    toggle.dataset.on = a.on ? "1" : "0";
    const next = !e.next_at ? "" : e.next_at * 1000 <= Date.now() ? " Putaran berikutnya segera, begitu mesin tenang."
      : ` Putaran berikutnya sekitar ${new Date(e.next_at * 1000).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit", hour12: false })}.`;
    const off = a.env_off ? "Mati lewat TRADING_RUST_ALWAYS=off." : "Dijeda dari panel ini.";
    const outcome = (x) => (x.stayed ? "setelan tetap" : x.kept ? "model lama dipertahankan" : x.trusted ? "diganti, lulus ujian" : "diganti, belum lulus");
    const exam = (x) => (x.trades ? `${x.trades} trade, menang ${pct(x.win_rate)}, ${signed(x.sum_r, 1)} R` : "tanpa transaksi");
    $("rust-always").replaceChildren(
      h("p", { class: a.on ? "" : "note-warn" }, a.on
        ? `Aktif. Tiap ${Math.round((a.every_s || 900) / 60)} menit, selama mesin tenang, satu putaran menguji setelan baku, ${a.extra} setelan acak yang baru, dan setelan yang sedang dipakai, semuanya pada tanggal uji mundur yang sama.${next}`
        : `${off} Tanpa putaran ini, pencarian penuh hanya jalan seminggu sekali atau saat model rugi di data baru.`),
      e.rounds
        ? h("p", { class: "hint" }, `${e.rounds} putaran, mulai ${ago(e.since)}, ${e.tried} percobaan setelan${e.failed ? `, ${e.failed} putaran gagal` : ""}. Setelan yang menang lagi dan lagi dipertahankan; model baru menggantikannya hanya bila juara baru unggul jelas.`)
        : h("p", { class: "hint" }, "Belum ada putaran yang selesai."),
      e.winners && e.winners.length ? rustTable(["Setelan juara", "Juara", "Terakhir"], e.winners.map((w) => [w.label, `${w.n} kali`, ago(w.last)])) : "",
      e.log && e.log.length ? h("div", { class: "roundlog" }, h("p", { class: "hint" }, "Putaran terakhir (yang terbaru di atas):"),
        e.log.slice(-6).reverse().map((x) => h("p", { class: "hint" }, `${ago(x.at)}: ${x.champion || "-"}. ${exam(x)}; ${outcome(x)}.`))) : "",
      h("p", { class: "hint" }, `Makin banyak setelan berbeda menang pada ujian yang sama, makin mudah satu lolos karena kebetulan, jadi t yang dituntut naik. ` +
        ((e.trials || 1) > 1 ? `Sekarang ${num(e.t_bar, 1)}, karena ${e.trials} setelan berbeda sudah menang pada ujian yang hampir sama (satu setelan saja: ${num(rules.min_t, 1)}). `
          : `Sekarang masih ${num(rules.min_t, 1)}: baru satu setelan yang menang pada ujian ini. `) +
        `Model baru dipercaya hanya bila lulus ujian itu; angka yang paling jujur tetap "Untung sejak dilatih".`));
  }

  // The owner's ratio, 10 trades with at most 3 lost: what the exam said about it, and whether the model's own chances came true.
  function ratioBox(rep, es, model) {
    const ask = (rep.ratio || {}).asked || 0;
    const cal = (rep.exam || {}).calibration || {};
    const chosen = ((rep.search || {}).board || []).find((c) => c.chosen);
    const candle = !model.candle ? `tidak ada${model.candle_note ? `: ${model.candle_note}` : ""}`
      : chosen && chosen.columns === "semua" ? "dibaca pohon (setelan terpilih memakainya)"
        : `ada, tetapi setelan terpilih (${chosen ? chosen.columns : "-"}) tidak membacanya, jadi tidak dipakai`;
    if (!ask || !es.trades) {
      return h("p", { class: "hint" }, ask ? "Belum ada transaksi di ujian, jadi rasio belum bisa dinilai." : "Rasio menang tidak diminta untuk model ini (TRADING_RUST_WIN_RATIO=0).");
    }
    const lost = Math.round((1 - ask) * 10);
    const won = es.win_rate ?? 0;
    const kept = won >= ask;
    const gap = es.p_mean === null || es.p_mean === undefined ? null : (es.p_mean - won) * 100;
    return h("div", { class: "ratiobox" },
      h("p", { class: kept ? "" : "note-warn" },
        `Rasio: menang ${es.wins} dari ${es.trades} transaksi ujian (${pct(won)}); diminta ${pct(ask)}, yaitu 10 transaksi paling banyak ${lost} rugi. ` + (kept ? "Tercapai di ujian." : "Belum tercapai.")),
      h("p", { class: "hint" },
        `Dengan keyakinan 95%, menang paling sedikit ${pct(es.win_lower)}. Dalam blok 10 transaksi: ${es.blocks10_ok} dari ${es.blocks10} blok paling banyak ${lost} rugi; ` +
        `10 berturut-turut yang terburuk berisi ${es.worst10 ?? "-"} rugi; rugi beruntun terpanjang ${es.loss_streak}.`),
      h("p", { class: "hint" },
        (gap === null ? "" : `Model memperkirakan menang ${pct(es.p_mean)} pada transaksi yang diambil, kenyataannya ${pct(won)} ` +
          `(${Math.abs(gap) < 2 ? "hampir sama" : gap > 0 ? `model terlalu yakin ${num(gap, 1)} poin` : `model terlalu hati-hati ${num(-gap, 1)} poin`}). `) +
        (cal.ece === undefined ? "" : `Seluruh ujian: peluang yang dikatakan meleset ${pct(cal.ece)} rata-rata dari yang terjadi. `) +
        `Peluang minimal yang dituntut dari tiap panggilan: ${pct((rep.ratio || {}).pmin || 0)}.`),
      h("p", { class: "hint" }, `Fitur candle AI: ${candle}.`),
      h("p", { class: "hint" }, `Wajar bila sesekali ada 4 rugi dalam 10: dengan peluang menang sebenarnya ${pct(ask)}, kira-kira ${pct(lossOdds(ask, lost))} dari blok 10 transaksi begitu. Itu ciri peluang, bukan model rusak.`),
      calibrationTable(cal));
  }

  // P(more than `lost` losses in 10 trades) when each trade wins with chance `win`.
  function lossOdds(win, lost) {
    const choose = (n, k) => { let c = 1; for (let i = 1; i <= k; i++) c = (c * (n - k + i)) / i; return c; };
    let within = 0;
    for (let k = 0; k <= lost; k++) within += choose(10, k) * (1 - win) ** k * win ** (10 - k);
    return Math.max(0, 1 - within);
  }

  function calibrationTable(cal) {
    const bins = cal.bins || [];
    if (!bins.length) return "";
    return h("details", { class: "sub" }, h("summary", null, "Peluang yang dikatakan lawan yang terjadi"),
      rustTable(["Dikatakan", "Rencana", "Terjadi"], bins.map((b) => [`${pct(b.from)}-${pct(b.to)}`, String(b.n), h("td", { class: `num ${Math.abs(b.said - b.real) > 0.1 ? "neg" : ""}` }, pct(b.real))])),
      h("p", { class: "hint" }, "Dari semua rencana pada baris ujian (bukan hanya yang diambil). Terjadi di dekat 'Dikatakan' berarti peluangnya bisa dipercaya."));
  }

  function showRustExam(rep, es) {
    const exam = rep.exam || {};
    const beat = (rep.beats) || {};
    const rows = [
      [h("b", null, `Model Rust (${es.trades} trade)`), signed(es.sum_r, 1), h("td", { class: "num" }, "-")],
      ["Selalu jual (rencana acuan)", signed(exam.always_sell_sum_r, 1), yesNo(beat.selalu_jual)],
      ["Selalu beli (rencana acuan)", signed(exam.always_buy_sum_r, 1), yesNo(beat.selalu_beli)],
      [`Satu rencana tetap (${(exam.static || {}).plan || "-"})`, signed((exam.static || {}).sum_r, 1), yesNo(beat.rencana_tetap)],
      [`Masuk acak (${es.trades} trade)`, signed(exam.random_sum_r, 1), yesNo(beat.acak)],
    ];
    $("rust-exam").replaceChildren(rustTable(["Aturan", "Total R", "Model lebih baik?"], rows),
      h("p", { class: "hint" }, "Yang paling keras ujiannya adalah 'selalu jual': pada data yang turun, tidak perlu model untuk untung. Model baru berarti bila ia mengalahkannya, atau tetap untung saat arah pasar berbalik. Rencana tetap dipilih dari data latih saja."));
  }

  function showRustFolds(rep) {
    const folds = (rep.walk_forward || {}).folds || [];
    $("rust-folds").replaceChildren(folds.length ? rustTable(["Periode dagang", "Trade", "Total R", "Selalu jual R"],
      folds.map((f) => [h("td", { title: `rata-rata ${signed(f.stats.avg_r, 3)} R per trade` }, f.from.slice(0, 10), h("br"), `sampai ${f.to.slice(0, 10)}`),
        String(f.stats.trades), h("td", { class: `num ${f.stats.trades && f.stats.sum_r <= 0 ? "neg" : ""}` }, signed(f.stats.sum_r, 1)), signed(f.always_sell_sum_r, 1)]))
      : h("p", { class: "hint" }, "Belum ada."),
    h("p", { class: "hint" }, "Tiap baris: model dilatih hanya dengan baris sebelum periode itu, lalu berdagang di periode itu. Transaksi 0 berarti tidak ada batas yang untung di data validasi, jadi model menahan diri."));
  }

  function showRustForward(r) {
    const total = r.forward_total || {};
    const f = r.forward;
    const stat = (label, s) => [label, String((s || {}).trades ?? 0), signed((s || {}).sum_r, 1), signed((s || {}).sum_usd, 0)];
    const rows = [];
    if (f && f.rows) rows.push([`Model sekarang, ${f.from} sampai ${f.to}`, ...stat("", f.stats).slice(1), signed(f.always_sell_sum_r, 1)]);
    rows.push([`Semua segmen sejak model pertama (${r.forward_segments || 0})`, String(total.trades || 0), signed(total.sum_r, 1), signed(total.sum_usd, 0), signed(total.always_sell_sum_r, 1)]);
    const bad = r.forward_error;     // the rows that came after the last number were not scored: say so, the number is not current
    $("rust-forward").replaceChildren(rustTable(["Segmen", "Trade", "Total R", "USD", "Selalu jual R"], rows),
      bad ? h("p", { class: "note-warn" }, `Penilaian bar baru gagal (${ago(bad.at)}): ${bad.text}. Angka di atas yang terakhir berhasil, jadi belum termasuk bar baru.`) : "",
      h("p", { class: "hint" }, "Satu-satunya angka di sini yang benar-benar di luar sampel: model dagang pada baris yang baru ada setelah ia selesai dilatih. Tiap kali dilatih ulang, segmen model lama disimpan dan segmen baru mulai dari nol."));
  }

  function showRustBoard(rep) {
    const all = (rep.search || {}).board || [];
    const board = [...all].sort((a, b) => Number(b.chosen) - Number(a.chosen) || (b.score ?? -1e9) - (a.score ?? -1e9)).slice(0, 12);
    $("rust-board").replaceChildren(board.length ? rustTable(["Setelan", "Trade", "Menang", "Total R", "Skor"],
      board.map((c) => [h("td", { title: `${c.profitable_folds} dari ${c.folds} lipatan untung` }, c.chosen ? h("b", null, `${c.label}, ${c.columns} (dipilih)`) : `${c.label}, ${c.columns}`),
        String(c.stats.trades), pct(c.stats.win_rate), signed(c.stats.sum_r, 1), c.score === null ? "-" : num(c.score, 1)]))
      : h("p", { class: "hint" }, "Belum ada."),
    h("p", { class: "hint" }, `Skor = jumlah transaksi x batas bawah rata-ratanya. ${(rep.search || {}).tries || all.length} percobaan (setelan pohon x peluang minimal "p...") pada tanggal yang sama, 12 teratas di sini; semakin banyak dicoba, semakin besar peluang satu yang untung kebetulan, itu sebabnya ujian akhir dipisah dan t yang dituntut naik.`));
  }

  function showRustFeatures(rep) {
    const top = rep.top_features || [];
    const most = Math.max(0.0001, ...top.map((f) => f.share));
    $("rust-features").replaceChildren(top.length ? rustTable(["Ukuran", "Bagian dari keputusan"],
      top.map((f) => [f.name, h("td", { class: "num" }, h("span", { class: "feattrack" }, h("i", { class: "featbar", style: `width:${Math.max(4, Math.round((f.share / most) * 100))}%` })), pct(f.share))]))
      : h("p", { class: "hint" }, "Belum ada."));
  }

  async function toggleAlways() {
    const toggle = $("rust-always-toggle");
    toggle.disabled = true;
    try {
      await T.api("/api/quant/rust/always", { method: "POST", body: { on: toggle.dataset.on !== "1" } });
    } catch (e) { $("rust-note").textContent = e.message; }
    later("rust", loadRust, 300);
  }

  async function trainRust(mode) {
    $("rust-train").disabled = $("rust-search").disabled = true;
    $("rust-note").textContent = "memulai...";
    try {
      const r = await T.api("/api/quant/rust/train", { method: "POST", body: { symbol: S.symbol, timeframe: $("rust-tf").value, mode } });
      $("rust-note").textContent = r.started ? "dimulai di latar belakang (prioritas terendah)" : "sedang jalan";
    } catch (e) { $("rust-note").textContent = e.message; }
    $("rust-train").disabled = $("rust-search").disabled = !S.symbol;
    later("rust", loadRust, 1500);
  }

  // ------------------------------------------------------------------ the ensemble
  async function loadEnsemble() {
    clearTimeout(timers.ens);
    if (!S.symbol) return;
    let next = wait("ens-pane", 60000, 240000);
    if (!document.hidden) {
      try {
        const r = await T.api(`/api/quant/ensemble?symbol=${encodeURIComponent(S.symbol)}&timeframe=${$("ens-tf").value}`);
        showEnsemble(r);
        if (r.refreshing) next = 5000;
      } catch (e) { $("ens-note").textContent = e.message; }
    }
    $("ens-refresh").disabled = !S.symbol;
    later("ens", loadEnsemble, next);
  }

  function showEnsemble(r) {
    const v = r.view || {};
    const pill = $("ens-pill");
    const side = v.side;
    pill.textContent = !v.ok ? "belum siap" : side === "buy" ? `BUY ${pct(v.p_up)}` : side === "sell" ? `SELL ${pct(1 - v.p_up)}` : "menahan diri";
    pill.className = "pill " + (side === "buy" ? "buyp" : side === "sell" ? "sellp" : "off");
    $("ens-note").textContent = r.refreshing ? "menghitung bobot..." : v.fitted_at ? `bobot dihitung ${ago(v.fitted_at)}` : "";
    const card = $("ens-card");
    card.hidden = false;
    card.className = "ancard " + (side || "");
    if (!v.ok) {
      card.replaceChildren(h("p", { class: "note-warn" }, v.reason || "belum ada bobot"));
      renderVoters([]);
      renderRehearsal(null, r.state);
      return;
    }
    const re = v.rehearsal || {};
    card.replaceChildren(
      h("div", { class: "probrow" }, h("span", null, `P(naik) ${(v.p_up * 100).toFixed(1)}%`),
        h("div", { class: "probbar" }, h("i", { style: `width:${(v.p_up * 100).toFixed(1)}%` })), h("span", null, `${v.active} suara aktif`)),
      v.abstain ? h("p", { class: "hint" }, `Menahan diri: ${v.reason}.`) : h("p", { class: "hint" }, `Ensemble memilih ${side === "buy" ? "BUY" : "SELL"} dengan keyakinan ${pct(v.confidence)}.`),
      re.ensemble ? h("p", { class: re.trusted ? "hint" : "note-warn" },
        `Uji mundur: ${re.ensemble.trades} trade, ${signed(re.ensemble.sum_r)} R, t ${num(re.ensemble.t_stat, 1)}. ` +
        (re.trusted ? "Cukup meyakinkan untuk dipercaya." : "Belum cukup meyakinkan, jadi arahnya tidak dipakai.")) : "");
    renderVoters(v.voters || []);
    renderRehearsal(re, r.state);
  }

  function renderVoters(list) {
    const strongest = Math.max(0.0001, ...list.map((c) => Math.abs(c.push)));
    $("ens-voters").replaceChildren(list.length ? table(["Pemilih", "Bobot", "Dorongan"], list.map((c) => [
      h("td", { title: c.name }, c.muted ? `${c.label} (dibisukan)` : c.label), signed(c.weight),
      h("td", { class: "pushcell", title: `skor ${signed(c.score)}` }, pushBar(c.push / strongest))])) : h("p", { class: "hint" }, "Belum ada pemilih."));
  }

  function renderRehearsal(re, state) {
    const box = $("ens-rehearsal");
    if (!re || !re.ensemble) { box.replaceChildren(h("p", { class: "hint" }, (state && state.reason) || "Belum diuji mundur.")); return; }
    const row = (name, x) => (x ? [name, x.trades, signed(x.sum_r), signed(x.avg_r, 3), num(x.t_stat, 1)] : [name, "-", "-", "-", "-"]);
    box.replaceChildren(table(["", "Trade", "Total R", "Rata R", "t"], [row("Ensemble", re.ensemble), row("Suara rata", re.equal_vote),
      row("Selalu buy", re.always_buy), row("Selalu sell", re.always_sell)]),
    h("p", { class: "hint" }, `${re.rows} baris diuji bergerak maju: bobot tiap langkah hanya dari panggilan yang hasilnya sudah diketahui saat itu. ` +
      `Benar arah ${pct(re.hit_rate)}${re.beats_static ? ", mengalahkan selalu buy dan selalu sell" : ", belum mengalahkan selalu buy atau selalu sell"}.`));
  }

  async function refreshWeights() {
    $("ens-refresh").disabled = true;
    try {
      const r = await T.api("/api/quant/ensemble/refresh", { method: "POST", body: { symbol: S.symbol, timeframe: $("ens-tf").value } });
      $("ens-note").textContent = r.started ? "menghitung bobot di latar belakang..." : "masih menghitung";
      later("ens", loadEnsemble, 8000);
    } catch (e) { T.setBanner(e.message); }
    $("ens-refresh").disabled = false;
  }

  // ------------------------------------------------------------------ training
  const JOB = (name) => name.replace(/^brain /, "Otak ").replace(/^ensemble /, "Bobot ensemble ").replace(/^boost /, "Pohon Rust ")
    .replace(/^oof /, "Tebakan out-of-fold candle ").replace(/^rust /, "Pelatih Rust ");

  async function loadTraining() {
    clearTimeout(timers.train);
    let next = wait("train-pane", 30000, 90000);
    if (!document.hidden) {
      try {
        const q = S.symbol ? `?symbol=${encodeURIComponent(S.symbol)}&timeframe=${$("ens-tf").value}` : "";
        next = showTraining(await T.api(`/api/quant/training${q}`)) || next;
      } catch (e) { $("train-note").textContent = e.message; }
    }
    later("train", loadTraining, next);
  }

  function showTraining(r) {
    const a = r.auto || {};
    const running = r.pipeline && r.pipeline.running;
    const pill = $("train-pill");
    pill.textContent = running ? "prosedur jalan" : a.running ? JOB(a.running.job) : !a.enabled ? "mati" : a.waiting ? "menunggu" : "siaga";
    pill.className = "pill " + (running || a.running ? "demo" : a.enabled ? "sim" : "off");
    const last = Object.entries(a.last || {}).sort((x, y) => y[1].at - x[1].at).slice(0, 5);
    $("train-auto").replaceChildren(
      h("p", { class: "hint" }, !a.enabled ? "Latihan otomatis mati (TRADING_AUTO_TRAIN=off)."
        : a.running ? `Sedang: ${JOB(a.running.job)}.` : a.waiting ? `Menunggu: ${a.waiting}.` : `Siaga, memeriksa tiap ${Math.round((a.every_s || 300) / 60)} menit (terakhir ${ago(a.checked_at)}).`),
      last.length ? table(["Pekerjaan", "Kapan", "Detik"], last.map(([name, x]) => [
        h("td", { class: stateClass(x.ok), title: x.note || "" }, `${x.ok ? "" : "gagal: "}${JOB(name)}`), ago(x.at), num(x.seconds, 0)])) : "");
    showSteps(r.pipeline || {}, r.presets || {});
    $("train-run").hidden = !!running;
    $("train-stop").hidden = !running;
    $("train-w-pill").textContent = String((r.weights || []).length);
    $("train-w-pill").className = "pill " + ((r.weights || []).length ? "demo" : "off");
    $("train-weights").replaceChildren((r.weights || []).length ? table(["Tanggal uji", "Trade", "Total R", "t"], r.weights.map((w) => [
      `${day(w.from)} s/d ${day(w.to)}`, w.trades, signed(w.sum_r), num(w.t_stat, 1)])) : h("p", { class: "hint" }, "Belum ada. Bobot disimpan hanya bila untung di tanggal uji mundurnya, setelah tiap pelatihan otak."));
    showFree(r.free || {});
    return running || a.running ? 8000 : 0;         // something is running: look again soon; 0 keeps the usual pace
  }

  function showSteps(p, presets) {
    const box = $("train-steps");
    const steps = (p.steps && p.steps.length) ? p.steps : ((presets[$("train-preset").value] || {}).steps || []).map((s) => ({ name: s.name, what: s.what, status: "" }));
    box.replaceChildren(h("ol", { class: "labsteplist" }, steps.map((s) => h("li", { class: `labstep ${s.status || ""}` },
      h("b", null, s.what || s.name), s.status ? h("span", { class: "pill " + (s.status === "gagal" ? "bad" : s.status === "selesai" ? "demo" : s.status === "jalan" ? "sim" : "off") },
        `${s.status}${s.seconds ? ` · ${num(s.seconds, 0)} d` : ""}`) : "",
      s.error ? h("div", { class: "note-warn" }, s.error) : "", resultLine(s) ? h("div", { class: "hint" }, resultLine(s)) : ""))));
    if (p.error) box.append(h("p", { class: "note-warn" }, p.error));
    if (p.finished && !p.running && p.ok) box.append(h("p", { class: "hint" }, `Prosedur ${p.preset} selesai ${ago(p.finished)}.`));
  }

  function resultLine(s) {
    const r = s.result;
    if (!r) return "";
    if (r.skipped) return `dilewati: ${r.skipped}`;
    if (s.name === "boost" && r.real) {
      const ab = (x) => (x && x.ab ? `${x.ab.kept ? "model baru dipakai" : "model lama tetap"} (${num(x.ab.candidate_loss * 100, 2)}% lawan ${x.ab.saved_loss === null ? "-" : num(x.ab.saved_loss * 100, 2) + "%"})` : "");
      const proxy = (x) => x.skipped || (x.failed ? `gagal (${x.failed}), model data nyata tetap dipakai` : ab(x));
      return `Data nyata: ${ab(r.real)}.${r.proxy ? ` Dengan riwayat proxy: ${proxy(r.proxy)}.` : ""} ` +
        "Angka: kesalahan di ujian yang sama sebagai persen dari tebakan tanpa otak, makin kecil makin baik.";
    }
    if (s.name === "verdict" && r.boost) return `Pohon Rust: ${r.boost.verdict || "-"}${r.gpt ? " · GPT sudah punya ujian" : ""}`;
    if (s.name === "gpt") return r.note || "";
    return "";
  }

  function showFree(f) {
    const d = f.data || {};
    const src = Object.entries(f.sources || {});
    $("train-free-box").replaceChildren(
      h("p", { class: "hint" }, `Sinkron terakhir ${ago(f.last_sync)}. Sumber gratis tanpa kunci; tidak ada yang melewati blokir atau tantangan bot.`),
      src.length ? table(["Sumber", "Hasil"], src.map(([name, x]) => [name, h("td", { class: "num " + (x.ok === false ? "neg" : "pos"), title: x.error || "" }, x.ok === false ? "gagal" : "ok")])) : "",
      d.proxy ? h("p", { class: "hint" }, d.proxy.ok ? `Riwayat proxy: ${(d.proxy.bars || 0).toLocaleString("id-ID")} bar sebelum data nyata.` : `Riwayat proxy: ${d.proxy.reason || "belum dibangun"}.`) : "");
  }

  async function runPipeline() {
    const body = { preset: $("train-preset").value, symbol: S.symbol || "XAUUSD" };
    if ($("train-proxy").checked) body.proxy_bars = 100000;
    $("train-run").disabled = true;
    try {
      await T.api("/api/quant/pipeline/run", { method: "POST", body });
      $("train-note").textContent = "prosedur dimulai di latar belakang";
    } catch (e) { T.setBanner(e.message); }
    $("train-run").disabled = false;
    later("train", loadTraining, 1500);
  }

  async function stopPipeline() {
    try { await T.api("/api/quant/pipeline/stop", { method: "POST" }); $("train-note").textContent = "akan berhenti setelah langkah ini"; } catch (e) { T.setBanner(e.message); }
  }

  async function syncFree() {
    $("train-free").disabled = true;
    try {
      const r = await T.api("/api/quant/free/sync", { method: "POST" });
      $("train-note").textContent = r.started ? "mengambil data gratis di latar belakang" : r.reason;
    } catch (e) { T.setBanner(e.message); }
    $("train-free").disabled = false;
    later("train", loadTraining, 5000);
  }

  // ------------------------------------------------------------------ the reviews
  async function loadReviews() {
    clearTimeout(timers.rev);
    if (!document.hidden) {
      try { showReviews(await T.api("/api/quant/reviews?limit=15")); } catch (e) { $("rev-note").textContent = e.message; }
    }
    later("rev", loadReviews, wait("rev-pane", 60000, 240000));
  }

  function showReviews(r) {
    const s = r.summary || {};
    $("rev-pill").textContent = s.trades ? `${s.read}/${s.trades} dibaca` : "kosong";
    $("rev-pill").className = "pill " + (s.read ? "demo" : "off");
    const stat = (label, value, cls) => h("span", { class: `anstat ${cls || ""}` }, h("small", null, label), h("b", null, String(value)));
    const sum = $("rev-summary");
    sum.hidden = !s.trades;
    sum.replaceChildren(stat("Trade", s.trades), stat("Menang", pct(s.win_rate)), stat("Total", signed(s.net), s.net > 0 ? "pos" : s.net < 0 ? "neg" : ""),
      stat("Sisa dari puncak", s.avg_left_on_table_atr === null ? "-" : `${num(s.avg_left_on_table_atr)} ATR`), stat("Searah tren M15", pct(s.share_with_trend)),
      stat("Masuk baik / cukup / lemah", ["baik", "cukup", "lemah"].map((k) => (s.entry || {})[k] || 0).join(" / ")));
    $("rev-list").replaceChildren(...(r.reviews || []).map(reviewCard));
    if (!(r.reviews || []).length) $("rev-list").replaceChildren(h("p", { class: "hint" }, r.auto ? `Belum ada trade yang dibaca. Posisi yang kamu buka selagi server trading hidup dicatat (dicek tiap menit), lalu dibaca setelah tutup, maksimal ${r.max_per_day} per hari.` : "Pembaca otomatis mati (TRADING_REVIEW_AUTO=off); tombol di atas tetap bisa dipakai."));
    openList();
  }

  function reviewCard(row) {
    const f = row.facts || {};
    const res = f.hasil || {};
    const during = f.selama_posisi || {};
    const rv = row.review;
    const grade = (g) => h("span", { class: "pill " + (g === "baik" ? "demo" : g === "lemah" ? "sim" : "off") }, g || "-");
    return h("article", { class: `labreview ${row.profit > 0 ? "win" : row.profit < 0 ? "loss" : ""}` },
      h("header", null, h("b", null, `#${row.ticket} ${row.symbol} ${String(row.side).toUpperCase()}`), h("span", { class: stateClass(row.profit >= 0) }, signed(row.profit)),
        row.open ? h("span", { class: "pill sim" }, "masih terbuka") : ""),
      f.buka ? h("p", { class: "hint" }, `Buka ${f.buka.waktu} di ${f.buka.harga}, sesi ${f.buka.sesi}; tutup di ${f.tutup.harga} (${f.tutup.cara}) setelah ${f.durasi_menit} menit. ` +
        `Gerak ${signed(res.gerak_poin)} poin = ${signed(res.dalam_atr)} ATR${res.dalam_R !== null && res.dalam_R !== undefined ? `, ${signed(res.dalam_R)} R` : ""}. ` +
        `Puncak untung ${num(during.puncak_untung_atr)} ATR (sisa ${num(during.tersisa_dari_puncak_atr)} ATR), puncak rugi ${num(during.puncak_rugi_atr)} ATR.` +
        (f.satu_jam_setelah_tutup ? ` Satu jam setelah tutup harga ${f.satu_jam_setelah_tutup.gerak_searah_posisi_atr >= 0 ? "terus searah" : "berbalik"} ${num(Math.abs(f.satu_jam_setelah_tutup.gerak_searah_posisi_atr))} ATR.` : "")) : "",
      rv ? h("div", { class: "labwords" },
        h("p", null, h("b", null, "Kenapa masuk (dugaan): "), rv.alasan_masuk, " ", grade(rv.mutu_masuk)),
        h("p", null, h("b", null, "Tutup dibanding buka: "), rv.tutup_vs_buka, " ", grade(rv.mutu_keluar)),
        h("p", null, h("b", null, "Pelajaran: "), rv.pelajaran, h("span", { class: "hint" }, ` (keyakinan ${rv.keyakinan})`)))
        : h("p", { class: "note-warn" }, row.note || row.state));
  }

  function openList() {
    const mine = (S.positions || []).filter((p) => !String(p.comment || "").startsWith("auto"));
    $("rev-open").replaceChildren(...mine.map((p) => h("div", { class: "row" },
      h("span", { class: "hint" }, `#${p.ticket} ${p.symbol} ${String(p.side).toUpperCase()} ${p.volume} lot, P/L ${signed(p.profit)}`),
      h("button", { class: "btn mini", type: "button" }, "Baca posisi ini"))));
    [...$("rev-open").querySelectorAll("button")].forEach((b, i) => { b.onclick = () => readOpen(mine[i], b); });
  }

  async function readOpen(position, button) {
    button.disabled = true;
    $("rev-note").textContent = "membaca posisi terbuka (satu panggilan model)...";
    try {
      const row = await T.api("/api/quant/reviews/open", { method: "POST", body: { ticket: Number(position.ticket) } });
      $("rev-list").prepend(reviewCard(row));
      $("rev-note").textContent = "";
    } catch (e) { $("rev-note").textContent = e.message; }
    button.disabled = false;
  }

  async function readClosed() {
    $("rev-run").disabled = true;
    $("rev-note").textContent = "membaca (paling banyak dua panggilan model)...";
    try {
      const r = await T.api("/api/quant/reviews/run", { method: "POST" });
      $("rev-note").textContent = !r.ok ? r.reason : `${r.read.length} dibaca, ${r.waiting} menunggu model, ${(r.unseen || []).length} tanpa data pembukaan.`;
    } catch (e) { $("rev-note").textContent = e.message; }
    $("rev-run").disabled = false;
    loadReviews();
  }

  // ------------------------------------------------------------------ wiring
  T.labSymbolChanged = () => {
    $("ens-refresh").disabled = !S.symbol;
    loadRust();
    loadEnsemble();
    loadTraining();
  };
  $("rust-tf").onchange = loadRust;
  $("rust-train").onclick = () => trainRust("auto");
  $("rust-search").onclick = () => trainRust("search");
  $("rust-always-toggle").onclick = toggleAlways;
  $("rust-pane").addEventListener("toggle", () => { if (isOpen("rust-pane")) loadRust(); });
  $("ens-tf").onchange = loadEnsemble;
  $("ens-refresh").onclick = refreshWeights;
  $("train-run").onclick = runPipeline;
  $("train-stop").onclick = stopPipeline;
  $("train-free").onclick = syncFree;
  $("train-preset").onchange = loadTraining;
  $("rev-run").onclick = readClosed;
  $("ens-pane").addEventListener("toggle", () => { if (isOpen("ens-pane")) loadEnsemble(); });
  $("train-pane").addEventListener("toggle", () => { if (isOpen("train-pane")) loadTraining(); });
  $("rev-pane").addEventListener("toggle", () => { if (isOpen("rev-pane")) loadReviews(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    loadRust();
    loadEnsemble();
    loadTraining();
    loadReviews();
  });
  loadTraining();
  loadReviews();
})();
