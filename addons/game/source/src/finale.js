// Layar akhir pertandingan: judul yang huruf-hurufnya jatuh satu per satu, confetti kertas, angka yang menghitung naik,
// medali dari statistik, dan podium tiga besar untuk mode tarung kill. Isi dihitung dari ringkasan battle.summary().

const NS = 'http://www.w3.org/2000/svg';
// ikon garis sederhana (viewBox 24): dipakai di medali
const ICON = {
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zm10-3a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  far: 'M12 2v4M12 18v4M2 12h4M18 12h4M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10zm0 4a1 1 0 1 0 0 2 1 1 0 0 0 0-2z',
  flame: 'M12 2c1 4 6 6 6 12a6 6 0 0 1-12 0c0-3 2-5 3-6 0 2 1 3 2 3 0-4-1-6 1-9z',
  skull: 'M12 2a8 8 0 0 0-8 8c0 3 1.5 5 3 6v4h10v-4c1.5-1 3-3 3-6a8 8 0 0 0-8-8zM9 10a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3zm6 0a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3z',
  shield: 'M12 2l8 3v6c0 5-3.5 9-8 11-4.5-2-8-6-8-11V5l8-3z',
  chute: 'M3 10a9 7 0 0 1 18 0zM5 10l6 9M19 10l-6 9M12 10v9M10 19h4v3h-4z',
  clock: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 4v6l4 3',
  fist: 'M6 9h11a3 3 0 0 1 3 3v3a6 6 0 0 1-6 6h-3a5 5 0 0 1-5-5zM6 9V6a2 2 0 0 1 4 0v3M10 9V5a2 2 0 0 1 4 0v4M14 9V6a2 2 0 0 1 4 0v4',
  star: 'M12 2l3 7 7 .5-5.5 4.5 2 7-6.5-4-6.5 4 2-7L2 9.5 9 9z',
  boot: 'M7 2h6v9l6 3a3 3 0 0 1 2 3v2H3v-5l4-2z',
};
function icon(name) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  const p = document.createElementNS(NS, 'path');
  p.setAttribute('d', ICON[name]);
  s.appendChild(p);
  return s;
}
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const mmss = (t) => { t = Math.round(t); return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0'); };

// medali: syarat + teks. Urutan = prioritas tampil.
export const MEDALS = [
  { id: 'clean', name: 'NYARIS SEMPURNA', icon: 'star', test: (s) => s.mode === 'dm' && s.win && s.deaths <= 3, desc: (s) => `menang, cuma ${s.deaths} kali tumbang` },
  { id: 'killer', name: 'PEMBERSIH', icon: 'skull', test: (s) => s.kills >= (s.mode === 'dm' ? 30 : 5), desc: (s) => `${s.kills} eliminasi` },
  { id: 'eye', name: 'MATA ELANG', icon: 'eye', test: (s) => s.head >= 3, desc: (s) => `${s.head} headshot` },
  { id: 'far', name: 'TEMBAKAN JAUH', icon: 'far', test: (s) => s.longest >= 80, desc: (s) => `kill dari ${s.longest} m` },
  { id: 'streak', name: 'TAK TERBENDUNG', icon: 'flame', test: (s) => s.bestStreak >= 3, desc: (s) => `${s.bestStreak} kill tanpa tumbang` },
  { id: 'drop', name: 'PEMBURU SUPLAI', icon: 'chute', test: (s) => s.drops >= 1, desc: (s) => `${s.drops} paket suplai` },
  { id: 'dmg', name: 'TANGAN BESI', icon: 'fist', test: (s) => s.dmg >= 1000, desc: (s) => `${s.dmg} damage` },
  { id: 'tank', name: 'BADAK', icon: 'shield', test: (s) => s.taken >= 250 && (s.win || s.mode === 'dm'), desc: (s) => `menahan ${s.taken} damage` },
  { id: 'survivor', name: 'PENYINTAS', icon: 'clock', test: (s) => s.mode === 'br' && s.place <= 10, desc: (s) => `bertahan ${mmss(s.time)}, top 10` },
];
const FALLBACK = { id: 'brave', name: 'BERANI TURUN', icon: 'boot', desc: () => 'ikut bertarung sampai akhir' };
export function medalsFor(s, max = 4) {
  const got = MEDALS.filter((m) => m.test(s)).slice(0, max);
  return got.length ? got : [FALLBACK];
}

export function titleFor(s) {
  if (s.mode === 'dm') {
    if (s.win) return { win: true, tag: `TARUNG ${s.target} KILL`, title: 'RAJA ARENA', sub: `Kamu yang pertama mencapai ${s.target} kill` };
    return { win: false, tag: `TARUNG ${s.target} KILL`, title: `${String(s.winner).toUpperCase()} MENANG`, sub: `Kamu di posisi #${s.place} dengan ${s.kills} kill` };
  }
  if (s.win) return { win: true, tag: 'BATTLE ROYALE', title: 'JUARA!', sub: `Kamu yang terakhir berdiri dari ${s.total} pemain` };
  const how = s.killedBy ? `Ditembak ${s.killedBy}` : 'Tumbang di luar zona';
  return { win: false, tag: 'BATTLE ROYALE', title: s.place <= 5 ? 'NYARIS JUARA' : 'TERELIMINASI', sub: `${how} · peringkat #${s.place}` };
}

function statsFor(s) {
  if (s.mode === 'dm') {
    const kd = s.deaths ? s.kills / s.deaths : s.kills;
    return [['KILL', s.kills, 0], ['TUMBANG', s.deaths, 0], ['K/D', kd, 2], ['BERUNTUN', s.bestStreak, 0]];
  }
  return [['ELIMINASI', s.kills, 0], ['DAMAGE', s.dmg, 0], ['HEADSHOT', s.head, 0], ['BERTAHAN', s.time, -1]];
}

let raf = 0;
function countUp(nodes) {
  cancelAnimationFrame(raf);
  const t0 = performance.now(), D = 1100;
  const step = (now) => {
    const k = Math.min(1, (now - t0 - 350) / D), e = k <= 0 ? 0 : 1 - Math.pow(1 - k, 3);
    for (const [n, v, dec] of nodes) n.textContent = dec === -1 ? mmss(v * e) : (v * e).toFixed(dec).replace('.', ',');
    if (k < 1) raf = requestAnimationFrame(step);
  };
  raf = requestAnimationFrame(step);
}

function confetti(root, on) {
  root.textContent = '';
  if (!on || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const cols = ['#8c55c1', '#627acf', '#d6e1ff', '#f4f7ff', '#1e212b', '#ffffff'];
  for (let i = 0; i < 44; i++) {
    const c = el('i');
    const w = 6 + Math.random() * 8;
    c.style.cssText = `left:${Math.random() * 100}%;width:${w}px;height:${w * (0.5 + Math.random())}px;background:${cols[i % cols.length]};` +
      `animation-delay:${(Math.random() * 1.6).toFixed(2)}s;animation-duration:${(2.6 + Math.random() * 2.2).toFixed(2)}s;--rx:${(Math.random() * 720 - 360) | 0}deg;--dx:${(Math.random() * 120 - 60) | 0}px`;
    root.appendChild(c);
  }
}

function podium(s) {
  const wrap = el('div', 'podium');
  const top = s.board.slice(0, 3);
  [1, 0, 2].forEach((ix, slot) => {
    const r = top[ix];
    if (!r) return;
    const col = el('div', 'pod ' + ['p1', 'p2', 'p3'][ix] + (r.you ? ' you' : ''));
    col.style.animationDelay = (0.25 + slot * 0.12) + 's';
    col.appendChild(el('em', '', r.you ? 'KAMU' : r.name));
    const blk = el('div', 'blk');
    blk.appendChild(el('b', '', String(ix + 1)));
    blk.appendChild(el('span', '', r.kills + ' KILL'));
    col.appendChild(blk);
    wrap.appendChild(col);
  });
  const me = el('div', 'me-line', `Kamu #${s.place} · ${s.kills} kill · ${s.deaths} tumbang`);
  const box = el('div');
  box.append(wrap, me);
  return box;
}
function rankBlock(s) {
  const box = el('div', 'rankblk');
  box.appendChild(el('small', '', 'PERINGKAT'));
  box.appendChild(el('b', '', '#' + s.place));
  box.appendChild(el('span', '', 'DARI ' + s.total + ' PEMAIN'));
  return box;
}

export function renderFinale(s) {
  const $ = (id) => document.getElementById(id);
  const t = titleFor(s);
  const fin = $('fin');
  fin.classList.toggle('win', t.win);
  fin.classList.toggle('lose', !t.win);
  $('finTag').textContent = t.tag;
  const h = $('finTitle');
  h.textContent = '';
  h.setAttribute('aria-label', t.title);
  [...t.title].forEach((ch, i) => {
    const sp = el('span', ch === ' ' ? 'sp' : '', ch === ' ' ? ' ' : ch);
    sp.setAttribute('aria-hidden', 'true');
    sp.style.animationDelay = (i * 0.045) + 's';
    h.appendChild(sp);
  });
  $('finSub').textContent = t.sub;
  const left = $('finLeft');
  left.textContent = '';
  left.appendChild(s.mode === 'dm' ? podium(s) : rankBlock(s));
  const st = $('finStats');
  st.textContent = '';
  const nodes = [];
  statsFor(s).forEach(([label, v, dec], i) => {
    const tile = el('div', 'fst');
    tile.style.animationDelay = (0.3 + i * 0.07) + 's';
    const b = el('b', '', dec === -1 ? '0:00' : '0');
    tile.append(b, el('span', '', label));
    st.appendChild(tile);
    nodes.push([b, v, dec]);
  });
  countUp(nodes);
  const md = $('finMedals');
  md.textContent = '';
  medalsFor(s).forEach((m, i) => {
    const card = el('div', 'medal');
    card.style.animationDelay = (0.9 + i * 0.14) + 's';
    const badge = el('div', 'mb');
    badge.appendChild(icon(m.icon));
    const txt = el('div', 'mt');
    txt.append(el('b', '', m.name), el('span', '', m.desc(s)));
    card.append(badge, txt);
    md.appendChild(card);
  });
  confetti($('confetti'), t.win);
}
