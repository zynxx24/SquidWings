/* Database page: the harness's own SQLite databases (rust/core/src/db/ through web/db_api.py).

   Left: databases and their tables (yours, then the harness's own stores, read-only). Right: what is open.
   A database has Tabel, Desain (cards you drag, relations you draw from a column's dot to another table's column),
   SQL and Operasi. A table has Data (a grid: double-click, Enter or the menu edits a cell), Struktur (drag the
   handle to reorder columns), SQL and Operasi. Every item has a menu on right-click, long press, or Shift+F10.
   A CSV, JSON or SQL file dropped anywhere is imported. Every name from the server is escaped before it is shown. */
(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const enc = encodeURIComponent;
  const fmt = n => Number(n || 0).toLocaleString('id-ID');
  const bytes = n => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n || 0} B`);
  const PIN_KEY = 'router-pin';
  const HISTORY_KEY = 'db:sql-history';
  const TYPES = ['INTEGER', 'TEXT', 'REAL', 'NUMERIC', 'BLOB', 'BOOLEAN', 'DATE', 'DATETIME', 'VARCHAR(255)'];
  const OPS = [['contains', 'berisi'], ['=', '='], ['!=', '≠'], ['>', '>'], ['<', '<'], ['>=', '≥'], ['<=', '≤'], ['starts', 'diawali'], ['ends', 'diakhiri'], ['empty', 'kosong'], ['not_empty', 'tidak kosong'], ['null', 'NULL'], ['not_null', 'bukan NULL']];
  const RULES = ['NO ACTION', 'CASCADE', 'SET NULL', 'RESTRICT', 'SET DEFAULT'];
  const PAGE = 50;
  const ICON = {
    table: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 10v10"/></svg>',
    view: '<svg viewBox="0 0 24 24"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
    db: '<svg viewBox="0 0 24 24"><ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 1.7 3.6 3 8 3s8-1.3 8-3v-13"/></svg>',
    chev: '<svg class="db-chev" viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>',
    lock: '<svg class="db-lock" viewBox="0 0 24 24"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
    plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
    grip: '<svg viewBox="0 0 24 24"><path d="M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01" stroke-width="3"/></svg>',
    dots: '<svg viewBox="0 0 24 24"><path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3"/></svg>',
    search: '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    filter: '<svg viewBox="0 0 24 24"><path d="M4 5h16l-6 7v6l-4 2v-8z"/></svg>',
    x: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>',
    play: '<svg viewBox="0 0 24 24"><path d="M7 5v14l11-7z"/></svg>',
    edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg>',
    download: '<svg viewBox="0 0 24 24"><path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/></svg>',
    upload: '<svg viewBox="0 0 24 24"><path d="M12 20V9m-5 5 5-5 5 5M5 4h14"/></svg>',
  };

  const S = { dbs: [], system: [], tables: {}, expanded: new Set(), db: '', table: '', tab: '', filter: '',
    grid: null, sort: '', desc: false, search: '', filters: [], offset: 0, picked: new Set(), sel: null, design: null };

  /* ── Server ───────────────────────────────────────── */
  const pin = () => { try { return sessionStorage.getItem(PIN_KEY) || ''; } catch { return ''; } };
  async function request(url, options = {}, retried = false) {
    const headers = { ...options.headers };
    if (pin()) headers['X-Router-Pin'] = pin();
    window.SquidPage?.begin?.();
    let response;
    try { response = await fetch(url, { ...options, headers }); } finally { window.SquidPage?.end?.(); }
    const data = await response.json().catch(() => ({}));
    if (response.status === 403 && !retried) {
      const got = await ask({ title: 'PIN router', text: 'Mengubah database dari luar komputer ini butuh PIN router (sama dengan halaman Router).', ok: 'Lanjut', fields: [{ name: 'pin', label: 'PIN', type: 'password' }] });
      if (got && got.pin) { try { sessionStorage.setItem(PIN_KEY, got.pin); } catch { /* private window */ } return request(url, options, true); }
    }
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Gagal (HTTP ${response.status}).`);
    return data;
  }
  const api = (action, body = {}) => request('/api/db/call', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, ...body }) });
  async function attempt(fn, done) {
    try { const out = await fn(); if (done) toast(typeof done === 'function' ? done(out) : done); return out; } catch (err) { toast(err.message, true); return null; }
  }

  let toastTimer = 0;
  function toast(text, bad = false) {
    const box = $('db-toast');
    box.textContent = text;
    box.style.background = bad ? 'var(--err)' : '';
    box.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.remove('show'), bad ? 5200 : 2600);
  }

  /* ── Dialogs ──────────────────────────────────────── */
  /* ask({title, text, fields, ok, danger, wide, html, mount}) → values or null. A field: {name, label, type, value,
     options:[[v,l]], hint, placeholder}. `html` replaces the fields; `mount(form)` wires it, and its `collect()`
     answer (or null to stay open) becomes the result. */
  function ask({ title, text = '', fields = [], ok = 'Simpan', danger = false, wide = false, html = '', mount = null }) {
    const dialog = $('db-dialog');
    dialog.className = `db-dialog${wide ? ' wide' : ''}`;
    const field = f => {
      if (f.type === 'check') return `<label class="db-check"><input type="checkbox" name="${esc(f.name)}" ${f.value ? 'checked' : ''}>${esc(f.label)}</label>`;
      const input = f.options
        ? `<select name="${esc(f.name)}">${f.options.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(f.value ?? '') ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>`
        : f.type === 'area' ? `<textarea name="${esc(f.name)}" placeholder="${esc(f.placeholder || '')}">${esc(f.value ?? '')}</textarea>`
          : `<input name="${esc(f.name)}" type="${esc(f.type || 'text')}" value="${esc(f.value ?? '')}" placeholder="${esc(f.placeholder || '')}" ${f.list ? `list="dl-${esc(f.name)}"` : ''} autocomplete="off">${f.list ? `<datalist id="dl-${esc(f.name)}">${f.list.map(v => `<option value="${esc(v)}">`).join('')}</datalist>` : ''}`;
      return `<label class="db-field"><span>${esc(f.label)}</span>${input}${f.hint ? `<small>${esc(f.hint)}</small>` : ''}</label>`;
    };
    dialog.innerHTML = `<form method="dialog"><header><h2 id="db-dialog-title">${esc(title)}</h2>${text ? `<p>${esc(text)}</p>` : ''}</header>
      <div class="db-fields">${html || fields.map(field).join('')}</div>
      <footer><button type="button" class="btn" value="cancel" data-cancel>Batal</button><button type="submit" class="btn ${danger ? 'danger' : 'primary'}" value="ok">${esc(ok)}</button></footer></form>`;
    const form = dialog.querySelector('form');
    const wired = mount ? mount(form) : null;
    return new Promise(resolve => {
      let answered = false;
      const finish = value => { if (answered) return; answered = true; dialog.close(); resolve(value); };
      form.querySelector('[data-cancel]').onclick = () => finish(null);
      dialog.oncancel = e => { e.preventDefault(); finish(null); };
      form.onsubmit = e => {
        e.preventDefault();
        if (wired && wired.collect) { const value = wired.collect(); if (value !== null) finish(value); return; }
        const out = {};
        fields.forEach(f => { const el = form.elements[f.name]; out[f.name] = f.type === 'check' ? el.checked : el.value; });
        finish(out);
      };
      dialog.showModal();
      (form.querySelector('input:not([type="checkbox"]), select, textarea') || form.querySelector('[type="submit"]')).focus();
    });
  }
  const sure = (title, text, ok = 'Hapus') => ask({ title, text, ok, danger: true }).then(Boolean);

  /* ── Navigation (#/db/table/tab) ──────────────────── */
  function go(db = '', table = '', tab = '') {
    const parts = [db, table, tab].filter((x, i, all) => x || all.slice(i + 1).some(Boolean)).map(enc);
    const hash = parts.length ? `#/${parts.join('/')}` : '#/';
    if (location.hash === hash) route(); else location.hash = hash;
  }
  function route() {
    const [db = '', table = '', tab = ''] = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
    const changed = db !== S.db || table !== S.table;
    S.db = db; S.table = table;
    S.tab = tab || (table ? 'data' : db ? 'tables' : '');
    if (changed) { S.sort = ''; S.desc = false; S.search = ''; S.filters = []; S.offset = 0; S.picked.clear(); S.sel = null; }
    if (db) S.expanded.add(db);
    if (db && !S.tables[db] && dbInfo(db)) loadTables(db).then(renderTree, () => { S.tables[db] = []; renderTree(); });
    $('db').dataset.pane = db ? 'main' : 'side';
    renderTree();
    render();
  }
  const isSystem = db => S.system.some(s => s.name === db);
  const dbInfo = db => S.dbs.find(d => d.name === db) || S.system.find(d => d.name === db);

  /* ── Tree ─────────────────────────────────────────── */
  async function loadDbs() {
    const data = await api('databases');
    S.dbs = data.databases; S.system = data.system;
    await Promise.all([...S.expanded].filter(dbInfo).map(loadTables));
  }
  async function loadTables(db) {
    const info = dbInfo(db);
    if (!info || (info.system && !info.exists)) { S.tables[db] = []; return []; }
    S.tables[db] = (await api('tables', { db })).tables;
    info.tables = S.tables[db].length;
    return S.tables[db];
  }
  function node(db, system) {
    const open = S.expanded.has(db.name);
    const q = S.filter.toLowerCase();
    const tables = (S.tables[db.name] || []).filter(t => !q || t.name.toLowerCase().includes(q) || db.name.toLowerCase().includes(q));
    if (q && !db.name.toLowerCase().includes(q) && !tables.length) return '';
    const on = S.db === db.name && !S.table;
    return `<button type="button" class="db-node ${on ? 'on' : ''}" data-db="${esc(db.name)}" aria-expanded="${open}" title="${esc(db.note || db.name)}">${ICON.chev}<span>${esc(db.name)}</span>${system ? ICON.lock : ''}<em>${fmt(db.tables)}</em></button>
      ${open ? (S.tables[db.name] ? tables.map(t => `<button type="button" class="db-node table ${S.db === db.name && S.table === t.name ? 'on' : ''}" data-db="${esc(db.name)}" data-table="${esc(t.name)}">${t.kind === 'view' ? ICON.view : ICON.table}<span>${esc(t.name)}</span><em>${fmt(t.rows)}</em></button>`).join('') || '<p class="db-none">Belum ada tabel.</p>' : '<div class="db-skel"></div>') : ''}`;
  }
  function renderTree() {
    const tree = $('db-tree');
    const focused = document.activeElement && tree.contains(document.activeElement) ? [document.activeElement.dataset.db, document.activeElement.dataset.table] : null;
    tree.innerHTML = `<p class="db-group">Database milikmu</p>${S.dbs.map(d => node(d, false)).join('') || '<p class="db-none">Belum ada. Tekan + untuk membuat.</p>'}
      <p class="db-group">Sistem harness (baca saja)</p>${S.system.map(d => node(d, true)).join('')}`;
    if (focused) tree.querySelector(`[data-db="${CSS.escape(focused[0] || '')}"]${focused[1] ? `[data-table="${CSS.escape(focused[1])}"]` : ':not([data-table])'}`)?.focus({ preventScroll: true });
  }
  $('db-tree').addEventListener('click', async e => {
    const b = e.target.closest('.db-node');
    if (!b) return;
    const { db, table } = b.dataset;
    if (table) { go(db, table); return; }
    const toggle = e.target.closest('.db-chev') || (S.db === db && !S.table);
    if (S.expanded.has(db) && toggle) { S.expanded.delete(db); renderTree(); return; }
    S.expanded.add(db);
    if (!S.tables[db]) { renderTree(); await attempt(() => loadTables(db)); }
    if (toggle && S.db === db) renderTree(); else go(db);
  });
  $('db-filter').addEventListener('input', async e => {
    S.filter = e.target.value.trim();
    if (S.filter) await Promise.all([...S.dbs, ...S.system].filter(d => !S.tables[d.name] && (!d.system || d.exists)).map(d => loadTables(d.name).catch(() => [])));
    if (S.filter) [...S.dbs, ...S.system].forEach(d => S.expanded.add(d.name));
    renderTree();
  });

  /* ── Layout of the right side ─────────────────────── */
  function crumbs() {
    const parts = [`<button type="button" data-go="">Database</button>`];
    if (S.db) parts.push(`<i>/</i><button type="button" data-go="${esc(S.db)}">${esc(S.db)}</button>`);
    if (S.table) parts.push(`<i>/</i><button type="button" data-go="${esc(S.db)}" data-go-table="${esc(S.table)}">${esc(S.table)}</button>`);
    if (S.db && isSystem(S.db)) parts.push('<span class="ro">baca saja</span>');
    $('db-crumbs').innerHTML = parts.join('');
    $('db-back').querySelector('span').textContent = S.table ? S.db : 'Database';
    $('db-back').setAttribute('aria-label', S.table ? `Kembali ke ${S.db}` : 'Kembali ke daftar database');
  }
  $('db-crumbs').addEventListener('click', e => { const b = e.target.closest('[data-go]'); if (b) go(b.dataset.go, b.dataset.goTable || ''); });
  function tabs(list) {
    $('db-tabs').innerHTML = list.map(([key, label]) => `<button type="button" role="tab" data-tab="${key}" aria-selected="${S.tab === key}">${esc(label)}</button>`).join('');
  }
  $('db-tabs').addEventListener('click', e => { const b = e.target.closest('[data-tab]'); if (b) go(S.db, S.table, b.dataset.tab); });
  function body(html, flush = false) {
    const box = $('db-body');
    box.className = `db-body${flush ? ' flush' : ''} db-enter`;
    box.innerHTML = html;
    box.getBoundingClientRect();   // restart the entrance animation
    return box;
  }

  async function render() {
    crumbs();
    if (!S.db) { tabs([]); return home(); }
    if (!dbInfo(S.db)) { tabs([]); body(`<div class="db-empty"><b>Database "${esc(S.db)}" tidak ada</b><span>Mungkin sudah dihapus atau diganti namanya.</span><button type="button" class="btn" data-home>Lihat semua database</button></div>`).querySelector('[data-home]').onclick = () => go(); return null; }
    if (!S.table) {
      tabs([['tables', 'Tabel'], ['design', 'Desain'], ['sql', 'SQL'], ['ops', 'Operasi']]);
      return ({ tables: dbTables, design, sql: sqlView, ops: dbOps }[S.tab] || dbTables)();
    }
    tabs([['data', 'Data'], ['structure', 'Struktur'], ['sql', 'SQL'], ['ops', 'Operasi']]);
    return ({ data: dataView, structure, sql: sqlView, ops: tableOps }[S.tab] || dataView)();
  }

  /* ── Home ─────────────────────────────────────────── */
  const dbCard = d => `<button type="button" class="db-card ${d.system ? 'ro' : ''}" data-open-db="${esc(d.name)}"><b>${esc(d.name)}</b><small>${esc(d.note || 'Database milikmu')}</small>
      <span class="db-meta"><span>${fmt(d.tables)} tabel</span><span>${bytes(d.size)}</span></span></button>`;
  function home() {
    body(`<div class="db-hero"><h1>Database harness</h1><p>Database SQLite milikmu dan milik agent, dijalankan inti Rust SquidWings. Buat tabel dengan klik, isi datanya seperti spreadsheet, tarik garis untuk relasi.</p></div>
      <div class="db-cards"><button type="button" class="db-card add" data-new-db>${ICON.plus}Database baru</button>${S.dbs.map(dbCard).join('')}</div>
      <p class="db-section">Sistem harness</p><div class="db-cards">${S.system.filter(s => s.exists).map(dbCard).join('')}</div>
      <p class="db-note">Database sistem hanya bisa dibaca. Untuk mengolahnya, klik kanan lalu "Salin ke database milikmu".</p>`);
  }
  $('db-body').addEventListener('click', e => {
    const card = e.target.closest('[data-open-db]');
    if (card) go(card.dataset.openDb);
    else if (e.target.closest('[data-new-db]')) newDb();
    else if (e.target.closest('[data-new-table]')) newTable();
    const t = e.target.closest('[data-open-table]');
    if (t) go(S.db, t.dataset.openTable);
  });

  /* ── Database: tables ─────────────────────────────── */
  async function dbTables() {
    body('<div class="db-skel"></div><div class="db-skel"></div>');
    const tables = await attempt(() => loadTables(S.db));
    if (!tables) return;
    renderTree();
    const ro = isSystem(S.db);
    body(`<div class="db-hero"><h1>${esc(S.db)}</h1><p>${fmt(tables.length)} tabel · ${bytes(dbInfo(S.db).size)}${ro ? ' · hanya bisa dibaca' : ''}</p></div>
      <div class="db-cards">${ro ? '' : `<button type="button" class="db-card add" data-new-table>${ICON.plus}Tabel baru</button>`}
      ${tables.map(t => `<button type="button" class="db-card" data-open-table="${esc(t.name)}" data-db="${esc(S.db)}" data-table="${esc(t.name)}"><b>${esc(t.name)}</b><small>${t.kind === 'view' ? 'View' : 'Tabel'}</small><span class="db-meta"><span>${fmt(t.rows)} baris</span><span>${fmt(t.columns)} kolom</span></span></button>`).join('')}</div>
      ${!tables.length && !ro ? '<div class="db-empty"><b>Database ini masih kosong</b><span>Buat tabel pertama, atau seret file CSV ke halaman ini supaya tabelnya dibuat dari file itu.</span></div>' : ''}`);
  }

  async function newDb(template = '') {
    const got = await ask({ title: 'Database baru', text: 'Huruf, angka, _ atau -. Contoh: toko, keuangan_2026.', ok: 'Buat', fields: [{ name: 'name', label: 'Nama database', value: template, placeholder: 'toko' }] });
    if (!got || !got.name.trim()) return;
    if (await attempt(() => api('create_db', { name: got.name.trim() }), `Database ${got.name.trim()} dibuat.`)) { await loadDbs(); go(got.name.trim()); }
  }

  /* ── Column builder (new table, edit column) ──────── */
  const typeOptions = value => [...new Set([...TYPES, ...(value && !TYPES.includes(value) ? [value] : [])])].map(t => `<option ${t === value ? 'selected' : ''}>${esc(t)}</option>`).join('') + `<option value="" ${value === '' ? 'selected' : ''}>(tanpa tipe)</option>`;
  const colRow = c => `<div class="db-col" data-from="${esc(c.from || '')}">
      <button type="button" class="db-handle" aria-label="Seret untuk mengubah urutan">${ICON.grip}</button>
      <input name="name" value="${esc(c.name || '')}" placeholder="nama_kolom" aria-label="Nama kolom">
      <select name="type" aria-label="Tipe">${typeOptions(c.type ?? 'TEXT')}</select>
      <input name="default" value="${esc(c.default ?? '')}" placeholder="bawaan" aria-label="Nilai bawaan">
      <span class="db-checks"><label class="db-check" title="Primary key"><input type="checkbox" name="pk" ${c.pk ? 'checked' : ''}>PK</label><label class="db-check" title="Naik otomatis (AUTOINCREMENT)"><input type="checkbox" name="autoinc" ${c.autoinc ? 'checked' : ''}>AI</label><label class="db-check" title="Wajib diisi (NOT NULL)"><input type="checkbox" name="notnull" ${c.notnull ? 'checked' : ''}>NN</label><label class="db-check" title="Tidak boleh kembar (UNIQUE)"><input type="checkbox" name="unique" ${c.unique ? 'checked' : ''}>UQ</label></span>
      <button type="button" class="db-icon" data-drop-col aria-label="Hapus kolom ini">${ICON.x}</button></div>`;
  function readCols(box) {
    return [...box.querySelectorAll('.db-col')].map(row => {
      const v = name => row.querySelector(`[name="${name}"]`);
      return { name: v('name').value.trim(), type: v('type').value, default: v('default').value, pk: v('pk').checked, autoinc: v('autoinc').checked, notnull: v('notnull').checked, unique: v('unique').checked, from: row.dataset.from || null };
    }).filter(c => c.name);
  }
  /* Drag a row by its handle to a new place. Pointer events, so it works with a finger as well as a mouse. */
  function sortable(box, rowSel, onDone) {
    box.addEventListener('pointerdown', e => {
      const handle = e.target.closest('.db-handle');
      const row = handle && handle.closest(rowSel);
      if (!row) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      row.classList.add('dragging');
      let over = null;
      const move = ev => {
        const hit = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(rowSel);
        if (over && over !== hit) over.classList.remove('over');
        over = hit && hit !== row && box.contains(hit) ? hit : null;
        if (over) over.classList.add('over');
      };
      const up = () => {
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        handle.removeEventListener('pointercancel', up);
        row.classList.remove('dragging');
        if (over) {
          over.classList.remove('over');
          const rows = [...box.querySelectorAll(rowSel)];
          if (rows.indexOf(over) > rows.indexOf(row)) over.after(row); else over.before(row);
          onDone?.();
        }
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
      handle.addEventListener('pointercancel', up);
    });
    box.addEventListener('keydown', e => {
      const row = e.target.closest('.db-handle') && e.target.closest(rowSel);
      if (!row || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
      e.preventDefault();
      if (e.key === 'ArrowUp' && row.previousElementSibling?.matches(rowSel)) row.previousElementSibling.before(row);
      else if (e.key === 'ArrowDown' && row.nextElementSibling?.matches(rowSel)) row.nextElementSibling.after(row);
      else return;
      row.querySelector('.db-handle').focus();
      onDone?.();
    });
  }

  async function newTable() {
    const starter = [{ name: 'id', type: 'INTEGER', pk: true, autoinc: true }, { name: 'nama', type: 'TEXT', notnull: true }, { name: 'dibuat', type: 'DATETIME', default: 'CURRENT_TIMESTAMP' }];
    const got = await ask({
      title: 'Tabel baru', ok: 'Buat tabel', wide: true,
      text: 'Seret ⋮⋮ untuk mengubah urutan. PK = primary key, AI = naik otomatis, NN = wajib diisi, UQ = tidak boleh kembar.',
      html: `<label class="db-field"><span>Nama tabel</span><input name="table" placeholder="produk" autocomplete="off"></label><div class="db-cols">${starter.map(colRow).join('')}</div><div class="db-row"><button type="button" class="btn small" data-add-col>${ICON.plus}Kolom</button></div>`,
      mount: form => {
        const cols = form.querySelector('.db-cols');
        sortable(cols, '.db-col');
        form.querySelector('[data-add-col]').onclick = () => { cols.insertAdjacentHTML('beforeend', colRow({ type: 'TEXT' })); cols.lastElementChild.querySelector('input').focus(); };
        cols.addEventListener('click', e => { if (e.target.closest('[data-drop-col]')) e.target.closest('.db-col').remove(); });
        return { collect: () => {
          const table = form.elements.table.value.trim();
          const columns = readCols(cols);
          if (!table) { toast('Nama tabel belum diisi.', true); form.elements.table.focus(); return null; }
          if (!columns.length) { toast('Tambahkan minimal satu kolom.', true); return null; }
          return { table, columns };
        } };
      },
    });
    if (!got) return;
    if (await attempt(() => api('create_table', { db: S.db, ...got }), `Tabel ${got.table} dibuat.`)) { await loadTables(S.db); go(S.db, got.table, 'structure'); }
  }

  /* ── Table: data grid ─────────────────────────────── */
  const numeric = type => /INT|REAL|NUM|FLOA|DOUB|DEC/i.test(type || '');
  const shown = v => (v === null ? 'NULL' : typeof v === 'object' ? (v.$blob !== undefined ? `[blob ${bytes(v.$blob)}]` : JSON.stringify(v)) : String(v));
  function parse(text, type) {
    if (numeric(type) && /^\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*$/.test(text)) return Number(text);
    return text;
  }
  async function loadGrid() {
    S.grid = await api('rows', { db: S.db, table: S.table, offset: S.offset, limit: PAGE, sort: S.sort, desc: S.desc, search: S.search, filters: S.filters });
    const listed = (S.tables[S.db] || []).find(t => t.name === S.table);
    if (listed && !S.search && !S.filters.length && listed.rows !== S.grid.total) { listed.rows = S.grid.total; renderTree(); }
    return S.grid;
  }
  async function dataView() {
    const box = body(`<div class="db-bar"><label class="db-search">${ICON.search}<input id="db-q" type="search" placeholder="Cari di semua kolom" value="${esc(S.search)}" aria-label="Cari di tabel"></label>
        <button type="button" class="btn" data-filter>${ICON.filter}<span>Filter</span></button>
        <div class="db-chips" id="db-chips"></div><span class="db-spacer"></span>
        <button type="button" class="btn danger hidden" id="db-del-picked">${ICON.trash}<span>Hapus terpilih</span></button>
        ${isSystem(S.db) ? '' : `<button type="button" class="btn primary" data-add-row>${ICON.plus}<span>Baris</span></button>`}</div>
      <div class="db-grid-wrap" id="db-grid-wrap" tabindex="0" aria-label="Isi tabel. Panah memilih sel, Enter mengubah, Shift+F10 membuka menu."><div class="db-skel"></div></div>
      <div class="db-foot" id="db-foot"></div>`, true);
    let typing = 0;
    box.querySelector('#db-q').addEventListener('input', e => { clearTimeout(typing); typing = setTimeout(() => { S.search = e.target.value.trim(); S.offset = 0; refreshGrid(); }, 250); });
    box.querySelector('[data-filter]').onclick = addFilter;
    box.querySelector('[data-add-row]')?.addEventListener('click', () => rowForm());
    box.querySelector('#db-del-picked').onclick = deletePicked;
    await refreshGrid();
  }
  async function refreshGrid() {
    if (!(await attempt(loadGrid))) {
      const wrap = $('db-grid-wrap');
      if (wrap) wrap.innerHTML = '<p class="db-error">Tabel ini tidak bisa dibaca. Muat ulang, atau buka tab Struktur untuk melihat tabelnya.</p>';
      return;
    }
    renderGrid();
  }
  function renderGrid() {
    const g = S.grid;
    const wrap = $('db-grid-wrap');
    if (!wrap || !g) return;
    const editable = !isSystem(S.db) && (g.rowid || g.pk.length);
    $('db-chips').innerHTML = S.filters.map((f, i) => `<span class="db-chip">${esc(f.column)} ${esc((OPS.find(o => o[0] === f.op) || [f.op, f.op])[1])} ${['empty', 'not_empty', 'null', 'not_null'].includes(f.op) ? '' : esc(f.value)}<button type="button" data-unfilter="${i}" aria-label="Hapus filter">${ICON.x}</button></span>`).join('');
    $('db-chips').querySelectorAll('[data-unfilter]').forEach(b => { b.onclick = () => { S.filters.splice(Number(b.dataset.unfilter), 1); S.offset = 0; refreshGrid(); }; });
    if (!g.rows.length) {
      wrap.innerHTML = `<div class="db-empty"><b>${S.search || S.filters.length ? 'Tidak ada baris yang cocok' : 'Tabel ini belum berisi data'}</b><span>${S.search || S.filters.length ? 'Ubah pencarian atau hapus filternya.' : editable ? 'Tekan + Baris, atau seret file CSV ke halaman ini.' : ''}</span></div>`;
    } else {
      const head = g.columns.map((c, i) => `<th data-col="${i}" scope="col"><span class="db-th">${g.pk.includes(c) ? '<span class="db-key" title="Primary key">PK</span>' : ''}${esc(c)} <span class="db-type">${esc(g.types[i] || '·')}</span>${S.sort === c ? `<span class="arrow">${S.desc ? '↓' : '↑'}</span>` : ''}</span></th>`).join('');
      const rows = g.rows.map((row, r) => `<tr data-row="${r}" class="${S.picked.has(g.rowids[r]) ? 'picked' : ''}"><td class="num">${editable && g.rowid ? `<input type="checkbox" data-pick="${r}" aria-label="Pilih baris ${S.offset + r + 1}" ${S.picked.has(g.rowids[r]) ? 'checked' : ''}>` : ''}${S.offset + r + 1}</td>${row.map((v, c) => `<td data-cell="${r}:${c}" class="${v === null ? 'null' : ''} ${typeof v === 'number' ? 'n' : ''}" title="${esc(shown(v).slice(0, 400))}">${esc(shown(v).slice(0, 200))}</td>`).join('')}</tr>`).join('');
      wrap.innerHTML = `<table class="db-grid"><thead><tr><th class="num" scope="col">#</th>${head}</tr></thead><tbody>${rows}</tbody></table>`;
      markSel();
    }
    const last = Math.min(g.total, S.offset + g.rows.length);
    $('db-foot').innerHTML = `<span>${g.total ? `${fmt(S.offset + 1)}–${fmt(last)} dari ${fmt(g.total)} baris` : '0 baris'}</span>${S.picked.size ? `<span>${fmt(S.picked.size)} dipilih</span>` : ''}
      <span class="db-pager"><button type="button" class="btn small" data-page="-1" ${S.offset ? '' : 'disabled'}>Sebelumnya</button><button type="button" class="btn small" data-page="1" ${last < g.total ? '' : 'disabled'}>Berikutnya</button></span>`;
    $('db-foot').querySelectorAll('[data-page]').forEach(b => { b.onclick = () => { S.offset = Math.max(0, S.offset + Number(b.dataset.page) * PAGE); S.sel = null; refreshGrid(); }; });
    $('db-del-picked').classList.toggle('hidden', !S.picked.size);
  }
  function markSel() {
    const wrap = $('db-grid-wrap');
    wrap.querySelectorAll('td.sel').forEach(td => td.classList.remove('sel'));
    if (S.sel) wrap.querySelector(`[data-cell="${S.sel[0]}:${S.sel[1]}"]`)?.classList.add('sel');
  }
  function sortBy(col) {
    const name = S.grid.columns[col];
    if (S.sort === name) { if (S.desc) { S.sort = ''; S.desc = false; } else S.desc = true; } else { S.sort = name; S.desc = false; }
    S.offset = 0;
    refreshGrid();
  }
  const keyOf = r => (S.grid.rowid ? { rowid: S.grid.rowids[r] } : { key: Object.fromEntries(S.grid.pk.map(c => [c, S.grid.rows[r][S.grid.columns.indexOf(c)]])) });
  async function saveCell(r, c, value) {
    const g = S.grid;
    if (await attempt(() => api('update', { db: S.db, table: S.table, ...keyOf(r), values: { [g.columns[c]]: value } }))) { g.rows[r][c] = value; }
    renderGrid();
  }
  function editCell(r, c) {
    const g = S.grid;
    if (isSystem(S.db) || !(g.rowid || g.pk.length)) { toast('Tabel ini hanya bisa dibaca.', true); return; }
    const value = g.rows[r][c];
    if (value && typeof value === 'object') { toast('Isi blob tidak bisa diubah di sini.', true); return; }
    const td = $('db-grid-wrap').querySelector(`[data-cell="${r}:${c}"]`);
    if (!td) return;
    td.classList.add('editing');
    td.innerHTML = `<input value="${esc(value === null ? '' : value)}" aria-label="Ubah ${esc(g.columns[c])}" placeholder="${value === null ? 'NULL' : ''}">`;
    const input = td.querySelector('input');
    input.focus();
    input.select();
    let done = false;
    const finish = save => {
      if (done) return;
      done = true;
      const text = input.value;
      if (save && !(value === null && text === '') && String(value ?? '') !== text) saveCell(r, c, parse(text, g.types[c]));
      else renderGrid();
      $('db-grid-wrap').focus({ preventScroll: true });
    };
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); finish(true); }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
    });
    input.addEventListener('blur', () => finish(true));
  }
  async function rowForm(r = null) {
    const g = S.grid;
    const editing = r !== null;
    const fields = g.columns.map((c, i) => ({ name: `c${i}`, label: `${c}${g.types[i] ? ` · ${g.types[i]}` : ''}`, value: editing ? (g.rows[r][i] === null ? '' : shown(g.rows[r][i])) : '', placeholder: editing ? (g.rows[r][i] === null ? 'NULL' : '') : 'kosong = nilai bawaan' }));
    const got = await ask({ title: editing ? `Ubah baris ${S.offset + r + 1}` : `Baris baru di ${S.table}`, text: editing ? 'Kosongkan isian untuk NULL.' : 'Isian yang dikosongkan memakai nilai bawaan kolomnya.', fields, ok: editing ? 'Simpan' : 'Tambah' });
    if (!got) return;
    const values = {};
    g.columns.forEach((c, i) => {
      const text = got[`c${i}`];
      if (editing) { const before = g.rows[r][i]; const now = text === '' ? null : parse(text, g.types[i]); if (now !== before && !(typeof before === 'object' && before)) values[c] = now; } else if (text !== '') values[c] = parse(text, g.types[i]);
    });
    if (editing && !Object.keys(values).length) return;
    const ok = editing ? await attempt(() => api('update', { db: S.db, table: S.table, ...keyOf(r), values }), 'Baris disimpan.')
      : await attempt(() => api('insert', { db: S.db, table: S.table, values }), 'Baris ditambahkan.');
    if (ok) { if (!editing) S.offset = Math.max(0, Math.floor(g.total / PAGE) * PAGE); refreshGrid(); }
  }
  async function deleteRows(list) {
    const g = S.grid;
    if (!list.length || !(await sure(`Hapus ${list.length} baris?`, 'Baris yang dihapus tidak bisa dikembalikan.'))) return;
    const ok = g.rowid ? await attempt(() => api('delete', { db: S.db, table: S.table, rowids: list.map(r => g.rowids[r]) }), `${list.length} baris dihapus.`)
      : await Promise.all(list.map(r => api('delete', { db: S.db, table: S.table, ...keyOf(r) }))).then(() => toast(`${list.length} baris dihapus.`), err => toast(err.message, true));
    if (ok !== null) { list.forEach(r => S.picked.delete(g.rowids[r])); S.sel = null; refreshGrid(); }
  }
  async function deletePicked() {
    const ids = [...S.picked];
    if (!ids.length || !(await sure(`Hapus ${ids.length} baris terpilih?`, 'Baris yang dihapus tidak bisa dikembalikan.'))) return;
    if (await attempt(() => api('delete', { db: S.db, table: S.table, rowids: ids }), `${ids.length} baris dihapus.`)) { S.picked.clear(); refreshGrid(); }
  }
  async function addFilter(prefill = {}) {
    const g = S.grid;
    if (!g) return;
    const got = await ask({ title: 'Filter baris', ok: 'Terapkan', fields: [
      { name: 'column', label: 'Kolom', options: g.columns.map(c => [c, c]), value: prefill.column },
      { name: 'op', label: 'Syarat', options: OPS, value: prefill.op || 'contains' },
      { name: 'value', label: 'Nilai', value: prefill.value ?? '', hint: 'Tidak dipakai untuk kosong dan NULL.' }] });
    if (!got) return;
    S.filters.push({ column: got.column, op: got.op, value: parse(got.value, g.types[g.columns.indexOf(got.column)]) });
    S.offset = 0;
    refreshGrid();
  }
  document.addEventListener('click', e => {
    const wrap = $('db-grid-wrap');
    if (!wrap || !wrap.contains(e.target) || !S.grid) return;
    const pick = e.target.closest('[data-pick]');
    if (pick) { const id = S.grid.rowids[Number(pick.dataset.pick)]; if (pick.checked) S.picked.add(id); else S.picked.delete(id); renderGrid(); return; }
    const th = e.target.closest('th[data-col]');
    if (th) { sortBy(Number(th.dataset.col)); return; }
    const td = e.target.closest('td[data-cell]');
    if (td && !td.classList.contains('editing')) { S.sel = td.dataset.cell.split(':').map(Number); markSel(); }
  });
  document.addEventListener('dblclick', e => {
    const td = e.target.closest('#db-grid-wrap td[data-cell]');
    if (td) { const [r, c] = td.dataset.cell.split(':').map(Number); editCell(r, c); }
  });
  document.addEventListener('keydown', e => {
    const wrap = $('db-grid-wrap');
    if (!wrap || e.target !== wrap || !S.grid || !S.grid.rows.length) return;
    const [r, c] = S.sel || [0, 0];
    const rows = S.grid.rows.length, cols = S.grid.columns.length;
    const moves = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
    if (moves[e.key]) {
      e.preventDefault();
      S.sel = S.sel ? [Math.max(0, Math.min(rows - 1, r + moves[e.key][0])), Math.max(0, Math.min(cols - 1, c + moves[e.key][1]))] : [0, 0];
      markSel();
      wrap.querySelector('td.sel')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } else if ((e.key === 'Enter' || e.key === 'F2') && S.sel) { e.preventDefault(); editCell(r, c); } else if (e.key === 'Delete' && S.sel && !isSystem(S.db)) { e.preventDefault(); saveCell(r, c, null); }
  });

  /* ── Table: structure ─────────────────────────────── */
  async function structure() {
    body('<div class="db-skel"></div><div class="db-skel"></div><div class="db-skel"></div>');
    const sc = await attempt(() => api('schema', { db: S.db, table: S.table }));
    if (!sc) return;
    S.schema = sc;
    const ro = isSystem(S.db) || sc.kind === 'view';
    const relOf = name => sc.relations.find(r => r.columns.includes(name));
    const item = (c, i) => {
      const rel = relOf(c.name);
      return `<div class="db-item" data-col="${i}" data-name="${esc(c.name)}">
        ${ro ? '<span></span>' : `<button type="button" class="db-handle" aria-label="Seret ${esc(c.name)} untuk mengubah urutan">${ICON.grip}</button>`}
        <b>${esc(c.name)}</b><span><span class="db-type">${esc(c.type || 'tanpa tipe')}</span></span>
        <span class="flags">${c.pk ? '<span class="db-flag pk">PK</span>' : ''}${c.autoinc ? '<span class="db-flag">AI</span>' : ''}${c.notnull ? '<span class="db-flag">NOT NULL</span>' : ''}${c.unique ? '<span class="db-flag">UNIQUE</span>' : ''}${c.default !== null ? `<span class="db-flag">= ${esc(c.default)}</span>` : ''}${rel ? `<span class="db-flag fk">→ ${esc(rel.table)}.${esc(rel.to[rel.columns.indexOf(c.name)] || '')}</span>` : ''}</span>
        <span class="db-item-tools">${ro ? '' : `<button type="button" class="db-icon" data-edit-col="${i}" aria-label="Ubah kolom ${esc(c.name)}">${ICON.edit}</button><button type="button" class="db-icon" data-col-menu="${i}" aria-label="Menu kolom ${esc(c.name)}">${ICON.dots}</button>`}</span></div>`;
    };
    const box = body(`<div class="db-sub"><h3>${fmt(sc.columns.length)} kolom · ${fmt(sc.rows)} baris</h3>${ro ? '' : `<button type="button" class="btn primary small" data-add-column>${ICON.plus}Kolom</button>`}</div>
      <div class="db-list" id="db-cols">${sc.columns.map(item).join('')}</div>
      ${ro ? '' : '<p class="db-note">Seret ⋮⋮ (atau pilih lalu panah atas/bawah) untuk mengubah urutan kolom. Datanya ikut pindah.</p>'}
      <div class="db-sub"><h3>Relasi</h3>${ro ? '' : `<button type="button" class="btn small" data-add-rel>${ICON.plus}Relasi</button>`}</div>
      <div class="db-list">${sc.relations.map((r, i) => `<div class="db-item"><span></span><b>${esc(r.columns.join(', '))}</b><span class="db-flag fk">→ ${esc(r.table)}.${esc(r.to.join(', ') || 'PK')}</span><span class="flags">hapus: ${esc(r.on_delete)} · ubah: ${esc(r.on_update)}</span><span class="db-item-tools">${ro ? '' : `<button type="button" class="db-icon" data-drop-rel="${i}" aria-label="Hapus relasi">${ICON.trash}</button>`}</span></div>`).join('') || '<p class="db-none">Belum ada relasi. Tambahkan di sini, atau tarik garis di tab Desain database.</p>'}</div>
      <div class="db-sub"><h3>Indeks</h3>${ro ? '' : `<button type="button" class="btn small" data-add-index>${ICON.plus}Indeks</button>`}</div>
      <div class="db-list">${sc.indexes.map(x => `<div class="db-item"><span></span><b>${esc(x.name)}</b><span>${x.unique ? '<span class="db-flag">UNIQUE</span>' : ''}</span><span class="flags">${esc(x.columns.join(', '))}${x.origin === 'pk' ? ' (primary key)' : x.origin === 'u' ? ' (dari UNIQUE)' : ''}</span><span class="db-item-tools">${ro || x.origin !== 'c' ? '' : `<button type="button" class="db-icon" data-drop-index="${esc(x.name)}" aria-label="Hapus indeks ${esc(x.name)}">${ICON.trash}</button>`}</span></div>`).join('') || '<p class="db-none">Belum ada indeks. Indeks membuat pencarian di kolom itu lebih cepat.</p>'}</div>
      <div class="db-sub"><h3>SQL tabel ini</h3></div><pre class="db-sql">${esc(sc.sql)}</pre>`);
    if (ro) return;
    sortable(box.querySelector('#db-cols'), '.db-item', reorder);
    box.querySelector('[data-add-column]').onclick = addColumn;
    box.querySelector('[data-add-rel]').onclick = () => addRelation();
    box.querySelector('[data-add-index]').onclick = addIndex;
    box.querySelectorAll('[data-edit-col]').forEach(b => { b.onclick = () => editColumn(Number(b.dataset.editCol)); });
    box.querySelectorAll('[data-col-menu]').forEach(b => { b.onclick = () => { const r = b.getBoundingClientRect(); window.SQMenu.show(columnMenu(Number(b.dataset.colMenu)), r.left, r.bottom); }; });
    box.querySelectorAll('[data-drop-rel]').forEach(b => { b.onclick = () => dropRelation(sc.relations[Number(b.dataset.dropRel)].columns[0]); });
    box.querySelectorAll('[data-drop-index]').forEach(b => { b.onclick = async () => { if (await sure(`Hapus indeks ${b.dataset.dropIndex}?`, 'Datanya tidak berubah, hanya pencarian yang bisa lebih lambat.') && await attempt(() => api('drop_index', { db: S.db, table: S.table, index: b.dataset.dropIndex }), 'Indeks dihapus.')) structure(); }; });
  }
  const asCol = c => ({ ...c, from: c.name });
  async function reorder() {
    const names = [...$('db-cols').querySelectorAll('.db-item')].map(el => el.dataset.name);
    const columns = names.map(n => asCol(S.schema.columns.find(c => c.name === n)));
    if (await attempt(() => api('alter_table', { db: S.db, table: S.table, columns }), 'Urutan kolom disimpan.')) structure(); else structure();
  }
  async function editColumn(i) {
    const c = S.schema.columns[i];
    const got = await ask({ title: `Ubah kolom ${c.name}`, text: 'Tabel dibangun ulang dengan aman: datanya dipindahkan, indeks dan relasi dipasang lagi.', fields: [
      { name: 'name', label: 'Nama', value: c.name },
      { name: 'type', label: 'Tipe', value: c.type, list: TYPES },
      { name: 'default', label: 'Nilai bawaan', value: c.default ?? '', hint: 'Kosong = tanpa nilai bawaan. Contoh: 0, aktif, CURRENT_TIMESTAMP.' },
      { name: 'notnull', label: 'Wajib diisi (NOT NULL)', type: 'check', value: c.notnull },
      { name: 'unique', label: 'Tidak boleh kembar (UNIQUE)', type: 'check', value: c.unique },
      { name: 'pk', label: 'Primary key', type: 'check', value: c.pk > 0 }] });
    if (!got) return;
    const changedDefault = (got.default || '') !== (c.default ?? '');
    const columns = S.schema.columns.map((x, j) => (j !== i ? asCol(x) : { name: got.name.trim(), type: got.type.trim(), notnull: got.notnull, unique: got.unique, pk: got.pk ? (x.pk || 1) : 0, autoinc: got.pk && x.autoinc, from: x.name, ...(changedDefault ? { default: got.default } : { default_sql: x.default_sql }) }));
    if (await attempt(() => api('alter_table', { db: S.db, table: S.table, columns }), `Kolom ${got.name.trim()} disimpan.`)) structure();
  }
  async function addColumn(after = '') {
    const got = await ask({ title: 'Kolom baru', fields: [
      { name: 'name', label: 'Nama kolom', placeholder: 'harga' },
      { name: 'type', label: 'Tipe', value: 'TEXT', list: TYPES },
      { name: 'default', label: 'Nilai bawaan', hint: 'Dipakai untuk baris yang sudah ada.' },
      { name: 'after', label: 'Letak', options: [['', 'Paling akhir'], ['^', 'Paling awal'], ...S.schema.columns.map(c => [c.name, `Setelah ${c.name}`])], value: after },
      { name: 'notnull', label: 'Wajib diisi (NOT NULL)', type: 'check' },
      { name: 'unique', label: 'Tidak boleh kembar (UNIQUE)', type: 'check' }], ok: 'Tambah' });
    if (!got || !got.name.trim()) return;
    if (await attempt(() => api('add_column', { db: S.db, table: S.table, after: got.after, column: { name: got.name.trim(), type: got.type.trim(), default: got.default, notnull: got.notnull, unique: got.unique } }), `Kolom ${got.name.trim()} ditambahkan.`)) structure();
  }
  async function dropColumn(name) {
    if (await sure(`Hapus kolom ${name}?`, 'Isi kolom ini di semua baris ikut terhapus.') && await attempt(() => api('drop_column', { db: S.db, table: S.table, column: name }), `Kolom ${name} dihapus.`)) structure();
  }
  function columnMenu(i) {
    const c = S.schema.columns[i];
    return [{ heading: c.name },
      { label: 'Ubah kolom', run: () => editColumn(i) },
      { label: 'Ganti nama', run: async () => { const got = await ask({ title: 'Ganti nama kolom', fields: [{ name: 'to', label: 'Nama baru', value: c.name }] }); if (got && got.to.trim() && await attempt(() => api('rename_column', { db: S.db, table: S.table, column: c.name, to: got.to.trim() }), 'Nama kolom diganti.')) structure(); } },
      { label: 'Tambah kolom setelahnya', run: () => addColumn(c.name) },
      { label: 'Buat indeks', run: async () => { if (await attempt(() => api('create_index', { db: S.db, table: S.table, columns: [c.name] }), 'Indeks dibuat.')) structure(); } },
      { label: 'Jadikan relasi ke tabel lain', run: () => addRelation(c.name) },
      { separator: true },
      { label: 'Hapus kolom', danger: true, run: () => dropColumn(c.name) }];
  }
  async function addRelation(column = '') {
    const tables = (await attempt(() => api('relations', { db: S.db })))?.tables;
    if (!tables) return;
    const others = tables.filter(t => t.kind === 'table');
    const got = await ask({ title: 'Relasi baru', text: 'Kolom di tabel ini menunjuk ke kunci tabel lain. Isinya harus ada di tabel tujuan.', fields: [
      { name: 'column', label: `Kolom di ${S.table}`, options: S.schema.columns.map(c => [c.name, c.name]), value: column },
      { name: 'table', label: 'Tabel tujuan', options: others.map(t => [t.name, t.name]) },
      { name: 'to', label: 'Kolom tujuan', hint: 'Kosong = primary key tabel tujuan.', list: [...new Set(others.flatMap(t => t.columns.filter(c => c.pk).map(c => c.name)))] },
      { name: 'on_delete', label: 'Kalau baris tujuan dihapus', options: RULES.map(r => [r, { 'NO ACTION': 'Tolak penghapusan', CASCADE: 'Ikut hapus baris ini', 'SET NULL': 'Kosongkan (NULL)', RESTRICT: 'Tolak (langsung)', 'SET DEFAULT': 'Pakai nilai bawaan' }[r]]) }], ok: 'Buat relasi' });
    if (!got) return;
    if (await attempt(() => api('add_relation', { db: S.db, table: S.table, relation: { column: got.column, table: got.table, to: got.to.trim() ? [got.to.trim()] : [], on_delete: got.on_delete } }), 'Relasi dibuat.')) structure();
  }
  async function dropRelation(column, table = S.table, after = structure) {
    if (await sure('Hapus relasi?', `Kolom ${column} tidak lagi menunjuk ke tabel lain. Datanya tetap ada.`) && await attempt(() => api('drop_relation', { db: S.db, table, column }), 'Relasi dihapus.')) after();
  }
  async function addIndex() {
    const html = `<label class="db-field"><span>Nama indeks (boleh kosong)</span><input name="index" autocomplete="off"></label><div class="db-field"><span>Kolom</span>${S.schema.columns.map(c => `<label class="db-check"><input type="checkbox" name="col" value="${esc(c.name)}">${esc(c.name)}</label>`).join('')}</div><label class="db-check"><input type="checkbox" name="unique">Tidak boleh kembar (UNIQUE)</label>`;
    const got = await ask({ title: 'Indeks baru', html, ok: 'Buat', mount: form => ({ collect: () => {
      const columns = [...form.querySelectorAll('[name="col"]:checked')].map(x => x.value);
      if (!columns.length) { toast('Pilih minimal satu kolom.', true); return null; }
      return { index: form.elements.index.value.trim(), columns, unique: form.elements.unique.checked };
    } }) });
    if (got && await attempt(() => api('create_index', { db: S.db, table: S.table, ...got }), 'Indeks dibuat.')) structure();
  }

  /* ── SQL ──────────────────────────────────────────── */
  const history = () => { try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch { return []; } };
  function remember(sql) { try { localStorage.setItem(HISTORY_KEY, JSON.stringify([sql, ...history().filter(x => x !== sql)].slice(0, 30))); } catch { /* full */ } }
  function sqlView() {
    const start = S.table ? `SELECT * FROM "${S.table.replace(/"/g, '""')}" LIMIT 100;` : '';
    const box = body(`<div class="db-editor"><textarea id="db-sql" spellcheck="false" aria-label="Perintah SQL" placeholder="SELECT * FROM produk WHERE harga > 10000;">${esc(S.lastSql?.[S.db] ?? start)}</textarea>
        <div class="db-row"><button type="button" class="btn primary" id="db-run">${ICON.play}Jalankan</button><span class="db-note">Ctrl+Enter. Beberapa perintah dipisah titik koma.${isSystem(S.db) ? ' Database sistem: hanya perintah baca.' : ''}</span></div></div>
      <div id="db-out"></div>
      ${history().length ? `<div class="db-sub"><h3>Riwayat</h3></div><div class="db-history">${history().map((h, i) => `<button type="button" data-hist="${i}" title="${esc(h)}">${esc(h.replace(/\s+/g, ' '))}</button>`).join('')}</div>` : ''}`);
    const area = box.querySelector('#db-sql');
    const run = async () => {
      const sql = area.value.trim();
      if (!sql) return;
      S.lastSql = { ...S.lastSql, [S.db]: area.value };
      const out = $('db-out');
      out.innerHTML = '<div class="db-skel"></div>';
      try {
        const data = await api('query', { db: S.db, sql });
        remember(sql);
        out.innerHTML = (data.hidden ? `<p class="db-note">${fmt(data.hidden)} perintah pertama berhasil, tidak ditampilkan.</p>` : '') + data.results.map(r => `<div class="db-result"><header><code>${esc(r.sql.replace(/\s+/g, ' '))}</code><span>${r.columns ? `${fmt(r.rows.length)}${r.truncated ? '+' : ''} baris` : `${fmt(r.changes)} baris berubah`} · ${r.ms.toFixed(1)} ms</span></header>
          ${r.columns ? (r.rows.length ? `<div class="db-grid-wrap"><table class="db-grid"><thead><tr>${r.columns.map(c => `<th scope="col">${esc(c)}</th>`).join('')}</tr></thead><tbody>${r.rows.map(row => `<tr>${row.map(v => `<td class="${v === null ? 'null' : ''} ${typeof v === 'number' ? 'n' : ''}">${esc(shown(v).slice(0, 200))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` : '<p>Tidak ada baris.</p>') : ''}</div>`).join('')
          + (data.failed ? `<p class="db-error">${esc(data.failed.error)}${data.failed.at > 1 ? `\nPerintah sebelumnya sudah dijalankan.` : ''}</p>` : '');
        if (data.results.some(r => !r.columns)) { await loadDbs(); renderTree(); }
      } catch (err) { out.innerHTML = `<p class="db-error">${esc(err.message)}</p>`; }
    };
    box.querySelector('#db-run').onclick = run;
    area.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); run(); }
      if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); area.setRangeText('  ', area.selectionStart, area.selectionEnd, 'end'); }
    });
    box.querySelectorAll('[data-hist]').forEach(b => { b.onclick = () => { area.value = history()[Number(b.dataset.hist)]; area.focus(); }; });
    area.focus();
  }

  /* ── Desain: cards and relation lines ─────────────── */
  async function design() {
    body('<div class="db-skel"></div>', true);
    const [map, layout] = await Promise.all([attempt(() => api('relations', { db: S.db })), attempt(() => api('layout_get', { db: S.db }))]);
    if (!map) return;
    const ro = isSystem(S.db);
    const pos = Object.fromEntries(Object.entries(layout || {}).map(([name, at]) => [name, [Number(at[0]) || 0, Number(at[1]) || 0]]));
    map.tables.forEach((t, i) => { if (!pos[t.name]) pos[t.name] = [40 + (i % 4) * 280, 70 + Math.floor(i / 4) * 300]; });
    S.design = { map, pos };
    const card = t => `<div class="db-er" data-er="${esc(t.name)}" style="left:${pos[t.name][0]}px;top:${pos[t.name][1]}px">
        <header title="Seret untuk memindahkan">${t.kind === 'view' ? ICON.view : ICON.table}<b>${esc(t.name)}</b><small>${fmt(t.rows)}</small></header>
        <ul>${t.columns.map(c => `<li data-er-col="${esc(c.name)}">${c.pk ? '<span class="db-key">PK</span>' : ''}<span>${esc(c.name)}</span><span class="db-type">${esc(c.type || '·')}</span>${ro || t.kind === 'view' ? '' : `<i class="db-port" data-port="${esc(c.name)}" title="Tarik ke kolom tabel lain untuk membuat relasi"></i>`}</li>`).join('')}</ul></div>`;
    const box = body(`<div class="db-bar"><span class="db-note">${ro ? 'Seret kartu untuk merapikan.' : 'Seret judul kartu untuk memindahkan. Tarik titik di kanan kolom ke kolom tabel lain untuk membuat relasi. Klik garis untuk menghapusnya.'}</span><span class="db-spacer"></span>
        <button type="button" class="btn small" data-tidy>Rapikan</button>${ro ? '' : `<button type="button" class="btn small primary" data-new-table>${ICON.plus}Tabel</button>`}</div>
      <div class="db-canvas" id="db-canvas"><div class="db-plane" id="db-plane"><svg class="db-lines" id="db-lines"></svg>${map.tables.map(card).join('')}</div></div>`, true);
    if (!map.tables.length) $('db-plane').insertAdjacentHTML('beforeend', '<div class="db-empty"><b>Belum ada tabel</b><span>Buat tabel dulu, lalu susun dan hubungkan di sini.</span></div>');
    sizePlane();
    drawLines();
    box.querySelector('[data-tidy]').onclick = () => { map.tables.forEach((t, i) => { pos[t.name] = [40 + (i % 4) * 280, 70 + Math.floor(i / 4) * 300]; }); saveLayout(); design(); };
  }
  function sizePlane() {
    const plane = $('db-plane');
    let w = 0, h = 0;
    plane.querySelectorAll('.db-er').forEach(el => { w = Math.max(w, el.offsetLeft + el.offsetWidth + 80); h = Math.max(h, el.offsetTop + el.offsetHeight + 80); });
    plane.style.width = `${w}px`;
    plane.style.height = `${h}px`;
    $('db-lines').setAttribute('width', w);
    $('db-lines').setAttribute('height', h);
  }
  const cardOf = table => $('db-plane').querySelector(`[data-er="${CSS.escape(table)}"]`);
  function anchor(table, column, side) {
    const card = cardOf(table);
    const li = card?.querySelector(`[data-er-col="${CSS.escape(column)}"]`) || card?.querySelector('header');
    if (!card || !li) return null;
    return [card.offsetLeft + (side === 'right' ? card.offsetWidth : 0), card.offsetTop + li.offsetTop + li.offsetHeight / 2];
  }
  /* A line leaves from the side of a card that faces the other card, so it never runs underneath either. */
  function link(fromTable, fromCol, toTable, toCol) {
    const a = cardOf(fromTable), b = cardOf(toTable);
    if (!a || !b) return null;
    const leftward = b.offsetLeft + b.offsetWidth / 2 < a.offsetLeft + a.offsetWidth / 2;
    const overlap = b.offsetLeft < a.offsetLeft + a.offsetWidth && a.offsetLeft < b.offsetLeft + b.offsetWidth;
    const from = anchor(fromTable, fromCol, overlap || !leftward ? 'right' : 'left');
    const to = anchor(toTable, toCol, overlap ? 'right' : leftward ? 'right' : 'left');
    return from && to ? curve(from, to, overlap ? [1, 1] : leftward ? [-1, 1] : [1, -1]) : null;
  }
  const curve = (a, b, dir = [1, -1]) => { const dx = Math.max(50, Math.abs(b[0] - a[0]) / 2); return `M${a[0]},${a[1]} C${a[0] + dir[0] * dx},${a[1]} ${b[0] + dir[1] * dx},${b[1]} ${b[0]},${b[1]}`; };
  function drawLines() {
    const svg = $('db-lines');
    if (!svg || !S.design) return;
    const paths = [];
    S.design.map.tables.forEach(t => t.relations.forEach(r => r.columns.forEach((col, i) => {
      const target = S.design.map.tables.find(x => x.name === r.table);
      const d = link(t.name, col, r.table, r.to[i] || target?.columns.find(c => c.pk)?.name || '');
      if (d) paths.push(`<path d="${d}" data-rel-table="${esc(t.name)}" data-rel-col="${esc(col)}"><title>${esc(`${t.name}.${col} → ${r.table}.${r.to[i] || 'PK'}`)}</title></path>`);
    })));
    svg.innerHTML = paths.join('');
  }
  let layoutTimer = 0;
  function saveLayout() { clearTimeout(layoutTimer); layoutTimer = setTimeout(() => api('layout_set', { db: S.db, positions: S.design.pos }).catch(() => { /* positions are only comfort */ }), 400); }
  document.addEventListener('pointerdown', e => {
    const plane = $('db-plane');
    if (!plane || !plane.contains(e.target) || e.button > 0) return;
    const port = e.target.closest('.db-port');
    const head = e.target.closest('.db-er header');
    if (head) {
      const card = head.parentElement;
      const name = card.dataset.er;
      const start = [e.clientX, e.clientY, card.offsetLeft, card.offsetTop];
      head.setPointerCapture(e.pointerId);
      card.classList.add('lift');
      const move = ev => {
        const x = Math.max(0, Math.round(start[2] + ev.clientX - start[0])), y = Math.max(0, Math.round(start[3] + ev.clientY - start[1]));
        card.style.left = `${x}px`; card.style.top = `${y}px`;
        S.design.pos[name] = [x, y];
        drawLines();
      };
      const up = () => { head.removeEventListener('pointermove', move); head.removeEventListener('pointerup', up); card.classList.remove('lift'); sizePlane(); saveLayout(); };
      head.addEventListener('pointermove', move);
      head.addEventListener('pointerup', up);
      return;
    }
    if (port) {
      e.preventDefault();
      const from = port.closest('.db-er').dataset.er;
      const column = port.dataset.port;
      const svg = $('db-lines');
      const draft = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      draft.setAttribute('class', 'draft');
      svg.append(draft);
      port.setPointerCapture(e.pointerId);
      let over = null;
      const a = anchor(from, column, 'right');
      const move = ev => {
        const box = plane.getBoundingClientRect();
        draft.setAttribute('d', curve(a, [ev.clientX - box.left, ev.clientY - box.top]));
        const li = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('[data-er-col]');
        const ok = li && li.closest('.db-er').dataset.er !== from ? li : null;
        if (over && over !== ok) over.classList.remove('target');
        over = ok; if (over) over.classList.add('target');
      };
      const up = async () => {
        port.removeEventListener('pointermove', move); port.removeEventListener('pointerup', up);
        draft.remove();
        if (!over) return;
        over.classList.remove('target');
        const target = over.closest('.db-er').dataset.er, to = over.dataset.erCol;
        if (await attempt(() => api('add_relation', { db: S.db, table: from, relation: { column, table: target, to: [to] } }), `Relasi ${from}.${column} → ${target}.${to} dibuat.`)) design();
      };
      port.addEventListener('pointermove', move);
      port.addEventListener('pointerup', up);
    }
  });
  document.addEventListener('click', e => {
    const path = e.target.closest('#db-lines path[data-rel-col]');
    if (path && !isSystem(S.db)) dropRelation(path.dataset.relCol, path.dataset.relTable, design);
  });

  /* ── Operations ───────────────────────────────────── */
  const exportUrl = (format, table = '') => `/api/db/export?db=${enc(S.db)}&format=${format}${table ? `&table=${enc(table)}` : ''}`;
  function opsList(items) {
    return `<div class="db-list">${items.map(([label, note, action, kind]) => `<div class="db-item"><span></span><b>${esc(label)}</b><span></span><span class="flags">${esc(note)}</span><span class="db-item-tools">${typeof action === 'string' ? `<a class="btn small" href="${esc(action)}" download>${ICON.download}Unduh</a>` : `<button type="button" class="btn small ${kind || ''}" data-op="${items.indexOf(items.find(x => x[2] === action))}">${esc(kind === 'danger' ? 'Hapus' : 'Buka')}</button>`}</span></div>`).join('')}</div>`;
  }
  function bindOps(box, items) { box.querySelectorAll('[data-op]').forEach(b => { b.onclick = () => items[Number(b.dataset.op)][2](); }); }
  async function dbOps() {
    const ro = isSystem(S.db);
    const stats = await attempt(() => api('stats', { db: S.db }));
    const items = [
      ['Ekspor SQL', 'Semua tabel, indeks, dan isinya, bisa diimpor lagi.', exportUrl('sql')],
      ['Ekspor JSON', 'Semua tabel sebagai {tabel: [baris]}.', exportUrl('json')],
      ...(ro ? [['Salin ke database milikmu', 'Salinan yang bisa diubah.', () => copyDb()]] : [
        ['Impor file', 'CSV atau JSON jadi tabel, atau jalankan file .sql.', () => pickImport()],
        ['Salin database', 'Salinan lengkap dengan nama baru.', () => copyDb()],
        ['Ganti nama', `Sekarang: ${S.db}`, () => renameDb()],
        ['Kecilkan file (VACUUM)', 'Membuang ruang kosong sisa data yang dihapus.', async () => { const r = await attempt(() => api('vacuum', { db: S.db })); if (r) toast(`${bytes(r.before)} → ${bytes(r.after)}`); }]]),
      ['Cek kesehatan', 'Integritas file dan relasi yang tidak cocok.', () => checkDb()],
      ...(ro ? [] : [['Hapus database', 'File database dan susunan Desain-nya.', () => dropDb(), 'danger']]),
    ];
    const box = body(`<div class="db-hero"><h1>Operasi ${esc(S.db)}</h1><p>${stats ? `${fmt(stats.tables)} tabel · ${bytes(stats.bytes)} · SQLite ${esc(stats.sqlite)}` : ''}</p></div>${opsList(items)}`);
    bindOps(box, items);
  }
  async function tableOps() {
    const ro = isSystem(S.db);
    const items = [
      ['Ekspor CSV', 'Bisa dibuka di Excel atau Google Sheets.', exportUrl('csv', S.table)],
      ['Ekspor JSON', 'Daftar baris sebagai objek.', exportUrl('json', S.table)],
      ['Ekspor SQL', 'CREATE TABLE dan INSERT untuk tabel ini.', exportUrl('sql', S.table)],
      ...(ro ? [] : [
        ['Impor ke tabel ini', 'CSV atau JSON dengan judul kolom yang sama.', () => pickImport(S.table)],
        ['Salin tabel', 'Struktur dan isinya ke tabel baru.', () => copyTable(S.table)],
        ['Ganti nama tabel', `Sekarang: ${S.table}`, () => renameTable(S.table)],
        ['Kosongkan tabel', 'Semua baris dihapus, strukturnya tetap.', () => emptyTable(S.table), 'danger'],
        ['Hapus tabel', 'Tabel dan semua isinya.', () => dropTable(S.table), 'danger']]),
    ];
    bindOps(body(`<div class="db-hero"><h1>Operasi ${esc(S.table)}</h1></div>${opsList(items)}`), items);
  }
  async function copyDb(name = S.db) {
    const got = await ask({ title: `Salin ${name}`, fields: [{ name: 'to', label: 'Nama salinan', value: `${name.replace(/^sistem-/, '')}_salinan` }], ok: 'Salin' });
    if (got && await attempt(() => api('copy_db', { name, to: got.to.trim() }), `Salinan ${got.to.trim()} dibuat.`)) { await loadDbs(); go(got.to.trim()); }
  }
  async function renameDb(name = S.db) {
    const got = await ask({ title: `Ganti nama ${name}`, fields: [{ name: 'to', label: 'Nama baru', value: name }] });
    if (got && got.to.trim() !== name && await attempt(() => api('rename_db', { name, to: got.to.trim() }), 'Nama database diganti.')) { S.expanded.delete(name); delete S.tables[name]; await loadDbs(); go(got.to.trim()); }
  }
  async function dropDb(name = S.db) {
    if (await sure(`Hapus database ${name}?`, 'Semua tabel dan isinya hilang dan tidak bisa dikembalikan. Ekspor dulu kalau masih perlu.', 'Hapus database') && await attempt(() => api('drop_db', { name }), `Database ${name} dihapus.`)) { S.expanded.delete(name); delete S.tables[name]; await loadDbs(); go(); }
  }
  async function checkDb(name = S.db) {
    const r = await attempt(() => api('check', { db: name }));
    if (r) ask({ title: r.ok ? 'Database sehat' : 'Ada masalah', text: r.ok ? 'File utuh dan semua relasi cocok.' : `${r.integrity.join('; ')}${r.foreign_keys.length ? ` · ${r.foreign_keys.length} baris tidak cocok dengan relasinya` : ''}`, ok: 'Tutup' });
  }
  async function copyTable(table) {
    const got = await ask({ title: `Salin tabel ${table}`, fields: [{ name: 'to', label: 'Nama tabel baru', value: `${table}_salinan` }, { name: 'data', label: 'Ikut salin isinya', type: 'check', value: true }], ok: 'Salin' });
    if (got && await attempt(() => api('copy_table', { db: S.db, table, to: got.to.trim(), data: got.data }), 'Tabel disalin.')) { await loadTables(S.db); go(S.db, got.to.trim()); }
  }
  async function renameTable(table) {
    const got = await ask({ title: `Ganti nama ${table}`, fields: [{ name: 'to', label: 'Nama baru', value: table }] });
    if (got && got.to.trim() !== table && await attempt(() => api('rename_table', { db: S.db, table, to: got.to.trim() }), 'Nama tabel diganti.')) { await loadTables(S.db); go(S.db, got.to.trim(), S.tab); }
  }
  async function emptyTable(table) {
    if (await sure(`Kosongkan ${table}?`, 'Semua baris dihapus. Struktur tabel tetap.', 'Kosongkan') && await attempt(() => api('empty_table', { db: S.db, table }), 'Tabel dikosongkan.')) { await loadTables(S.db); render(); }
  }
  async function dropTable(table) {
    if (await sure(`Hapus tabel ${table}?`, 'Tabel dan semua isinya hilang.', 'Hapus tabel') && await attempt(() => api('drop_table', { db: S.db, table }), `Tabel ${table} dihapus.`)) { await loadTables(S.db); go(S.db); }
  }

  /* ── Import (file picker or drop) ─────────────────── */
  let importInto = '';
  function pickImport(table = '') { importInto = table; $('db-file').click(); }
  $('db-file').onchange = e => { const file = e.target.files[0]; e.target.value = ''; if (file) importFile(file, importInto); };
  async function importFile(file, table = '') {
    if (!S.db || isSystem(S.db)) { toast('Buka database milikmu dulu, lalu impor ke sana.', true); return; }
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    const format = ext === 'json' ? 'json' : ext === 'sql' ? 'sql' : 'csv';
    const guess = table || S.table || file.name.replace(/\.[^.]+$/, '').replace(/[^\p{L}\p{N}_]+/gu, '_').replace(/^_+|_+$/g, '').toLowerCase() || 'impor';
    const got = format === 'sql' ? await ask({ title: `Jalankan ${file.name}?`, text: `Semua perintah di file ini dijalankan di ${S.db} dalam satu transaksi.`, ok: 'Jalankan' })
      : await ask({ title: `Impor ${file.name}`, text: 'Tabel yang belum ada dibuat dari judul kolom, dengan tipe yang ditebak dari isinya.', ok: 'Impor', fields: [{ name: 'table', label: 'Ke tabel', value: guess, list: (S.tables[S.db] || []).map(t => t.name) }] });
    if (!got) return;
    try {
      const response = await fetch(`/api/upload?name=${enc(file.name)}`, { method: 'POST', body: file });
      const up = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(up.detail || (response.status === 413 ? 'File terlalu besar untuk link ini.' : `Unggah gagal (HTTP ${response.status}).`));
      const out = await request('/api/db/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ db: S.db, table: got.table || '', format, file: up.pending }) });
      toast(format === 'sql' ? `${fmt(out.statements)} perintah dijalankan.` : `${fmt(out.rows)} baris masuk ke ${out.table}${out.created ? ' (tabel baru)' : ''}.`);
      await loadTables(S.db);
      if (format === 'sql') render(); else go(S.db, out.table, 'data');
    } catch (err) { toast(err.message, true); }
  }
  let dragDepth = 0;
  const hasFiles = e => [...(e.dataTransfer?.types || [])].includes('Files');
  document.addEventListener('dragenter', e => { if (hasFiles(e)) { dragDepth += 1; $('db-drop').classList.remove('hidden'); } });
  document.addEventListener('dragleave', e => { if (hasFiles(e) && --dragDepth <= 0) { dragDepth = 0; $('db-drop').classList.add('hidden'); } });
  document.addEventListener('dragover', e => { if (hasFiles(e)) e.preventDefault(); });
  document.addEventListener('drop', e => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth = 0; $('db-drop').classList.add('hidden'); const file = e.dataTransfer.files[0]; if (file) importFile(file); });

  /* ── Menus (right-click, long press, Shift+F10) ───── */
  function dbMenu(name) {
    const info = dbInfo(name);
    if (!info) return null;
    return [{ heading: name },
      { label: 'Buka', run: () => go(name) },
      { label: 'Desain', run: () => go(name, '', 'design') },
      { label: 'SQL', run: () => go(name, '', 'sql') },
      ...(info.system ? [{ separator: true }, { label: 'Salin ke database milikmu', run: () => copyDb(name) }] : [
        { label: 'Tabel baru', run: () => { go(name); setTimeout(newTable, 50); } },
        { separator: true },
        { label: 'Ganti nama', run: () => renameDb(name) },
        { label: 'Salin', run: () => copyDb(name) },
        { label: 'Ekspor SQL', run: () => { location.href = `/api/db/export?db=${enc(name)}&format=sql`; } },
        { label: 'Cek kesehatan', run: () => checkDb(name) },
        { separator: true },
        { label: 'Hapus database', danger: true, run: () => dropDb(name) }])];
  }
  function tableMenu(db, table) {
    const ro = isSystem(db);
    const open = tab => () => go(db, table, tab);
    return [{ heading: table },
      { label: 'Data', run: open('data') }, { label: 'Struktur', run: open('structure') }, { label: 'SQL', run: open('sql') },
      { separator: true },
      { label: 'Ekspor CSV', run: () => { location.href = `/api/db/export?db=${enc(db)}&table=${enc(table)}&format=csv`; } },
      ...(ro ? [] : [
        { label: 'Salin tabel', run: () => { S.db = db; copyTable(table); } },
        { label: 'Ganti nama', run: () => { S.db = db; renameTable(table); } },
        { separator: true },
        { label: 'Kosongkan', danger: true, run: () => { S.db = db; emptyTable(table); } },
        { label: 'Hapus tabel', danger: true, run: () => { S.db = db; dropTable(table); } }])];
  }
  function cellMenu(r, c) {
    const g = S.grid;
    const ro = isSystem(S.db) || !(g.rowid || g.pk.length);
    const value = g.rows[r][c];
    S.sel = [r, c];
    markSel();
    return [{ heading: `${g.columns[c]} · baris ${S.offset + r + 1}` },
      ...(ro ? [] : [{ label: 'Ubah sel', hint: 'Enter', run: () => editCell(r, c) }, { label: 'Ubah baris', run: () => rowForm(r) }, { label: 'Jadikan NULL', hint: 'Del', disabled: value === null, run: () => saveCell(r, c, null) }]),
      { label: 'Salin isi', run: () => navigator.clipboard.writeText(shown(value)).then(() => toast('Disalin.'), () => toast('Browser menolak menyalin.', true)) },
      { label: `Filter: ${g.columns[c]} = ini`, disabled: value === null || typeof value === 'object', run: () => { S.filters.push({ column: g.columns[c], op: '=', value }); S.offset = 0; refreshGrid(); } },
      ...(ro ? [] : [{ separator: true }, { label: 'Tambah baris', run: () => rowForm() }, { label: 'Hapus baris', danger: true, run: () => deleteRows([r]) }])];
  }
  function headMenu(c) {
    const g = S.grid;
    const name = g.columns[c];
    return [{ heading: name },
      { label: 'Urutkan naik', run: () => { S.sort = name; S.desc = false; S.offset = 0; refreshGrid(); } },
      { label: 'Urutkan turun', run: () => { S.sort = name; S.desc = true; S.offset = 0; refreshGrid(); } },
      { label: 'Filter kolom ini', run: () => addFilter({ column: name }) },
      ...(isSystem(S.db) ? [] : [{ separator: true }, { label: 'Ubah kolom di Struktur', run: () => go(S.db, S.table, 'structure') }])];
  }
  if (window.SQMenu) {
    window.SQMenu.on(document.body, ({ target }) => {
      const tree = target.closest('.db-node, .db-card[data-open-db], .db-card[data-open-table]');
      if (tree) return tree.dataset.table ? tableMenu(tree.dataset.db, tree.dataset.table) : tree.dataset.openTable ? tableMenu(S.db, tree.dataset.openTable) : dbMenu(tree.dataset.db || tree.dataset.openDb);
      const td = target.closest('#db-grid-wrap td[data-cell]');
      if (td && S.grid) { const [r, c] = td.dataset.cell.split(':').map(Number); return cellMenu(r, c); }
      const th = target.closest('#db-grid-wrap th[data-col]');
      if (th && S.grid) return headMenu(Number(th.dataset.col));
      if (target.id === 'db-grid-wrap' && S.sel && S.grid) return cellMenu(...S.sel);
      const col = target.closest('#db-cols .db-item');
      if (col && S.schema && !isSystem(S.db)) return columnMenu(Number(col.dataset.col));
      const er = target.closest('.db-er');
      if (er) return tableMenu(S.db, er.dataset.er);
      const line = target.closest('#db-lines path[data-rel-col]');
      if (line && !isSystem(S.db)) return [{ heading: `${line.dataset.relTable}.${line.dataset.relCol}` }, { label: 'Hapus relasi', danger: true, run: () => dropRelation(line.dataset.relCol, line.dataset.relTable, design) }];
      return null;
    });
  }

  /* ── Start ────────────────────────────────────────── */
  $('db-new').onclick = () => newDb();
  $('db-back').onclick = () => (S.table ? go(S.db) : go());
  $('db-refresh').onclick = async () => { S.tables = {}; await attempt(loadDbs); route(); };
  window.addEventListener('hashchange', route);
  document.addEventListener('keydown', e => {
    if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) { e.preventDefault(); $('db-filter').focus(); }
  });
  (async () => {
    try { await loadDbs(); } catch (err) { body(`<div class="db-empty"><b>Database belum bisa dibuka</b><span>${esc(err.message)}</span><button type="button" class="btn" data-reload>Coba lagi</button></div>`).querySelector('[data-reload]').onclick = () => location.reload(); return; }
    route();
  })();
})();
