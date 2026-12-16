/* The test trades: one row per timeframe, the open trade of the chosen one, the gate of ten, the ended ones, and the hearing of each (the twelve seats beside Claude's 5W1H). */
(() => {
  "use strict";

  const T = window.TradePanel;
  const { $, h, inR, tone } = T;
  const FIVE_W = [["apa", "Apa"], ["siapa", "Siapa"], ["kapan", "Kapan"], ["di_mana", "Di mana"], ["mengapa", "Mengapa"], ["bagaimana", "Bagaimana"]];
  const SOURCE = { rust: "Rust", dewan: "Dewan" };
  const cause = (name) => T.CAUSE[name] || name || "-";
  const backers = (t) => (t.sources || []).map((s) => SOURCE[s] || s).join(" + ");
  const price = (v, t) => T.fixed(v, t.digits);

  /* A row of fixed places that fill up, one per trade: the twenty comparisons with Claude. */
  function slots(marks, size, label) {
    return h("ol", { class: "slots", "aria-label": label, style: `--places:${size}` },
      Array.from({ length: size }, (_, i) => h("li", { class: marks[i] ? marks[i].kind : "", title: marks[i] ? marks[i].title : null },
        h("span", { class: "sr-only" }, marks[i] ? marks[i].title : "belum ada"))));
  }

  const markOf = (t) => ({ kind: t.r > 0 ? "won" : t.r < 0 ? "lost" : "flat", title: `${T.SIDE[t.side]} ${T.END[t.status] || ""}, ${inR(t.r)}` });

  /* Every timeframe of the run with its own ten places: the row chooses what the chart and the parts below it show. */
  function drawFrames(r) {
    $("frames").hidden = !r.frames.length;
    T.redraw("frames", [T.view, r.frames.map((f) => [f.last, f.open && [f.open.side, f.open.r_now], f.gate, f.results.sum_r])], () => r.frames.map((f) => {
      const marks = f.last.map(markOf), g = f.gate;
      const says = f.open ? `${T.SIDE[f.open.side]} berjalan${T.missing(f.open.r_now) ? "" : `, ${inR(f.open.r_now)}`}`
        : g.passed ? "Lolos, order boleh dikirim" : `${Math.min(g.trades, g.needed)} dari ${g.needed} trade uji`;
      const row = h("button", { type: "button", class: "frame", "aria-pressed": String(f.timeframe === T.view) },
        h("b", null, f.timeframe),
        h("span", { class: "what" }, h("span", { class: "slots small", "aria-hidden": "true", style: `--places:${g.needed}` },
          Array.from({ length: g.needed }, (_, i) => h("span", { class: marks[i] ? marks[i].kind : "" }))), h("small", null, says)),
        h("span", { class: `end ${tone(f.results.sum_r)}` }, f.results.trades ? inR(f.results.sum_r) : "-"));
      row.onclick = () => T.pickView(f.timeframe);
      return row;
    }));
  }

  function drawOpen(t) {
    $("open").hidden = !t;
    if (!t) return;
    T.redraw("open", [t.id, t.price, t.r_now], () => [
      h("div", { class: "head" }, h("h2", null, `Trade uji ${t.timeframe} berjalan`), h("b", { class: tone(t.r_now) }, T.missing(t.r_now) ? "baru dibuka" : inR(t.r_now))),
      h("dl", { class: "facts" },
        h("div", null, h("dt", null, "Sisi"), h("dd", { class: t.side }, T.SIDE[t.side])),
        h("div", null, h("dt", null, "Entry"), h("dd", null, price(t.entry, t))),
        h("div", null, h("dt", null, "SL"), h("dd", null, price(t.sl, t))),
        h("div", null, h("dt", null, "TP"), h("dd", null, price(t.tp, t)))),
      h("p", null, T.sentence(t.why)),
      h("p", { class: "hint" }, `Dibuka ${T.when(t.opened)}, paling lama sampai ${T.when(t.hold_until)}. ${T.sentence(t.order)}`)]);
  }

  function drawGate(f) {
    $("gate").hidden = !f;
    if (!f) return;
    const g = f.gate, all = f.results, order = f.order;
    T.redraw("gate", [f.timeframe, f.note, g, all, order], () => {
      return [
        h("div", { class: "head" }, h("h2", null, `Syarat order sungguhan ${f.timeframe}`), h("b", { class: g.passed ? "good" : "" }, g.passed ? "Lolos" : "Belum lolos")),
        h("p", null, T.sentence(g.why)),
        f.note ? h("p", { class: "hint" }, T.sentence(f.note)) : null,
        h("dl", { class: "facts" },
          h("div", null, h("dt", null, "Win rate"), h("dd", null, T.percent(all.win_rate))),
          h("div", null, h("dt", null, "Untung / rugi"), h("dd", null, `${all.wins} / ${all.losses}`)),
          h("div", null, h("dt", null, "Total"), h("dd", { class: tone(all.sum_r) }, inR(all.sum_r))),
          h("div", null, h("dt", null, "Rata-rata"), h("dd", { class: tone(all.avg_r) }, inR(all.avg_r)))),
        order.live ? h("p", null, "Ada posisi sungguhan yang sedang diikuti.") : null,
        order.note ? h("p", { class: "hint" }, T.sentence(order.note)) : null];
    });
  }

  function drawLikeness(r) {
    const like = r.likeness;
    const compared = r.trades.filter((t) => t.heard && t.heard.same !== null && t.heard.same !== undefined).slice(0, like.goal).reverse();
    T.redraw("likeness", [like.same, like.of, like.recent, like.reached, like.luck, compared.map((t) => t.id)], () => [
      h("div", { class: "head" }, h("h2", null, "Dewan sama dengan Claude"), h("b", { class: like.reached ? "good" : "" }, `${like.recent} dari ${like.goal}`)),
      slots(compared.map((t) => ({ kind: t.heard.same ? "won" : "lost", title: `Claude ${cause(t.heard.claude)}, dewan ${cause(t.heard.council)}` })),
        like.goal, "Sebab yang disebut dewan dibanding Claude, per trade"),
      h("p", { class: "hint" }, like.of
        ? `${like.same} dari ${like.of} trade dibaca dengan sebab yang sama (${T.percent(like.rate)}). Menebak saja sudah sama di ${T.percent(like.luck)}. Target: minimal ${T.percent(like.share)} di ${like.goal} trade terbaru atau lebih.`
        : "Dibandingkan setelah trade uji pertama kena SL, TP, atau habis waktu.")]);
  }

  const verdict = (t) => {
    if (!t.heard) return t.court_error ? `Sidang ditunda: ${t.court_error}` : "Menunggu sidang";
    if (!t.heard.claude) return t.court_error || "Dewan sudah membaca";
    return `${cause(t.heard.claude)} · ${t.heard.same ? "dewan sama" : `dewan: ${cause(t.heard.council)}`}`;
  };

  function drawTrades(r) {
    T.redraw("trades", r.trades.map((t) => [t.id, t.heard, t.court_error]), () => (r.trades.length
      ? r.trades.map((t) => {
        const row = h("button", { type: "button", class: "trade" },
          h("span", { class: `tag ${t.side}` }, T.SIDE[t.side]),
          h("span", { class: "what" }, h("b", null, `${t.timeframe} ${T.END[t.status] || t.status}, ${backers(t)}`), h("small", null, verdict(t))),
          h("span", { class: "end" }, h("b", { class: tone(t.r) }, inR(t.r)), h("small", null, T.when(t.closed))));
        row.onclick = () => openHearing(t.id);
        return row;
      })
      : h("p", { class: "hint" }, "Belum ada. Trade uji dibuka saat bar tutup dan Rust atau dewan melihat peluang.")));
    T.redraw("causes", r.causes, () => (r.causes.length ? h("table", null,
      h("caption", null, "Sebab menurut Claude"),
      h("thead", null, h("tr", null, h("th", { scope: "col" }, "Sebab"), h("th", { scope: "col" }, "Trade"), h("th", { scope: "col" }, "Untung"), h("th", { scope: "col" }, "Total"))),
      h("tbody", null, r.causes.map((c) => h("tr", null, h("th", { scope: "row" }, cause(c.cause)), h("td", null, c.trades), h("td", null, c.wins),
        h("td", { class: tone(c.sum_r) }, inR(c.sum_r)))))) : null));
  }

  // ---------------------------------------------------------------- one hearing
  async function openHearing(id) {
    $("hearing-body").replaceChildren(h("p", { class: "hint", role: "status" }, "Memuat sidang..."));
    $("hearing").showModal();
    try {
      $("hearing-body").replaceChildren(...hearing(await T.api(`/api/quant/ai/trade/${id}`)).filter(Boolean));
    } catch (e) {
      $("hearing-body").replaceChildren(h("p", { role: "alert" }, e.message));
    }
  }
  $("hearing-close").onclick = () => $("hearing").close();
  $("hearing").addEventListener("click", (e) => { if (e.target === $("hearing")) $("hearing").close(); });

  function hearing(t) {
    const court = t.court || {}, claude = court.teacher || {}, beside = court.compare;
    const top = h("p", null, h("b", { class: t.side }, T.SIDE[t.side]), ` di ${price(t.entry, t)}, ${T.END[t.status] || t.status} di ${price(t.exit, t)}: `,
      h("b", { class: tone(t.r) }, inR(t.r)), ` di ${t.timeframe}. Dibuka ${T.when(t.opened)} karena ${t.why}.`);
    if (!court.seats) return [top, h("p", { class: "hint" }, t.court_error ? `Sidang ditunda: ${t.court_error}. Dicoba lagi setiap setengah jam.` : "Belum disidangkan.")];
    return [top,
      beside ? h("p", { class: `verdict ${beside.same ? "won" : "lost"}` }, beside.same ? `Dewan dan Claude sama: ${cause(beside.claude)}.`
        : `Beda. Claude menyebut ${cause(beside.claude)}, dewan ${beside.council ? cause(beside.council) : "tidak sepakat pada satu sebab"}.`) : null,
      h("h3", null, "Claude, 5W1H"),
      claude.cause ? h("dl", { class: "five" }, FIVE_W.map(([key, label]) => h("div", null, h("dt", null, label), h("dd", null, claude[key]))),
        h("div", null, h("dt", null, "Sebab"), h("dd", null, h("b", null, cause(claude.cause)), claude.cause_why ? `. ${claude.cause_why}` : "")),
        h("div", null, h("dt", null, "Akibat"), h("dd", null, claude.effect)),
        claude.lesson ? h("div", null, h("dt", null, "Pelajaran"), h("dd", null, claude.lesson)) : null)
        : h("p", { class: "hint" }, claude.off ? "Claude dimatikan di pengaturan dewan." : `Claude belum menjawab: ${claude.error || "menunggu"}.`),
      h("h3", null, "Dua belas kursi"),
      h("ul", { class: "seats" }, court.seats.map((s) => {
        const key = (claude.lenses || {})[s.seat], ok = beside ? beside.seats[s.seat] : undefined;
        return h("li", null,
          h("div", { class: "head" }, h("b", null, T.seatName(s.seat)), h("span", { class: ok === true ? "good" : ok === false ? "bad" : "" },
            s.error ? "tidak menjawab" : `${cause(s.cause)}${ok === true ? ", sama" : ok === false ? `, Claude: ${cause(key.cause)}` : ""}`)),
          h("p", null, s.error || [s.why, s.effect].filter(Boolean).join(" ")),
          s.lesson ? h("p", { class: "hint" }, `${s.kept ? "Pelajaran dipakai" : "Pelajaran dicatat"}: ${s.lesson}`) : null);
      }))];
  }

  T.drawResults = (r) => {
    const chosen = T.frameOf(r);
    drawFrames(r);
    drawOpen(chosen ? chosen.open : null);
    drawGate(chosen);
    drawLikeness(r);
    drawTrades(r);
  };
})();
