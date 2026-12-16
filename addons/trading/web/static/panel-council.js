/* Dewan 12 analis, guru Claude: twelve LLM seats vote on every closed bar, each from its own part of the evidence, and
   Claude teaches them until the council's call is Claude's.

   The card holds the switches (one symbol on one timeframe, a round on each closed bar, Claude as the teacher), how alike
   the council and Claude have been (the calls, every seat against Claude's key, the chart seats and the news seats apart),
   the last round with the net vote, Claude's own call, every seat's vote beside Claude's key for it, the council's
   simulated record beside chance, the 10/3 gate that real orders wait for, the books of weights it learns with, the rules
   Claude wrote, and the model calls spent today. Text from the server reaches the page only through h(), as text. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, S, h } = T;
  const CLAUDE = "claude";
  const SIDE = { buy: "BELI", sell: "JUAL", none: "TUNGGU" };
  const TARGET = { lens: "kunci Claude", call: "putusan Claude", market: "hasil pasar" };
  const SHORT = { lens: "kunci", call: "putusan", market: "pasar" };
  const PART = { grafik: "Kursi grafik", berita: "Kursi berita dan makro" };
  const OP = { add: "tambah", edit: "ubah", drop: "hapus" };
  const none = (v) => v === null || v === undefined;
  const num = (v, d = 2) => (none(v) || Number.isNaN(Number(v)) ? "-" : (Number(v) + 0).toFixed(d));   // + 0: never "-0.00"
  const signed = (v, d = 2) => (none(v) ? "-" : `${v > 0 ? "+" : ""}${(Number(v) + 0).toFixed(d)}`);
  const pct = (part, of) => (of ? `${Math.round((part / of) * 100)}%` : "-");
  const when = (t) => (t ? new Date(t * 1000).toLocaleString("id-ID", { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "-");
  const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
  const stat = (label, value, cls) => h("span", { class: `anstat ${cls || ""}` }, h("small", null, label), h("b", null, String(value ?? "-")));
  const level = (label, value, cls) => h("div", { class: `anlevel ${cls || ""}` }, h("small", null, label), h("b", null, value));
  const said = (v) => (!v || !v.side ? "diam" : v.side === "none" ? SIDE.none
    : `${SIDE[v.side] || v.side}${none(v.confidence) ? "" : ` ${Math.round(v.confidence * 100)}%`}`);
  const likeStat = (label, x) => h("span", { class: "anstat" }, h("small", null, label), h("b", null, x && x.of ? pct(x.same, x.of) : "-"),
    x && x.of ? h("small", null, `${x.same} dari ${x.of}`) : null);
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
    $("council-note").textContent = "Dewan bersidang: 12 kursi dan Claude, biasanya dua sampai tiga menit.";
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
    return none(last.council_r) ? "tidak transaksi" : `${signed(last.council_r)} R`;
  }

  function showLikeness(r) {
    const like = (r.record || {}).likeness || {};
    const on = !!(r.claude || {}).on;
    const box = $("council-like");
    box.hidden = !on && !like.rounds;
    if (box.hidden) return;
    const n = like.rounds || 0;
    const parts = like.parts || {};
    const state = !on ? "Claude mati" : like.reached ? "mirip 100%" : like.bad ? "beda jauh, dilatih lebih keras"
      : n ? "belum mirip, dilatih tiap bar" : "menunggu ronde pertama";
    box.className = `councillike ${like.reached ? "reached" : ""}`;
    box.replaceChildren(
      h("header", null, h("b", null, "Kemiripan dengan Claude"), h("span", { class: `chip ${like.reached ? "pos" : like.bad ? "neg" : ""}` }, state)),
      h("div", { class: "likefig" }, h("b", null, n ? `${like.same} dari ${n}` : "-"),
        h("small", null, `ronde terakhir: putusan dewan sama dengan putusan Claude. Target ${like.window || 24} dari ${like.window || 24}.`)),
      h("div", { class: "likebar", role: "img", "aria-label": `${like.same || 0} dari ${n} putusan sama` },
        h("i", { style: `width:${n ? Math.round((like.same / n) * 100) : 0}%` })),
      h("div", { class: "anstats" }, likeStat("Kursi sama kunci", like.seats), ...Object.keys(PART).map((k) => likeStat(PART[k], parts[k]))),
      h("p", { class: "hint" }, on
        ? `Sama ${like.streak || 0} ronde berturut-turut. Tiap bar Claude memberi kunci jawaban untuk tiap kursi; kursi yang beda dilatih ulang dengan aturan, dan bobot belajar mengikuti Claude.`
        : "Claude dimatikan: dewan bekerja sendiri. Aturan dari guru tetap dipakai, dan bobot dinilai dari hasil pasar."));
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
    const teacher = (last.votes || []).find((x) => x.seat === CLAUDE) || {};
    const seatCost = (last.cost_usd || 0) - (teacher.cost_usd || 0);    // Claude's is an estimate, shown on its own card
    card.className = `ancard ${side === "buy" || side === "sell" ? side : ""}`;
    card.replaceChildren(
      h("div", { class: "anhead" }, h("span", { class: `anside ${side}` }, SIDE[side] || side), h("b", null, `Dewan: suara bersih ${signed(last.net)}`),
        h("span", { class: "hint" }, `Ditanya ${when(last.asked_at)} · ${last.answered} dari 12 kursi menjawab (${counts.buy || 0} beli, ` +
          `${counts.sell || 0} jual, ${counts.none || 0} tunggu) · ambang ${num(r.threshold)} · ${last.calls} panggilan` +
          `${seatCost > 0.00005 ? `, $${num(seatCost, 4)}` : ""}${last.model ? ` · ${last.model}` : ""} · ${num(last.took_s, 0)} detik`)),
      netBar(last.net, r.threshold),
      pick ? h("div", { class: "anlevels" }, level("Entry", T.fmtPx(pick.entry, d)), level("SL", T.fmtPx(pick.stop, d), "sell"),
        level("TP", T.fmtPx(pick.target, d), "buy"), level("Hasil simulasi", outcome(last), tone(last.council_r)))
        : h("p", { class: "anwhy" }, last.why || ""));
  }

  function showTeacher(r) {
    const last = r.last;
    const box = $("council-teacher");
    const v = last ? (last.votes || []).find((x) => x.seat === CLAUDE) : null;
    box.hidden = !v || (!v.side && !(r.claude || {}).on);
    if (box.hidden) return;
    const side = v.side || "";
    const cmp = last.compare;
    const odds = side ? [`peluang beli ${none(v.p_buy) ? "-" : pct(v.p_buy, 1)}`, `peluang jual ${none(v.p_sell) ? "-" : pct(v.p_sell, 1)}`,
      v.latency_ms ? `${num(v.latency_ms / 1000, 0)} detik` : null, v.cost_usd ? `perkiraan $${num(v.cost_usd, 3)}` : null].filter(Boolean).join(" · ") : "";
    box.className = `ancard teacher ${side === "buy" || side === "sell" ? side : ""}`;
    box.replaceChildren(
      h("div", { class: "anhead" }, h("span", { class: `anside ${side}` }, side ? SIDE[side] : "DIAM"), h("b", null, "Claude (guru, tidak ikut suara)"),
        cmp ? h("span", { class: `chip ${cmp.same ? "pos" : "neg"}` }, cmp.same ? "putusan dewan sama" : "putusan dewan beda") : null,
        cmp && cmp.claude_own && cmp.claude !== cmp.claude_own
          ? h("span", { class: "hint" }, `dewan dibandingkan dengan hitungan kuncinya: ${(SIDE[cmp.claude] || cmp.claude).toLowerCase()}`) : null,
        odds ? h("span", { class: "hint" }, odds) : null),
      h("p", { class: "anwhy" }, v.why || v.error || ""));
  }

  function showSeats(r) {
    const last = r.last;
    const votes = new Map(((last && last.votes) || []).map((v) => [v.seat, v]));
    const keys = (votes.get(CLAUDE) || {}).lenses || {};
    const same = ((last && last.compare) || {}).seats || {};
    const records = new Map((((r.record || {}).seats) || []).map((s) => [s.key, s]));
    const bySeat = ((r.record || {}).likeness || {}).by_seat || {};
    const rules = r.rules || {};
    $("council-seats").replaceChildren(...(r.seats || []).filter((seat) => seat.key !== CLAUDE).map((seat) => {
      const v = votes.get(seat.key) || {};
      const s = records.get(seat.key) || {};
      const m = bySeat[seat.key] || {};
      const key = keys[seat.key];
      const match = same[seat.key];
      const side = v.side || "";
      const weight = Number((r.weights || {})[seat.key] ?? 1);
      const taught = (rules[seat.key] || []).length;
      return h("article", { class: `seat ${side === "buy" || side === "sell" ? side : side === "none" ? "wait" : "silent"}` },
        h("header", null, h("b", null, seat.label), h("span", { class: "vote" }, said(v))),
        key ? h("small", { class: `key ${match === true ? "same" : match === false ? "differ" : ""}`, title: key.why || null },
          `kunci Claude: ${said(key)}${match === true ? " · sama" : match === false ? " · beda" : ""}`) : null,
        h("small", null, `bobot ${num(weight)} · ${m.of ? `mirip ${m.same}/${m.of}` : "belum dibandingkan"}`),
        h("div", { class: "wbar", title: `bobot ${num(weight)}, rata-rata semua kursi 1` }, h("i", { style: `width:${Math.min(100, weight * 50)}%` })),
        h("small", null, s.trades ? `${s.trades} transaksi, ${s.wins} untung, ${signed(s.avg_r)} R` : "belum ada transaksi"),
        h("p", null, v.why || v.error || (last ? "" : "Belum ada ronde.")),
        taught ? h("small", { class: "taught" }, `${taught} aturan dari guru`) : null);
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
      stat("Rata-rata", none(c.avg_r) ? "-" : `${signed(c.avg_r)} R`, tone(c.avg_r)),
      stat("Gerbang 10/3", gate.passed ? "lolos" : "belum", gate.passed ? "pos" : ""),
      stat("10 terakhir", gate.trades ? `${gate.losses_last} rugi, batas ${gate.max_losses}` : "-", gate.trades >= gate.needed && !gate.passed ? "neg" : ""),
      stat("Ronde selesai", `${rec.scored || 0} dari ${rec.rounds || 0}`),
      stat("Panggilan hari ini", `${r.calls_today} / ${r.max_calls_day}`));
    const same = rec.baseline_same || {};
    const note = $("council-baseline");
    note.hidden = !rec.rounds;
    note.textContent = (same.rounds ? `Pembanding di ${same.rounds} ronde yang sama, per transaksi: arah acak ${signed(same.coin)} R, ` +
      `selalu beli ${signed(same.always_buy)} R, selalu jual ${signed(same.always_sell)} R` +
      `${none(c.t_stat) ? "" : `. Uji t dewan ${num(c.t_stat)}`}. ` : "") + `Gerbang: ${gate.why || "-"}.`;
  }

  function showLearning(r) {
    const L = (r.record || {}).learning;
    const box = $("council-learn");
    if (!L) { box.replaceChildren(h("p", { class: "hint" }, "Belum ada ronde untuk dipelajari.")); return; }
    const byClaude = L.judged_by === "claude";
    const lead = L.leader;
    const rows = [...(L.learners || [])].sort((a, b) => b.share - a.share).slice(0, 8);
    box.replaceChildren(
      h("p", { class: "hint" }, `${(L.learners || []).length} buku bobot: tiap learning rate (LR) belajar dari kunci Claude untuk tiap kursi ` +
        `(kunci), dari putusan Claude (putusan), dan dari hasil pasar (pasar). ${byClaude ? `Dinilai dari kemiripan dengan Claude di ${L.compared} ronde.` : `Dinilai dari hasil pasar di ${L.rounds} ronde selesai.`} ` +
        `Pemimpin: ${lead ? `${TARGET[lead.target] || lead.target}, learning rate ${num(lead.eta)}, rugi dihitung ${num(lead.loss, 0)} kali` : "belum ada"}. ` +
        `Pencampur bergerak ${num(L.meta_eta, 1)} per poin${L.bad ? ", dipercepat karena hasil sedang jelek" : ""}.`),
      h("table", { class: "simrank" },
        h("thead", null, h("tr", null, ["Dari", "LR", "Rugi x", byClaude ? "Sama" : "R", "Bagian"]
          .map((t, i) => h("th", { class: i ? "num" : null }, t)))),
        h("tbody", null, rows.map((x) => h("tr", null,
          h("td", null, SHORT[x.target] || x.target),
          h("td", { class: "num" }, num(x.eta)),
          h("td", { class: "num" }, num(x.loss, 0)),
          h("td", { class: `num ${byClaude ? "" : tone(x.score)}` }, byClaude ? num(x.score, 0) : signed(x.score)),
          h("td", { class: "num" }, pct(x.share, 1)))))));
  }

  function showRules(r) {
    const rules = r.rules || {};
    const labels = new Map((r.seats || []).map((s) => [s.key, s.label]));
    const books = (r.seats || []).filter((s) => (rules[s.key] || []).length);
    const log = [...(r.rule_log || [])].reverse();
    $("council-rules").replaceChildren(
      books.length ? h("div", { class: "councilrules" }, books.map((s) => h("section", null,
        h("h4", null, s.key === CLAUDE ? "Claude, aturannya sendiri" : s.label),
        h("ol", null, rules[s.key].map((x) => h("li", null, h("small", null, x.id), x.text))))))
        : h("p", { class: "hint" }, "Belum ada aturan. Claude menulisnya saat sebuah kursi membaca datanya berbeda dari kunci Claude."),
      log.length ? h("ul", { class: "rulelog" }, log.map((x) => h("li", null,
        h("small", null, `${when(x.at)}${x.drill ? " · latihan" : ""} · ${labels.get(x.seat) || x.seat} · ${OP[x.op] || x.op} ${x.id || ""}`),
        x.text ? ` ${x.text}` : ""))) : null);
  }

  function showRounds(r) {
    const paid = (v) => (none(v) ? "berjalan" : `${signed(v)} R`);
    const tip = (x) => [x.why, none(x.net) ? null : `suara bersih ${signed(x.net)}`,
      `beli ${paid(x.buy_r)}, jual ${paid(x.sell_r)}`].filter(Boolean).join(" · ");
    $("council-rounds").replaceChildren(h("table", { class: "simrank" },
      h("thead", null, h("tr", null, ["Ditanya", "Dewan", "Claude", "Sama", "Hasil"].map((t, i) => h("th", { class: i > 3 ? "num" : null }, t)))),
      h("tbody", null, (r.rounds || []).map((x) => h("tr", { title: tip(x) },
        h("td", null, when(x.asked_at)),
        h("td", { class: x.decision === "buy" ? "pos" : x.decision === "sell" ? "neg" : "" }, SIDE[x.decision] || x.decision),
        h("td", { class: x.claude === "buy" ? "pos" : x.claude === "sell" ? "neg" : "",
          title: x.claude_own && x.claude_own !== x.claude ? "Putusan Claude sendiri beda dengan hitungan kuncinya. Dewan dibandingkan dengan hitungan kuncinya." : null },
          x.claude ? SIDE[x.claude] || x.claude : "-",
          x.claude_own && x.claude_own !== x.claude ? h("small", null, ` (sendiri ${(SIDE[x.claude_own] || x.claude_own).toLowerCase()})`) : null),
        h("td", { class: x.same === true ? "pos" : x.same === false ? "neg" : "" }, x.same === true ? "sama" : x.same === false ? "beda" : "-"),
        h("td", { class: `num ${tone(x.council_r)}` }, none(x.council_r) ? (x.scored ? "-" : "berjalan") : signed(x.council_r)))))));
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
    const teacher = r.claude || {};
    const pill = $("council-pill");
    pill.textContent = r.sitting ? "bersidang" : r.watching ? `${gate.passed ? "lolos 10/3" : "jalan"} · ${r.timeframe}`
      : cfg.enabled ? `jalan · ${cfg.symbol} ${cfg.timeframe}` : "mati";
    pill.className = "pill " + (r.sitting || cfg.enabled ? "demo" : "off");
    $("council-on").checked = !!r.watching;
    $("council-claude").checked = !!teacher.on;
    $("council-claude").disabled = !teacher.installed && !teacher.on;
    $("council-claude").title = teacher.installed ? "" : "Claude Code tidak terpasang di mesin ini";
    if (document.activeElement !== $("council-max")) $("council-max").value = r.max_calls_day;
    $("council-run").disabled = !S.symbol || !!r.sitting;
    const loop = r.loop || {};
    $("council-note").textContent = r.sitting ? "Dewan bersidang..." : loop.error ? `Terakhir (${when(loop.at)}): ${loop.error}`
      : r.watching && loop.note ? `${loop.note} (${when(loop.at)})` : "";
    showLikeness(r);
    showCard(r);
    showTeacher(r);
    showSeats(r);
    showRecord(r);
    showLearning(r);
    showRules(r);
    showRounds(r);
  }

  $("council-on").addEventListener("change", () => {
    if (!S.symbol) { $("council-on").checked = false; T.setBanner("Pilih simbol dulu."); return; }
    save({ enabled: $("council-on").checked, symbol: S.symbol, timeframe: $("council-tf").value });
  });
  $("council-claude").addEventListener("change", () => save({ claude: $("council-claude").checked }));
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
