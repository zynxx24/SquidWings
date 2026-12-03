/* Chat widgets: blocks in an answer that the chat draws as something to tap.

   ```pilihan      one option per line; a tap sends it as the user's reply. "@lokasi" asks the browser for
                   the user's location and sends that.
   ```tempat       a places card a maps tool made: tabs per place, a small map, "Rute ke sini".
   ```rute         a route card: our map with the road line, Google Maps with the route filled in, the steps.

   The tool blocks hold only an id on their first line (the card is fetched from the chat's widget store);
   the lines after it are what Telegram and the terminal show, and what shows here if the card is gone. */
(() => {
  'use strict';

  const SQ = () => window.SQ;
  const esc = text => SQ().esc(String(text ?? ''));
  const LOCATION = '@lokasi';
  const ID = /^[0-9a-f]{10}$/;
  // Card data can come from an imported scrape: only web links reach an href, only Google's map page the frame.
  const safeUrl = url => (/^https?:\/\//i.test(String(url || '')) ? String(url) : '');
  const EMBED = /^https:\/\/www\.google\.com\/maps\/embed\?/;
  const safeEmbed = url => (EMBED.test(String(url || '')) ? String(url) : '');

  /* ── Leaflet, loaded the first time a map is drawn ─────────────────────── */
  let leaflet = null;
  function loadLeaflet() {
    if (window.L) return Promise.resolve(window.L);
    if (leaflet) return leaflet;
    leaflet = new Promise((resolve, reject) => {
      const css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = '/static/vendor/leaflet/leaflet.css';
      document.head.appendChild(css);
      const script = document.createElement('script');
      script.src = '/static/vendor/leaflet/leaflet.js';
      script.onload = () => resolve(window.L);
      script.onerror = () => { leaflet = null; reject(new Error('Peta tidak bisa dimuat.')); };
      document.head.appendChild(script);
    });
    return leaflet;
  }

  function dark() {
    const theme = document.documentElement.dataset.theme;
    return theme === 'dark' || (theme !== 'light' && window.matchMedia('(prefers-color-scheme: dark)').matches);
  }

  async function makeMap(box) {
    const L = await loadLeaflet();
    const map = L.map(box, { zoomControl: true, attributionControl: true, scrollWheelZoom: false, tap: true });
    // OpenStreetMap's own tiles: a browser with this page as referrer is within their tile policy. Dark themes
    // get them inverted by CSS (.wg-dark).
    box.classList.toggle('wg-dark', dark());
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, referrerPolicy: 'strict-origin-when-cross-origin',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
    }).addTo(map);
    return { L, map };
  }

  const pin = (L, label, kind = '') => L.divIcon({
    className: 'wg-pin-wrap', html: `<span class="wg-pin ${kind}">${esc(label)}</span>`, iconSize: [28, 28], iconAnchor: [14, 14],
  });

  /* ── Sending a reply ───────────────────────────────────────────────────── */
  function send(text) {
    const sq = SQ();
    if (!sq || !sq.sendText) return false;
    if (sq.S.busy) { sq.toast('Tunggu balasan ini selesai dulu.'); return false; }
    sq.sendText(text);
    return true;
  }

  function shareLocation(button) {
    if (!window.isSecureContext || !navigator.geolocation) {
      SQ().toast('Lokasi hanya bisa dibaca lewat link https atau di komputer ini. Ketik alamatmu saja.');
      return;
    }
    const before = button.innerHTML;
    button.disabled = true;
    button.textContent = 'Membaca lokasi…';
    navigator.geolocation.getCurrentPosition(pos => {
      const { latitude, longitude, accuracy } = pos.coords;
      button.innerHTML = before;
      button.disabled = false;
      const sent = send(`📍 Lokasi saya sekarang: ${latitude.toFixed(6)}, ${longitude.toFixed(6)} (akurasi ±${Math.round(accuracy)} m)`);
      if (sent) button.closest('.choices')?.classList.add('done');
    }, err => {
      button.innerHTML = before;
      button.disabled = false;
      SQ().toast(err.code === 1
        ? 'Izin lokasi ditolak. Izinkan lokasi untuk situs ini di pengaturan browser, atau ketik alamatmu.'
        : 'Lokasi belum terbaca. Coba lagi di tempat terbuka, atau ketik alamatmu.');
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
  }

  /* ── ```pilihan ────────────────────────────────────────────────────────── */
  function choices(lines) {
    const options = lines.map(l => l.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, '').trim()).filter(Boolean).slice(0, 12);
    const group = document.createElement('div');
    group.className = 'choices';
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', 'Pilihan jawaban');
    options.forEach(option => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'choice';
      if (option.toLowerCase() === LOCATION) {
        button.classList.add('choice-location');
        button.innerHTML = `${SQ().icon('place', 15)}<span>Pakai lokasi saya</span>`;
        button.onclick = () => shareLocation(button);
      } else {
        button.textContent = option;
        button.onclick = () => {
          if (!send(option)) return;
          group.classList.add('done');
          button.classList.add('chosen');
          button.setAttribute('aria-pressed', 'true');
        };
      }
      group.appendChild(button);
    });
    return group;
  }

  /* ── Cards from the widget store ───────────────────────────────────────── */
  function fallback(lines, message) {
    const box = document.createElement('div');
    box.className = 'wg-fallback';
    const links = lines.map(line => esc(line).replace(/(https:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>'));
    box.innerHTML = `${message ? `<p class="wg-note">${esc(message)}</p>` : ''}<p>${links.join('<br>')}</p>`;
    return box;
  }

  async function card(kind, lines) {
    const id = (lines[0] || '').trim();
    const holder = document.createElement('div');
    holder.className = `wg wg-${kind} wg-loading`;
    holder.setAttribute('aria-busy', 'true');
    holder.innerHTML = `<div class="wg-skeleton">${kind === 'tempat' ? 'Menyiapkan daftar tempat…' : 'Menyiapkan peta rute…'}</div>`;
    const session = SQ().S.session;
    if (!ID.test(id) || !session) {
      holder.replaceChildren(fallback(lines.slice(ID.test(id) ? 1 : 0)));
      holder.classList.remove('wg-loading');
      return holder;
    }
    SQ().api(`/api/session/${encodeURIComponent(session)}/widget/${id}`).then(data => {
      holder.classList.remove('wg-loading');
      holder.removeAttribute('aria-busy');
      holder.replaceChildren();
      if (data.type === 'places') placesCard(holder, data);
      else if (data.type === 'route') routeCard(holder, data);
      else holder.replaceChildren(fallback(lines.slice(1)));
    }).catch(err => {
      holder.classList.remove('wg-loading');
      holder.removeAttribute('aria-busy');
      holder.replaceChildren(fallback(lines.slice(1), `Kartu tidak bisa dimuat (${err.message}).`));
    });
    return holder;
  }

  /* Tabs with arrow keys, as a tablist should have. */
  function tablist(bar, onSelect) {
    const tabs = () => [...bar.querySelectorAll('[role="tab"]')];
    bar.addEventListener('click', e => {
      const tab = e.target.closest('[role="tab"]');
      if (tab) onSelect(tab);
    });
    bar.addEventListener('keydown', e => {
      const list = tabs();
      const at = list.indexOf(document.activeElement);
      if (at < 0) return;
      const next = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: list.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      const tab = list[(next + list.length) % list.length];
      tab.focus();
      onSelect(tab);
    });
  }

  function selectTab(bar, tab) {
    bar.querySelectorAll('[role="tab"]').forEach(t => {
      const on = t === tab;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
    });
    tab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  /* ── ```tempat: places as tabs ─────────────────────────────────────────── */
  function placesCard(root, data) {
    const places = (data.places || []).filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon));
    const from = Array.isArray(data.from) ? data.from : null;
    // A search from coordinates is a search from where the user is.
    const fromName = !data.from_name || /^[-\d.,\s]+$/.test(data.from_name) ? (from ? 'lokasimu' : '') : data.from_name;
    const uid = `wg${Math.random().toString(36).slice(2, 8)}`;
    root.setAttribute('aria-label', data.title || 'Tempat');
    root.innerHTML = `
      <header class="wg-head"><span class="wg-ico">${SQ().icon('place', 16)}</span>
        <div class="wg-title"><b>${esc(data.title || 'Tempat')}</b>
        <span class="wg-sub">${places.length} tempat${fromName ? ` · dari ${esc(fromName)}` : ''}</span></div></header>
      <div class="wg-map" aria-hidden="true"></div>
      <div class="wg-tabs" role="tablist" aria-label="Daftar tempat">${places.map((p, i) => `
        <button type="button" role="tab" id="${uid}-t${i}" aria-controls="${uid}-panel" aria-selected="false" tabindex="-1" data-i="${i}">
          <span class="wg-num">${i + 1}</span><span class="wg-tab-name">${esc(p.name)}</span>${p.distance ? `<span class="wg-tab-dist">${esc(p.distance)}</span>` : ''}
        </button>`).join('')}</div>
      <div class="wg-panel" role="tabpanel" id="${uid}-panel" tabindex="0"></div>
      ${safeUrl(data.search) ? `<footer class="wg-foot"><a href="${esc(safeUrl(data.search))}" target="_blank" rel="noopener">Cari yang sama di Google Maps ↗</a></footer>` : ''}`;
    if (!places.length) {
      root.querySelector('.wg-panel').innerHTML = '<p class="wg-note">Tidak ada tempat dengan titik lokasi.</p>';
      return;
    }
    const bar = root.querySelector('.wg-tabs');
    const panel = root.querySelector('.wg-panel');
    const markers = [];
    let current = -1;

    const show = i => {
      current = i;
      const p = places[i];
      selectTab(bar, bar.querySelector(`[data-i="${i}"]`));
      panel.setAttribute('aria-labelledby', `${uid}-t${i}`);
      const facts = [
        p.rating ? `<span class="wg-rating">★ ${esc(p.rating)}${p.reviews ? ` <small>(${esc(p.reviews)} ulasan)</small>` : ''}</span>` : '',
        p.opening_hours ? `<span>Buka: ${esc(p.opening_hours)}</span>` : '',
        p.cuisine ? `<span>Masakan: ${esc(p.cuisine)}</span>` : '',
      ].filter(Boolean);
      panel.innerHTML = `
        <h4 class="wg-name">${esc(p.name)}</h4>
        <p class="wg-meta">${[p.category, p.distance ? `${p.distance} dari ${fromName || 'titik cari'}` : ''].filter(Boolean).map(esc).join(' · ')}</p>
        ${p.address ? `<p class="wg-addr">${esc(p.address)}</p>` : ''}
        ${facts.length ? `<p class="wg-facts">${facts.join('')}</p>` : ''}
        <div class="wg-actions">
          <button type="button" class="wg-btn primary" data-act="route">${SQ().icon('route', 15)}<span>Rute ke sini</span></button>
          <button type="button" class="wg-btn" data-act="ask">Tanya soal tempat ini</button>
          ${safeUrl(p.google_maps) ? `<a class="wg-btn" href="${esc(safeUrl(p.google_maps))}" target="_blank" rel="noopener">Google Maps ↗</a>` : ''}
          ${safeUrl(p.website) ? `<a class="wg-btn ghost" href="${esc(safeUrl(p.website))}" target="_blank" rel="noopener">Situs ↗</a>` : ''}
        </div>`;
      const at = `${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}`;
      panel.querySelector('[data-act="route"]').onclick = () => {
        const start = from ? `${fromName && fromName !== 'lokasimu' ? fromName : 'lokasi saya'} (${from[0].toFixed(6)}, ${from[1].toFixed(6)})` : 'lokasi saya';
        send(`Tunjukkan rute ke ${p.name} (${at}) dari ${start}.`);
      };
      panel.querySelector('[data-act="ask"]').onclick = () => send(`Ceritakan soal ${p.name}${p.address ? `, ${p.address}` : ''} (${at}).`);
      markers.forEach((m, j) => {
        if (!m || !m.getElement()) return;
        m.getElement().classList.toggle('on', j === i);
        m.setZIndexOffset(j === i ? 1000 : 0);
      });
      if (markers[i] && root._map) root._map.panTo(markers[i].getLatLng(), { animate: true });
    };
    tablist(bar, tab => show(Number(tab.dataset.i)));
    show(0);

    makeMap(root.querySelector('.wg-map')).then(({ L, map }) => {
      root._map = map;
      const bounds = [];
      if (from) {
        L.marker(from, { icon: pin(L, '', 'start'), keyboard: false, title: fromName || 'Titik cari' }).addTo(map);
        bounds.push(from);
      }
      places.forEach((p, i) => {
        const m = L.marker([p.lat, p.lon], { icon: pin(L, i + 1), keyboard: false, title: p.name }).addTo(map);
        m.on('click', () => show(i));
        markers[i] = m;
        bounds.push([p.lat, p.lon]);
      });
      map.fitBounds(bounds, { padding: [28, 28], maxZoom: 17 });
      markers[current]?.getElement()?.classList.add('on');
      markers[current]?.setZIndexOffset(1000);
    }).catch(err => {
      root.querySelector('.wg-map').replaceWith(Object.assign(document.createElement('p'), { className: 'wg-note', textContent: err.message }));
    });
  }

  /* ── ```rute: our map, Google Maps, the steps ──────────────────────────── */
  function routeCard(root, data) {
    const hasLine = Array.isArray(data.line) && data.line.length > 1;
    const steps = data.steps || [];
    const uid = `wg${Math.random().toString(36).slice(2, 8)}`;
    const views = [
      safeEmbed(data.embed) && ['gmaps', 'Google Maps'],
      hasLine && ['map', 'Peta'],
      steps.length && ['steps', `Langkah (${steps.length})`],
    ].filter(Boolean);
    root.setAttribute('aria-label', `Rute ke ${data.to_name || 'tujuan'}`);
    root.innerHTML = `
      <header class="wg-head"><span class="wg-ico">${SQ().icon('route', 16)}</span>
        <div class="wg-title"><b>${esc(data.from_name || 'Lokasi kamu')} → ${esc(data.to_name || 'Tujuan')}</b>
        <span class="wg-sub">${[data.distance, data.duration && `±${data.duration}`, data.mode_label].filter(Boolean).map(esc).join(' · ') || 'Rute di Google Maps'}</span></div></header>
      ${data.note ? `<p class="wg-note">${esc(data.note)}</p>` : ''}
      <div class="wg-tabs wg-seg" role="tablist" aria-label="Tampilan rute">${views.map(([key, label]) => `
        <button type="button" role="tab" id="${uid}-${key}" aria-controls="${uid}-p-${key}" aria-selected="false" tabindex="-1" data-view="${key}">${esc(label)}</button>`).join('')}</div>
      ${views.map(([key]) => `<div class="wg-view wg-view-${key}" role="tabpanel" id="${uid}-p-${key}" aria-labelledby="${uid}-${key}" hidden></div>`).join('')}
      <div class="wg-actions wg-foot-actions">
        <a class="wg-btn primary" href="${esc(safeUrl(data.google_maps) || '#')}" target="_blank" rel="noopener">${SQ().icon('route', 15)}<span>Mulai navigasi di Google Maps</span></a>
      </div>`;
    const bar = root.querySelector('.wg-tabs');
    const drawn = {};
    const draw = {
      gmaps: box => {
        // Only Google's own keyless embed page may be framed, re-checked at the sink (not just when the tab was built).
        const src = safeEmbed(data.embed);
        box.innerHTML = src
          ? `<iframe class="wg-frame" src="${esc(src)}" title="Rute di Google Maps ke ${esc(data.to_name || 'tujuan')}" loading="lazy" referrerpolicy="no-referrer-when-downgrade" allowfullscreen></iframe>`
          : '<p class="wg-note">Peta rute tidak tersedia.</p>';
      },
      map: box => {
        box.innerHTML = '<div class="wg-map tall" aria-hidden="true"></div>';
        makeMap(box.firstChild).then(({ L, map }) => {
          root._map = map;
          const line = L.polyline(data.line, { color: getComputedStyle(root).getPropertyValue('--accent').trim() || '#0d7a6f', weight: 5, opacity: 0.9 }).addTo(map);
          L.marker(data.from, { icon: pin(L, 'A', 'start'), keyboard: false, title: data.from_name || 'Mulai' }).addTo(map);
          L.marker(data.to, { icon: pin(L, 'B', 'end'), keyboard: false, title: data.to_name || 'Tujuan' }).addTo(map);
          map.fitBounds(line.getBounds(), { padding: [24, 24] });
        }).catch(err => { box.innerHTML = `<p class="wg-note">${esc(err.message)}</p>`; });
      },
      steps: box => {
        box.innerHTML = `<ol class="wg-steps">${steps.map(s => `<li><span>${esc(s.text)}</span>${s.distance ? `<small>${esc(s.distance)}</small>` : ''}</li>`).join('')}</ol>`;
      },
    };
    const open = tab => {
      selectTab(bar, tab);
      const key = tab.dataset.view;
      root.querySelectorAll('.wg-view').forEach(v => { v.hidden = !v.classList.contains(`wg-view-${key}`); });
      const box = root.querySelector(`.wg-view-${key}`);
      if (!drawn[key]) { drawn[key] = true; draw[key](box); }
      if (key === 'map' && root._map) setTimeout(() => root._map.invalidateSize(), 0);
    };
    tablist(bar, open);
    const first = bar.querySelector('[role="tab"]');
    if (first) open(first);
  }

  /* ── Finding the blocks ────────────────────────────────────────────────── */
  const KINDS = ['pilihan', 'tempat', 'rute'];
  const SELECTOR = KINDS.map(k => `pre > code.language-${k}`).join(', ');

  function enhance(container) {
    container.querySelectorAll(SELECTOR).forEach(code => {
      const pre = code.parentElement;
      const kind = KINDS.find(k => code.classList.contains(`language-${k}`));
      const lines = code.textContent.replace(/\n$/, '').split('\n');
      if (kind === 'pilihan') { pre.replaceWith(choices(lines)); return; }
      const slot = document.createElement('div');
      pre.replaceWith(slot);
      card(kind, lines).then(el => slot.replaceWith(el));
    });
  }

  window.SQWidgets = { enhance, loadLeaflet };
})();
