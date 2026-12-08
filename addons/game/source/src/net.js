// Mabar: sambungan ke server (go/internal/mabar) dan pertandingan yang dijalankan server.
// Server yang menentukan posisi pemain lain, kena tembak, darah, amunisi, dan siapa menang. Di sini gerakan sendiri
// dihitung langsung supaya tidak terasa telat, dan pemain lain digambar sedikit di masa lalu supaya halus.
import { WIDS, WSTAT, VEST, HELM, BODY_S, WNAME, SHIRT, PANTS, newGear } from './ai.js';
import { KINDS } from './loot.js';

export const PROTO = 2;
const F = { alive: 1, crouch: 2, aim: 4, fire: 8, hurt: 16, reload: 32, air: 64, hidden: 128 };
const TAU = Math.PI * 2, ENT = 12, HEAD = 6, ITEM_N = 5;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const wrap = (a) => { a %= TAU; return a > Math.PI ? a - TAU : a < -Math.PI ? a + TAU : a; };
const r5 = (v) => Math.round(v * 1e5) / 1e5;

// sidik jari peta (FNV-1a atas semua kotak dalam cm)
export function mapSum(arena) {
  let h = 2166136261;
  for (const s of arena.solids) {
    for (const v of [s.x0, s.x1, s.y0, s.y1, s.z0, s.z1]) {
      const n = Math.floor(v * 100 + 0.5) | 0;
      for (let k = 0; k < 32; k += 8) h = Math.imul(h ^ ((n >>> k) & 255), 16777619);
    }
  }
  return h >>> 0;
}

