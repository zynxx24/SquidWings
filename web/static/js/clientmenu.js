/* A client's own buttons in Menu cepat (web/quick_api.py, brain/utils/client_menu.py): photos of bills are read by the
   local OCR one by one, the person looks over the numbers, and they go into the client's CSV. */
(() => {
  'use strict';

  const { $, esc, icon, api, post } = window.SQ;
  const MONTHS = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember'];
  const FIELDS = [['lwbp_start', 'LWBP awal'], ['lwbp_end', 'LWBP akhir'], ['wbp_start', 'WBP awal'], ['wbp_end', 'WBP akhir'],
    ['lwbp_price', 'Tarif LWBP (Rp)'], ['wbp_price', 'Tarif WBP (Rp)'], ['factor', 'Faktor kali meter'], ['total', 'Total tagihan (Rp)']];
  // Per client: the bills on screen. Kept when the panel closes, so nothing typed is lost.
  const work = new Map();
  let host = null;      // { back, close, place } from the quick menu
  let shown = null;     // the work whose form is open
  let nextId = 1;

  const url = (menu, part) => `/api/quick/clients/${encodeURIComponent(menu.id)}/${part}`;
  const open = state => shown === state && $('qc-items');
  const title = item => {
    const { month, year } = item.values;
    return month && year ? `${MONTHS[month - 1] || ''} ${year}` : item.name;
  };

  async function mount(box, controls) {
    host = controls;
    shown = null;
    let menus = [];
    try { menus = (await api('/api/quick/clients')).clients || []; } catch (err) { box.innerHTML = `<p class="qm-error">Menu klien tidak terbaca: ${esc(err.message)}</p>`; return; }
    if (!box.isConnected || !menus.length) return;
    box.innerHTML = menus.map((m, i) => `
      <button type="button" class="qm-card qc-card" data-client="${i}">
        <span class="qm-ico">${icon('doc', 20)}</span>
        <span class="qm-text"><b>${esc(m.client)} · ${esc(m.title)}</b><small>${esc(m.blurb)}</small></span>
        <span class="qm-mode is-direct">Tanpa AI · tanpa token</span>
      </button>`).join('');
    box.querySelectorAll('[data-client]').forEach(b => { b.onclick = () => form(menus[Number(b.dataset.client)]); });
    host.place();
  }

  function form(menu) {
    if (!work.has(menu.id)) work.set(menu.id, { menu, items: [], reading: false, saving: false, accept: false, done: '', error: '' });
    const state = work.get(menu.id);
    state.menu = { ...menu, has_csv: menu.has_csv || state.menu.has_csv };
    shown = state;
    const panel = $('quick-panel');
    panel.innerHTML = `
      <div class="qm-head">
        <button type="button" class="icon-btn icon-small qm-back" aria-label="Kembali ke daftar menu">${icon('back', 16)}</button>
        <span class="qm-head-ico">${icon('doc', 16)}</span>
        <h3 id="quick-title">${esc(menu.client)} · ${esc(menu.title)}</h3>
        <button type="button" class="icon-btn icon-small qm-close" aria-label="Tutup menu cepat">${icon('x', 16)}</button>
      </div>
      <p class="qm-lead">Pilih foto rekening PLN, boleh beberapa sekaligus. Periksa angkanya, lalu simpan.</p>
      <div class="qc-pick">
        <button type="button" class="btn btn-ghost" id="qc-photo">${icon('clip', 15)} Pilih foto</button>
        <button type="button" class="btn btn-ghost" id="qc-manual">Isi manual</button>
        <input id="qc-input" type="file" accept="image/jpeg,image/png,image/webp" multiple hidden>
      </div>
      <div id="qc-items" class="qc-items"></div>
      <p id="qc-note" class="qc-note" role="status"></p>
      <p id="qc-error" class="qm-error" role="alert"></p>
      <div id="qc-foot" class="qm-foot"></div>`;
    panel.querySelector('.qm-back').onclick = host.back;
    panel.querySelector('.qm-close').onclick = host.close;
    $('qc-photo').onclick = () => $('qc-input').click();
    $('qc-input').onchange = e => { addPhotos(state, [...e.target.files]); e.target.value = ''; };
    $('qc-manual').onclick = () => {
      state.items.push({ id: nextId++, name: 'Data baru', status: 'new', values: {}, problems: [], open: true });
      draw(state);
    };
    draw(state);
    $('qc-photo').focus();
  }

  function addPhotos(state, files) {
    Object.assign(state, { done: '', error: '' });
    for (const file of files) state.items.push({ id: nextId++, name: file.name, file, status: 'wait', values: {}, problems: [] });
    draw(state);
    readNext(state);
  }

  async function readNext(state) {     // one at a time: the OCR works on one photo best, and the computer stays usable
    if (state.reading) return;
    state.reading = true;
    for (let item = waiting(state); item; item = waiting(state)) {
      item.status = 'busy';
      draw(state);
      try {
        const found = await api(url(state.menu, 'read'), { method: 'POST', body: item.file });
        Object.assign(item, { values: found.values, problems: found.problems, status: found.problems.length ? 'check' : 'ok', open: found.problems.length > 0 });
      } catch (err) { Object.assign(item, { status: 'error', problems: [err.message] }); }
      delete item.file;
      draw(state);
    }
    state.reading = false;
    draw(state);
  }
  const waiting = state => state.items.find(item => item.status === 'wait');

  const STATUS = { wait: 'Menunggu', busy: 'Membaca foto...', ok: 'Cocok dengan total', check: 'Perlu dicek', new: 'Isi angkanya', edited: 'Diubah', error: 'Gagal' };

  function itemHtml(item) {
    const v = item.values;
    const total = Number(v.total) ? `Rp ${Number(v.total).toLocaleString('en-US')}` : '';
    const head = `<span class="qc-name">${esc(title(item))}</span><span class="qc-total">${total}</span><span class="qc-status" data-status="${item.status}">${STATUS[item.status]}</span>`;
    const drop = `<button type="button" class="icon-btn icon-small qc-drop" aria-label="Buang ${esc(title(item))}">${icon('x', 14)}</button>`;
    const problems = item.problems.map(p => `<p class="qc-problem">${esc(p)}</p>`).join('');
    if (['wait', 'busy', 'error'].includes(item.status)) {
      return `<div class="qc-item" data-item="${item.id}"><div class="qc-row">${head}</div>${item.status === 'busy' ? '' : drop}${problems}</div>`;
    }
    const input = ([key, label]) => `<label><span>${label}</span><input data-field="${key}" inputmode="decimal" autocomplete="off" value="${esc(v[key] ?? '')}"></label>`;
    return `<div class="qc-item" data-item="${item.id}">
      <details ${item.open ? 'open' : ''}><summary class="qc-row">${head}</summary>${problems}
        <div class="qc-fields">
          <label><span>Bulan pemakaian</span><select data-field="month"><option value="">Pilih</option>${MONTHS.map((m, i) => `<option value="${i + 1}" ${Number(v.month) === i + 1 ? 'selected' : ''}>${m}</option>`).join('')}</select></label>
          <label><span>Tahun</span><input data-field="year" inputmode="numeric" autocomplete="off" value="${esc(v.year ?? '')}"></label>
          ${FIELDS.map(input).join('')}
          <label class="qc-wide"><span>No rekening</span><input data-field="account" autocomplete="off" placeholder="123456789012-0126" value="${esc(v.account ?? '')}"></label>
        </div>
        <p class="qm-muted">Tulis angka tanpa pemisah ribuan, titik untuk desimal.</p>
      </details>${drop}</div>`;
  }

  function draw(state) {
    if (!open(state)) return;
    const box = $('qc-items');
    const active = document.activeElement?.dataset?.field && [document.activeElement.closest('[data-item]')?.dataset.item, document.activeElement.dataset.field];
    box.innerHTML = state.items.map(itemHtml).join('');
    box.querySelectorAll('[data-item]').forEach(el => wire(state, el));
    if (active) box.querySelector(`[data-item="${active[0]}"] [data-field="${active[1]}"]`)?.focus();
    foot(state);
    host.place();
  }

  function wire(state, el) {
    const item = state.items.find(i => i.id === Number(el.dataset.item));
    const drop = el.querySelector('.qc-drop');
    if (drop) drop.onclick = () => { state.items = state.items.filter(i => i !== item); draw(state); $('qc-photo').focus(); };
    const details = el.querySelector('details');
    if (details) details.ontoggle = () => { item.open = details.open; };
    el.querySelectorAll('[data-field]').forEach(field => {
      field.oninput = () => {
        item.values[field.dataset.field] = field.value.trim();
        item.status = 'edited';
        el.querySelector('.qc-name').textContent = title(item);
        const status = el.querySelector('.qc-status');
        status.dataset.status = 'edited';
        status.textContent = STATUS.edited;
      };
    });
  }

  const ready = state => state.items.filter(i => ['ok', 'check', 'new', 'edited'].includes(i.status));

  function foot(state) {
    $('qc-note').textContent = state.done;
    $('qc-error').textContent = state.error;
    const count = ready(state).length;
    const doubt = state.error || state.items.some(i => i.status === 'check' && i.problems.length);
    $('qc-foot').innerHTML = `
      ${state.menu.has_csv ? `<a class="btn btn-ghost" href="${url(state.menu, 'csv')}" download>${icon('download', 15)} Unduh CSV</a>` : '<span></span>'}
      ${count && doubt ? `<label class="qc-accept"><input type="checkbox" id="qc-accept" ${state.accept ? 'checked' : ''}> Sudah saya cek ke kertas, simpan walau tidak cocok</label>` : ''}
      <button type="button" class="btn btn-primary qm-run" id="qc-save" ${!count || state.reading || state.saving ? 'disabled' : ''}>${state.saving ? 'Menyimpan...' : `Simpan ke CSV${count ? ` (${count})` : ''}`}</button>`;
    const accept = $('qc-accept');
    if (accept) accept.onchange = () => { state.accept = accept.checked; };
    $('qc-save').onclick = () => save(state);
  }

  async function save(state) {
    const sent = ready(state);
    Object.assign(state, { saving: true, error: '', done: '' });
    foot(state);
    try {
      const result = await post(url(state.menu, 'rows'), { rows: sent.map(i => i.values), accept: state.accept });
      state.items = state.items.filter(i => !sent.includes(i));
      state.menu.has_csv = true;
      state.accept = false;
      state.done = [result.added.length ? `Masuk ke ${result.csv}: ${result.added.join(', ')}.` : '',
        result.skipped.length ? `Sudah ada, tidak ditambah lagi: ${result.skipped.join(', ')}.` : ''].filter(Boolean).join(' ');
    } catch (err) { state.error = err.message; }
    state.saving = false;
    draw(state);
    if (open(state)) $(state.error ? 'qc-error' : 'qc-note').scrollIntoView({ block: 'center' });
  }

  window.SQClients = { mount };
})();
