/* Grup AI: group chats whose members are AIs (web/group_api.py, brain/agent/group_chat.py).

   Three panes: the groups, the conversation, and the group's info. On a phone one at a time (data-pane).
   One event stream brings every group's news; on (re)connect the page reads again what it may have missed. */
(() => {
  'use strict';

  const { $, esc, icon, api, post, toast, md, store, S, fillModelOptions, shortModel, formatTokens, formatSeconds, describeTool, enhanceCode } = window.SQ;
  const root = $('view-group');
  const REPLY = [['admin', 'Admin dulu, lalu dia membagi tugas'], ['all', 'Semua anggota menjawab'], ['mention', 'Hanya yang disebut dengan @']];
  const POWER = [['normal', 'Normal: jawaban, riset, dokumen'], ['besar', 'Besar: bikin aplikasi atau video (token lebih banyak)']];
  const REPLY_SHORT = [['admin', 'Admin dulu'], ['all', 'Semua'], ['mention', 'Yang di-@']];
  const POWER_SHORT = [['normal', 'Normal'], ['besar', 'Besar']];
  const FOLD = 1400;   // characters after which a message starts folded

  // groups: id -> group; chats: id -> { list, more, loaded }; the rest is what the page shows now.
  const G = { groups: new Map(), chats: new Map(), open: null, panel: null, editing: null, presets: null, drafts: {}, files: [], reply: null, unfolded: new Set(), stream: null, query: '' };

  const put = (url, body) => api(url, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const current = () => G.groups.get(G.open) || null;
  const chatOf = id => { if (!G.chats.has(id)) G.chats.set(id, { list: [], more: false, loaded: false }); return G.chats.get(id); };
  const initials = name => name.trim().split(/\s+/).slice(0, 2).map(w => [...w][0] || '').join('').toUpperCase();
  const avatar = (name, color, cls = '') => `<span class="av ${cls}" data-color="${color}" aria-hidden="true">${esc(initials(name))}</span>`;
  const groupColor = g => [...g.id].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 8;
  const clock = at => new Date(at * 1000).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit' });
  const dayStart = date => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  function day(at) {
    const gap = Math.round((dayStart(new Date()) - dayStart(new Date(at * 1000))) / 864e5);
    if (gap === 0) return 'Hari ini';
    if (gap === 1) return 'Kemarin';
    return new Date(at * 1000).toLocaleDateString('id-ID', { day: 'numeric', month: 'long', year: 'numeric' });
  }
  const size = bytes => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`);
  const plain = text => text.replace(/[*_`#>]/g, '').trim();
  const escapeRe = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  /* ── Data ────────────────────────────────────────── */
  async function loadGroups() {
    const data = await api('/api/groups');
    G.groups = new Map(data.groups.map(g => [g.id, g]));
    G.listed = true;
    badge();
  }
  function merge(id, messages) {
    const chat = chatOf(id);
    const byId = new Map(chat.list.map(m => [m.id, m]));
    messages.forEach(m => byId.set(m.id, m));
    chat.list = [...byId.values()].sort((a, b) => a.id - b.id);
  }
  async function loadMessages(id) {
    const data = await api(`/api/groups/${id}/messages`);
    const chat = chatOf(id);
    // After a gap longer than one page the old part no longer joins up: start again from the newest page.
    const first = data.messages[0];
    if (!chat.loaded || (first && chat.list.length && chat.list[chat.list.length - 1].id < first.id)) { chat.list = []; chat.more = data.more; }
    chat.loaded = true;
    merge(id, data.messages);
  }
  async function loadOlder() {
    const chat = chatOf(G.open);
    if (!chat.more || chat.busy || !chat.list.length) return;
    chat.busy = true;
    try {
      const id = G.open;
      const data = await api(`/api/groups/${id}/messages?before=${chat.list[0].id}`);
      chat.more = data.more;
      merge(id, data.messages);
      if (id !== G.open) return;
      const box = $('grp-log');
      const from = box.scrollHeight - box.scrollTop;
      renderLog();
      box.scrollTop = box.scrollHeight - from;
    } catch (err) { toast(err.message); } finally { chat.busy = false; }
  }
  function connect() {
    if (G.stream) return;
    G.stream = new window.SQLive('/api/groups/events');
    G.stream.onopen = () => sync();
    G.stream.onmessage = e => onEvent(JSON.parse(e.data));
  }
  async function sync() {
    try {
      await loadGroups();
      if (G.open && !G.groups.has(G.open)) G.open = null;
      if (G.open) await loadMessages(G.open);
      $('grp-offline').classList.add('hidden');
      render();
    } catch (err) {
      $('grp-offline').classList.remove('hidden');
      $('grp-offline').querySelector('span').textContent = `Belum tersambung: ${err.message}`;
    }
  }
  const watching = id => id === G.open && S.view === 'group' && !document.hidden;
  function seen(id) {
    const group = G.groups.get(id);
    if (!group || !group.unread) return;
    group.unread = 0;
    badge();
    post(`/api/groups/${id}/read`).catch(() => { /* counted again at the next sync */ });
  }
  function onEvent(event) {
    if (event.type === 'group') {
      const before = G.groups.get(event.group.id);
      G.groups.set(event.group.id, event.group);
      if (watching(event.group.id)) seen(event.group.id);
      badge();
      renderList();
      if (event.group.id === G.open) {
        if (!event.group.last && before && before.last) { G.chats.delete(G.open); chatOf(G.open).loaded = true; renderLog(); }
        renderHead();
        renderTyping();
        if (G.panel === 'info' && !$('grp-info').contains(document.activeElement)) renderPanel();
      }
      return;
    }
    if (event.type === 'group_deleted') {
      G.groups.delete(event.group_id);
      G.chats.delete(event.group_id);
      if (G.open === event.group_id) { G.open = null; G.panel = null; pane('list'); }
      render();
      return;
    }
    const group = G.groups.get(event.group_id);
    if (!group) return;
    if (event.type === 'typing') {
      group.typing = event.typing;
      renderList();
      if (group.id === G.open) { renderHead(); renderTyping(); }
      return;
    }
    if (event.type === 'message') {
      const known = chatOf(group.id).list.some(m => m.id === event.message.id);
      if (chatOf(group.id).loaded) merge(group.id, [event.message]);
      if (!group.last || event.message.id >= group.last.id) group.last = event.message;
      if (!known && event.message.sender !== 'user') group.unread = (group.unread || 0) + 1;
      if (watching(group.id)) seen(group.id);
      badge();
      renderList();
      if (group.id === G.open) renderLog(known ? null : event.message.id);
    }
  }
  function badge() {
    const total = [...G.groups.values()].reduce((sum, g) => sum + (g.unread || 0), 0);
    const el = $('nav-group-count');
    el.textContent = total > 99 ? '99+' : String(total);
    el.classList.toggle('hidden', !total);
  }

  /* ── Left: the groups ────────────────────────────── */
  function doing(group) {
    const ids = Object.keys(group.typing || {});
    const people = ids.map(id => group.members.find(m => m.id === id)).filter(Boolean);
    if (!people.length) return group.running ? 'menyiapkan jawaban…' : '';
    if (people.length > 1) return `${people.map(m => m.name).join(', ')} sedang bekerja…`;
    const act = group.typing[people[0].id];
    if (!act) return `${people[0].name} sedang mengetik…`;
    const { verb, target } = describeTool(act.name, act.detail);
    return `${people[0].name}: ${`${verb} ${target}`.trim()}`;
  }
  function preview(group) {
    const busy = doing(group);
    if (busy) return `<span class="busy">${esc(busy)}</span>`;
    const m = group.last;
    if (!m) return 'Belum ada pesan';
    const who = m.sender === 'user' ? 'Kamu: ' : m.sender === 'system' ? '' : `${m.name}: `;
    const text = m.error ? 'gagal menjawab' : plain(m.text) || (m.files || []).map(f => f.name).join(', ');
    return esc((who + text).slice(0, 140));
  }
  function renderList() {
    const box = $('grp-list');
    const q = G.query.trim().toLowerCase();
    const groups = [...G.groups.values()].sort((a, b) => b.updated_at - a.updated_at)
      .filter(g => !q || `${g.name} ${g.topic} ${g.members.map(m => `${m.name} ${m.job}`).join(' ')}`.toLowerCase().includes(q));
    if (!groups.length) {
      box.innerHTML = G.listed ? `<p class="grp-none">${q ? 'Tidak ada grup yang cocok.' : 'Belum ada grup. Tekan Grup baru untuk membuatnya.'}</p>` : '<div class="skeleton"></div><div class="skeleton"></div>';
      return;
    }
    const focused = box.contains(document.activeElement) ? document.activeElement.dataset.group : null;
    box.innerHTML = groups.map(g => `<button type="button" class="grp-row ${g.id === G.open ? 'on' : ''} ${g.unread ? 'unread' : ''}" data-group="${esc(g.id)}" ${g.id === G.open ? 'aria-current="true"' : ''}>
        ${avatar(g.name, groupColor(g), 'av-group')}
        <span class="grp-row-main"><span class="grp-row-top"><b>${esc(g.name)}</b><time>${g.last ? esc(day(g.last.at) === 'Hari ini' ? clock(g.last.at) : day(g.last.at)) : ''}</time></span>
        <span class="grp-row-sub"><span>${preview(g)}</span>${g.unread ? `<em aria-label="${g.unread} pesan belum dibaca">${g.unread > 99 ? '99+' : g.unread}</em>` : ''}</span></span></button>`).join('');
    if (focused) box.querySelector(`[data-group="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  }

  /* ── Middle: the conversation ────────────────────── */
  function renderHead() {
    const group = current();
    $('grp-chat').classList.toggle('empty', !group);
    if (!group) return;
    $('grp-head-av').innerHTML = avatar(group.name, groupColor(group), 'av-group');
    $('grp-head-name').textContent = group.name;
    const busy = doing(group);
    $('grp-head-sub').textContent = busy || `${group.members.map(m => m.name).join(', ')}, kamu`;
    $('grp-head-sub').classList.toggle('busy', Boolean(busy));
    $('grp-stop').classList.toggle('hidden', !group.running);
  }
  function fileHtml(file) {
    const inner = `${icon('doc', 18)}<span><b>${esc(file.name)}</b><small>${esc(file.error || size(file.size || 0))}</small></span>`;
    if (!file.url) return `<span class="msg-file ${file.error ? 'bad' : ''}">${inner}</span>`;
    const url = esc(file.url);
    const save = `<a class="msg-file" href="${url}?download=1" download="${esc(file.name)}">${inner}${icon('download', 16)}</a>`;
    if (file.kind === 'image') return `<a class="msg-media" href="${url}" target="_blank" rel="noopener"><img src="${url}" alt="${esc(file.name)}" loading="lazy"></a>`;
    if (file.kind === 'video') return `<video class="msg-media" src="${url}" controls preload="metadata"></video>${save}`;
    if (file.kind === 'audio') return `<audio src="${url}" controls preload="metadata"></audio>${save}`;
    return save;
  }
  /* "@Nama" in a rendered message, in its member's colour. Code stays as it is. */
  function markMentions(box, group) {
    const names = [...group.members.map(m => m.name), 'semua'].sort((a, b) => b.length - a.length).map(escapeRe);
    const pattern = new RegExp(`@(${names.join('|')})(?![\\p{L}\\p{N}_])`, 'giu');
    const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) if (walker.currentNode.data.includes('@') && !walker.currentNode.parentElement.closest('code, pre, a')) nodes.push(walker.currentNode);
    nodes.forEach(node => {
      const parts = document.createDocumentFragment();
      let last = 0;
      for (const hit of node.data.matchAll(pattern)) {
        const member = group.members.find(m => m.name.toLowerCase() === hit[1].toLowerCase());
        const tag = document.createElement('span');
        tag.className = 'at';
        if (member) tag.dataset.color = member.color;
        tag.textContent = hit[0];
        parts.append(node.data.slice(last, hit.index), tag);
        last = hit.index + hit[0].length;
      }
      if (last) { parts.append(node.data.slice(last)); node.replaceWith(parts); }
    });
  }
  function bubble(m, group, first, tail) {
    if (m.sender === 'system') return `<p class="msg-note" data-id="${m.id}">${esc(m.text)}</p>`;
    const mine = m.sender === 'user';
    const member = group.members.find(x => x.id === m.sender);
    const color = member ? member.color : 0;
    const quoted = m.reply_to ? chatOf(group.id).list.find(x => x.id === m.reply_to) : null;
    const folded = m.text.length > FOLD && !G.unfolded.has(m.id);
    const meta = [m.model ? shortModel(m.model) : '', m.seconds ? formatSeconds(m.seconds * 1000) : '', m.tokens ? `${formatTokens(m.tokens)} token` : ''].filter(Boolean).join(' · ');
    return `<article class="msg ${mine ? 'mine' : ''} ${first ? 'first' : ''} ${tail ? 'tail' : ''}" data-id="${m.id}">
        ${mine ? '' : tail ? avatar(m.name, color) : '<span class="av-gap"></span>'}
        <div class="msg-col">
          ${first && !mine ? `<header><b data-color="${color}">${esc(m.name)}</b>${member ? `<span>${esc(member.job)}</span>` : '<span>sudah keluar</span>'}${member && member.admin ? '<i>Admin</i>' : ''}</header>` : ''}
          <div class="msg-box">
            ${m.reply_to ? `<button type="button" class="msg-quote" data-jump="${m.reply_to}"><b>${esc(quoted ? (quoted.sender === 'user' ? 'Kamu' : quoted.name) : 'Pesan lama')}</b><span>${esc(quoted ? plain(quoted.text).slice(0, 120) || 'file' : 'gulir ke atas untuk melihatnya')}</span></button>` : ''}
            ${m.error ? `<p class="msg-error">Gagal menjawab: ${esc(m.error)}</p>` : ''}
            ${m.text ? `<div class="msg-text prose ${folded ? 'folded' : ''}">${mine ? esc(m.text).replace(/\n/g, '<br>') : md(m.text)}</div>` : ''}
            ${folded ? '<button type="button" class="msg-more" data-unfold>Baca selengkapnya</button>' : ''}
            ${(m.files || []).map(fileHtml).join('')}
            <footer><time ${meta ? `title="${esc(meta)}"` : ''}>${clock(m.at)}</time></footer>
          </div>
        </div>
        <span class="msg-tools"><button type="button" class="icon-btn" data-reply aria-label="Balas ${esc(m.name)}" title="Balas">${icon('reply', 15)}</button>${m.text ? `<button type="button" class="icon-btn" data-copy aria-label="Salin pesan" title="Salin">${icon('copy', 15)}</button>` : ''}</span>
      </article>`;
  }
  const atBottom = box => box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  function renderLog(fresh = null) {
    const group = current();
    const box = $('grp-log');
    if (!group) { box.innerHTML = ''; return; }
    const chat = chatOf(group.id);
    const stay = box.dataset.group === group.id && !atBottom(box);
    const top = box.scrollTop;
    if (!chat.loaded) {
      box.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div>';
    } else if (!chat.list.length) {
      box.innerHTML = hello(group);
    } else {
      const list = chat.list;
      const joined = (a, b) => a && b && a.sender === b.sender && day(a.at) === day(b.at) && b.at - a.at <= 600;
      box.innerHTML = list.map((m, i) => {
        const last = list[i - 1];
        const newDay = !last || day(last.at) !== day(m.at);
        const first = newDay || !joined(last, m);
        const tail = !joined(m, list[i + 1]);
        return `${newDay ? `<p class="msg-day">${esc(day(m.at))} ${esc(clock(m.at))}</p>` : ''}${bubble(m, group, first, tail)}`;
      }).join('') + (list.some(m => m.sender === 'user') ? '' : hello(group));
      box.querySelectorAll('.msg-text').forEach(text => { markMentions(text, group); enhanceCode(text); });
    }
    const mine = fresh && chat.list.some(m => m.id === fresh && m.sender === 'user');
    box.dataset.group = group.id;
    if (fresh) box.querySelector(`[data-id="${fresh}"]`)?.classList.add('fresh');
    if (stay && !mine) { box.scrollTop = top; if (fresh) $('grp-down').classList.remove('hidden'); } else toBottom();
  }
  /* An empty chat says who answers and offers a first message to tap, so nobody has to guess what to type. */
  function hello(group) {
    const lead = group.members.find(m => m.admin) || group.members[0];
    const asks = [
      lead ? [`@${lead.name} `, `Tanya ${lead.name}`, lead] : null,
      ['@semua kenalkan diri dan kerjaan kalian', 'Kenalan dengan semua', null],
      group.topic ? [`Bantu aku: ${group.topic.split(/[.!?\n]/)[0].slice(0, 80)}`, 'Mulai dari tujuan grup', null] : null,
    ].filter(Boolean);
    return `<div class="grp-hello">${avatar(group.name, groupColor(group), 'av-group av-big')}
      <h3>${esc(group.name)}</h3><p>${esc(REPLY.find(r => r[0] === group.reply_mode)[1])}. Ketik @ untuk memanggil anggota tertentu.</p>
      <div class="grp-chips">${asks.map(([text, label, who]) => `<button type="button" class="grp-chip ${who ? '' : 'plain'}" data-say="${esc(text)}">${who ? avatar(who.name, who.color, 'av-small') : ''}${esc(label)}</button>`).join('')}</div></div>`;
  }
  function toBottom() {
    const box = $('grp-log');
    box.scrollTop = box.scrollHeight;
    $('grp-down').classList.add('hidden');
  }
  function renderTyping() {
    const group = current();
    const box = $('grp-typing');
    const people = group ? Object.keys(group.typing || {}).map(id => group.members.find(m => m.id === id)).filter(Boolean) : [];
    const log = $('grp-log');
    const follow = atBottom(log);
    box.classList.toggle('hidden', !people.length);
    box.innerHTML = people.map(m => {
      const act = group.typing[m.id];
      const told = act ? describeTool(act.name, act.detail) : null;
      return `<div class="typer">${avatar(m.name, m.color)}<span class="typer-bubble"><b data-color="${m.color}">${esc(m.name)}</b>${told ? `<small>${esc(`${told.verb} ${told.target}`.trim())}</small>` : ''}<span class="dots" aria-label="sedang mengetik"><i></i><i></i><i></i></span></span></div>`;
    }).join('');
    if (follow) toBottom();
  }

  /* ── Writing ─────────────────────────────────────── */
  const input = $('grp-input');
  const narrow = matchMedia('(max-width: 760px)');
  const hint = () => { input.placeholder = narrow.matches ? 'Tulis pesan' : 'Tulis pesan, @ untuk memanggil anggota'; };
  narrow.addEventListener('change', hint);
  hint();
  function grow() {
    $('grp-form').classList.toggle('ready', Boolean(input.value.trim() || G.files.length));
    if (!input.offsetParent) return;          // hidden: measured again when the chat shows
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
  }
  function renderComposer() {
    const group = current();
    const quoted = group && G.reply ? chatOf(group.id).list.find(m => m.id === G.reply) : null;
    $('grp-reply').classList.toggle('hidden', !quoted);
    $('grp-reply').innerHTML = quoted ? `<span><b>Membalas ${esc(quoted.sender === 'user' ? 'pesanmu' : quoted.name)}</b>${esc(plain(quoted.text).slice(0, 120) || 'file')}</span><button type="button" class="icon-btn" aria-label="Batal membalas">${icon('x', 15)}</button>` : '';
    if (quoted) $('grp-reply').querySelector('button').onclick = () => { G.reply = null; renderComposer(); input.focus(); };
    $('grp-files').classList.toggle('hidden', !G.files.length);
    $('grp-files').innerHTML = G.files.map((f, i) => `<span class="msg-file">${icon('doc', 16)}<span><b>${esc(f.name)}</b><small>${f.pending ? size(f.size) : 'mengunggah…'}</small></span><button type="button" class="icon-btn" data-file="${i}" aria-label="Hapus ${esc(f.name)}">${icon('x', 14)}</button></span>`).join('');
    $('grp-files').querySelectorAll('[data-file]').forEach(b => { b.onclick = () => { G.files.splice(Number(b.dataset.file), 1); renderComposer(); }; });
    $('grp-form').classList.toggle('ready', Boolean(input.value.trim() || G.files.length));
  }
  async function attach(list) {
    for (const file of list) {
      if (G.files.length >= 10) { toast('Paling banyak 10 file dalam satu pesan.'); break; }
      const entry = { name: file.name, size: file.size, pending: '' };
      G.files.push(entry);
      renderComposer();
      try {
        const response = await fetch(`/api/upload?name=${encodeURIComponent(file.name)}`, { method: 'POST', body: file });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || (response.status === 413 ? 'File terlalu besar untuk link ini.' : `Unggah gagal (HTTP ${response.status}).`));
        entry.pending = data.pending;
      } catch (err) {
        G.files = G.files.filter(f => f !== entry);
        toast(`${file.name}: ${err.message}`);
      }
      renderComposer();
    }
  }
  async function send() {
    const group = current();
    const text = input.value.trim();
    if (!group || G.sending || (!text && !G.files.length)) return;
    if (G.files.some(f => !f.pending)) { toast('Tunggu filenya selesai diunggah dulu.'); return; }
    G.sending = true;
    const kept = { text: input.value, files: G.files, reply: G.reply };
    input.value = '';
    G.files = [];
    G.reply = null;
    grow();
    renderComposer();
    try {
      const data = await post(`/api/groups/${group.id}/messages`, { text, reply_to: kept.reply, files: kept.files.map(f => f.pending) });
      delete G.drafts[group.id];
      const known = chatOf(group.id).list.some(m => m.id === data.message.id);
      if (!known) { merge(group.id, [data.message]); if (G.open === group.id) renderLog(data.message.id); }
    } catch (err) {
      if (G.open === group.id && !input.value) { input.value = kept.text; G.files = kept.files; G.reply = kept.reply; grow(); renderComposer(); }
      toast(`Belum terkirim: ${err.message}`);
    } finally { G.sending = false; }
  }

  /* "@" opens the member list above the box. */
  const menu = $('grp-mention');
  let options = [];
  let chosen = 0;
  function mentionQuery() {
    const hit = input.value.slice(0, input.selectionStart).match(/(?:^|[\s(])@([\p{L}\p{N} .'-]{0,40})$/u);
    return hit ? hit[1].toLowerCase() : null;
  }
  function renderMention() {
    const group = current();
    const q = group ? mentionQuery() : null;
    options = q === null ? [] : [...group.members.filter(m => m.name.toLowerCase().startsWith(q) || (q && m.job.toLowerCase().startsWith(q))),
      ...('semua'.startsWith(q) ? [{ name: 'semua', job: 'Semua anggota', color: 0 }] : [])];
    chosen = Math.min(chosen, Math.max(0, options.length - 1));
    menu.classList.toggle('hidden', !options.length);
    input.setAttribute('aria-expanded', String(options.length > 0));
    if (options.length) input.setAttribute('aria-activedescendant', `grp-at-${chosen}`); else input.removeAttribute('aria-activedescendant');
    menu.innerHTML = options.map((m, i) => `<button type="button" role="option" tabindex="-1" id="grp-at-${i}" aria-selected="${i === chosen}" data-at="${i}">${avatar(m.name, m.color, 'av-small')}<b>${esc(m.name)}</b><span>${esc(m.job)}</span></button>`).join('');
  }
  function pick(index) {
    const before = input.value.slice(0, input.selectionStart).replace(/@[^@]*$/, `@${options[index].name} `);
    const after = input.value.slice(input.selectionStart).replace(/^ /, '');
    input.value = before + after;
    input.setSelectionRange(before.length, before.length);
    options = [];
    menu.classList.add('hidden');
    input.focus();
    grow();
  }
  input.addEventListener('input', () => { chosen = 0; grow(); renderMention(); if (G.open) G.drafts[G.open] = input.value; });
  input.addEventListener('blur', () => menu.classList.add('hidden'));
  input.addEventListener('keydown', e => {
    if (options.length && !menu.classList.contains('hidden')) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); chosen = (chosen + (e.key === 'ArrowDown' ? 1 : options.length - 1)) % options.length; renderMention(); return; }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pick(chosen); return; }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); menu.classList.add('hidden'); return; }
    }
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  menu.addEventListener('mousedown', e => { e.preventDefault(); const b = e.target.closest('[data-at]'); if (b) pick(Number(b.dataset.at)); });

  /* ── Right: info, one member, the jobs, a new group ─ */
  const bodyOf = (group, changes = {}) => ({ name: group.name, topic: group.topic, members: group.members, reply_mode: group.reply_mode, power: group.power, max_rounds: group.max_rounds, admin_adds: group.admin_adds, ...changes });
  async function save(changes) {
    const group = current();
    if (!group) return null;
    try {
      const saved = await put(`/api/groups/${group.id}`, bodyOf(group, changes));
      G.groups.set(saved.id, saved);
      renderList();
      renderHead();
      return saved;
    } catch (err) { toast(err.message); return null; }
  }
  const panelHead = (title, back) => `<header class="grp-panel-head"><button type="button" data-back aria-label="${back ? 'Kembali' : 'Tutup'}">${icon(back ? 'back' : 'x', 20)}${back ? 'Kembali' : 'Tutup'}</button><h3>${esc(title)}</h3><span></span></header>`;
  const seg = (key, list, value) => `<div class="seg" role="radiogroup">${list.map(([v, l]) => `<label><input type="radio" name="seg-${key}" data-set="${key}" value="${v}" ${v === value ? 'checked' : ''}>${esc(l)}</label>`).join('')}</div>`;
  const toggle = (attrs, on, label) => `<span class="switch"><input type="checkbox" role="switch" ${attrs} ${on ? 'checked' : ''} aria-label="${esc(label)}"><i aria-hidden="true"></i></span>`;
  const memberRow = m => `<button type="button" class="grp-person" data-member="${esc(m.id)}">${avatar(m.name, m.color)}<span><b>${esc(m.name)}</b><small>${esc(m.job || 'anggota')} · ${esc(m.model_id === 'auto' ? 'Auto' : shortModel(m.model_id))}</small></span>${m.admin ? '<i>Admin</i>' : ''}</button>`;

  function infoPanel(group) {
    const reply = REPLY.find(r => r[0] === group.reply_mode);
    const power = POWER.find(r => r[0] === group.power);
    return `${panelHead('Info grup')}
      <div class="grp-panel-body">
        <div class="grp-id">${avatar(group.name, groupColor(group), 'av-group av-big')}<h2>${esc(group.name)}</h2><p>${group.members.length} anggota AI${group.running ? ' · sedang bekerja' : ''}</p></div>
        <div class="grp-actions">
          <button type="button" class="grp-action" data-add>${icon('plus', 20)}Anggota</button>
          <button type="button" class="grp-action" data-chat>${icon('chat', 20)}Obrolan</button>
          <button type="button" class="grp-action" data-clear>${icon('refresh', 20)}Kosongkan</button>
        </div>
        <div class="grp-sec"><h4>Grup</h4></div>
        <div class="grp-cells">
          <label class="grp-cell"><span>Nama grup</span><input data-set="name" maxlength="60" value="${esc(group.name)}"></label>
          <label class="grp-cell"><span>Grup ini untuk apa</span><textarea data-set="topic" rows="3" maxlength="1000" placeholder="Dibaca semua anggota sebelum menjawab.">${esc(group.topic)}</textarea></label>
        </div>
        <div class="grp-sec"><h4>${group.members.length} anggota AI</h4></div>
        <div class="grp-cells">
          <button type="button" class="grp-person add" data-add><span class="av av-add">${icon('plus', 16)}</span><span><b>Tambah anggota</b><small>Pilih dari kerjaannya</small></span></button>
          ${group.members.map(memberRow).join('')}
        </div>
        <div class="grp-sec"><h4>Siapa yang menjawab pesanmu</h4></div>
        <div class="grp-cells"><div class="grp-cell">${seg('reply_mode', REPLY_SHORT, group.reply_mode)}</div></div>
        <p class="grp-foot-note">${esc(reply ? reply[1] : '')}.${group.reply_mode === 'admin' && !group.members.some(m => m.admin) ? ' Belum ada admin, jadi semua anggota akan menjawab.' : ''}</p>
        <div class="grp-sec"><h4>Tenaga tiap anggota</h4></div>
        <div class="grp-cells"><div class="grp-cell">${seg('power', POWER_SHORT, group.power)}</div></div>
        <p class="grp-foot-note">${esc(power ? power[1] : '')}.</p>
        <div class="grp-sec"><h4>Admin</h4></div>
        <div class="grp-cells">
          <div class="grp-cell row"><span>Bagi tugas paling banyak</span><span class="stepper"><button type="button" data-step="-1" aria-label="Kurangi" ${group.max_rounds <= 1 ? 'disabled' : ''}>−</button><output aria-live="polite">${group.max_rounds}×</output><button type="button" data-step="1" aria-label="Tambah" ${group.max_rounds >= 8 ? 'disabled' : ''}>+</button></span></div>
          <label class="grp-cell row"><span>Boleh menambah anggota sendiri</span>${toggle('data-set="admin_adds"', group.admin_adds, 'Admin boleh menambah anggota sendiri')}</label>
        </div>
        <p class="grp-foot-note">Hitungan bagi tugas berlaku untuk tiap pesanmu.</p>
        <div class="grp-sec"></div>
        <div class="grp-cells">
          <button type="button" class="grp-link danger" data-clear>Kosongkan obrolan</button>
          <button type="button" class="grp-link danger" data-delete>Hapus grup</button>
        </div>
      </div>`;
  }
  function memberPanel(group) {
    const m = group.members.find(x => x.id === G.editing);
    if (!m) { G.panel = 'info'; return infoPanel(group); }
    return `${panelHead(m.name, true)}
      <form class="grp-panel-body" data-member-form>
        <div class="grp-id">${avatar(m.name, m.color, 'av-big')}<h2>${esc(m.name)}</h2><p>${esc(m.job || 'anggota')}</p></div>
        <div class="grp-cells">
          <label class="grp-cell"><span>Nama (dipanggil dengan @)</span><input name="name" maxlength="40" required value="${esc(m.name)}"></label>
          <label class="grp-cell"><span>Kerjaannya</span><input name="job" maxlength="80" value="${esc(m.job)}"></label>
          <label class="grp-cell"><span>Model</span><select name="model_id"></select></label>
        </div>
        <div class="grp-sec"><h4>Cara kerjanya</h4></div>
        <div class="grp-cells"><label class="grp-cell"><textarea name="instructions" rows="8" maxlength="4000" aria-label="Cara kerjanya" placeholder="Apa yang dia kerjakan, urutannya, dan hasil seperti apa yang kamu mau.">${esc(m.instructions)}</textarea></label></div>
        <div class="grp-sec"></div>
        <div class="grp-cells"><label class="grp-cell row"><span>Admin: membagi tugas dan merangkum hasil</span>${toggle('name="admin"', m.admin, 'Jadikan admin')}</label></div>
        <button type="submit" class="btn btn-primary grp-save">Simpan</button>
        <div class="grp-sec"></div>
        <div class="grp-cells"><button type="button" class="grp-link danger" data-kick>Keluarkan dari grup</button></div>
      </form>`;
  }
  const jobRow = (job, extra) => `<button type="button" class="grp-person" data-job="${esc(job.key)}"><span class="av av-job" data-color="${job.color}" aria-hidden="true">${esc(initials(job.job))}</span><span><b>${esc(job.job)}</b><small>${esc(job.instructions)}</small></span>${extra}</button>`;
  function addPanel(group) {
    const count = job => group.members.filter(m => m.job === job.job).length;
    return `${panelHead('Tambah anggota', true)}
      <div class="grp-panel-body"><p class="grp-foot-note first">Ketuk satu kerjaan untuk memasukkannya. Nama, cara kerja, dan modelnya bisa diubah setelah itu.</p>
        <div class="grp-sec"></div>
        <div class="grp-cells">
          <button type="button" class="grp-person add" data-job="lain"><span class="av av-add">${icon('plus', 16)}</span><span><b>Kerjaan lain</b><small>Tulis sendiri nama dan tugasnya</small></span></button>
          ${G.presets.jobs.map(job => jobRow(job, count(job) ? `<i>${count(job)} di grup</i>` : '')).join('')}
        </div></div>`;
  }
  function newPanel() {
    const draft = G.draft;
    const example = G.presets.examples.find(x => x.key === draft.example);
    return `${panelHead('Grup baru')}
      <form class="grp-panel-body" data-new-form>
        <div class="grp-cells">
          <label class="grp-cell"><span>Nama grup</span><input name="name" maxlength="60" required value="${esc(draft.name)}" placeholder="Misalnya: Skripsi bab 2"></label>
          <label class="grp-cell"><span>Grup ini untuk apa</span><textarea name="topic" rows="2" maxlength="1000" placeholder="Boleh kosong">${esc(draft.topic)}</textarea></label>
        </div>
        <div class="grp-sec"><h4>Mulai dari contoh</h4></div>
        <div class="grp-examples">${G.presets.examples.map(x => `<button type="button" class="grp-example" data-example="${esc(x.key)}" aria-pressed="${draft.example === x.key}"><b>${esc(x.name)}</b><small>${x.members.length} anggota</small></button>`).join('')}</div>
        <div class="grp-sec"><h4>Anggota</h4><span>${example ? example.members.length : draft.jobs.size} dipilih</span></div>
        <div class="grp-cells">
        ${example ? example.members.map((m, i) => `<div class="grp-person still">${avatar(m.name, i % 8)}<span><b>${esc(m.name)}</b><small>${esc(m.job)}</small></span>${m.admin ? '<i>Admin</i>' : ''}</div>`).join('')
        : G.presets.jobs.map(job => `<label class="grp-person pick"><span class="av av-job" data-color="${job.color}" aria-hidden="true">${esc(initials(job.job))}</span><span><b>${esc(job.job)}</b><small>${esc(job.instructions)}</small></span><input type="checkbox" name="job" value="${esc(job.key)}" aria-label="Pilih ${esc(job.job)}" ${draft.jobs.has(job.key) ? 'checked' : ''}></label>`).join('')}
        </div>
        ${example ? '<button type="button" class="link-btn" data-own>Pilih anggota sendiri</button>' : ''}
        <div class="grp-foot"><button type="submit" class="btn btn-primary btn-block">Buat grup</button></div>
      </form>`;
  }

  function renderPanel() {
    const box = $('grp-info');
    const group = current();
    if (G.panel && G.panel !== 'new' && !group) G.panel = null;
    root.querySelector('.grp').classList.toggle('with-info', Boolean(G.panel));
    box.classList.toggle('hidden', !G.panel);
    if (!G.panel) { box.innerHTML = ''; box.dataset.panel = ''; return; }
    const scroll = box.dataset.panel === G.panel ? box.querySelector('.grp-panel-body')?.scrollTop || 0 : 0;
    const moved = box.dataset.panel !== G.panel;
    box.innerHTML = { info: () => infoPanel(group), member: () => memberPanel(group), add: () => addPanel(group), new: newPanel }[G.panel]();
    box.dataset.panel = G.panel;
    if (moved) { box.classList.remove('slide'); void box.offsetWidth; box.classList.add('slide'); }
    box.querySelector('.grp-panel-body').scrollTop = scroll;
    bindPanel(box, group);
  }
  function openPanel(name, focus = true) {
    G.panel = name;
    renderPanel();
    if (name) pane('info');
    else pane(G.open ? 'chat' : 'list');
    if (name && focus) $('grp-info').querySelector(name === 'new' || name === 'member' ? 'input' : '[data-back]')?.focus({ preventScroll: true });
  }
  async function presets() {
    if (!G.presets) {
      G.presets = await api('/api/groups/presets');
      G.presets.jobs.forEach((job, i) => { job.color = i % 8; });
    }
    return G.presets;
  }
  async function showAdd() { try { await presets(); openPanel('add'); } catch (err) { toast(err.message); } }
  async function showNew() {
    try {
      await presets();
      G.draft = { name: '', topic: '', example: '', jobs: new Set(['koordinator', 'peneliti', 'penulis']) };
      openPanel('new');
    } catch (err) { toast(err.message); }
  }
  function freeName(members, want) {
    const taken = new Set(members.map(m => m.name.toLowerCase()));
    let name = want;
    for (let n = 2; taken.has(name.toLowerCase()); n += 1) name = `${want} ${n}`;
    return name;
  }
  const freeColor = members => [0, 1, 2, 3, 4, 5, 6, 7].find(c => !members.some(m => m.color === c)) ?? members.length % 8;

  function bindInfo(box, group) {
    box.querySelectorAll('[data-set]').forEach(el => {
      el.onchange = async () => {
        const key = el.dataset.set;
        const value = el.type === 'checkbox' ? el.checked : el.value.trim();
        const saved = await save({ [key]: value });
        if (!saved || el.type === 'radio') renderPanel();
      };
    });
    box.querySelectorAll('[data-step]').forEach(b => {
      b.onclick = async () => {
        const next = Math.max(1, Math.min(8, current().max_rounds + Number(b.dataset.step)));
        if (await save({ max_rounds: next })) { renderPanel(); $('grp-info').querySelector(`[data-step="${b.dataset.step}"]`)?.focus({ preventScroll: true }); }
      };
    });
    box.querySelectorAll('[data-add]').forEach(b => { b.onclick = showAdd; });
    box.querySelector('[data-chat]').onclick = () => { openPanel(null); input.focus(); };
    box.querySelectorAll('[data-member]').forEach(b => { b.onclick = () => { G.editing = b.dataset.member; openPanel('member', false); }; });
    box.querySelectorAll('[data-clear]').forEach(b => {
      b.onclick = async () => {
        if (!confirm(`Kosongkan obrolan "${group.name}"? Anggota dan file yang sudah dibuat tetap ada.`)) return;
        try { await post(`/api/groups/${group.id}/clear`); toast('Obrolan dikosongkan.'); } catch (err) { toast(err.message); }
      };
    });
    box.querySelector('[data-delete]').onclick = async () => {
      if (!confirm(`Hapus grup "${group.name}" beserta obrolannya? File yang sudah dibuat tetap ada di foldernya.`)) return;
      try { await api(`/api/groups/${group.id}`, { method: 'DELETE' }); onEvent({ type: 'group_deleted', group_id: group.id }); } catch (err) { toast(err.message); }
    };
  }
  function bindMember(box, group) {
    const form = box.querySelector('[data-member-form]');
    const member = group.members.find(m => m.id === G.editing);
    fillModelOptions(form.elements.model_id, member.model_id, true);
    form.onsubmit = async e => {
      e.preventDefault();
      const f = form.elements;
      const changed = { ...member, name: f.name.value.trim(), job: f.job.value.trim(), instructions: f.instructions.value.trim(), model_id: f.model_id.value || 'auto', admin: f.admin.checked };
      if (await save({ members: current().members.map(m => (m.id === member.id ? changed : m)) })) { toast(`${changed.name} disimpan.`); renderLog(); openPanel('info'); }
    };
    box.querySelector('[data-kick]').onclick = async () => {
      if (group.members.length === 1) { toast('Grup butuh minimal satu anggota.'); return; }
      if (!confirm(`Keluarkan ${member.name} dari grup?`)) return;
      if (await save({ members: current().members.filter(m => m.id !== member.id) })) openPanel('info');
    };
  }
  function bindAdd(box) {
    box.querySelectorAll('[data-job]').forEach(b => {
      b.onclick = async () => {
        const job = G.presets.jobs.find(x => x.key === b.dataset.job) || { name: 'Anggota baru', job: '', instructions: '', admin: false };
        const members = current().members;
        const fresh = { name: freeName(members, job.name), job: job.job, instructions: job.instructions, admin: job.admin, model_id: 'auto', color: freeColor(members) };
        const saved = await save({ members: [...members, fresh] });
        if (!saved) return;
        if (b.dataset.job === 'lain') { G.editing = saved.members[saved.members.length - 1].id; openPanel('member'); return; }
        toast(`${fresh.name} (${fresh.job}) masuk grup.`);
        renderPanel();
        box.querySelector(`[data-job="${CSS.escape(b.dataset.job)}"]`)?.focus({ preventScroll: true });
      };
    });
  }
  function bindNew(box) {
    const form = box.querySelector('[data-new-form]');
    const keep = () => { G.draft.name = form.elements.name.value; G.draft.topic = form.elements.topic.value; };
    box.querySelectorAll('[data-example]').forEach(b => {
      b.onclick = () => {
        keep();
        const example = G.presets.examples.find(x => x.key === b.dataset.example);
        const was = G.presets.examples.find(x => x.key === G.draft.example);
        if (!G.draft.name || (was && G.draft.name === was.name)) G.draft.name = example.name;
        if (!G.draft.topic || (was && G.draft.topic === was.topic)) G.draft.topic = example.topic;
        G.draft.example = example.key;
        renderPanel();
      };
    });
    const own = box.querySelector('[data-own]');
    if (own) own.onclick = () => { keep(); G.draft.example = ''; renderPanel(); };
    box.querySelectorAll('[name="job"]').forEach(el => {
      el.onchange = () => {
        if (el.checked) G.draft.jobs.add(el.value); else G.draft.jobs.delete(el.value);
        box.querySelector('.grp-sec span').textContent = `${G.draft.jobs.size} dipilih`;
      };
    });
    form.onsubmit = async e => {
      e.preventDefault();
      keep();
      const example = G.presets.examples.find(x => x.key === G.draft.example);
      const members = example ? example.members : G.presets.jobs.filter(j => G.draft.jobs.has(j.key)).map(j => ({ name: j.name, job: j.job, instructions: j.instructions, admin: j.admin, model_id: 'auto' }));
      if (!members.length) { toast('Pilih minimal satu anggota.'); return; }
      try {
        const made = await post('/api/groups', { name: G.draft.name, topic: G.draft.topic, members, reply_mode: members.some(m => m.admin) ? 'admin' : 'all', power: example ? example.power : 'normal' });
        G.groups.set(made.id, made);
        G.panel = null;
        open(made.id);
      } catch (err) { toast(err.message); }
    };
  }
  function bindPanel(box, group) {
    box.querySelector('[data-back]').onclick = () => openPanel(G.panel === 'member' || G.panel === 'add' ? 'info' : null);
    ({ info: bindInfo, member: bindMember, add: bindAdd, new: bindNew })[G.panel](box, group);
  }

  /* ── Moving around ───────────────────────────────── */
  function pane(name) { root.querySelector('.grp').dataset.pane = name; if (name === 'chat') requestAnimationFrame(grow); }
  async function open(id) {
    if (G.open && input.value) G.drafts[G.open] = input.value;
    if (G.open !== id) { G.files = []; G.reply = null; }
    G.open = id;
    store.set('group:last', id);
    if (G.panel) G.panel = window.innerWidth > 1100 ? 'info' : null;
    input.value = G.drafts[id] || '';
    pane('chat');
    render();
    grow();
    if (!matchMedia('(hover: none)').matches) input.focus();
    try { await loadMessages(id); if (G.open === id) { renderLog(); seen(id); renderList(); } } catch (err) { toast(err.message); }
  }
  function render() {
    renderList();
    renderHead();
    renderLog();
    renderTyping();
    renderComposer();
    renderPanel();
  }

  $('grp-list').addEventListener('click', e => { const row = e.target.closest('[data-group]'); if (row) open(row.dataset.group); });
  $('grp-search').addEventListener('input', e => { G.query = e.target.value; renderList(); });
  $('grp-new').onclick = showNew;
  $('grp-new-empty').onclick = showNew;
  $('grp-back').onclick = () => { pane('list'); G.panel = null; renderPanel(); };
  $('grp-open-info').onclick = () => openPanel(G.panel ? null : 'info');
  $('grp-info-btn').onclick = () => openPanel(G.panel ? null : 'info');
  $('grp-stop').onclick = async () => { try { await post(`/api/groups/${G.open}/stop`); } catch (err) { toast(err.message); } };
  $('grp-down').onclick = toBottom;
  $('grp-retry').onclick = sync;
  $('grp-form').addEventListener('submit', e => { e.preventDefault(); send(); });
  $('grp-attach').onclick = () => $('grp-file').click();
  $('grp-file').onchange = e => { attach([...e.target.files]); e.target.value = ''; };
  $('grp-chat').addEventListener('dragover', e => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); });
  $('grp-chat').addEventListener('drop', e => { if (!e.dataTransfer.files.length || !G.open) return; e.preventDefault(); attach([...e.dataTransfer.files]); });
  $('grp-log').addEventListener('scroll', e => {
    if (e.target.scrollTop < 80) loadOlder();
    if (atBottom(e.target)) $('grp-down').classList.add('hidden');
  }, { passive: true });
  $('grp-log').addEventListener('click', e => {
    const ask = e.target.closest('[data-say]');
    if (ask) { input.value = ask.dataset.say; grow(); input.focus(); input.setSelectionRange(input.value.length, input.value.length); renderMention(); return; }
    const box = e.target.closest('[data-id]');
    if (!box) return;
    const id = Number(box.dataset.id);
    const message = chatOf(G.open).list.find(m => m.id === id);
    if (e.target.closest('[data-reply]')) { G.reply = id; renderComposer(); input.focus(); }
    else if (e.target.closest('[data-copy]')) navigator.clipboard.writeText(message.text).then(() => toast('Pesan disalin.'), () => toast('Browser menolak menyalin.'));
    else if (e.target.closest('[data-unfold]')) { G.unfolded.add(id); box.querySelector('.msg-text').classList.remove('folded'); e.target.remove(); }
    else if (e.target.closest('[data-jump]')) {
      const target = $('grp-log').querySelector(`[data-id="${e.target.closest('[data-jump]').dataset.jump}"]`);
      if (!target) { toast('Pesan itu belum dimuat. Gulir ke atas dulu.'); return; }
      target.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      target.classList.add('found');
      setTimeout(() => target.classList.remove('found'), 1400);
    }
  });
  /* Long press (phone), right-click or the Menu key on a message: reply, copy, read all. */
  if (window.SQMenu) {
    window.SQMenu.on($('grp-log'), ({ target }) => {
      const box = target.closest('.msg[data-id]');
      if (!box || target.closest('a, button, video, audio')) return null;
      const id = Number(box.dataset.id);
      const message = chatOf(G.open).list.find(m => m.id === id);
      if (!message) return null;
      return [
        { label: 'Balas', run: () => { G.reply = id; renderComposer(); input.focus(); } },
        ...(message.text ? [{ label: 'Salin teks', run: () => navigator.clipboard.writeText(message.text).then(() => toast('Pesan disalin.'), () => toast('Browser menolak menyalin.')) }] : []),
        ...(message.sender !== 'user' && message.sender !== 'system' ? [{ label: `Sebut @${message.name}`, run: () => { input.value = `@${message.name} ${input.value}`; grow(); input.focus(); } }] : []),
        ...(box.querySelector('[data-unfold]') ? [{ label: 'Baca selengkapnya', run: () => box.querySelector('[data-unfold]').click() }] : []),
      ];
    });
  }
  root.addEventListener('keydown', e => { if (e.key === 'Escape' && G.panel) { e.stopPropagation(); $('grp-info').querySelector('[data-back]').click(); } });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && G.open && S.view === 'group') seen(G.open); });

  window.SQGroups = {
    open() {
      connect();
      if (!G.open && window.innerWidth > 760) {
        const last = store.get('group:last');
        loadGroups().then(() => { if (!G.open && G.groups.has(last)) open(last); else render(); }).catch(err => toast(err.message));
      }
      render();
      if (G.open) seen(G.open);
    },
    /* The unread count next to "Grup AI" before the page was opened once. */
    count: () => loadGroups().catch(() => { /* shown when the page opens */ }),
  };
})();
