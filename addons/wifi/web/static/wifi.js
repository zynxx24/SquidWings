/* Wi-Fi rumah: reads /api/wifi (wifid, the Rust daemon, behind the SquidWings server) and sends the owner's changes.
   Every name shown comes from devices on the network, so all of it is escaped before it reaches the page. */
(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const nf1 = new Intl.NumberFormat('id-ID', { maximumFractionDigits: 1 });
  const nf0 = new Intl.NumberFormat('id-ID', { maximumFractionDigits: 0 });
  const W = { s: null, hist: null, events: [], last: 0, tab: 'home', range: 600, filter: 'online', q: '', kind: 'all', scan: null, scanBand: 'all', plan: null, statusAt: 0, histAt: 0 };
  const STATUS_MS = 3000, HISTORY_MS = 15000;

  /* ── talking to the server ───────────────────────────── */
  async function api(path, opts = {}) {
    const res = await fetch('/api/wifi' + path, { cache: 'no-store', ...opts, headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) } });
    let data = null;
    try { data = await res.json(); } catch { /* an empty or non-JSON answer is reported below */ }
    if (!res.ok) {
      const detail = data && (data.detail || data.message);
      const text = Array.isArray(detail) ? detail.map(d => d.msg).join('; ') : detail;
      throw new Error(text || `Server menjawab ${res.status}.`);
    }
    return data;
  }
  const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}) });

  /* ── formatting ──────────────────────────────────────── */
  function rate(bps) {
    const v = Number(bps) || 0;
    if (v >= 1e9) return [nf1.format(v / 1e9), 'Gbps'];
    if (v >= 1e6) return [nf1.format(v / 1e6), 'Mbps'];
    if (v >= 1e3) return [nf0.format(v / 1e3), 'kbps'];
    return [nf0.format(v), 'bps'];
  }
  const rateText = v => rate(v).join(' ');
  function bytes(n) {
    const v = Number(n) || 0;
    if (v >= 1e12) return nf1.format(v / 1e12) + ' TB';
    if (v >= 1e9) return nf1.format(v / 1e9) + ' GB';
    if (v >= 1e6) return nf0.format(v / 1e6) + ' MB';
    return nf0.format(v / 1e3) + ' KB';
  }
  function dur(s) {
    s = Math.max(0, Math.floor(Number(s) || 0));
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return `${d} hari ${h} jam`;
    if (h) return `${h} jam ${m} mnt`;
    if (m) return `${m} mnt`;
    return `${s} dtk`;
  }
  function ago(t) {
    const s = Date.now() / 1000 - t;
    if (s < 10) return 'baru saja';
    if (s < 60) return `${Math.floor(s)} dtk lalu`;
    if (s < 3600) return `${Math.floor(s / 60)} menit lalu`;
    if (s < 86400) return `${Math.floor(s / 3600)} jam lalu`;
    return `${Math.floor(s / 86400)} hari lalu`;
  }
  const clock = t => new Date(t * 1000).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit' });
  function dayLabel(t) {
    const d = new Date(t * 1000), today = new Date();
    const key = x => x.toDateString();
    const yesterday = new Date(today); yesterday.setDate(today.getDate() - 1);
    if (key(d) === key(today)) return 'Hari ini';
    if (key(d) === key(yesterday)) return 'Kemarin';
    return d.toLocaleDateString('id-ID', { weekday: 'long', day: 'numeric', month: 'long' });
  }
  const bandName = b => (b === '5g' ? '5 GHz' : b === '2g' ? '2,4 GHz' : '');
  const ACT = {
    aktif: ['Sedang dipakai', 'Wi-Fi aktif: layar menyala atau ada data mengalir'],
    tidur: ['Tidur', 'Tersambung, tapi Wi-Fi-nya hemat daya (layar mati atau tidak dipakai)'],
    kabel: ['Kabel', 'Tersambung lewat kabel LAN'],
    mati: ['Tidak tersambung', 'Wi-Fi perangkat mati, di luar jangkauan, atau perangkatnya mati'],
  };
  const actBadge = d => `<span class="w-act w-act-${esc(d.activity)}" title="${esc(ACT[d.activity]?.[1] || '')}"><i aria-hidden="true"></i>${esc(ACT[d.activity]?.[0] || d.activity)}</span>`;
  function minutesText(m) {
    if (!m) return 'belum dipakai';
    const h = Math.floor(m / 60), r = m % 60;
    return h ? `${h} jam${r ? ` ${r} mnt` : ''}` : `${r} mnt`;
  }
  // 24 hours in 5-minute slots, drawn as one SVG strip: in use, asleep, away.
  function timeline(mac, tall = false) {
    const day = W.hist && W.hist.activity && W.hist.activity[mac];
    if (!day) return '';
    const n = day.length, h = tall ? 18 : 8;
    let rects = '';
    for (let i = 0; i < n; i++) {
      if (!day[i]) continue;
      let j = i;
      while (j + 1 < n && day[j + 1] === day[i]) j++;
      rects += `<rect x="${i}" y="0" width="${j - i + 1}" height="${h}" class="l${day[i]}"/>`;
      i = j;
    }
    return `<svg class="w-tl${tall ? ' tall' : ''}" viewBox="0 0 ${n} ${h}" preserveAspectRatio="none" role="img" aria-label="Pemakaian 24 jam terakhir"><rect x="0" y="0" width="${n}" height="${h}" class="l0"/>${rects}</svg>`;
  }

  /* ── the signal bars motif ───────────────────────────── */
  const bars = (n, label) => `<span class="w-bars" data-n="${n}" role="img" aria-label="${esc(label)}"><i></i><i></i><i></i><i></i></span>`;
  const rssiBars = r => (r >= -55 ? 4 : r >= -65 ? 3 : r >= -72 ? 2 : 1);
  const fiberBars = rx => (rx >= -20 ? 4 : rx >= -24 ? 3 : rx >= -27 ? 2 : 1);

  const SVG = {
    phone: '<rect x="7" y="2.5" width="10" height="19" rx="2.2"/><path d="M11 18.5h2"/>',
    laptop: '<rect x="4" y="5" width="16" height="10" rx="1.5"/><path d="M2 19h20"/>',
    tablet: '<rect x="4.5" y="2.5" width="15" height="19" rx="2"/><path d="M11 18.5h2"/>',
    tv: '<rect x="2.5" y="4" width="19" height="13" rx="1.5"/><path d="M8 21h8M12 17v4"/>',
    printer: '<path d="M7 9V3h10v6"/><rect x="3" y="9" width="18" height="8" rx="1.5"/><path d="M7 14h10v7H7z"/>',
    camera: '<rect x="3" y="7" width="13" height="10" rx="2"/><path d="m16 11 5-3v8l-5-3"/>',
    other: '<rect x="4" y="4" width="16" height="16" rx="3"/><circle cx="12" cy="12" r="3"/>',
    more: '<circle cx="5" cy="12" r="1.6" fill="currentColor"/><circle cx="12" cy="12" r="1.6" fill="currentColor"/><circle cx="19" cy="12" r="1.6" fill="currentColor"/>',
  };
  const svg = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${SVG[name] || SVG.other}</svg>`;

  /* ── toast and dialog ────────────────────────────────── */
  function toast(text, bad = false) {
    const el = $('w-toast');
    el.textContent = text;
    el.classList.toggle('err', bad);
    el.classList.remove('hidden');
    clearTimeout(toast.t);
    toast.t = setTimeout(() => el.classList.add('hidden'), bad ? 9000 : 5000);
  }

  // A dialog whose OK runs `submit(form)`; an error stays in the dialog so the owner can fix it and try again.
  function ask({ title, body, ok = 'Simpan', danger = false, submit, focus }) {
    const dlg = $('w-dialog');
    $('dlg-title').textContent = title;
    $('dlg-body').innerHTML = body;
    $('dlg-err').classList.add('hidden');
    const okBtn = $('dlg-ok');
    okBtn.textContent = ok;
    okBtn.disabled = false;
    okBtn.className = 'w-btn ' + (danger ? 'w-btn-danger' : 'w-btn-primary');
    const form = $('dlg-form');
    form.onsubmit = async e => {
      if (e.submitter && e.submitter.value === 'cancel') return;
      e.preventDefault();
      okBtn.disabled = true;
      const label = okBtn.textContent;
      okBtn.textContent = 'Memproses…';
      try {
        const message = await submit(form);
        dlg.close();
        if (message) toast(message);
      } catch (err) {
        $('dlg-err').textContent = err.message;
        $('dlg-err').classList.remove('hidden');
      } finally {
        okBtn.disabled = false;
        okBtn.textContent = label;
      }
    };
    dlg.showModal();
    const first = focus ? dlg.querySelector(focus) : dlg.querySelector('#dlg-body input, #dlg-body select') || okBtn;
    if (first) first.focus();
  }

  async function act(body) {
    const res = await post('/action', body);
    poll(true);
    return res.message;
  }

  /* ── action menu for a device ────────────────────────── */
  let menu = null;
  function closeMenu() {
    if (!menu) return;
    const opener = menu.opener;
    menu.remove();
    menu = null;
    document.removeEventListener('pointerdown', outside, true);
    if (opener) opener.focus();
  }
  function outside(e) { if (menu && !menu.contains(e.target)) closeMenu(); }
  function minutesToMorning() {
    const now = new Date(), t = new Date(now);
    t.setHours(6, 0, 0, 0);
    if (t <= now) t.setDate(t.getDate() + 1);
    return Math.round((t - now) / 60000);
  }
  function openMenu(btn, d) {
    closeMenu();
    const items = [];
    items.push(['detail', 'Lihat detail']);
    items.push(['rename', 'Ganti nama…']);
    if (d.blocked) items.push(['unblock', 'Izinkan tersambung lagi']);
    else if (!d.this_server) {
      items.push(['head', 'Blokir dari Wi-Fi']);
      items.push(['b1', 'Putuskan sekarang (1 menit)']);
      items.push(['b60', '1 jam']);
      items.push(['bnight', 'Sampai besok jam 06.00']);
      items.push(['b0', 'Sampai diizinkan lagi', 'danger']);
    }
    items.push(['hr']);
    items.push(['copy', 'Salin alamat MAC']);
    menu = document.createElement('div');
    menu.className = 'w-menu';
    menu.setAttribute('role', 'menu');
    menu.opener = btn;
    menu.innerHTML = items.map(([k, label, cls]) => k === 'hr' ? '<hr>' : k === 'head' ? `<div class="w-menu-head">${esc(label)}</div>`
      : `<button role="menuitem" data-k="${k}" class="${cls || ''}">${esc(label)}</button>`).join('');
    document.body.append(menu);
    const r = btn.getBoundingClientRect();
    const w = menu.offsetWidth, h = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + 'px';
    menu.style.top = (r.bottom + h + 8 > innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + 'px';
    menu.querySelector('button').focus();
    menu.addEventListener('keydown', e => {
      const list = [...menu.querySelectorAll('button')];
      const i = list.indexOf(document.activeElement);
      if (e.key === 'Escape') { e.preventDefault(); closeMenu(); }
      if (e.key === 'ArrowDown') { e.preventDefault(); list[(i + 1) % list.length].focus(); }
      if (e.key === 'ArrowUp') { e.preventDefault(); list[(i - 1 + list.length) % list.length].focus(); }
    });
    menu.addEventListener('click', e => {
      const k = e.target.closest('button')?.dataset.k;
      if (!k) return;
      closeMenu();
      deviceAction(k, d);
    });
    setTimeout(() => document.addEventListener('pointerdown', outside, true));
  }

  function deviceAction(k, d) {
    const who = `<b>${esc(d.name)}</b>`;
    if (k === 'detail') return showDetail(d);
    if (k === 'copy') {
      navigator.clipboard?.writeText(d.mac).then(() => toast(`MAC ${d.mac} disalin.`), () => toast(d.mac));
      return;
    }
    if (k === 'rename') {
      return ask({
        title: 'Ganti nama perangkat',
        body: `<p class="w-muted">Nama ini disimpan di router, jadi ikut tampil di aplikasi router juga. Kosongkan untuk kembali ke nama bawaan perangkat.</p>
          <label class="w-form">Nama <input name="name" maxlength="32" value="${esc(d.alias || d.name === d.mac ? d.alias : d.name)}" autocomplete="off"></label>`,
        submit: form => act({ kind: 'rename', mac: d.mac, name: form.elements.name.value.trim() }),
      });
    }
    if (k === 'unblock') {
      return ask({ title: 'Izinkan lagi?', body: `<p>${who} boleh tersambung ke Wi-Fi lagi.</p>`, ok: 'Izinkan',
        submit: () => act({ kind: 'unblock', mac: d.mac }) });
    }
    const minutes = { b1: 1, b60: 60, bnight: minutesToMorning(), b0: 0 }[k];
    if (minutes === undefined) return;
    const how = k === 'b1' ? 'diputus sekarang dan baru bisa tersambung lagi setelah 1 menit'
      : k === 'b0' ? 'diblokir sampai kamu izinkan lagi di tab Diblokir'
        : k === 'bnight' ? 'diblokir sampai besok jam 06.00' : 'diblokir selama 1 jam';
    ask({
      title: 'Blokir perangkat?',
      body: `<p>${who} (${esc(d.ip || d.mac)}) akan ${how}. Berlaku di Wi-Fi 2,4 GHz dan 5 GHz.</p>`,
      ok: k === 'b1' ? 'Putuskan' : 'Blokir', danger: true,
      submit: () => act({ kind: 'block', mac: d.mac, minutes }),
    });
  }

  function showDetail(d) {
    const row = (k, v) => (v === undefined || v === null || v === '' ? '' : `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`);
    const conn = d.conn === 'lan' ? `Kabel LAN ${d.port.replace('LAN', '')}` : `Wi-Fi ${bandName(d.band)}`;
    ask({
      title: d.name,
      body: `<dl class="w-dl">
        ${row('Status', d.blocked ? 'Diblokir' : d.online ? 'Tersambung' : `Terputus, terakhir ${d.last_seen ? ago(d.last_seen) : 'tidak diketahui'}`)}
        ${row('Pemakaian Wi-Fi', `${ACT[d.activity]?.[0] || ''}. ${ACT[d.activity]?.[1] || ''}`)}
        ${d.conn !== 'lan' ? row('Dipakai 24 jam', minutesText(d.active_min_24h)) : ''}
        ${d.last_awake ? row('Terakhir aktif', `${new Date(d.last_awake * 1000).toLocaleString('id-ID')} (${ago(d.last_awake)})`) : ''}
        ${row('Lewat', conn)}
        ${row('Alamat IP', d.ip)}
        ${row('Alamat MAC', d.mac + (d.random_mac ? ' (acak, fitur privasi HP)' : ''))}
        ${row('Nama dari perangkat', d.hostname)}
        ${row('Nama di router', d.alias)}
        ${d.rssi != null ? row('Sinyal', `${d.rssi} dBm, ${d.signal}`) : ''}
        ${d.snr != null ? row('SNR', `${d.snr} dB`) : ''}
        ${d.rx_mbps != null ? row('Kecepatan link', `unduh ${d.tx_mbps} Mbps, unggah ${d.rx_mbps} Mbps`) : ''}
        ${row('Standar Wi-Fi', d.standard)}
        ${d.connected_s != null ? row('Tersambung selama', dur(d.connected_s)) : ''}
        ${row('Jenis (DHCP)', d.vendor_class)}
        ${d.lease_s != null ? row('Sewa IP sisa', dur(d.lease_s)) : ''}
        ${d.first_seen ? row('Pertama terlihat', new Date(d.first_seen * 1000).toLocaleString('id-ID')) : ''}
        ${d.block_until ? row('Blokir berakhir', new Date(d.block_until * 1000).toLocaleString('id-ID')) : ''}
      </dl>${d.conn !== 'lan' && W.hist && W.hist.activity && W.hist.activity[d.mac] ? `<h3 class="w-label">24 jam terakhir</h3>${timeline(d.mac, true)}<p class="w-legend"><span class="w-key k2"></span>Dipakai <span class="w-key k1"></span>Tidur <span class="w-key k0"></span>Tidak tersambung</p>` : ''}${d.this_server ? '<p class="w-muted">Ini laptop yang menjalankan SquidWings, jadi tidak bisa diblokir dari sini.</p>' : ''}`,
      ok: 'Tutup',
      submit: async () => '',
    });
    $('dlg-cancel').classList.add('hidden');
    $('w-dialog').addEventListener('close', () => $('dlg-cancel').classList.remove('hidden'), { once: true });
  }

  /* ── rendering ───────────────────────────────────────── */
  function renderHead(s) {
    const r = s.router || {};
    const parts = [r.model || 'Router', s.host, r.uptime_s ? `nyala ${dur(r.uptime_s)}` : ''].filter(Boolean);
    $('w-router').textContent = parts.join(' · ');
    const h = s.health || {};
    const fresh = h.last_ok && Date.now() / 1000 - h.last_ok < 20;
    const live = $('w-live');
    live.className = 'w-live ' + (s.rebooting_until ? 'warn' : h.login_held || !fresh ? 'err' : 'ok');
    $('w-live-text').textContent = s.rebooting_until ? 'Router restart'
      : h.login_held ? 'Login ke router ditahan'
        : fresh ? `Terpantau, ${ago(h.last_ok)}` : h.last_ok ? `Data terakhir ${ago(h.last_ok)}` : 'Belum tersambung ke router';
    $('n-devices').textContent = s.counts ? String(s.counts.online) : '';
    $('n-blocked').textContent = s.counts && s.counts.blocked ? String(s.counts.blocked) : '';
  }

  function renderAlert(s) {
    const el = $('w-alert'), h = s.health || {};
    let html = '', warn = false;
    if (s.rebooting_until) {
      html = `<span>Router sedang restart. Perkiraan kembali sekitar ${esc(clock(s.rebooting_until))}.</span>`;
      warn = true;
    } else if (h.login_held) {
      html = `<span>${esc(h.login_held)}</span><button class="w-btn" data-relogin>Coba login lagi</button>`;
    } else if (h.last_error && (!h.last_ok || Date.now() / 1000 - h.last_ok > 30)) {
      html = `<span>${esc(h.last_error)}</span>`;
    }
    el.classList.toggle('hidden', !html);
    el.classList.toggle('warn', warn);
    if (el.dataset.html !== html) { el.innerHTML = html; el.dataset.html = html; }
  }

  function hop(title, value, note, cls = '', barsHtml = '') {
    return `<li class="w-hop ${cls}"><h3>${esc(title)}</h3><div class="w-val">${barsHtml}<span>${value}</span></div><p>${note}</p></li>`;
  }

  function renderPath(s) {
    const net = s.internet || {}, o = s.optic || {}, r = s.router || {}, c = s.counts || {};
    const up = net.connected;
    const rx = o.rx_dbm;
    const wifiOn = (s.ssids || []).filter(x => x.enabled && x.radio_on !== false).map(x => bandName(x.band));
    $('w-path').innerHTML = [
      hop('Internet', up ? 'Tersambung' : net.status ? 'Terputus' : 'Memuat', up ? `IP ${esc(net.ip)} · ${esc(dur(net.uptime_s))}` : esc(net.last_error || 'Menunggu data router'),
        up ? '' : net.status ? 'bad' : '', bars(up ? 4 : 1, up ? 'internet tersambung' : 'internet terputus')),
      hop('Sinyal fiber', rx != null ? `${nf1.format(rx)} <small>dBm</small>` : 'Memuat', rx != null ? (rx >= -25 ? 'Normal' : rx >= -27 ? 'Agak lemah' : 'Lemah, minta cek ISP') + (o.temp_c != null ? ` · modul ${nf0.format(o.temp_c)} °C` : '') : '',
        rx != null && rx < -27 ? 'bad' : rx != null && rx < -25 ? 'meh' : '', rx != null ? bars(fiberBars(rx), `sinyal fiber ${rx} dBm`) : ''),
      hop('Router', r.cpu != null ? `CPU ${r.cpu}% · RAM ${r.memory}%` : 'Memuat', `${esc(r.model || '')}${r.uptime_s ? ' · nyala ' + esc(dur(r.uptime_s)) : ''}`,
        r.cpu > 85 || r.memory > 90 ? 'meh' : ''),
      hop('Wi-Fi', `${(c.wifi_2g || 0) + (c.wifi_5g || 0)} <small>perangkat</small>`, `${c.active || 0} dipakai, ${c.asleep || 0} tidur · 2,4 GHz: ${c.wifi_2g || 0} · 5 GHz: ${c.wifi_5g || 0}${wifiOn.length < 2 && s.ssids && s.ssids.length ? ' · sebagian mati' : ''}`,
        wifiOn.length ? '' : 'bad'),
      hop('Kabel LAN', `${c.lan || 0} <small>perangkat</small>`, c.blocked ? `${c.blocked} perangkat diblokir` : 'Port LAN router'),
    ].join('');
  }

  function renderSpeed(s) {
    const sp = s.speed;
    const put = (id, v) => {
      const [num, unit] = sp ? rate(v) : ['0', 'Mbps'];
      $(id).innerHTML = `${esc(num)}<small>${esc(unit)}</small>`;
    };
    put('sp-down', sp && sp.down_bps);
    put('sp-up', sp && sp.up_bps);
    $('sp-today').textContent = s.today ? `${bytes(s.today.down + s.today.up)}` : '0';
    $('sp-today').title = s.today ? `Unduh ${bytes(s.today.down)}, unggah ${bytes(s.today.up)}` : '';
  }

  function renderNotes(s) {
    const notes = [];
    const net = s.internet || {}, o = s.optic || {}, r = s.router || {};
    if (net.status && !net.connected) notes.push(['err', `Internet terputus (${esc(net.status)}). Kalau lebih dari 10 menit, hubungi ISP.`]);
    if (o.rx_dbm != null && o.rx_dbm < -25) notes.push(['warn', `Sinyal fiber ${nf1.format(o.rx_dbm)} dBm, mendekati batas lemah. Kabel fiber yang tertekuk atau konektor kotor sering jadi sebabnya.`]);
    const devs = s.devices || [];
    const weak = devs.filter(d => d.online && d.rssi != null && d.rssi < -75);
    if (weak.length) notes.push(['warn', `${weak.length} perangkat sinyalnya lemah: ${esc(weak.slice(0, 3).map(d => d.name).join(', '))}. Dekatkan ke router, atau pakai Wi-Fi 2,4 GHz yang jangkauannya lebih jauh.`, 'weak']);
    const fresh = devs.filter(d => d.is_new && !d.this_server);
    if (fresh.length) notes.push(['', `${fresh.length} perangkat baru dalam 24 jam: ${esc(fresh.slice(0, 3).map(d => d.name).join(', '))}. Pastikan kamu kenal semuanya.`, 'new']);
    const mixed = (s.ssids || []).filter(x => x.security_mode === 'wpa/wpa2-psk');
    if (mixed.length) notes.push(['warn', `Keamanan Wi-Fi ${esc(mixed.map(x => x.ssid).join(' dan '))} masih WPA/WPA2 campuran (TKIP). WPA2 (AES) lebih aman dan lebih cepat; perangkat lama mungkin perlu disambung ulang.`, 'wifi']);
    if (r.memory > 90 || r.cpu > 85) notes.push(['warn', `Router sibuk (CPU ${r.cpu}%, RAM ${r.memory}%). Restart router di tab Alat bisa membantu kalau internet terasa lambat.`]);
    if (s.filter && s.filter.read && s.filter.mode === 1) notes.push(['warn', 'Filter MAC router mode daftar putih: blokir dari halaman ini tidak dipakai.']);
    if (!notes.length && net.connected) notes.push(['ok', 'Semua normal: internet tersambung, sinyal fiber bagus, tidak ada perangkat baru atau sinyal lemah.']);
    $('w-notes').innerHTML = notes.map(([cls, text, go]) => `<li class="${cls}"><span>${text}</span>${go ? `<button class="w-link" data-note="${go}">Lihat</button>` : ''}</li>`).join('');
  }

  const KIND_GROUP = { new_device: 'device', online: 'device', offline: 'device', internet_down: 'internet', internet_up: 'internet', optic_low: 'internet', action: 'action' };

  function renderFeed() {
    const list = W.events.slice(-6).reverse();
    $('w-feed-home').innerHTML = list.length ? list.map(e => `<li><time>${esc(clock(e.t))}</time><span>${esc(e.text)}</span></li>`).join('')
      : '<li class="w-muted">Belum ada aktivitas. Perangkat yang datang dan pergi tercatat di sini.</li>';
  }

  function renderLog() {
    const list = W.events.filter(e => W.kind === 'all' || KIND_GROUP[e.kind] === W.kind).slice().reverse();
    if (!list.length) { $('log-list').innerHTML = '<p class="w-empty">Belum ada aktivitas untuk saringan ini.</p>'; return; }
    const days = [];
    for (const e of list) {
      const label = dayLabel(e.t);
      if (!days.length || days[days.length - 1].label !== label) days.push({ label, items: [] });
      days[days.length - 1].items.push(e);
    }
    $('log-list').innerHTML = days.map(d => `<div class="w-day"><h3>${esc(d.label)}</h3><ul>${d.items.map(e =>
      `<li class="k-${esc(e.kind)}"><time>${esc(clock(e.t))}</time><span>${esc(e.text)}</span></li>`).join('')}</ul></div>`).join('');
  }

  function matches(d) {
    const f = W.filter;
    if (f === 'online' && !d.online) return false;
    if ((f === '5g' || f === '2g') && !(d.online && d.band === f)) return false;
    if (f === 'lan' && d.conn !== 'lan') return false;
    if (f === 'new' && !d.is_new) return false;
    if (f === 'weak' && !(d.online && d.rssi != null && d.rssi < -72)) return false;
    if (f === 'active' && d.activity !== 'aktif') return false;
    if (f === 'asleep' && d.activity !== 'tidur') return false;
    if (!W.q) return true;
    const q = W.q.toLowerCase();
    return [d.name, d.ip, d.mac, d.hostname, d.alias].some(v => String(v || '').toLowerCase().includes(q));
  }

  function renderDevices(s) {
    const list = (s.devices || []).filter(matches);
    if (!list.length) {
      $('dev-list').innerHTML = `<p class="w-empty">${W.q ? 'Tidak ada perangkat yang cocok dengan pencarian.' : 'Tidak ada perangkat untuk saringan ini.'}</p>`;
      return;
    }
    $('dev-list').innerHTML = list.map((d, i) => {
      const tags = [d.is_new ? '<span class="w-tag new">Baru</span>' : '', d.this_server ? '<span class="w-tag me">Laptop server</span>' : '',
        d.blocked ? '<span class="w-tag blk">Diblokir</span>' : ''].join('');
      const conn = d.online ? (d.conn === 'lan' ? 'Kabel LAN' : `Wi-Fi ${bandName(d.band)}`)
        : d.blocked ? 'Tidak bisa tersambung' : `Terputus${d.last_seen ? ', ' + ago(d.last_seen) : ''}`;
      const link = d.online && d.tx_mbps != null ? `link ${d.tx_mbps}/${d.rx_mbps} Mbps` : d.standard || '';
      const sig = d.online && d.rssi != null
        ? `<span class="w-sig">${bars(rssiBars(d.rssi), `sinyal ${d.signal}`)}<b>${d.rssi} dBm</b> ${esc(d.signal)}</span>` : '<span class="w-muted">Tanpa data sinyal</span>';
      const time = d.online && d.connected_s != null ? `tersambung ${dur(d.connected_s)}` : '';
      const used = d.conn === 'lan' ? '' : `Dipakai 24 jam: ${minutesText(d.active_min_24h)}${d.activity !== 'aktif' && d.last_awake ? `, terakhir ${ago(d.last_awake)}` : ''}`;
      return `<div class="w-dev ${d.online ? 'on' : 'off'} ${d.blocked ? 'blocked' : ''}">
        <div class="w-ico">${svg(d.kind)}<span class="w-state"></span></div>
        <div style="min-width:0"><div class="w-name">${esc(d.name)}${tags}</div><div class="w-meta">${actBadge(d)} ${esc(d.ip || 'tanpa IP')} · ${esc(d.mac)}</div>
          ${d.conn !== 'lan' ? `<div class="w-use">${timeline(d.mac)}<span class="w-muted">${esc(used)}</span></div>` : ''}</div>
        <div class="w-cell"><b>${esc(conn)}</b><div class="w-muted">${esc(link)}</div></div>
        <div class="w-cell">${sig}<div class="w-muted">${esc(time)}</div></div>
        <div class="w-actions">${d.blocked ? `<button class="w-btn" data-i="${i}" data-quick="unblock">Izinkan</button>` : ''}
          <button class="w-btn w-btn-icon" data-i="${i}" data-menu aria-label="Aksi untuk ${esc(d.name)}" aria-haspopup="menu">${svg('more')}</button></div>
      </div>`;
    }).join('');
    W.shown = list;
  }

  function strength(pw) {
    let score = 0;
    if (pw.length >= 8) score++;
    if (pw.length >= 12) score++;
    if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
    if (/\d/.test(pw)) score++;
    if (/[^A-Za-z0-9]/.test(pw)) score++;
    return Math.min(4, score);
  }

  function randomPassword() {
    const chars = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789';
    const buf = new Uint32Array(14);
    crypto.getRandomValues(buf);
    return Array.from(buf, n => chars[n % chars.length]).join('');
  }

  function renderWifi(s) {
    const box = $('w-bands');
    if (!s.ssids || !s.ssids.length) { box.innerHTML = '<p class="w-empty">Pengaturan Wi-Fi belum terbaca dari router.</p>'; return; }
    const me = (s.devices || []).find(d => d.this_server && d.online);
    box.innerHTML = optimizePanel() + s.ssids.map(x => {
      const on = x.radio_on !== false && x.enabled;
      const channel = x.channel ? `${x.channel}${x.auto_channel ? ' (otomatis)' : ''}` : 'otomatis';
      return `<article class="w-panel w-band" data-band="${esc(x.band)}">
        <div class="w-panel-head"><h2>${bars(on ? 4 : 1, on ? 'menyala' : 'mati')} Wi-Fi ${esc(bandName(x.band))}</h2>
          <span class="w-btns"><button class="w-btn" data-adv="${esc(x.band)}">Channel dan kecepatan</button><button class="w-btn" data-edit="${esc(x.band)}">Nama dan password</button></span></div>
        <p class="w-ssid">${esc(x.ssid)}</p>
        <dl class="w-facts">
          <div><dt>Perangkat</dt><dd>${x.clients} dari maks ${x.max_clients}</dd></div>
          <div><dt>Channel</dt><dd>${esc(channel)}</dd></div>
          <div><dt>Keamanan</dt><dd>${esc(x.security)}</dd></div>
          <div><dt>Standar</dt><dd>${esc(STD[x.standard] || x.standard || '')}</dd></div>
          <div><dt>Lebar kanal</dt><dd>${esc(x.width || 'otomatis')}</dd></div>
          <div><dt>Daya pancar</dt><dd>${x.power != null ? x.power + '%' : ''}</dd></div>
        </dl>
        <div class="w-switch"><span>Wi-Fi ${esc(bandName(x.band))} menyala<small>${me && me.band === x.band ? 'Laptop server tersambung lewat band ini' : 'Mati berarti semua perangkat di band ini terputus'}</small></span>
          <input type="checkbox" class="w-toggle" data-radio="${esc(x.band)}" ${x.radio_on !== false ? 'checked' : ''} aria-label="Wi-Fi ${esc(bandName(x.band))} menyala"></div>
        <div class="w-switch"><span>Nama Wi-Fi terlihat<small>Kalau disembunyikan, perangkat baru harus mengetik namanya sendiri</small></span>
          <input type="checkbox" class="w-toggle" data-visible="${esc(x.band)}" ${x.visible ? 'checked' : ''} aria-label="Nama Wi-Fi ${esc(bandName(x.band))} terlihat"></div>
        <div class="w-switch"><span>Isolasi antarperangkat<small>Perangkat tidak bisa saling melihat (cocok untuk tamu), tapi Chromecast dan printer jadi tidak terlihat</small></span>
          <input type="checkbox" class="w-toggle" data-isolation="${esc(x.band)}" ${x.isolation ? 'checked' : ''} aria-label="Isolasi antarperangkat ${esc(bandName(x.band))}"></div>
      </article>`;
    }).join('');
  }

  function editWifi(band) {
    const x = (W.s.ssids || []).find(v => v.band === band);
    if (!x) return;
    const security = ['wpa2-psk', 'wpa/wpa2-psk', 'wpa2/wpa3-psk'];
    const labels = { 'wpa2-psk': 'WPA2 (AES), disarankan', 'wpa/wpa2-psk': 'WPA/WPA2 campuran, untuk perangkat sangat lama', 'wpa2/wpa3-psk': 'WPA2/WPA3, paling baru' };
    ask({
      title: `Wi-Fi ${bandName(band)}`,
      body: `<div class="w-form">
        <label>Nama Wi-Fi (SSID) <input name="ssid" maxlength="32" value="${esc(x.ssid)}" autocomplete="off" spellcheck="false" required></label>
        <label>Password baru <span class="w-hint">Kosongkan kalau tidak diganti. Minimal 8 karakter.</span>
          <span class="w-pw"><input name="password" type="password" minlength="8" maxlength="63" autocomplete="new-password" spellcheck="false">
          <button type="button" class="w-btn" data-show>Lihat</button><button type="button" class="w-btn" data-gen>Buatkan</button></span>
          <span class="w-meter" aria-hidden="true"><i></i></span><span class="w-hint" data-strength></span></label>
        <label>Keamanan <select name="security">${security.map(k => `<option value="${k}" ${k === x.security_mode ? 'selected' : ''}>${esc(labels[k])}</option>`).join('')}</select>
          <span class="w-hint">Mengganti keamanan butuh password baru juga.</span></label>
        <label>Batas perangkat <input name="max" type="number" min="1" max="64" value="${x.max_clients}"></label>
        <p class="w-muted">Setelah disimpan, Wi-Fi ini memuat ulang beberapa detik. Kalau nama atau password berubah, semua perangkat harus disambungkan ulang dengan data baru${(W.s.devices || []).some(d => d.this_server && d.band === band) ? ', termasuk laptop server ini, jadi akses dari jauh putus sampai laptop disambung ulang' : ''}.</p>
      </div>`,
      submit: async form => {
        const el = form.elements;
        const body = { kind: 'wifi', band };
        const ssid = el.ssid.value;
        if (!ssid.trim()) throw new Error('Nama Wi-Fi tidak boleh kosong.');
        if (ssid !== x.ssid) body.ssid = ssid;
        const pw = el.password.value;
        if (pw) {
          if (pw.length < 8) throw new Error('Password minimal 8 karakter.');
          body.password = pw;
        }
        if (el.security.value !== x.security_mode) {
          if (!pw) throw new Error('Isi password baru untuk mengganti keamanan.');
          body.security = el.security.value;
        }
        const max = Number(el.max.value);
        if (!Number.isInteger(max) || max < 1 || max > 64) throw new Error('Batas perangkat harus 1 sampai 64.');
        if (max !== x.max_clients) body.max_clients = max;
        if (Object.keys(body).length <= 2) throw new Error('Belum ada yang diubah.');
        return act(body);
      },
    });
    const dlg = $('dlg-body');
    const pw = dlg.querySelector('input[name=password]');
    const meter = dlg.querySelector('.w-meter i'), word = dlg.querySelector('[data-strength]');
    const paint = () => {
      const n = pw.value ? strength(pw.value) : 0;
      meter.style.width = `${n * 25}%`;
      meter.style.background = n >= 3 ? 'var(--ok)' : n === 2 ? 'var(--warn)' : 'var(--err)';
      word.textContent = pw.value ? ['Terlalu lemah', 'Lemah', 'Cukup', 'Kuat', 'Sangat kuat'][n] : '';
    };
    pw.addEventListener('input', paint);
    dlg.querySelector('[data-show]').onclick = e => {
      pw.type = pw.type === 'password' ? 'text' : 'password';
      e.target.textContent = pw.type === 'password' ? 'Lihat' : 'Sembunyikan';
    };
    dlg.querySelector('[data-gen]').onclick = () => { pw.value = randomPassword(); pw.type = 'text'; dlg.querySelector('[data-show]').textContent = 'Sembunyikan'; paint(); };
  }

  function toggleSetting(input) {
    const band = input.dataset.radio || input.dataset.visible || input.dataset.isolation;
    const want = input.checked;
    input.checked = !want;   // shown as it is until the router confirms
    const x = (W.s.ssids || []).find(v => v.band === band) || {};
    const name = `Wi-Fi ${bandName(band)}`;
    let title, text, body, danger = false;
    if (input.dataset.radio) {
      title = want ? `Nyalakan ${name}?` : `Matikan ${name}?`;
      const mine = (W.s.devices || []).some(d => d.this_server && d.online && d.band === band);
      text = want ? `${name} menyala lagi dan perangkat bisa tersambung.`
        : `${x.clients || 0} perangkat di ${name} akan terputus.${mine ? ' Laptop server ini juga tersambung lewat band ini: akses dari jauh putus sampai Wi-Fi dinyalakan dari rumah.' : ''}`;
      body = { kind: 'radio', band, enabled: want };
      danger = !want;
    } else if (input.dataset.visible) {
      title = want ? `Tampilkan nama ${name}?` : `Sembunyikan nama ${name}?`;
      text = want ? 'Nama Wi-Fi muncul lagi di daftar Wi-Fi HP dan laptop.' : 'Perangkat yang sudah tersimpan tetap bisa tersambung. Perangkat baru harus mengetik nama Wi-Fi sendiri.';
      body = { kind: 'wifi', band, visible: want };
    } else {
      title = want ? 'Nyalakan isolasi antarperangkat?' : 'Matikan isolasi antarperangkat?';
      text = want ? 'Perangkat di Wi-Fi ini tidak bisa saling melihat. Casting ke TV dan printer Wi-Fi tidak akan terlihat.' : 'Perangkat bisa saling melihat lagi (casting, printer, berbagi file).';
      body = { kind: 'wifi', band, isolation: want };
    }
    ask({ title, body: `<p>${esc(text)}</p><p class="w-muted">Wi-Fi memuat ulang beberapa detik.</p>`, ok: want ? 'Nyalakan' : 'Lanjutkan', danger, submit: () => act(body) });
  }

  const STD = { '11b': '802.11b', '11g': '802.11g', '11n': '802.11n saja', '11bg': '802.11b/g', '11gn': '802.11g/n', '11bgn': '802.11b/g/n (Wi-Fi 4)',
    '11a': '802.11a', '11na': '802.11a/n', '11ac': '802.11a/n/ac (Wi-Fi 5)' };
  const WIDTH = { 0: 'Otomatis 20/40 MHz', 1: '20 MHz', 2: '40 MHz', 3: 'Otomatis 20/40/80 MHz' };
  const CH = { '2g': [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13], '5g': [36, 40, 44, 48, 149, 153, 157, 161, 165] };

  function optimizePanel() {
    const p = W.plan;
    if (!p) return '<article class="w-panel w-wide w-opt"><p class="w-muted">Memeriksa pengaturan Wi-Fi…</p></article>';
    const steps = (p.bands || []).flatMap(b => (b.steps || []).map(st => ({ ...st, band: b.band })));
    if (!steps.length) {
      return `<article class="w-panel w-wide w-opt ok"><div class="w-panel-head"><h2>Kecepatan maksimal</h2></div>
        <p>Kedua band sudah di pengaturan terbaik router ini: WPA2 (AES), standar terbaru, kanal terlebar yang bisa dipilih router sendiri, daya pancar 100%. Channel otomatis dipilih ulang secara berkala oleh router.</p></article>`;
    }
    const me = (W.s.devices || []).some(d => d.this_server && d.band === '5g');
    return `<article class="w-panel w-wide w-opt"><div class="w-panel-head"><h2>Bisa lebih cepat</h2><button class="w-btn w-btn-primary" data-optimize>Terapkan semua</button></div>
      <ul class="w-steps">${steps.map(st => `<li><b>${esc(bandName(st.band))} · ${esc(st.what)}</b> <span>${esc(st.now)} → ${esc(st.to)}</span><p class="w-muted">${esc(st.why)}</p></li>`).join('')}</ul>
      <p class="w-muted">Wi-Fi memuat ulang beberapa detik per band dan perangkat tersambung lagi sendiri${me ? ', termasuk laptop server ini' : ''}.</p></article>`;
  }

  async function loadPlan() {
    try { W.plan = await api('/plan'); } catch { W.plan = null; }
    if (W.tab === 'wifi' && !$('w-dialog').open) renderWifi(W.s);
  }

  function optimize() {
    ask({ title: 'Terapkan pengaturan tercepat?', body: '<p>Setiap band memuat ulang beberapa detik. Password dan nama Wi-Fi tidak berubah.</p>', ok: 'Terapkan',
      submit: async () => { const m = await act({ kind: 'optimize' }); await loadPlan(); return m; } });
  }

  function editAdvanced(band) {
    const x = (W.s.ssids || []).find(v => v.band === band);
    if (!x) return;
    const sel = (name, opts, cur) => `<select name="${name}">${opts.map(([v, l]) => `<option value="${v}" ${String(v) === String(cur) ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
    const chNow = x.auto_channel ? 0 : x.channel;
    const best = W.scan && (W.scan.channels || []).find(c => c.band === band);
    const chOpts = [[0, `Otomatis${x.auto_channel && x.channel ? ` (sekarang ${x.channel})` : ''}`], ...CH[band].map(c => [c, `Channel ${c}${best && best.best === c ? ' (paling sepi)' : ''}`])];
    const widths = band === '5g' ? [0, 1, 2, 3] : [0, 1, 2];
    const stds = band === '5g' ? ['11a', '11na', '11ac'] : ['11b', '11g', '11n', '11bg', '11gn', '11bgn'];
    ask({
      title: `Channel dan kecepatan ${bandName(band)}`,
      body: `<div class="w-form">
        <label>Channel ${sel('channel', chOpts, chNow)}<span class="w-hint">Otomatis: router memilih channel paling sepi dan memeriksanya ulang berkala.${band === '5g' ? ' Channel 52 sampai 64 (radar) hanya lewat otomatis.' : ''}</span></label>
        <label>Lebar kanal ${sel('width', widths.map(w => [w, WIDTH[w]]), x.width_code)}<span class="w-hint">Makin lebar makin cepat, tapi lebih mudah terganggu tetangga.</span></label>
        <label>Daya pancar ${sel('power', [100, 80, 60, 40, 20].map(v => [v, `${v}%`]), x.power)}</label>
        <label>Standar ${sel('standard', stds.map(v => [v, STD[v]]), x.standard)}<span class="w-hint">Standar terbaru tetap menerima perangkat lama.</span></label>
        ${!best ? '<p class="w-muted">Pindai Wi-Fi tetangga di tab Alat untuk melihat channel yang paling sepi.</p>' : ''}
      </div>`,
      submit: async form => {
        const el = form.elements, body = { kind: 'advanced', band };
        const ch = Number(el.channel.value), w = Number(el.width.value), pw = Number(el.power.value), st = el.standard.value;
        if (ch !== chNow) body.channel = ch;
        if (w !== x.width_code) body.width = w;
        if (pw !== x.power) body.power = pw;
        if (st !== x.standard) body.standard = st;
        if (Object.keys(body).length <= 2) throw new Error('Belum ada yang diubah.');
        const m = await act(body);
        loadPlan();
        return m;
      },
    });
  }

  function useChannel(band, channel) {
    ask({ title: `Pakai channel ${channel}?`, body: `<p>Wi-Fi ${esc(bandName(band))} pindah ke channel ${channel} dan memuat ulang beberapa detik. Channel jadi tetap (tidak otomatis) sampai diganti lagi di tab Wi-Fi.</p>`,
      ok: 'Pindah channel', submit: () => act({ kind: 'advanced', band, channel }) });
  }

  function renderBlocked(s) {
    const list = (s.devices || []).filter(d => d.blocked);
    if (!list.length) { $('blk-list').innerHTML = '<p class="w-empty">Tidak ada perangkat yang diblokir.</p>'; return; }
    $('blk-list').innerHTML = `<div class="w-scroll"><table class="w-table"><thead><tr><th>Perangkat</th><th>MAC</th><th>Sampai</th><th></th></tr></thead><tbody>${list.map(d =>
      `<tr><td>${esc(d.name)}</td><td class="num">${esc(d.mac)}</td><td>${d.block_until ? `${esc(new Date(d.block_until * 1000).toLocaleString('id-ID', { weekday: 'short', hour: '2-digit', minute: '2-digit' }))} <span class="w-muted">(${esc(dur(d.block_until - Date.now() / 1000))} lagi)</span>` : 'Sampai diizinkan'}</td>
        <td><button class="w-btn" data-unblock="${esc(d.mac)}">Izinkan</button></td></tr>`).join('')}</tbody></table></div>`;
  }

  function renderHealth(s) {
    const h = s.health || {};
    const ms = Object.entries(h.fetch_ms || {}).map(([k, v]) => `${k} ${v} ms`).join(', ');
    const rows = [
      ['Login router', h.login_held ? 'Ditahan, menunggu kamu' : h.logged_in ? 'Aktif' : 'Belum'],
      ['Data terakhir', h.last_ok ? `${clock(h.last_ok)} (${ago(h.last_ok)})` : 'Belum ada'],
      ['Masalah terakhir', h.last_error || 'Tidak ada'],
      ['Login sejak mulai', String(h.logins ?? 0)],
      ['Waktu baca router', ms || 'Belum ada'],
      ['Pemantau jalan sejak', h.started ? new Date(h.started * 1000).toLocaleString('id-ID') : ''],
      ['Firmware', `${s.router?.software || ''} (${s.router?.hardware || ''})`],
    ];
    $('w-health').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  }

  /* ── charts (canvas, colours from the palette) ───────── */
  function css(name, fallback) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback; }
  function fit(canvas) {
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return [ctx, w, h];
  }
  function niceMax(v) {
    if (v <= 0) return 1e6;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  function drawSpeed() {
    const canvas = $('w-chart');
    if (!canvas.clientWidth || !W.hist) return;
    const now = Date.now() / 1000;
    const pts = W.range > 3600 ? (W.hist.minutes || []).map(m => [m.t, m.down, m.up]) : (W.hist.live || []).filter(p => p[0] >= now - W.range);
    const [ctx, w, h] = fit(canvas);
    const pad = { l: 52, r: 8, t: 8, b: 20 };
    const muted = css('--muted', '#666'), line = css('--line', '#ddd');
    ctx.font = `11px ${css('--mono', 'monospace')}`;
    if (pts.length < 2) {
      ctx.fillStyle = muted;
      ctx.fillText('Grafik terisi setelah beberapa detik pemantauan.', pad.l, h / 2);
      $('w-peak').textContent = '';
      return;
    }
    const t0 = W.range > 3600 ? pts[0][0] : now - W.range, t1 = now;
    const max = niceMax(Math.max(...pts.map(p => Math.max(p[1], p[2]))));
    const x = t => pad.l + (t - t0) / (t1 - t0) * (w - pad.l - pad.r);
    const y = v => h - pad.b - v / max * (h - pad.t - pad.b);
    ctx.strokeStyle = line; ctx.fillStyle = muted; ctx.lineWidth = 1;
    for (let i = 0; i <= 2; i++) {
      const v = max * i / 2, yy = Math.round(y(v)) + 0.5;
      ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
      ctx.fillText(rateText(v), 0, yy + 4);
    }
    ctx.fillText(clock(t0), pad.l, h - 4);
    const end = clock(t1);
    ctx.fillText(end, w - pad.r - ctx.measureText(end).width, h - 4);
    const series = (i, color, fill) => {
      ctx.beginPath();
      pts.forEach((p, k) => (k ? ctx.lineTo(x(p[0]), y(p[i])) : ctx.moveTo(x(p[0]), y(p[i]))));
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.stroke();
      if (fill) {
        ctx.lineTo(x(pts[pts.length - 1][0]), y(0)); ctx.lineTo(x(pts[0][0]), y(0)); ctx.closePath();
        ctx.globalAlpha = 0.12; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
      }
    };
    series(2, css('--chart-2', muted), false);
    series(1, css('--accent', '#077'), true);
    const peak = pts.reduce((a, p) => (p[1] > a[1] ? p : a), pts[0]);
    $('w-peak').textContent = `· puncak unduh ${rateText(peak[1])} jam ${clock(peak[0])}`;
  }

  function drawUsage() {
    const canvas = $('w-usage');
    if (!canvas.clientWidth || !W.hist) return;
    const days = (W.hist.usage || []).slice().reverse();
    const [ctx, w, h] = fit(canvas);
    const muted = css('--muted', '#666');
    ctx.font = `11px ${css('--mono', 'monospace')}`;
    if (!days.length) { ctx.fillStyle = muted; ctx.fillText('Pemakaian harian tercatat mulai hari ini.', 8, h / 2); $('usage-sum').textContent = ''; return; }
    const pad = { l: 52, r: 8, t: 8, b: 20 };
    const max = niceMax(Math.max(...days.map(d => d.down + d.up)));
    const bw = Math.max(4, (w - pad.l - pad.r) / Math.max(days.length, 7) - 4);
    const y = v => h - pad.b - v / max * (h - pad.t - pad.b);
    ctx.strokeStyle = css('--line', '#ddd'); ctx.fillStyle = muted;
    for (let i = 0; i <= 2; i++) { const yy = Math.round(y(max * i / 2)) + 0.5; ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke(); ctx.fillText(bytes(max * i / 2), 0, yy + 4); }
    days.forEach((d, i) => {
      const x0 = pad.l + i * (bw + 4);
      ctx.fillStyle = css('--accent', '#077');
      ctx.fillRect(x0, y(d.down), bw, y(0) - y(d.down));
      ctx.fillStyle = css('--chart-2', muted);
      ctx.fillRect(x0, y(d.down + d.up), bw, y(d.down) - y(d.down + d.up));
      if (i === 0 || i === days.length - 1) { ctx.fillStyle = muted; ctx.fillText(d.date.slice(5), x0, h - 4); }
    });
    const total = days.reduce((a, d) => a + d.down + d.up, 0);
    $('usage-sum').innerHTML = `<span class="w-key w-key-down"></span>Unduh <span class="w-key w-key-up"></span>Unggah · total ${esc(bytes(total))} dalam ${days.length} hari`;
  }

  /* ── channel scan ────────────────────────────────────── */
  async function scan() {
    const btn = $('scan-btn');
    btn.disabled = true;
    btn.textContent = 'Memindai…';
    try {
      W.scan = await post('/scan');
      if (!W.scan.ok) throw new Error(W.scan.error || 'Router tidak memberi hasil pindai.');
      renderScan();
    } catch (err) {
      $('scan-out').innerHTML = `<p class="w-err">${esc(err.message)}</p>`;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Pindai lagi';
    }
  }

  function renderScan() {
    const r = W.scan;
    if (!r) return;
    const chans = (r.channels || []).map(c => {
      const max = Math.max(1, ...c.scores.map(s => s.load));
      const quiet = c.current && (c.best === c.current || c.current_load <= c.best_load);
      const advice = !c.networks ? 'Tidak ada Wi-Fi lain terdengar di band ini.'
        : quiet ? `Channel sekarang (${c.current}) sudah termasuk yang paling sepi.`
          : `Paling sepi: channel ${c.best}${c.current ? `, sekarang ${c.current}` : ''}.`;
      const move = c.networks && c.best && !quiet ? `<button class="w-btn" data-usech="${esc(c.band)}:${c.best}">Pakai channel ${c.best}</button>` : '';
      return `<div><h3 class="w-label">${esc(bandName(c.band))} · ${c.networks} jaringan</h3>
        ${c.scores.map(s => `<div class="w-chan-row ${s.channel === c.best ? 'best' : ''} ${s.channel === c.current ? 'cur' : ''}">
          <b>Ch ${s.channel}</b><span class="bar"><i style="width:${Math.round(s.load / max * 100)}%"></i></span><span class="w-muted">${s.channel === c.current ? 'kini' : s.channel === c.best ? 'sepi' : ''}</span></div>`).join('')}
        <p class="w-muted">${esc(advice)}</p>${move}</div>`;
    }).join('');
    const all = (r.networks || []).slice().sort((a, b) => b.rssi - a.rssi);
    const nets = all.filter(n => W.scanBand === 'all' || n.band === W.scanBand);
    const own = new Set((W.s?.ssids || []).map(x => x.ssid));
    const count = b => all.filter(n => b === 'all' || n.band === b).length;
    const strong = all.filter(n => n.rssi >= -67 && !own.has(n.ssid)).length;
    const open = all.filter(n => /open|none|tanpa/i.test(n.security || '')).length;
    $('scan-out').innerHTML = `<dl class="w-facts w-scan-sum">
        <div><dt>Wi-Fi terdengar</dt><dd>${all.length}</dd></div>
        <div><dt>2,4 / 5 GHz</dt><dd>${count('2g')} / ${count('5g')}</dd></div>
        <div><dt>Tetangga bersinyal kuat</dt><dd>${strong}</dd></div>
        <div><dt>Tanpa password</dt><dd>${open}</dd></div>
      </dl>
      <div class="w-chan">${chans}</div>
      <div class="w-toolbar"><div class="w-chips" role="group" aria-label="Saring hasil pindai" id="scan-filter">
        ${[['all', 'Semua'], ['2g', '2,4 GHz'], ['5g', '5 GHz']].map(([k, l]) => `<button data-sb="${k}" aria-pressed="${W.scanBand === k}">${l} (${count(k)})</button>`).join('')}</div></div>
      <div class="w-scroll"><table class="w-table"><thead><tr><th>Nama Wi-Fi</th><th>Band</th><th>Channel</th><th>Sinyal</th><th>Keamanan</th><th>Standar</th><th>Maks</th><th>BSSID</th></tr></thead><tbody>
      ${nets.map(n => `<tr${own.has(n.ssid) ? ' class="own"' : ''}><td>${esc(n.ssid || '(tersembunyi)')}${own.has(n.ssid) ? ' <span class="w-tag me">punyamu</span>' : ''}</td><td>${esc(bandName(n.band))}</td><td class="num">${n.channel}</td>
        <td><span class="w-sig">${bars(rssiBars(n.rssi), `${n.rssi} dBm`)} <span class="num">${n.rssi} dBm</span></span></td><td>${esc(n.security)}</td>
        <td>${esc(n.standard || '')}</td><td class="num">${n.max_mbps ? `${n.max_mbps} Mbps` : ''}</td><td class="num">${esc(n.bssid || '')}</td></tr>`).join('')}
      </tbody></table></div><p class="w-muted">Dipindai ${esc(clock(r.t))}. Sinyal tetangga di atas -67 dBm pada channel yang sama paling banyak memperlambat Wi-Fi kamu.</p>`;
  }

  /* ── polling ─────────────────────────────────────────── */
  function renderAll() {
    const s = W.s;
    if (!s) return;
    renderHead(s);
    renderAlert(s);
    if (W.tab === 'home') { renderPath(s); renderSpeed(s); renderNotes(s); renderFeed(); }
    if (W.tab === 'devices' && !menu) renderDevices(s);
    if (W.tab === 'wifi' && !$('w-dialog').open) renderWifi(s);
    if (W.tab === 'blocked') renderBlocked(s);
    if (W.tab === 'log') renderLog();
    if (W.tab === 'tools') renderHealth(s);
  }

  async function loadEvents() {
    const data = await api(`/events?after=${W.last}`);
    if (data.events && data.events.length) {
      W.events = W.events.concat(data.events).slice(-400);
      W.last = data.last;
    } else if (data.last < W.last) {
      W.events = []; W.last = 0;   // the daemon's log started over
    }
  }

  let polling = false;
  async function poll(force = false) {
    if (polling || (document.hidden && !force)) return;
    polling = true;
    try {
      W.s = await api('/status');
      W.statusAt = Date.now();
      if ((W.s.last_event || 0) !== W.last) await loadEvents();
      if (force || Date.now() - W.histAt > HISTORY_MS) {
        W.hist = await api('/history');
        W.histAt = Date.now();
      }
      renderAll();
      if (W.tab === 'wifi' && force) loadPlan();
      if (W.tab === 'home') drawSpeed();
      if (W.tab === 'tools') drawUsage();
    } catch (err) {
      const live = $('w-live');
      live.className = 'w-live err';
      $('w-live-text').textContent = 'Tidak tersambung';
      const el = $('w-alert');
      el.classList.remove('hidden', 'warn');
      el.textContent = err.message;
      el.dataset.html = '';
    } finally {
      polling = false;
    }
  }

  /* ── wiring ──────────────────────────────────────────── */
  const tabs = [...document.querySelectorAll('[role=tab]')];
  function showTab(name, focus = false) {
    W.tab = name;
    for (const t of tabs) {
      const on = t.dataset.tab === name;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      $(t.getAttribute('aria-controls')).classList.toggle('hidden', !on);
      if (on && focus) t.focus();
    }
    renderAll();
    if (name === 'home') drawSpeed();
    if (name === 'tools') drawUsage();
    if (name === 'wifi') loadPlan();
    history.replaceState(null, '', `#${name}`);
  }
  tabs.forEach((t, i) => {
    t.addEventListener('click', () => showTab(t.dataset.tab));
    t.addEventListener('keydown', e => {
      const k = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (k) { e.preventDefault(); showTab(tabs[(i + k + tabs.length) % tabs.length].dataset.tab, true); }
    });
  });

  document.addEventListener('click', e => {
    const el = e.target.closest('button');
    if (!el) return;
    if (el.dataset.go) showTab(el.dataset.go);
    if (el.dataset.note === 'weak') { W.filter = 'weak'; syncChips('dev-filter', 'f', 'weak'); showTab('devices'); }
    if (el.dataset.note === 'new') { W.filter = 'new'; syncChips('dev-filter', 'f', 'new'); showTab('devices'); }
    if (el.dataset.note === 'wifi') showTab('wifi');
    if (el.hasAttribute('data-relogin')) relogin(el);
    if (el.dataset.menu !== undefined && W.shown) openMenu(el, W.shown[Number(el.dataset.i)]);
    if (el.dataset.quick === 'unblock' && W.shown) deviceAction('unblock', W.shown[Number(el.dataset.i)]);
    if (el.dataset.edit) editWifi(el.dataset.edit);
    if (el.dataset.adv) editAdvanced(el.dataset.adv);
    if (el.hasAttribute('data-optimize')) optimize();
    if (el.dataset.usech) { const [b, c] = el.dataset.usech.split(':'); useChannel(b, Number(c)); }
    if (el.dataset.sb) { W.scanBand = el.dataset.sb; renderScan(); }
    if (el.dataset.unblock) {
      const d = (W.s.devices || []).find(v => v.mac === el.dataset.unblock);
      if (d) deviceAction('unblock', d);
    }
  });
  document.addEventListener('change', e => {
    const el = e.target;
    if (el.matches && el.matches('.w-toggle')) toggleSetting(el);
  });

  function syncChips(id, key, value) {
    for (const b of $(id).querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset[key] === value));
  }
  $('dev-filter').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    W.filter = b.dataset.f;
    syncChips('dev-filter', 'f', W.filter);
    renderAll();
  });
  $('log-filter').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    W.kind = b.dataset.k;
    syncChips('log-filter', 'k', W.kind);
    renderLog();
  });
  $('dev-q').addEventListener('input', e => { W.q = e.target.value.trim(); renderAll(); });
  document.querySelector('.w-seg').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    W.range = Number(b.dataset.range);
    for (const x of document.querySelectorAll('.w-seg button')) x.setAttribute('aria-pressed', String(x === b));
    drawSpeed();
  });
  $('scan-btn').addEventListener('click', scan);

  async function relogin(btn) {
    btn.disabled = true;
    try { toast(await act({ kind: 'relogin' })); } catch (err) { toast(err.message, true); } finally { btn.disabled = false; }
  }
  $('relogin-btn').addEventListener('click', e => relogin(e.currentTarget));

  const MAC_RE = /^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$/;
  $('blk-form').addEventListener('submit', async e => {
    e.preventDefault();
    const mac = $('blk-mac').value.trim().toUpperCase().replace(/-/g, ':');
    const err = $('blk-err');
    if (!MAC_RE.test(mac)) { err.textContent = 'Tulis MAC seperti AA:BB:CC:DD:EE:FF (6 pasang huruf atau angka 0 sampai 9, A sampai F).'; err.classList.remove('hidden'); return; }
    err.classList.add('hidden');
    const d = (W.s?.devices || []).find(v => v.mac === mac) || { mac, name: mac, ip: '' };
    ask({ title: 'Blokir perangkat?', body: `<p><b>${esc(d.name)}</b> tidak bisa tersambung ke Wi-Fi ${$('blk-min').value === '0' ? 'sampai diizinkan lagi' : 'untuk sementara'}.</p>`,
      ok: 'Blokir', danger: true, submit: async () => { const m = await act({ kind: 'block', mac, minutes: Number($('blk-min').value) }); $('blk-mac').value = ''; return m; } });
  });

  $('reboot-word').addEventListener('input', e => { $('reboot-btn').disabled = e.target.value.trim() !== 'RESTART'; });
  $('reboot-form').addEventListener('submit', e => {
    e.preventDefault();
    if ($('reboot-word').value.trim() !== 'RESTART') return;
    ask({ title: 'Restart router sekarang?', body: '<p>Internet dan Wi-Fi rumah mati sekitar 2 sampai 3 menit.</p>', ok: 'Restart', danger: true,
      submit: async () => { const m = await act({ kind: 'reboot', confirm: 'RESTART' }); $('reboot-word').value = ''; $('reboot-btn').disabled = true; return m; } });
  });

  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(true); });
  window.addEventListener('resize', () => { if (W.tab === 'home') drawSpeed(); if (W.tab === 'tools') drawUsage(); });
  window.addEventListener('sq-theme', () => { drawSpeed(); drawUsage(); });

  const start = location.hash.slice(1);
  if (tabs.some(t => t.dataset.tab === start)) showTab(start);
  poll(true);
  setInterval(() => poll(false), STATUS_MS);
})();
