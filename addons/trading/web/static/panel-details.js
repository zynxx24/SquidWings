/* What stands behind a decision: what the run does now, the council's last round, the Rust model and the seats' rules. */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, h, inR, tone } = T;
  const names = new Map();
  T.seatName = (key) => names.get(key) || key;
  T.frameOf = (r) => r.frames.find((f) => f.timeframe === T.view) || null;

  const JOB = { rust: "Model Rust", boost: "Model candle", oof: "Tebakan model candle" };
  const jobName = (job) => { const [kind, ...rest] = job.split(" "); return `${JOB[kind] || kind} ${rest.join(" ")}`; };

  T.drawNow = (r, feed) => {
    const loop = r.loop || {}, cfg = r.config, training = r.training || {};
    const state = !r.symbol ? "Belum dimulai" : cfg.running ? `Berjalan di ${r.symbol}` : "Berhenti";
    const say = !r.symbol ? `Pilih simbol, lalu tekan Start. AI memutuskan setiap bar tutup di ${r.timeframes.join(", ")}, mulai dari trade uji.`
      : loop.error ? `Gagal: ${loop.error}` : cfg.running ? `Setiap bar tutup diputuskan sendiri-sendiri di ${r.timeframes.join(", ")}, terus berulang.`
        : "Trade yang masih terbuka tetap diikuti sampai selesai.";
    const learning = training.running ? `Latihan berjalan: ${jobName(training.running.job)}.` : training.waiting ? `Latihan menunggu: ${training.waiting}.` : "";
    T.redraw("now", [state, say, loop.error, r.hearing, learning, feed], () => [
      h("p", { class: "state" }, h("i", { class: cfg.running ? "on" : "", "aria-hidden": "true" }), state),
      h("p", { class: loop.error ? "bad" : null, role: "status" }, say),
      feed ? h("p", { class: "hint" }, feed) : null,
      r.hearing ? h("p", { class: "hint" }, "Sidang hasil sedang berjalan.") : null,
      learning ? h("p", { class: "hint" }, learning) : null]);
  };

  T.drawCouncil = (r) => {
    const c = r.council;
    for (const s of (c && c.seats) || []) names.set(s.key, s.label);
    T.redraw("council-body", c, () => {
      if (!c || !c.last) return h("p", { class: "hint" }, "Belum ada ronde. Dewan bersidang saat bar tutup setelah Start.");
      const votes = new Map(c.last.votes.map((v) => [v.seat, v]));
      return [
        h("p", null, h("b", { class: c.last.decision }, T.SIDE[c.last.decision] || c.last.decision), ` di ${c.timeframe}, ${T.when(c.last.asked_at)}. ${T.sentence(c.last.why)}`),
        h("ul", { class: "seats" }, c.seats.map((s) => {
          const v = votes.get(s.key) || {};
          return h("li", null, h("div", { class: "head" }, h("b", null, s.label), h("span", { class: v.side }, T.SIDE[v.side] || "Tidak menjawab")),
            h("p", null, v.why || v.error || "-"), h("p", { class: "hint" }, `Bobot ${T.fixed(s.weight)}`));
        })),
        h("p", { class: "hint" }, c.max_calls_day ? `${c.calls_today} dari ${c.max_calls_day} panggilan model terpakai hari ini.` : `${c.calls_today} panggilan model hari ini, tanpa batas.`)];
    });
  };

  T.drawRust = (r) => {
    const f = T.frameOf(r) || {}, m = f.model, live = f.rust, done = ((r.training || {}).log || []).filter((x) => x.job.startsWith("rust")).slice(-4).reverse();
    T.redraw("rust-body", [T.view, m, live, done], () => [
      m ? [h("p", null, h("b", { class: m.exam.passed ? "good" : "" }, `${f.timeframe}: ${m.exam.passed ? "lolos ujian" : "belum lolos ujian"}. `), m.exam.verdict),
        h("dl", { class: "facts" },
          h("div", null, h("dt", null, "Trade ujian"), h("dd", null, m.exam.trades ?? "-")),
          h("div", null, h("dt", null, "Win rate"), h("dd", null, T.percent(m.exam.win_rate))),
          h("div", null, h("dt", null, "Total ujian"), h("dd", { class: tone(m.exam.sum_r) }, inR(m.exam.sum_r))),
          h("div", null, h("dt", null, "Ronde latihan"), h("dd", null, m.rounds))),
        h("p", { class: "hint" }, `Di ujian yang sama, selalu beli ${inR(m.exam.always_buy_sum_r)} dan selalu jual ${inR(m.exam.always_sell_sum_r)}. Dilatih ${T.when(m.trained_at)}.`)]
        : h("p", { class: "hint" }, `Belum ada model untuk ${T.view}. Latihan membuatnya sendiri selama server jalan.`),
      live ? h("p", null, live.best ? `Bar terakhir: ${live.best.name}, peluang ${T.percent(live.best.p_win)}.` : `Bar terakhir: ${live.reason || "tanpa pendapat"}.`) : null,
      done.length ? h("ul", { class: "log" }, done.map((x) => h("li", null, h("b", null, `${T.when(x.at)}, ${jobName(x.job)}`), ` ${x.note || (x.ok ? "selesai" : "gagal")}`))) : null]);
  };

  // ---------------------------------------------------------------- the rules, asked for when the part is opened
  async function loadRules() {
    try {
      const r = await T.api("/api/quant/ai/rules");
      const record = (x) => `Benar ${x.right} dari ${x.uses} dengan aturan ini, ${x.right_without} dari ${x.without} tanpa aturan ini.`;
      T.redraw("rules-body", r, () => [
        r.rules.length ? h("ul", { class: "seats" }, r.rules.map((x) => h("li", null, h("div", { class: "head" }, h("b", null, T.seatName(x.seat)), h("span", null, x.kind)),
          h("p", null, x.text), h("p", { class: "hint" }, record(x))))) : h("p", { class: "hint" }, "Belum ada aturan."),
        r.dropped.length ? [h("h3", null, "Dihapus karena kalah"), h("ul", { class: "seats" }, r.dropped.map((x) => h("li", null, h("b", null, T.seatName(x.seat)),
          h("p", null, x.text), h("p", { class: "hint" }, record(x)))))] : null]);
    } catch (e) { $("rules-body").replaceChildren(h("p", { role: "alert" }, e.message)); }
  }
  $("rules").addEventListener("toggle", () => { if ($("rules").open) loadRules(); });

  // ---------------------------------------------------------------- the model the seats ask
  let listed = false;
  async function loadModels() {
    if (listed) return;
    $("llm-note").textContent = "Memuat daftar model...";
    try {
      const [cfg, served] = await Promise.all([T.api("/api/quant/llm"), T.api("/api/quant/llm/models")]);
      const known = new Set(served.models);
      $("llm").replaceChildren(h("option", { value: "" }, cfg.default_model || served.default ? `Bawaan (${served.default || cfg.default_model})` : "Bawaan"),
        cfg.model && !known.has(cfg.model) ? h("option", { value: cfg.model }, `${cfg.model} (tidak tersedia)`) : "",
        ...served.groups.map((g) => h("optgroup", { label: g.name }, g.models.map((m) => h("option", { value: m }, m)))));
      $("llm").value = cfg.model;
      $("llm-note").textContent = cfg.model_problem || served.errors.join(" ");
      listed = true;
    } catch (e) { $("llm-note").textContent = e.message; }
  }
  $("council").addEventListener("toggle", () => { if ($("council").open) loadModels(); });
  $("llm").onchange = async () => {
    try {
      const cfg = await T.api("/api/quant/llm", { method: "POST", body: { model: $("llm").value } });
      $("llm-note").textContent = cfg.model_problem || "Tersimpan. Dipakai mulai ronde berikutnya.";
    } catch (e) { $("llm-note").textContent = e.message; listed = false; loadModels(); }
  };
})();