// ---------------------------------------------------------------- sambungan
// H: status(), lobby(m), room(round), refused(why), lost()
export class Link {
  constructor(H) {
    this.H = H; this.ws = null; this.round = null; this.waiting = false; this.want = true;
    this.state = /^https?:$/.test(location.protocol) ? 'wait' : 'none';
    this.online = 0; this.inRoom = { dm: 0, br: 0 }; this.rooms = []; this.tries = 0; this.rtt = 0;
    setInterval(() => this.send({ t: 'ping', c: Math.round(performance.now()) }), 5000);
  }
  get ok() { return this.state === 'on'; }
  set(state) { if (this.state !== state) { this.state = state; this.H.status(); } }
  open() {
    this.want = true;
    if (this.ws || this.state === 'none') return;
    this.set('wait');
    const ws = (this.ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/game/ws`));
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => { this.tries = 0; this.send({ t: 'hi', n: PROTO }); this.set('on'); };
    ws.onmessage = (e) => { if (ws === this.ws) this.onMessage(e.data); };
    ws.onclose = () => {
      if (ws !== this.ws) return;
      const was = this.round || this.waiting;
      this.ws = null; this.round = null; this.waiting = false; this.online = 0; this.rooms = [];
      this.set('gone');
      if (was) this.H.lost();
      // server tanpa mabar (Python saja) atau sedang mati: coba lagi makin jarang
      if (this.want) setTimeout(() => { if (this.want) this.open(); }, Math.min(15000, 1000 * 2 ** this.tries++));
    };
  }
  // dibuka dari menu ROOM: sambung sekarang, jangan menunggu giliran coba lagi
  retry() { if (!this.ws && this.state !== 'old') { this.tries = 0; this.open(); } }
  close() { this.want = false; if (this.ws) this.ws.close(); else this.set('gone'); }
  send(m) { if (this.ws && this.ws.readyState === 1) this.ws.send(m instanceof ArrayBuffer ? m : JSON.stringify(m)); }
  join(mode, o) { this.round = null; this.waiting = true; this.send({ t: 'join', mode, ...o }); }
  leave() { if (this.round || this.waiting) this.send({ t: 'leave' }); this.round = null; this.waiting = false; }
  onMessage(data) {
    if (data instanceof ArrayBuffer) { if (this.round) this.round.snapshot(new DataView(data), performance.now()); return; }
    const m = JSON.parse(data);
    switch (m.t) {
      case 'pong': this.rtt = performance.now() - m.c; break;
      case 'on': this.online = m.n; this.inRoom = { dm: m.dm, br: m.br }; this.rooms = m.rooms || []; this.H.status(); break;
      case 'lobby': if (this.waiting) this.H.lobby(m); break;
      case 'no':
        if (m.why === 'old') { this.close(); this.set('old'); break; }
        this.round = null; this.waiting = false; this.H.refused(m.why); break;
      case 'room':
        if (!this.waiting) break; // ronde baru di ruang yang sudah ditinggalkan
        this.waiting = false; this.round = new Round(this, m); this.H.room(this.round); break;
      default: if (this.round) this.round.message(m);
    }
  }
}

// ---------------------------------------------------------------- pertandingan
// Memakai bentuk yang sama dengan BotSim (bots, pl, alive, noise), jadi Battle menggambar keduanya dengan kode yang sama.
export class Round {
  constructor(link, m) {
    Object.assign(this, { link, info: m, you: m.you, mode: m.mode, B: null, P: null, snaps: [], later: [], off: null, jit: 12, rt: m.time, tp: 0, seq: 0, sent: [], inT: 0, end: null, ids: new Map() });
    this.pl = { isPlayer: true, x: 0, y: 0, z: 0, vx: 0, vz: 0, alive: true, crouch: 0, name: 'KAMU' };
    this.team = m.ents[m.you].tm;
    this.slots = m.ents.map((e) => this.makeBot(e));
    this.bots = this.slots.filter((b, i) => i !== m.you);
    this.ctl = { cur: 0, aim: false, crouch: false, yaw: 0, pitch: 0, ex: 0, ey: 0, ez: 0 };
    this.buf = new ArrayBuffer(24);
  }
  makeBot(e) {
    const b = { id: e.s, x: 0, y: -50, z: 0, yaw: 0, aimPitch: 0, vx: 0, vz: 0, speed: 0, moveMag: 0, crouch: 0, sc: BODY_S, wid: 'fist', alive: e.a, deathT: 99, flash: 0, fireAnim: 0, reloadT: 0,
      aiming: false, air: 0, hidden: true, ground: 0, shirt: SHIRT[e.l % SHIRT.length], pants: PANTS[e.l % PANTS.length], fall: 1, vest: newGear(0, VEST), helm: newGear(0, HELM), streak: 0 };
    return this.describe(b, e);
  }
  describe(b, e) {
    return Object.assign(b, { name: e.n, human: e.h, team: e.tm, ally: e.s !== this.you && e.tm === this.team, kills: e.k, deaths: e.d });
  }
  alive() { let n = 0; for (const b of this.bots) if (b.alive) n++; return n; }
  humans() { let n = 1; for (const b of this.bots) if (b.human) n++; return n; }
  allies() { return this.bots.filter((b) => b.ally && b.alive && !b.hidden); }
  noise() { /* server yang mengurus pendengaran bot */ }
  setDiff() { /* ditentukan ruang */ }

  // dipanggil Battle.start: pasang keadaan ruang
  begin(B, P) {
    this.B = B; this.P = P;
    const m = this.info;
    B.target = m.target;
    for (let i = 0; i < m.items.length; i += ITEM_N) this.addItem(m.items, i);
    for (let i = 0; i < m.doors.length; i += 2) B.setDoor(m.doors[i], m.doors[i + 1], false);
    if (m.mode === 'br') {
      const [x, z, dx, dz, len, t] = m.plane;
      B.plane = { x, z, dx, dz, t, len, gone: false };
      P.yaw = Math.atan2(-dx, -dz); P.pitch = -0.35;
      this.setZone(m.zone, false);
    }
  }
  addItem(a, i) { const it = this.B.addItem(KINDS[a[i + 1]], a[i + 2], a[i + 3], a[i + 4]); if (it) this.ids.set(a[i], it); }
  setZone(z, say) {
    const B = this.B, c = (a) => ({ cx: a[0], cz: a[1], r: a[2] });
    B.zone = c(z.c); B.next = c(z.n); B.zfrom = c(z.f); B.zst = z.st; B.zp = z.i; B.zt = z.t;
    if (say) B.zoneSay();
  }

  // ---- pesan
  snapshot(v, now) {
    const k = v.getUint32(1, true), s = this.snaps;
    if (s.length && k <= s[s.length - 1].k) return;
    s.push({ k, v });
    if (s.length > 40) s.shift();
    // selisih jam: ikuti paket tercepat, turun pelan kalau jaringan memang melambat
    const o = k - now;
    if (this.off === null || o > this.off) this.off = o;
    else { this.jit += (this.off - o - this.jit) * 0.06; this.off += (o - this.off) * 0.01; }
  }
  message(m) {
    const B = this.B;
    switch (m.t) {
      case 'ev': for (const e of m.e) this.event(e, m.k); break;
      case 'me': this.sync(m); break;
      case 'pos': this.place(m); break;
      case 'land': if (B.phase === 'drop') B.touchDown(this.P, B.arena.floorAt(this.P.x, this.P.z, 0.3, this.P.h + 1.2)); break;
      case 'zone': this.setZone(m.z, true); break;
      case 'drop': B.addDrop(m.i, m.x, m.z); break;
      case 'took': { const d = B.drops.find((q) => q.id === m.i); if (d) B.claimDrop(m.s === this.you ? this.pl : this.slots[m.s], d); break; }
      case 'ent': {
        const b = this.slots[m.e.s];
        this.describe(b, m.e);
        if (m.joined) B.H.toast(m.e.n.toUpperCase() + ' IKUT MAIN', true); else if (m.left) B.H.toast(m.left.toUpperCase() + ' KELUAR');
        break;
      }
      case 'end': this.finish(m); break;
      default:
    }
  }
  event(e, k) {
    const [t, a, b, c, d, x, y, z] = e, B = this.B, pl = B.pl;
    if (t === 'h') { pl.dmg += b; pl.hits++; B.H.hit(x, y, z, b, c, d); }
    else if (t === 'u') { pl.taken += b; B.H.hurt(d, x, b, c); }
    else if (t === 'g') B.H.got(KINDS[a]);
    else if (t === 'i+') { for (let i = 0; i < a.length; i += ITEM_N) this.addItem(a, i); }
    else if (t === 'i-') { for (const id of a) { const it = this.ids.get(id); if (it) { B.hideItem(it); this.ids.delete(id); } } }
    else if (t === 'o') B.setDoor(a, b, true);
    else if (t === 'd' && (a === this.you || b === this.you)) this.death(e);
    else this.later.push({ k, e }); // tembakan dan kematian orang lain: tunggu sampai gambarnya sampai di detik itu
  }
  death([, vi, ki, w, head]) {
    const B = this.B, pl = B.pl, v = this.slots[vi], k = ki >= 0 ? this.slots[ki] : null, wid = WIDS[w];
    const name = (b) => (b.id === this.you ? 'KAMU' : b.name);
    if (k && k.id !== this.you) k.kills++;
    if (v.id !== this.you) { v.deaths++; v.fall = Math.random() < 0.5 ? -1 : 1; }
    B.feed(k && name(k), name(v), k ? wid : '', head, vi === this.you || ki === this.you, k ? this.apart(k, v) : 0);
    if (ki === this.you) B.scored(v, head);
    if (vi !== this.you) return;
    pl.alive = false; pl.deaths++; pl.streak = 0; pl.hp = 0;
    Object.assign(B, { phase: 'dead', deathT: 0, endT: 0, ended: false, respawnT: 4, killedBy: k ? k.name : null });
    B.snd.eliminated();
    B.H.died(k ? k.name : 'ZONA BIRU', k ? WNAME[wid] : '', this.mode === 'dm', this.mode === 'br' && this.allies().length > 0);
  }
  apart(a, b) { const P = this.P, q = (e) => (e.id === this.you ? P : e); return Math.hypot(q(a).x - q(b).x, q(a).z - q(b).z); }
  sync(m) {
    const B = this.B, pl = B.pl, healed = m.m < pl.meds && m.hp > pl.hp + 5;
    pl.hp = m.hp; pl.meds = m.m; pl.kills = m.k;
    pl.vest = { lv: m.v[0], dur: m.v[1] }; pl.helm = { lv: m.h[0], dur: m.h[1] };
    if (healed) { B.snd.heal(); B.H.toast('+45 HP'); }
    if (!m.mag) return;
    this.sent = this.sent.filter((s) => s.n > m.n); // tembakan yang belum dihitung server
    const mag = m.mag.map((n, w) => (WSTAT[WIDS[w]].melee ? n : Math.max(0, n - this.sent.filter((s) => s.w === w).length)));
    B.H.ammo(m.o, mag, m.res);
  }
  place(m) {
    const B = this.B, P = this.P;
    this.tp = m.n;
    if (m.why === 'jump') { P.x = m.x; P.z = m.z; B.leapOut(P); return; }
    P.x = m.x; P.z = m.z; P.h = m.y; P.vy = 0; P.vx = P.vz = 0; B.px = P.x; B.pz = P.z;
    if (m.why !== 'spawn') { P.air = true; return; }
    P.air = false; P.yaw = m.yaw; P.pitch = 0;
    const back = B.phase === 'dead';
    Object.assign(B.pl, { hp: 100, alive: true, streak: 0 });
    B.phase = 'play';
    if (back) B.H.respawned();
  }
  finish(m) {
    const B = this.B;
    this.end = m; B.endT = 0; B.ended = false; B.pl.place = m.place;
    if (m.win) B.snd.win(); else if (this.mode === 'dm') B.snd.end();
    if (this.mode === 'dm') { const w = this.slots[m.winner]; B.winner = m.win ? 'KAMU' : w.name; B.phase = m.win ? 'won' : 'lost'; if (!m.win) B.H.lostTo(w.name, w.kills); } else if (m.win) B.phase = 'won';
    if (m.win) B.H.won(this.mode === 'br' && this.bots.some((b) => b.ally));
  }

  // ---- tiap frame
  tick(dt, P) {
    const now = performance.now(), s = this.snaps;
    if (this.off !== null) this.rt = Math.max(this.rt, now + this.off - clamp(70 + this.jit * 2.5, 95, 300));
    if (this.later.length) this.playLater();
    if (s.length) this.interpolate(dt);
    const B = this.B;
    if (this.mode === 'br') {
      if (this.off !== null) B.plane.t = Math.max(B.plane.t, ((this.rt - 1000) / 1000) * B.planeV);
      B.zt = Math.max(0, B.zt - dt);
      B.zoneMove(); B.zoneVis();
    }
    if (B.phase === 'dead' && this.mode === 'dm') { B.respawnT -= dt; B.deathT += dt; }
    this.inT -= dt;
    if (this.inT <= 0) { this.inT = Math.max(this.inT + 1 / 30, 0); this.sendInput(P); }
  }
  playLater() {
    const L = this.later, stale = L.length > 300; // tab lama tersembunyi: lewati tembakannya, hitung kematiannya
    let i = 0;
    for (; i < L.length && (stale || L[i].k <= this.rt); i++) {
      const e = L[i].e;
      if (e[0] === 'd') this.death(e); else if (!stale) this.shotSeen(e);
    }
    if (i) L.splice(0, i);
  }
  shotSeen([, slot, w, f]) {
    const b = this.slots[slot], B = this.B, c = B.camera.position;
    b.wid = WIDS[w]; b.fireAnim = 1;
    const y0 = b.y + 1.38 - b.crouch * 0.4;
    for (let i = 0, p = 0; i < f.length; i += 4, p++) {
      B.onBotShot(b, b.x, y0, b.z, f[i], f[i + 1], f[i + 2], f[i + 3] ? 1 : 0, p);
      if (p || b.ally) continue;
      // peluru lewat dekat kepala
      const dx = f[i] - b.x, dy = f[i + 1] - y0, dz = f[i + 2] - b.z, l2 = dx * dx + dy * dy + dz * dz || 1;
      const t = ((c.x - b.x) * dx + (c.y - y0) * dy + (c.z - b.z) * dz) / l2;
      if (t > 0.05 && t < 0.98) { const x = b.x + dx * t, z = b.z + dz * t; if (Math.hypot(x - c.x, y0 + dy * t - c.y, z - c.z) < 1.6) B.onWhiz(x, z); }
    }
  }
  interpolate(dt) {
    const s = this.snaps;
    while (s.length > 2 && s[1].k <= this.rt) s.shift();
    const A = s[0].v, Z = (s[1] || s[0]).v, span = s[1] ? s[1].k - s[0].k : 50;
    const f = s[1] ? clamp((this.rt - s[0].k) / span, 0, 1 + 120 / span) : 0; // paket telat: teruskan arah terakhir sebentar
    const n = Math.min(Z.getUint8(5), this.slots.length), sm = 1 - Math.exp(-dt * 14);
    for (let i = 0; i < n; i++) {
      const b = this.slots[i], o = HEAD + i * ENT;
      if (i === this.you) continue;
      const fl = Z.getUint8(o + 1), was = b.alive && !b.hidden;
      const x0 = A.getInt16(o + 2, true) / 70, z0 = A.getInt16(o + 4, true) / 70, y0 = A.getUint16(o + 6, true) / 100;
      const x1 = Z.getInt16(o + 2, true) / 70, z1 = Z.getInt16(o + 4, true) / 70, y1 = Z.getUint16(o + 6, true) / 100;
      const far = Math.abs(x1 - x0) + Math.abs(z1 - z0) > 5 || !was, g = far ? 1 : f;
      b.x = x0 + (x1 - x0) * g; b.z = z0 + (z1 - z0) * g; b.y = Math.max(0, y0 + (y1 - y0) * g);
      const a0 = (A.getUint16(o + 8, true) / 65536) * TAU, a1 = (Z.getUint16(o + 8, true) / 65536) * TAU;
      b.yaw = wrap(a0 + wrap(a1 - a0) * Math.min(1, g));
      b.aimPitch += (Z.getInt8(o + 10) / 80 - b.aimPitch) * sm;
      const k = far ? 0 : 1000 / span;
      b.vx += ((x1 - x0) * k - b.vx) * sm; b.vz += ((z1 - z0) * k - b.vz) * sm;
      b.speed = Math.hypot(b.vx, b.vz); b.moveMag = Math.min(1, b.speed / 4.5);
      const gear = Z.getUint8(o + 11);
      b.wid = WIDS[gear & 7]; b.vest.lv = (gear >> 3) & 3; b.helm.lv = (gear >> 5) & 3;
      b.alive = !!(fl & F.alive); b.hidden = !!(fl & F.hidden); b.air = fl & (F.air | F.hidden) ? 1 : 0;
      b.crouch = fl & F.crouch ? 1 : 0; b.aiming = !!(fl & F.aim);
      b.flash = fl & F.hurt ? 0.14 : Math.max(0, b.flash - dt); b.fireAnim = Math.max(0, b.fireAnim - dt * 6);
      if (!(fl & F.reload)) b.reloadT = 0; else b.reloadT = b.reloadT > 0 ? Math.max(0.01, b.reloadT - dt) : WSTAT[b.wid].reload;
      if (b.alive) b.deathT = 0; else b.deathT += dt;
    }
  }
  sendInput(P) {
    const v = new DataView(this.buf), c = this.ctl;
    this.B.ctl(c);
    v.setUint8(0, 1); v.setUint8(1, this.tp); v.setUint8(2, (c.crouch ? 1 : 0) | (c.aim ? 2 : 0)); v.setUint8(3, c.cur);
    [P.x, P.h, P.z, c.yaw, c.pitch].forEach((n, i) => v.setFloat32(4 + i * 4, n, true));
    this.link.send(this.buf);
  }
  shot(w, dirs) {
    this.sendInput(this.P); // posisi terbaru dulu, supaya asal tembakan cocok
    const c = this.ctl;
    this.seq++; this.sent.push({ n: this.seq, w });
    this.link.send({ t: 's', n: this.seq, w, at: Math.round(this.rt), o: [r5(c.ex), r5(c.ey), r5(c.ez)], d: dirs.map(r5) });
  }
  reload(w) { this.sendInput(this.P); this.link.send({ t: 'r', w }); }
  door(id, dir) { this.sendInput(this.P); this.link.send({ t: 'p', n: id, w: dir }); }
  heal(on) { this.link.send({ t: 'h', on }); }
  jump() { this.link.send({ t: 'j' }); }

  summary(S) {
    const m = this.end;
    Object.assign(S, { win: m.win, place: m.place, kills: m.kills, deaths: m.deaths, head: m.head, bestStreak: m.streak, longest: m.far, dmg: m.dealt, taken: m.taken, drops: m.drops,
      killedBy: m.by, total: m.total, squad: this.bots.filter((b) => b.ally).map((b) => b.name) });
    if (m.board) S.board = m.board.map((r) => ({ name: r.n, kills: r.k, deaths: r.d, you: r.s === this.you, human: r.h, alive: r.a }));
    return S;
  }
}
