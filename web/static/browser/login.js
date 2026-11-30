/* The assistant's login form. The password goes from this page to the server and is never shown again. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  if (params.get('site')) $('bl-site').value = params.get('site');
  (params.get('site') ? $('bl-email') : $('bl-site')).focus();

  function status(text, kind = '') { $('bl-status').textContent = text; $('bl-status').dataset.kind = kind; }

  async function call(url, options = {}) {
    const res = await fetch(url, { credentials: 'same-origin', ...options });
    let body = {};
    try { body = await res.json(); } catch { body = {}; }
    if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Gagal (${res.status})`);
    return body;
  }

  async function load() {
    const list = $('bl-list');
    try {
      const { logins } = await call('/api/browser/logins');
      if (!logins.length) {
        const li = document.createElement('li'); li.className = 'bl-empty'; li.textContent = 'Belum ada login tersimpan.';
        list.replaceChildren(li);
        return;
      }
      list.replaceChildren(...logins.map(entry => {
        const li = document.createElement('li');
        const who = document.createElement('div'); who.className = 'bl-who';
        const site = document.createElement('b'); site.textContent = entry.site;
        const email = document.createElement('span'); email.textContent = `${entry.email} · ${entry.updated}`;
        who.append(site, email);
        const remove = document.createElement('button');
        remove.type = 'button'; remove.textContent = 'Hapus';
        remove.setAttribute('aria-label', `Hapus login ${entry.site}`);
        remove.onclick = async () => {
          if (!confirm(`Hapus login ${entry.site} (${entry.email})?`)) return;
          try { await call(`/api/browser/logins/${encodeURIComponent(entry.id)}`, { method: 'DELETE' }); load(); }
          catch (err) { status(err.message, 'error'); }
        };
        li.append(who, remove);
        return li;
      }));
    } catch (err) { status(`Daftar login tidak bisa dimuat: ${err.message}`, 'error'); }
  }

  $('bl-show').onclick = () => {
    const field = $('bl-password');
    const show = field.type === 'password';
    field.type = show ? 'text' : 'password';
    $('bl-show').textContent = show ? 'Sembunyikan' : 'Lihat';
    $('bl-show').setAttribute('aria-pressed', String(show));
  };

  $('bl-form').addEventListener('submit', async e => {
    e.preventDefault();
    const site = $('bl-site').value.trim(), email = $('bl-email').value.trim(), password = $('bl-password').value;
    if (!site || !email || !password) { status('Isi situs, email, dan password dulu.', 'error'); return; }
    $('bl-save').disabled = true;
    status('Menyimpan…');
    try {
      const { saved } = await call('/api/browser/logins', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ site, email, password }) });
      $('bl-password').value = '';
      $('bl-password').type = 'password';
      $('bl-show').textContent = 'Lihat';
      status(`Tersimpan untuk ${saved.site}. Kembali ke chat dan balas "lanjut".`, 'ok');
      load();
    } catch (err) {
      status(err.message, 'error');
    } finally { $('bl-save').disabled = false; }
  });

  load();
})();
