/* The flow as a program: numbered lines with a keyword each (MULAI, MINTA, AI, BERSAMAAN, JIKA, ULANGI, SELESAI).

   It draws the same S.members the canvas draws. flowsteps.js turns the lines between nodes into steps and back, so
   whatever is changed here shows on the canvas and the other way round. */
(() => {
  'use strict';

  const { $, esc, icon, toast, md, S, fillModelOptions, shortModel, formatTokens, formatSeconds, describeTool, enhanceCode } = window.SQ;
  const T = window.SQSteps;
  const E = window.SQTeam.editor;

  const WORD = { agent: 'AI', gate: 'JIKA', switch: 'PILIH', merge: 'GABUNG', delay: 'TUNGGU', set: 'TULIS', http: 'AMBIL', telegram: 'KIRIM', database: 'CATAT', datatable: 'TABEL' };
  // These open in place; the others have a table, a preview or a test and use the full panel.
  const INLINE = new Set(['agent', 'gate', 'switch', 'delay', 'set', 'merge']);
  const TYPES = [['text', 'Teks pendek'], ['long', 'Teks panjang'], ['number', 'Angka'], ['choice', 'Pilihan']];
  const DONE = new Set(['completed', 'failed', 'cancelled', 'skipped']);

  let tree = null;
  let lines = new Map();    // id -> line number
  let slots = [];           // where a step can be added: { lane, index, where, gate, letter }
  const shown = new Set();  // steps whose result is open

  /* ── What a step says ────────────────────────────── */
  const quote = text => `"${String(text || '').trim() || '…'}"`;
  function conditionText(c) {
    switch (c.mode || 'contains') {
      case 'contains': return `hasilnya berisi ${quote(c.value)}`;
      case 'not_contains': return `hasilnya tidak berisi ${quote(c.value)}`;
      case 'equals': return `hasilnya sama persis dengan ${quote(c.value)}`;
      case 'regex': return `hasilnya cocok dengan pola ${quote(c.value)}`;
      case 'empty': return 'hasilnya kosong';
      case 'time': return `sekarang jam ${c.start || '--:--'} sampai ${c.end || '--:--'}`;
      case 'ai': return `AI menjawab ya untuk ${quote(c.value)}`;
      default: return 'syarat terpenuhi';
    }
  }
  function waitText(seconds) {
    const s = Number(seconds) || 0;
    return s >= 60 && s % 60 === 0 ? `${s / 60} menit` : `${s} detik`;
  }
  function summary(member) {
    const c = member.config || {};
    const name = `<b>${esc(member.name || 'Tanpa nama')}</b>`;
    switch (E.kindOf(member)) {
      case 'agent': {
        const job = (member.instructions || '').trim().split('\n')[0] || member.role || '';
        return `${name} <span class="ln-more">${esc(job) || 'belum diberi tugas'}</span>`;
      }
      case 'gate': return E.conditionsOf(c).map(x => esc(conditionText(x))).join(` <i>${c.combine === 'or' ? 'atau' : 'dan'}</i> `) || 'syarat belum diisi';
      case 'switch': return `jalur yang cocok <span class="ln-more">${esc(member.name || '')}</span>`;
      case 'delay': return esc(waitText(c.seconds));
      case 'merge': return c.mode === 'all' ? 'tunggu semua jalur selesai' : 'lanjut dari jalur mana pun yang sampai';
      case 'set': return `${name} <span class="ln-more">${esc((c.text || '').split('\n')[0])}</span>`;
      case 'telegram': return `ke Telegram <span class="ln-more">${esc(c.chat_id ? `chat ${c.chat_id}` : 'chat kamu')}</span>`;
      default: return `${name} <span class="ln-more">${esc(E.nodeDetail(member))}</span>`;
    }
  }

  /* ── Drawing ─────────────────────────────────────── */
  function number(part) {
    part.seq.forEach(block => {
      if (block.id) lines.set(block.id, lines.size + 1);
      (block.parallel || block.lanes || []).forEach(number);
    });
  }
  const refName = id => (E.memberById(id) ? `langkah ${lines.get(id) || '?'} (${esc(E.memberById(id).name)})` : 'langkah yang dihapus');

  function slotHtml(lane, index, label, extra = {}) {
    slots.push({ lane, index, ...extra });
    return `<button class="ln-add${label ? ' open' : ''}" type="button" data-slot="${slots.length - 1}" aria-label="${esc(label || 'Sisipkan langkah di sini')}"><span>${icon('plus', 12)}${label ? esc(label) : ''}</span></button>`;
  }

  function stepper(count, attrs, label) {
    return `<span class="ln-count" ${attrs}><button type="button" data-by="-1" aria-label="Kurangi AI" ${count <= 1 ? 'disabled' : ''}>−</button><output aria-label="${esc(label)}">${count} AI</output><button type="button" data-by="1" aria-label="Tambah AI yang bekerja bersamaan">+</button></span>`;
  }

  function stepHtml(block, lane, index, alone) {
    const member = E.memberById(block.id);
    const kind = E.kindOf(member);
    const issues = E.issuesOf(member);
    const open = S.openStep === block.id;
    const no = lines.get(block.id);
    return `<div class="ln" data-step="${esc(block.id)}" data-kind="${esc(kind)}" data-cat="${E.CATEGORY[kind] || 'ai'}">
        <span class="ln-no" aria-hidden="true">${no}</span>
        <div class="ln-card ${open ? 'open' : ''}">
          <div class="ln-head">
            <button class="ln-main" type="button" data-open="${esc(block.id)}" aria-expanded="${open}">
              <span class="visually-hidden">Langkah ${no}: </span><span class="kw">${WORD[kind] || 'LANGKAH'}</span><span class="ln-text">${summary(member)}</span></button>
            ${issues.length ? `<span class="ln-issue" title="${esc(issues.join('\n'))}">${esc(issues[0])}</span>` : ''}
            ${kind === 'agent' ? `<span class="ln-model">${esc(member.model_id === 'auto' || !member.model_id ? 'Auto' : shortModel(member.model_id))}</span>` : ''}
            ${kind === 'agent' && alone ? stepper(1, `data-split="${esc(block.id)}"`, 'Jumlah AI di langkah ini') : ''}
            <span class="ln-tools">
              <button class="icon-btn" type="button" data-move="-1" aria-label="Naikkan langkah ${no}" title="Naikkan" ${index === 0 ? 'disabled' : ''}>↑</button>
              <button class="icon-btn" type="button" data-move="1" aria-label="Turunkan langkah ${no}" title="Turunkan" ${index === lane.seq.length - 1 ? 'disabled' : ''}>↓</button>
              <button class="icon-btn" type="button" data-remove aria-label="Hapus langkah ${no}" title="Hapus">${icon('trash', 14)}</button>
            </span>
          </div>
          <div class="ln-state" hidden><span class="ln-state-text"></span><button class="link-btn" type="button" data-result hidden>Lihat hasil</button></div>
          <div class="ln-out prose" hidden></div>
          ${open ? '<div class="ln-edit"></div>' : ''}
        </div>
      </div>
      ${block.lanes ? lanesHtml(block, member) : ''}`;
  }

  function lanesHtml(block, member) {
    const kind = E.kindOf(member);
    const rules = (member.config || {}).rules || [];
    return block.lanes.map((one, i) => {
      const last = i === block.lanes.length - 1;
      const loop = (S.loops || []).findIndex(l => l.from === block.id && l.branch === one.key);
      // A Switch with two rules has no C: nothing to show unless a line was drawn from it.
      if (kind === 'switch' && !last && i >= rules.length && !one.seq.length && !one.goto && loop < 0) return '';
      const word = kind === 'gate' ? (i ? 'KALAU TIDAK' : 'MAKA') : (last ? 'SELAIN ITU' : 'JIKA');
      const what = kind === 'switch' && !last ? esc(rules[i] ? conditionText(rules[i]) : `jalur ${one.key}`) : '';
      return `<div class="lane" data-cat="logic"><div class="lane-head"><span class="kw">${word}</span>${what ? `<span class="ln-text">${what}</span>` : ''}</div>
        <div class="lane-body">${seqHtml(one, { gate: block.id, letter: one.key, empty: loop < 0 })}
        ${loop >= 0 ? `<p class="ln-note"><span class="kw">ULANGI</span><span>dari ${refName(S.loops[loop].to)}, paling banyak ${Number(S.loops[loop].max) || 3} kali</span>
          <button class="icon-btn" type="button" data-unloop="${loop}" aria-label="Hapus ulangan" title="Hapus ulangan">×</button></p>` : ''}</div></div>`;
    }).join('');
  }

  function parallelHtml(block) {
    const count = block.parallel.length;
    slots.push({ block });
    const key = slots.length - 1;
    const onlyAi = block.parallel.every(one => one.seq.length && one.seq[0].id && E.kindOf(E.memberById(one.seq[0].id)) === 'agent');
    return `<div class="lane para" data-cat="ai"><div class="lane-head"><span class="kw">BERSAMAAN</span>
        <span class="ln-text">${onlyAi ? 'dikerjakan sekaligus, hasilnya dibawa ke langkah berikutnya' : `${count} jalur berjalan sekaligus`}</span>${onlyAi ? stepper(count, `data-group="${key}"`, 'Jumlah AI yang bekerja bersamaan') : ''}</div>
      <div class="lane-body">${block.parallel.map(one => `<div class="para-lane">${seqHtml(one, { quiet: true })}</div>`).join('')}</div></div>`;
  }

  function seqHtml(part, extra = {}) {
    const html = part.seq.map((block, i) => (i || extra.top ? slotHtml(part, i, '', extra) : '')
      + (block.parallel ? parallelHtml(block) : stepHtml(block, part, i, !extra.quiet || part.seq.length > 1))).join('');
    let end = '';
    if (part.goto) end = `<p class="ln-note"><span class="kw">LANJUT</span><span>ke ${refName(part.goto)}</span></p>`;
    else if (part.end) end = '<p class="ln-note"><span class="kw">BERHENTI</span><span>di sini, tanpa langkah lagi</span></p>';
    else if (!part.seq.length && extra.gate) end = '<p class="ln-note quiet">Langsung ke langkah berikutnya.</p>';
    const label = extra.quiet ? '' : extra.top && !part.seq.length ? 'Tambah langkah pertama' : 'Tambah langkah';
    return `${html}${end}${slotHtml(part, part.seq.length, label, extra)}`;
  }

  function startHtml() {
    const schedule = S.schedule || { mode: 'off' };
    const manual = (schedule.mode || 'off') === 'off';
    const when = manual ? 'saat tombol Jalankan ditekan' : `otomatis: ${E.scheduleLabel(schedule)}`;
    const rows = S.inputs.map((q, i) => `<div class="ask" data-ask-row="${i}">
        <input data-q="label" value="${esc(q.label || '')}" maxlength="120" placeholder="Pertanyaannya, misalnya: Topik makalah" aria-label="Pertanyaan ${i + 1}">
        <select data-q="type" aria-label="Jenis isian ${i + 1}">${TYPES.map(([v, l]) => `<option value="${v}" ${v === (q.type || 'text') ? 'selected' : ''}>${l}</option>`).join('')}</select>
        <label class="check"><input type="checkbox" data-q="required" ${q.required ? 'checked' : ''}>Wajib</label>
        <button class="icon-btn" type="button" data-q-remove aria-label="Hapus pertanyaan ${i + 1}" title="Hapus">${icon('trash', 14)}</button>
        ${q.type === 'choice' ? `<input class="ask-wide" data-q="options" value="${esc((q.options || []).join(', '))}" placeholder="Pilihannya, pisahkan dengan koma: Formal, Santai" aria-label="Pilihan pertanyaan ${i + 1}">` : ''}
        ${!manual || q.default ? `<input class="ask-wide" data-q="default" maxlength="2000" value="${esc(q.default || '')}" placeholder="Isi bawaan${manual ? '' : ', dipakai saat berjalan otomatis'}" aria-label="Isi bawaan pertanyaan ${i + 1}">` : ''}
      </div>`).join('');
    return `<div class="ln" data-cat="trigger"><span class="ln-no" aria-hidden="true"></span><div class="ln-card">
        <div class="ln-head"><button class="ln-main" type="button" data-trigger><span class="kw">MULAI</span><span class="ln-text">${esc(when)}</span><span class="visually-hidden">, ubah kapan alur berjalan</span></button>
          <button class="link-btn" type="button" data-trigger>Ubah</button></div></div></div>
      <div class="ln" data-cat="data"><span class="ln-no" aria-hidden="true"></span><div class="ln-card">
        <div class="ln-head static"><span class="kw">MINTA</span><span class="ln-text">${S.inputs.length ? `${S.inputs.length} isian sebelum mulai` : 'satu kotak tugas di bawah. Tambah pertanyaan kalau butuh isian yang lebih jelas.'}</span></div>
        ${rows ? `<div class="asks">${rows}</div>` : ''}
        ${S.inputs.length && !manual ? '<p class="hint ask-hint">Saat berjalan otomatis tidak ada yang mengisi, jadi isi bawaannya yang dipakai.</p>' : ''}
        <button class="btn btn-ghost btn-small ask-add" type="button" data-ask-add>${icon('plus', 12)}Pertanyaan</button></div></div>`;
  }

  function endHtml() {
    const run = S.run;
    const done = run && DONE.has(run.status);
    return `<div class="ln ln-end" data-cat="output"><span class="ln-no" aria-hidden="true"></span><div class="ln-card">
      <div class="ln-head static"><span class="kw">SELESAI</span><span class="ln-text">${done ? 'hasil terakhir' : run ? 'sedang dikerjakan' : 'hasil langkah terakhir muncul di sini'}</span></div>
      <div class="ln-result prose" ${done && (run.result || run.error) ? '' : 'hidden'}></div></div></div>`;
  }

  function looseHtml() {
    if (!tree.loose.length) return '';
    return `<section class="loose"><h3>Belum dipakai</h3><p class="hint">Langkah ini tidak tersambung, jadi tidak dijalankan.</p>
      ${tree.loose.map(id => `<div class="loose-row" data-loose="${esc(id)}"><span>${esc(E.memberById(id).name)}</span>
        <button class="btn btn-ghost btn-small" type="button" data-use>Pasang di akhir</button><button class="icon-btn" type="button" data-remove aria-label="Hapus ${esc(E.memberById(id).name)}">${icon('trash', 14)}</button></div>`).join('')}</section>`;
  }

  function render() {
    if (S.tab !== 'steps' || S.page !== 'editor' || !S.trigger) return;
    const box = $('prog');
    if (box.contains(document.activeElement) && document.activeElement.matches('input, textarea, select') && !S.stepsForce) return;
    S.stepsForce = false;
    tree = T.read({ members: S.members, starts: S.starts });
    lines = new Map();
    slots = [];
    number(tree);
    const ai = [...lines.keys()].filter(id => E.kindOf(E.memberById(id)) === 'agent').length;
    box.innerHTML = `<header class="prog-head"><p><b>${ai}</b> AI <span>·</span> <b>${lines.size}</b> langkah</p><p class="hint">Dibaca dari atas ke bawah. Klik satu langkah untuk mengubahnya.</p></header>
      ${startHtml()}${seqHtml(tree, { top: true })}${endHtml()}${looseHtml()}`;
    bind(box);
    paint();
  }
  const redraw = () => { S.stepsForce = true; render(); };

  /* ── Changing ────────────────────────────────────── */
  function commit() {
    const out = T.write(tree, S.members, S.loops || []);
    S.members = out.members;
    S.starts = out.starts;
    S.loops = out.loops;
    E.autoLayout(true);
    S.fitted = false;
    S.stepsForce = true;
    E.afterChange();
  }

  function freshMember(kind, from = null) {
    const preset = E.NODE_DEFAULTS[kind];
    const base = from ? from.name.replace(/ \d+$/, '') : preset.name;
    const taken = new Set(S.members.map(m => m.name));
    let name = base;
    for (let n = 2; taken.has(name); n += 1) name = `${base} ${n}`;
    const member = {
      id: E.newId(), kind, name, role: from ? from.role : preset.role || name, model_id: kind === 'agent' ? (from ? from.model_id : E.defaultModel()) : '',
      instructions: from ? from.instructions : '', config: E.clone(from ? from.config || {} : preset.config), depends_on: [], branch: '',
    };
    S.members.push(member);
    return member;
  }

  function openAdd(slot) {
    const where = slot.gate ? 'Ditaruh di cabang ini' : 'Ditaruh di posisi yang kamu pilih';
    const earlier = slot.gate ? [...lines.keys()].filter(id => E.isAncestor(id, E.memberById(slot.gate))) : [];
    const looped = slot.gate && (S.loops || []).some(l => l.from === slot.gate && l.branch === slot.letter);
    const extra = [{ kind: 'together', label: 'Beberapa AI bersamaan', desc: 'Dua AI atau lebih bekerja sekaligus. Jumlahnya bisa ditambah.', cat: 'ai' }];
    if (earlier.length && !looped) extra.push({ kind: 'again', label: 'Ulangi dari langkah sebelumnya', desc: 'Kembali ke langkah sebelum syarat ini, paling banyak 3 kali.', cat: 'logic' });
    E.openCreator({ where, extra, from: null, insert: kind => insert(slot, kind, earlier) });
  }

  function insert(slot, kind, earlier) {
    E.checkpoint();
    if (kind === 'again') {
      S.loops = [...(S.loops || []), { from: slot.gate, branch: slot.letter, to: earlier[earlier.length - 1], max: 3 }];
      S.openStep = slot.gate;
      commit();
      toast('Langkah sebelumnya akan diulang. Jumlah dan titik ulangnya bisa diubah di syarat ini.');
      return;
    }
    const first = freshMember(kind === 'together' ? 'agent' : kind);
    const block = kind === 'together'
      ? { parallel: [{ seq: [{ id: first.id }] }, { seq: [{ id: freshMember('agent', first).id }] }] }
      : T.blockOf(first.id, kind);
    slot.lane.seq.splice(slot.index, 0, block);
    delete slot.lane.end;
    S.openStep = INLINE.has(E.kindOf(first)) ? first.id : null;
    commit();
    if (S.openStep) document.querySelector(`#prog [data-step="${CSS.escape(first.id)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
    else E.openNdv(first.id);
  }

  function removeStep(id) {
    const at = T.find(tree, id);
    const inside = at ? T.idsIn(at.block).length - 1 : 0;
    const name = E.memberById(id).name;
    if (inside && !confirm(`Hapus "${name}" beserta ${inside} langkah di dalamnya?`)) return;
    E.checkpoint();
    const gone = new Set(T.remove(tree, id));
    S.members = S.members.filter(m => !gone.has(m.id));
    if (gone.has(S.openStep)) S.openStep = null;
    commit();
  }

  function changeCount(block, by) {
    if (by > 0) {
      E.checkpoint();
      const last = block.parallel[block.parallel.length - 1].seq[0];
      block.parallel.push({ seq: [{ id: freshMember('agent', E.memberById(last.id)).id }] });
      commit();
      return;
    }
    const lane = block.parallel[block.parallel.length - 1];
    const ids = lane.seq.flatMap(T.idsIn);
    if (ids.length > 1 && !confirm(`Jalur terakhir berisi ${ids.length} langkah. Hapus semuanya?`)) return;
    E.checkpoint();
    const gone = new Set(ids.flatMap(id => T.remove(tree, id)));
    S.members = S.members.filter(m => !gone.has(m.id));
    commit();
  }

  function split(id) {
    const at = T.find(tree, id);
    if (!at) return;
    E.checkpoint();
    at.lane.seq[at.index] = { parallel: [{ seq: [at.block] }, { seq: [{ id: freshMember('agent', E.memberById(id)).id }] }] };
    commit();
  }

  /* ── Questions ───────────────────────────────────── */
  const slug = text => text.normalize('NFKD').replace(/[^ -~]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40);
  function bindAsks(box) {
    box.querySelector('[data-ask-add]').onclick = () => {
      E.checkpoint();
      S.inputs.push({ key: '', label: '', type: 'text', required: true, default: '', fresh: true });
      E.markDirty();
      E.renderForm();
      redraw();
      box.querySelector('.ask:last-child [data-q="label"]')?.focus();
    };
    box.querySelectorAll('[data-ask-row]').forEach(row => {
      const q = S.inputs[Number(row.dataset.askRow)];
      const touch = key => { E.checkpoint(`ask-${row.dataset.askRow}-${key}`); E.markDirty(); };
      row.querySelector('[data-q="label"]').oninput = e => {
        touch('label');
        q.label = e.target.value;
        // The name follows the question until a step uses it.
        const used = q.key && JSON.stringify(S.members).includes(`{{form.${q.key}}}`);
        if (!q.key || (q.fresh && !used)) {
          const base = slug(q.label);
          const taken = key => S.inputs.some(other => other !== q && other.key === key);
          let key = base;
          for (let n = 2; base && taken(key); n += 1) key = `${base.slice(0, 36)}_${n}`;
          q.key = key;
        }
      };
      row.querySelector('[data-q="label"]').onchange = () => E.renderForm();
      row.querySelector('[data-q="type"]').onchange = e => { touch('type'); q.type = e.target.value; e.target.blur(); E.renderForm(); redraw(); };
      row.querySelector('[data-q="required"]').onchange = e => { touch('required'); q.required = e.target.checked; E.renderForm(); };
      const options = row.querySelector('[data-q="options"]');
      if (options) { options.oninput = () => { touch('options'); q.options = options.value.split(',').map(x => x.trim()).filter(Boolean); }; options.onchange = () => E.renderForm(); }
      const preset = row.querySelector('[data-q="default"]');
      if (preset) { preset.oninput = () => { touch('default'); q.default = preset.value; }; preset.onchange = () => E.renderForm(); }
      row.querySelector('[data-q-remove]').onclick = () => { E.checkpoint(); S.inputs.splice(S.inputs.indexOf(q), 1); E.markDirty(); E.renderForm(); redraw(); };
    });
  }

  /* ── One step, opened in place ───────────────────── */
  function agentEditor(box, member) {
    const extra = (tree.also[member.id] || []).filter(x => lines.has(x.from));
    const reach = new Set(T.linesOf(tree).filter(e => e.to === member.id).map(e => e.from));
    const earlier = [...lines.keys()].filter(id => lines.get(id) < lines.get(member.id) && !reach.has(id) && !extra.some(x => x.from === id) && !T.LETTERS[E.kindOf(E.memberById(id))]);
    const asks = S.inputs.filter(q => q.key);
    box.innerHTML = `<div class="edit-row"><label class="field"><span>Nama</span><input data-name value="${esc(member.name)}" maxlength="60"></label>
        <label class="field"><span>Model</span><select data-model></select></label></div>
      <label class="field"><span>Tugasnya</span><textarea data-job rows="5" maxlength="4000" placeholder="Tulis seperti menyuruh orang. Contoh: Cari 5 sumber tentang topik ini, lalu tulis ringkasannya satu kalimat per sumber.">${esc(member.instructions)}</textarea></label>
      ${asks.length ? `<div class="chips-row"><small>Sisipkan isian:</small>${asks.map(q => `<button class="chip-btn" type="button" data-put="{{form.${esc(q.key)}}}">${esc(q.label)}</button>`).join('')}</div>` : ''}
      <div class="reads"><small>Membaca hasil:</small><span class="read-chip">${reach.has(T.TRIGGER) ? 'tugas dan isian awal' : 'langkah sebelumnya'}</span>
        ${extra.map(x => `<span class="read-chip">langkah ${lines.get(x.from)}, ${esc(E.memberById(x.from).name)}<button type="button" data-unread="${esc(x.from)}" aria-label="Berhenti membaca hasil ${esc(E.memberById(x.from).name)}">×</button></span>`).join('')}
        ${earlier.length ? `<select data-read aria-label="Baca juga hasil langkah lain"><option value="">+ baca juga…</option>${earlier.map(id => `<option value="${esc(id)}">langkah ${lines.get(id)}, ${esc(E.memberById(id).name)}</option>`).join('')}</select>` : ''}</div>
      <div class="edit-foot"><button class="btn btn-ghost btn-small" type="button" data-full>Pengaturan lengkap</button><button class="btn btn-primary btn-small" type="button" data-close>Selesai</button></div>`;
    fillModelOptions(box.querySelector('[data-model]'), member.model_id || 'auto', true);
    const job = box.querySelector('[data-job]');
    const save = (key, value) => { E.checkpoint(`field-${member.id}-${key}`); member[key] = value; E.markDirty(); E.refreshNodeCard(member); refreshLine(member); };
    box.querySelector('[data-name]').oninput = e => save('name', e.target.value.slice(0, 60));
    box.querySelector('[data-model]').onchange = e => save('model_id', e.target.value);
    job.oninput = () => save('instructions', job.value);
    box.querySelectorAll('[data-put]').forEach(button => {
      button.onmousedown = e => e.preventDefault();
      button.onclick = () => { job.setRangeText(button.dataset.put, job.selectionStart, job.selectionEnd, 'end'); job.focus(); save('instructions', job.value); };
    });
    box.querySelectorAll('[data-unread]').forEach(button => {
      button.onclick = () => { E.checkpoint(); tree.also[member.id] = tree.also[member.id].filter(x => x.from !== button.dataset.unread); commit(); };
    });
    const read = box.querySelector('[data-read]');
    if (read) read.onchange = () => { if (!read.value) return; E.checkpoint(); (tree.also[member.id] ||= []).push({ from: read.value, letter: '' }); read.blur(); commit(); };
  }

  function openEditor(line, member) {
    const box = line.querySelector('.ln-edit');
    if (E.kindOf(member) === 'agent') agentEditor(box, member);
    else {
      box.innerHTML = '<div class="ln-params"></div><div class="edit-foot"><button class="btn btn-ghost btn-small" type="button" data-full>Pengaturan lengkap</button><button class="btn btn-primary btn-small" type="button" data-close>Selesai</button></div>';
      const params = box.querySelector('.ln-params');
      E.renderParams(params, member);
      params.addEventListener('input', () => refreshLine(member));
      params.addEventListener('change', () => refreshLine(member));
    }
    box.querySelector('[data-full]').onclick = () => E.openNdv(member.id);
    box.querySelector('[data-close]').onclick = () => { S.openStep = null; redraw(); document.querySelector(`#prog [data-open="${CSS.escape(member.id)}"]`)?.focus(); };
  }

  function refreshLine(member) {
    const line = document.querySelector(`#prog [data-step="${CSS.escape(member.id)}"]`);
    if (!line) return;
    line.querySelector('.ln-text').innerHTML = summary(member);
    const model = line.querySelector('.ln-model');
    if (model) model.textContent = member.model_id === 'auto' || !member.model_id ? 'Auto' : shortModel(member.model_id);
    const issues = E.issuesOf(member);
    const mark = line.querySelector('.ln-issue');
    if (mark) { mark.hidden = !issues.length; mark.textContent = issues[0] || ''; }
  }

  function bind(box) {
    bindAsks(box);
    box.querySelectorAll('[data-trigger]').forEach(b => { b.onclick = () => E.openNdv(T.TRIGGER); });
    box.querySelectorAll('[data-slot]').forEach(b => { b.onclick = () => openAdd(slots[Number(b.dataset.slot)]); });
    box.querySelectorAll('[data-group]').forEach(el => el.querySelectorAll('[data-by]').forEach(b => { b.onclick = () => changeCount(slots[Number(el.dataset.group)].block, Number(b.dataset.by)); }));
    box.querySelectorAll('[data-split] [data-by="1"]').forEach(b => { b.onclick = () => split(b.closest('[data-split]').dataset.split); });
    box.querySelectorAll('[data-unloop]').forEach(b => { b.onclick = () => { E.checkpoint(); S.loops.splice(Number(b.dataset.unloop), 1); commit(); }; });
    box.querySelectorAll('[data-step]').forEach(line => {
      const id = line.dataset.step;
      const member = E.memberById(id);
      line.querySelector('[data-open]').onclick = () => {
        if (!INLINE.has(E.kindOf(member))) { E.openNdv(id); return; }
        S.openStep = S.openStep === id ? null : id;
        redraw();
        const again = document.querySelector(`#prog [data-step="${CSS.escape(id)}"]`);
        (again?.querySelector('[data-job]') || again?.querySelector('[data-open]'))?.focus({ preventScroll: true });
      };
      line.querySelectorAll('[data-move]').forEach(b => {
        b.onclick = () => {
          E.checkpoint();
          if (!T.move(tree, id, Number(b.dataset.move))) return;
          commit();
          document.querySelector(`#prog [data-step="${CSS.escape(id)}"] [data-move="${b.dataset.move}"]`)?.focus();
        };
      });
      line.querySelector('[data-remove]').onclick = () => removeStep(id);
      line.querySelector('[data-result]').onclick = () => { if (shown.has(id)) shown.delete(id); else shown.add(id); paint(); };
      if (line.querySelector('.ln-edit')) openEditor(line, member);
    });
    box.querySelectorAll('[data-loose]').forEach(row => {
      const id = row.dataset.loose;
      row.querySelector('[data-use]').onclick = () => {
        E.checkpoint();
        tree.loose = tree.loose.filter(x => x !== id);
        tree.seq.push(T.blockOf(id, E.kindOf(E.memberById(id))));
        commit();
      };
      row.querySelector('[data-remove]').onclick = () => removeStep(id);
    });
  }

  /* ── The run, line by line ───────────────────────── */
  function stateText(agent) {
    if (agent.status === 'running' && agent.activity) {
      const { verb, target } = describeTool(agent.activity.name, agent.activity.detail);
      return `${verb} ${target}`.trim();
    }
    const bits = [agent.error ? `Gagal: ${agent.error}` : agent.note || E.STATUS[agent.status] || agent.status];
    if (agent.completed_at && agent.started_at && agent.status !== 'running') bits.push(formatSeconds((agent.completed_at - agent.started_at) * 1000));
    if (agent.tokens) bits.push(`${formatTokens(agent.tokens)} token`);
    return bits.join(' · ');
  }

  function fill(box, text) {
    if (box.dataset.text === String(text.length) + text.slice(-40)) return;
    box.dataset.text = String(text.length) + text.slice(-40);
    box.innerHTML = md(text);
    enhanceCode(box);
  }

  function paint() {
    if (S.tab !== 'steps' || S.page !== 'editor' || !tree) return;
    const box = $('prog');
    box.querySelectorAll('[data-step]').forEach(line => {
      const agent = E.runState(line.dataset.step);
      line.dataset.status = agent ? agent.status : '';
      const state = line.querySelector('.ln-state');
      state.hidden = !agent || agent.status === 'queued';
      if (!agent) return;
      line.querySelector('.ln-state-text').textContent = stateText(agent);
      const has = agent.status === 'completed' && Boolean(agent.content);
      const open = has && shown.has(line.dataset.step);
      const button = line.querySelector('[data-result]');
      button.hidden = !has;
      button.textContent = open ? 'Tutup hasil' : 'Lihat hasil';
      const out = line.querySelector('.ln-out');
      out.hidden = !open;
      if (open) fill(out, agent.content);
    });
    const end = box.querySelector('.ln-end');
    if (!end) return;
    const run = S.run;
    const done = Boolean(run && DONE.has(run.status));
    end.dataset.status = run ? run.status : '';
    end.querySelector('.ln-text').textContent = done ? (run.error ? 'berhenti dengan masalah' : 'hasilnya') : run ? 'sedang dikerjakan…' : 'hasil langkah terakhir muncul di sini';
    const result = end.querySelector('.ln-result');
    const text = done ? [run.error ? `**${run.error}**` : '', run.result || ''].filter(Boolean).join('\n\n') : '';
    result.hidden = !text;
    if (text) fill(result, text);
  }

  window.SQTeamSteps = { render, paint };
})();
