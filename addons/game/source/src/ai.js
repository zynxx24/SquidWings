// AI bot battle royale: logika murni (tanpa THREE/DOM) agar bisa disimulasikan di Node.
const TAU = Math.PI * 2;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
export const angDiff = (a, b) => { let d = (a - b) % TAU; if (d > Math.PI) d -= TAU; else if (d < -Math.PI) d += TAU; return d; };
const turnTo = (cur, tgt, step) => cur + clamp(angDiff(tgt, cur), -step, step);
const dirOf = (yaw) => [-Math.sin(yaw), -Math.cos(yaw)];
const yawOf = (dx, dz) => Math.atan2(-dx, -dz);

// ---- statistik senjata (dipakai pemain & bot)
export const WSTAT = {
  pistol: { dmg: 28, head: 2.0, rate: 5.2, mag: 12, spread: 0.022, pellets: 1, fall: [15, 70, 0.45], reload: 1.15, see: 55, pref: [10, 32] },
  ar: { dmg: 24, head: 1.9, rate: 9.5, mag: 30, spread: 0.016, pellets: 1, fall: [30, 130, 0.55], reload: 1.9, see: 85, pref: [20, 55] },
  shotgun: { dmg: 14, head: 1.5, rate: 1.1, mag: 6, spread: 0.05, pellets: 8, fall: [6, 24, 0.12], reload: 2.1, see: 50, pref: [3, 13] },
  amr: { dmg: 98, head: 2.4, rate: 0.7, mag: 5, spread: 0.0016, pellets: 1, fall: [80, 300, 0.85], reload: 2.6, see: 150, pref: [60, 130] },
};
export function dmgAt(wid, dist, head) {
  const w = WSTAT[wid];
  const [n, f, m] = w.fall;
  const k = dist <= n ? 1 : dist >= f ? m : 1 - (1 - m) * ((dist - n) / (f - n));
  return w.dmg * k * (head ? w.head : 1);
}
// ukuran tubuh bot dibuat sedikit lebih besar agar mudah terlihat di layar HP
export const BODY_S = 1.12;
// tingkat kesulitan bot: pengali di atas perilaku dasar (SULIT = perilaku semula)
export const DIFFS = [
  { name: 'MUDAH', pd: 0.5, react: 1.9, aim: 0.62, spread: 1.7, see: 0.72, skill: 0.7, hp: 0.75, pause: 1.8, lead: 0.2 },
  { name: 'SEDANG', pd: 0.72, react: 1.35, aim: 0.82, spread: 1.3, see: 0.88, skill: 0.88, hp: 0.9, pause: 1.25, lead: 0.6 },
  { name: 'SULIT', pd: 1, react: 1, aim: 1, spread: 1, see: 1, skill: 1, hp: 1, pause: 1, lead: 1 },
];
export const WNAME = { pistol: 'PISTOL', ar: 'AR', shotgun: 'SHOTGUN', amr: 'AMR' };

// Rompi (badan) dan helm (kepala): level 1-3 memotong sebagian damage selama daya tahannya masih ada.
// Daya tahan berkurang sebesar damage mentah yang ditahan, jadi perlengkapan bagus tetap bisa hancur.
export const VEST = [null, { red: 0.3, dur: 80 }, { red: 0.4, dur: 150 }, { red: 0.55, dur: 220 }];
export const HELM = [null, { red: 0.3, dur: 80 }, { red: 0.4, dur: 150 }, { red: 0.55, dur: 230 }];
export const newGear = (lv, table) => ({ lv, dur: lv ? table[lv].dur : 0 });
// kembalikan damage setelah dipotong perlengkapan; gear.lv jadi 0 saat daya tahannya habis
export function absorb(gear, dmg, table) {
  if (!gear || !gear.lv || gear.dur <= 0) return dmg;
  const cut = dmg * table[gear.lv].red;
  gear.dur -= dmg;
  if (gear.dur <= 0) { gear.dur = 0; gear.lv = 0; }
  return dmg - cut;
}

export function rayCyl(ox, oy, oz, dx, dy, dz, cx, cz, r, y0, y1) {
  const px = ox - cx, pz = oz - cz, a = dx * dx + dz * dz;
  if (a < 1e-9) return Infinity;
  const b = px * dx + pz * dz, c = px * px + pz * pz - r * r, disc = b * b - a * c;
  if (disc < 0) return Infinity;
  const s = Math.sqrt(disc);
  let t = (-b - s) / a;
  if (t < 0) { t = (-b + s) / a; if (t < 0) return Infinity; }
  const y = oy + dy * t;
  return y < y0 || y > y1 ? Infinity : t;
}
export function raySphere(ox, oy, oz, dx, dy, dz, cx, cy, cz, r) {
  const px = ox - cx, py = oy - cy, pz = oz - cz, b = px * dx + py * dy + pz * dz, c = px * px + py * py + pz * pz - r * r, disc = b * b - c;
  if (disc < 0) return Infinity;
  const t = -b - Math.sqrt(disc);
  return t >= 0 ? t : c < 0 ? 0 : Infinity;
}
// uji sinar terhadap tubuh (silinder) + kepala (bola); kembalikan {t, head} atau null
const HIT = { t: 0, head: false };
export function hitBody(e, ox, oy, oz, dx, dy, dz, tol = 0) {
  const crouch = e.crouch || 0, sc = e.sc || 1, y = e.y || 0;
  const th = raySphere(ox, oy, oz, dx, dy, dz, e.x, y + 1.62 * sc - crouch * 0.5, e.z, 0.21 * sc + tol * 0.7);
  const tb = rayCyl(ox, oy, oz, dx, dy, dz, e.x, e.z, 0.34 * sc + tol, y, y + 1.46 * sc - crouch * 0.4);
  if (th === Infinity && tb === Infinity) return null;
  if (th <= tb) { HIT.t = th; HIT.head = true; } else { HIT.t = tb; HIT.head = false; }
  return HIT;
}

const NAMES = ['Rafi', 'Bima77', 'Sinta', 'NoobMaster', 'Dewi_X', 'Joko', 'Tegar', 'Ayu', 'Kevin_ID', 'Putra', 'Nadia', 'Reza', 'Siti', 'Dimas', 'Fajar', 'Lala', 'Agus', 'Wulan', 'Hendra', 'Bayu', 'Mega', 'Yoga', 'Rina', 'Andi', 'Vina', 'Galih', 'Tika', 'Ilham', 'Citra', 'Dani',
  'Kadek', 'Komang', 'Ketut', 'Wayan_Sniper', 'Made', 'Gede', 'Ratu', 'Ucok', 'Butet', 'Asep', 'Ujang', 'Teddy', 'Nyoman', 'Iqbal', 'Zaki', 'Salsa', 'Rizky', 'Aldi', 'Nanda', 'Pevita',
  'Bagas', 'Satria', 'Langit', 'Senja', 'Arya', 'Kirana', 'Raka', 'Dika', 'Febri', 'Oki'];
export const SHIRT = [0xff5a2a, 0x2d3fe0, 0xff8fb8, 0x16a596, 0xffd23f, 0xd6336c, 0xf3a8a0, 0x0f7f75, 0x8c55c1, 0x627acf];
export const PANTS = [0x17141f, 0x2a3aa8, 0x3b2f5e, 0x1f4f4a];

export class BotSim {
  constructor(arena, hooks = {}) {
    this.arena = arena;
    this.h = hooks;
    this.bots = [];
    this.pl = { isPlayer: true, x: 0, y: 0, z: 0, vx: 0, vz: 0, alive: true, crouch: 0, name: 'KAMU' };
    this.time = 0;
    this.shotsBudget = 0;
    this.diff = DIFFS[1];
  }

  setDiff(i) { this.diff = DIFFS[clamp(i | 0, 0, DIFFS.length - 1)]; }

  // opt.air = false: muncul langsung di darat (mode tarung kill), tanpa terjun
  spawn(n, opt = {}) {
    const A = this.arena, R = A.rand, air = opt.air !== false;
    this.bots.length = 0;
    const names = NAMES.slice().sort(() => R() - 0.5);
    // titik jatuh tersebar: pilih bangunan dengan jarak terjauh dari yang sudah dipakai
    const used = [];
    for (let i = 0; i < n; i++) {
      let bi = (R() * A.buildings.length) | 0;
      if (used.length) {
        let bs = -1;
        for (let k = 0; k < A.buildings.length; k++) {
          if (used.includes(k) && used.length < A.buildings.length) continue;
          let md = 1e9;
          for (const u of used) md = Math.min(md, Math.hypot(A.buildings[u].cx - A.buildings[k].cx, A.buildings[u].cz - A.buildings[k].cz));
          md += R() * 14;
          if (md > bs) { bs = md; bi = k; }
        }
      }
      used.push(bi);
      const bd = A.buildings[bi];
      let p = { x: bd.door.ox + (R() - 0.5) * 5, z: bd.door.oz + (R() - 0.5) * 5 };
      if (A.blockedAt(p.x, p.z, 0.6, 0, 3.4)) p = { x: bd.door.ox, z: bd.door.oz };
      if (!air) p = this.spawnPoint(15);
      const wid = this.randWeapon();
      const skill = (0.3 + R() * 0.62) * this.diff.skill;
      this.bots.push({
        id: i, name: names[i % names.length] + (i >= names.length ? i : ''), x: p.x, z: p.z, y: 0, yaw: R() * TAU, aimYaw: 0, aimPitch: 0,
        vx: 0, vz: 0, hp: 100 * this.diff.hp, sc: BODY_S, alive: true, wid, mag: WSTAT[wid].mag, reloadT: 0, cd: 0, burst: 0, burstPause: 0,
        skill, run: 4.1 + skill * 0.7, state: 'land', st: R() * 5 + 0.5, goal: null, path: [], pi: 0, tgt: null, lastSeen: null, hunt: 0,
        seenT: 0, react: 0, strafe: R() < 0.5 ? 1 : -1, strafeT: 0, pauseT: 0, stuckT: 0, sx: p.x, sz: p.z, steerOff: 0, steerT: 0,
        phase: R() * 6, flash: 0, deathT: 0, kills: 0, meds: 1 + ((R() * 2) | 0), healT: 0, crouch: 0, lootT: 0, alertT: 0, scanT: R() * 0.3,
        rot: null, speed: 0, kick: 0, moveMag: 0, shirt: SHIRT[i % SHIRT.length], pants: PANTS[(R() * PANTS.length) | 0], lastHitBy: null, fireAnim: 0,
        walkSpeed: 0, hurtDir: 0, bldg: -1, rotT: 0, coverT: 0, air: air ? 4 + R() * 12 : 0, lostT: 0, deaths: 0, streak: 0,
        vest: newGear(this.randGearLv(), VEST), helm: newGear(this.randGearLv(), HELM), dropId: -1, t0: air ? 0 : -100,
      });
      const b = this.bots[i];
      b.aimYaw = b.yaw;
      if (!air) { b.state = 'rotate'; b.st = 0; }
    }
    return this.bots;
  }

  alive() { let n = 0; for (const b of this.bots) if (b.alive) n++; return n; }

  randWeapon() { const r = this.arena.rand(); return r < 0.5 ? 'ar' : r < 0.72 ? 'shotgun' : r < 0.86 ? 'pistol' : 'amr'; }
  randGearLv() { const r = this.arena.rand(); return r < 0.45 ? 0 : r < 0.8 ? 1 : r < 0.96 ? 2 : 3; }

  // titik muncul yang bebas dan jauh dari pemain dan bot yang hidup (dipakai mode tarung kill)
  spawnPoint(minD) {
    const A = this.arena;
    let best = null, bs = -1;
    for (let k = 0; k < 14; k++) {
      const p = A.openPoint(A.R * 0.9, 1.0);
      let md = 1e9;
      if (this.pl.alive) md = Math.hypot(p.x - this.pl.x, p.z - this.pl.z);
      for (const o of this.bots) if (o.alive) md = Math.min(md, Math.hypot(p.x - o.x, p.z - o.z));
      if (md >= minD) return p;
      if (md > bs) { bs = md; best = p; }
    }
    return best || A.openPoint();
  }

  // hidup kembali di titik baru dengan senjata dan perlengkapan acak (mode tarung kill)
  respawn(b) {
    const p = this.spawnPoint(22), wid = this.randWeapon();
    Object.assign(b, {
      x: p.x, z: p.z, y: 0, vx: 0, vz: 0, hp: 100 * this.diff.hp, alive: true, wid, mag: WSTAT[wid].mag, reloadT: 0, cd: 0, burst: 0, burstPause: 0,
      state: 'rotate', st: 0, goal: null, path: [], pi: 0, tgt: null, lastSeen: null, hunt: 0, seenT: 0, react: 0, pauseT: 0, stuckT: 0, sx: p.x, sz: p.z,
      flash: 0, deathT: 0, meds: 1, healT: 0, crouch: 0, alertT: 0, lastHitBy: null, fireAnim: 0, air: 0, lostT: 0, streak: 0,
      vest: newGear(this.randGearLv(), VEST), helm: newGear(this.randGearLv(), HELM), dropId: -1, t0: -100, yaw: this.arena.rand() * TAU,
    });
    b.aimYaw = b.yaw;
  }

  // suara tembakan memberi petunjuk bagi bot di sekitar
  noise(x, z, radius, src) {
    for (const b of this.bots) {
      if (!b.alive || b === src || b.tgt) continue;
      const d = Math.hypot(b.x - x, b.z - z);
      if (d < radius && d > 4 && this.arena.rand() < 0.4) {
        b.alertT = 5; b.lastSeen = { x: x + (this.arena.rand() - 0.5) * 8, z: z + (this.arena.rand() - 0.5) * 8 }; b.hunt = 5;
        if (b.state !== 'cover' && b.state !== 'heal') { b.state = 'hunt'; b.st = 0; }
      }
    }
  }

  damage(b, dmg, head, killer, wid) {
    if (!b.alive) return false;
    if (killer) dmg = head ? absorb(b.helm, dmg, HELM) : absorb(b.vest, dmg, VEST);
    this.lastDealt = Math.min(dmg, b.hp);
    b.hp -= dmg; b.flash = 0.14; b.lastHitBy = killer;
    b.alertT = 6;
    if (killer && !b.tgt) { b.lastSeen = { x: killer.x, z: killer.z }; b.hunt = 5; if (b.state !== 'cover' && b.state !== 'heal') { b.state = 'hunt'; b.st = 0; } }
    if (killer) b.hurtDir = Math.atan2(killer.x - b.x, killer.z - b.z);
    b.healT = 0;
    if (b.hp <= 0) {
      b.hp = 0; b.alive = false; b.deathT = 0; b.state = 'dead'; b.deaths++; b.streak = 0;
      if (killer && killer.kills !== undefined) { killer.kills++; killer.streak = (killer.streak || 0) + 1; }
      if (this.h.death) this.h.death(b, killer, wid, head);
      return true;
    }
    return false;
  }

  // -------------------------------------------------------------- update
  update(dt, ctx) {
    this.time += dt;
    this.ctx = ctx;
    const A = this.arena;
    for (let i = 0; i < this.bots.length; i++) {
      const b = this.bots[i];
      if (!b.alive) { b.deathT += dt; b.vx *= 0.9; b.vz *= 0.9; continue; }
      this.think(b, dt, ctx);
      if (b.air > 0) continue;
      this.move(b, dt);
      b.flash = Math.max(0, b.flash - dt);
      b.fireAnim = Math.max(0, b.fireAnim - dt * 6);
    }
    // saling mendorong agar bot tidak menumpuk
    for (let i = 0; i < this.bots.length; i++) {
      const a = this.bots[i];
      if (!a.alive) continue;
      for (let j = i + 1; j < this.bots.length; j++) {
        const c = this.bots[j];
        if (!c.alive) continue;
        const dx = c.x - a.x, dz = c.z - a.z, d2 = dx * dx + dz * dz;
        if (d2 < 0.64 && d2 > 1e-6) { const d = Math.sqrt(d2), p = (0.8 - d) * 0.5; a.x -= (dx / d) * p; a.z -= (dz / d) * p; c.x += (dx / d) * p; c.z += (dz / d) * p; }
      }
    }
    void A;
  }

  // -------------------------------------------------------------- otak
  think(b, dt, ctx) {
    const A = this.arena, R = A.rand;
    const W = WSTAT[b.wid];
    if (b.air > 0) { b.air -= dt; b.y = Math.max(0, b.air * 8); b.desired = null; b.t0 = this.time; return; }
    b.y = 0;
    b.st += dt;
    b.alertT = Math.max(0, b.alertT - dt);

    // zona
    const zr = ctx.zone.r, zd = Math.hypot(b.x - ctx.zone.cx, b.z - ctx.zone.cz);
    const outside = zd > zr - 2;
    const nz = ctx.next;
    const needRot = outside || (nz && Math.hypot(b.x - nz.cx, b.z - nz.cz) > nz.r - 4 && ctx.zoneSoon);

    // persepsi (berkala)
    b.scanT -= dt;
    if (b.scanT <= 0) { b.scanT = 0.2 + R() * 0.12; this.scan(b, W); }

    // tembakan & reload berjalan selalu
    b.cd -= dt;
    if (b.reloadT > 0) { b.reloadT -= dt; if (b.reloadT <= 0) b.mag = W.mag; }
    if (b.pauseT > 0) b.pauseT -= dt;

    const t = b.tgt;
    if (t && !t.alive) { b.tgt = null; }

    // transisi keadaan
    if (b.state === 'heal') {
      b.healT += dt; b.crouch = 1;
      if (b.healT >= 3.2) { b.hp = Math.min(100, b.hp + 45); b.meds--; b.state = 'rotate'; b.st = 0; b.crouch = 0; b.healT = 0; }
      if (b.tgt && b.tgt.alive && b.seenT > 0.3 && this.dist(b, b.tgt) < 30) { b.state = 'engage'; b.st = 0; b.crouch = 0; b.healT = 0; }
      b.desired = null;
      return;
    }
    if (b.hp < 38 && b.meds > 0 && (!b.tgt || b.seenT < 0.1) && b.state !== 'cover') { b.state = 'cover'; b.st = 0; b.coverT = 0; this.pickCover(b); }

    if (b.tgt && b.tgt.alive) {
      if (b.state !== 'engage' && b.state !== 'cover') { b.state = 'engage'; b.st = 0; b.react = (0.3 + (1 - b.skill) * 0.55) * this.diff.react; b.seenT = 0; }
      if (b.state === 'cover' && b.hp > 38) { b.state = 'engage'; b.st = 0; }
    } else if (b.state === 'engage') { b.state = 'hunt'; b.st = 0; b.hunt = 4; }

    // paket suplai yang sudah mendarat menarik bot terdekat (tidak saat bertarung)
    const drops = ctx.drops;
    if (drops && drops.length && !b.tgt && b.state !== 'heal' && b.state !== 'cover' && b.state !== 'engage' && b.state !== 'drop') {
      for (const d of drops) {
        if (!d.landed || d.taken || b.dropId === d.id) continue;
        b.dropId = d.id; // satu keputusan per paket
        if (Math.hypot(d.x - b.x, d.z - b.z) < 150 && R() < 0.55) { b.state = 'drop'; b.st = 0; b.goal = d; }
        break;
      }
    }

    switch (b.state) {
      case 'drop': {
        const d = b.goal;
        if (!d || d.taken || b.st > 60) { b.state = 'rotate'; b.st = 0; b.goal = null; break; }
        if (Math.hypot(d.x - b.x, d.z - b.z) < 1.8) { if (this.h.claim) this.h.claim(b, d); b.state = 'rotate'; b.st = 0; b.goal = null; break; }
        this.goTo(b, d.x, d.z, needRot ? b.run + 0.8 : b.run);
        break;
      }
      case 'land': {
        b.desired = null;
        if (b.st > 1.5 + (b.id % 6)) { this.chooseLoot(b); }
        break;
      }
      case 'loot': this.doLoot(b, dt); break;
      case 'rotate': this.doRotate(b, dt, needRot); break;
      case 'hunt': {
        b.hunt -= dt;
        if (b.lastSeen) this.goTo(b, b.lastSeen.x, b.lastSeen.z, b.run * 0.9);
        else { b.desired = null; b.yaw += (b.id % 2 ? 1 : -1) * 1.6 * dt; b.aimYaw = b.yaw; } // celingak-celinguk
        if (b.hunt <= 0 || (b.lastSeen && Math.hypot(b.x - b.lastSeen.x, b.z - b.lastSeen.z) < 2)) { b.state = needRot ? 'rotate' : 'loot'; b.st = 0; b.path = []; if (b.state === 'loot') this.chooseLoot(b); }
        break;
      }
      case 'cover': this.doCover(b, dt); break;
      case 'engage': this.doEngage(b, dt, W); break;
      default: b.desired = null;
    }
    // zona mendesak: selalu keluar dari lingkaran biru kecuali bertarung dekat
    if (needRot && b.state !== 'engage' && b.state !== 'cover' && b.state !== 'rotate' && b.state !== 'hunt' && b.state !== 'land' && b.state !== 'drop') { b.state = 'rotate'; b.st = 0; b.path = []; }
    if (needRot && b.state === 'land') { b.state = 'rotate'; b.st = 0; }
  }

  dist(b, o) { return Math.hypot(b.x - o.x, b.z - o.z); }

  // cari musuh yang terlihat
  scan(b, W) {
    const A = this.arena;
    const ex = b.x, ez = b.z, ey = 1.55;
    const [fx, fz] = dirOf(b.aimYaw);
    let best = null, bd = 1e9;
    const cand = (o) => {
      if (!o.alive || o === b || o.air > 0) return;
      if (o !== this.pl && this.time - (b.t0 || 0) < 13) return; // baru mendarat: sibuk mencari loot, belum mengincar sesama bot
      const dx = o.x - ex, dz = o.z - ez, d = Math.hypot(dx, dz);
      if (d > W.see * this.diff.see || d < 0.01) return;
      const near = d < 14 || b.alertT > 0 || b.state === 'engage';
      if (!near && (dx * fx + dz * fz) / d < 0.3) return;
      if (d > 40 && o !== b.tgt && A.rand() > 0.55 - d / 300) return;
      // pilih target yang lebih dekat; bertahan pada target lama kecuali ada yang jauh lebih dekat
      const eff = o === b.tgt ? d * 0.7 : d;
      if (eff >= bd) return;
      const oy = o.y || 0, cy = oy + 1.2 - (o.crouch || 0) * 0.4;
      if (!A.los(ex, ey, ez, o.x, cy, o.z) && !A.los(ex, ey, ez, o.x, oy + 1.62, o.z)) return;
      best = o; bd = eff;
    };
    cand(this.pl);
    for (let i = 0; i < this.bots.length; i++) cand(this.bots[i]);
    if (best) {
      if (b.tgt !== best) { b.tgt = best; b.react = (0.28 + (1 - b.skill) * 0.55) * this.diff.react; b.seenT = 0; }
      b.lastSeen = { x: best.x, z: best.z }; b.lostT = 0;
    } else if (b.tgt) {
      b.lostT = (b.lostT || 0) + 0.25;
      if (b.lostT > 0.6) { b.hunt = 4; b.tgt = null; }
    }
  }

  // -------------------------------------------------------------- perilaku
  chooseLoot(b) {
    const A = this.arena, R = A.rand;
    let best = null, bs = 1e9;
    for (let k = 0; k < 4; k++) {
      const bi = (R() * A.buildings.length) | 0, bd = A.buildings[bi];
      const d = Math.hypot(bd.cx - b.x, bd.cz - b.z) + R() * 25;
      if (d < bs && Math.hypot(bd.cx - this.ctx.zone.cx, bd.cz - this.ctx.zone.cz) < this.ctx.zone.r - 6) { best = bi; bs = d; }
    }
    if (best == null) { b.state = 'rotate'; b.st = 0; return; }
    const bd = A.buildings[best];
    b.bldg = best; b.state = 'loot'; b.st = 0; b.pi = 0; b.lootT = 0;
    b.path = [{ x: bd.door.ox, z: bd.door.oz }, { x: bd.door.x, z: bd.door.z }, { x: bd.door.ix, z: bd.door.iz }, { x: bd.in.x, z: bd.in.z }];
  }
  doLoot(b, dt) {
    if (b.pi >= b.path.length) {
      b.desired = null; b.lootT -= dt;
      b.aimYaw = turnTo(b.aimYaw, b.yaw + Math.sin(this.time * 0.7 + b.id) * 0.8, dt * 1.2);
      if (b.lootT <= 0) { if (this.arena.rand() < 0.45) this.chooseLoot(b); else { b.state = 'rotate'; b.st = 0; b.path = []; b.goal = null; } }
      return;
    }
    const p = b.path[b.pi];
    const d = Math.hypot(p.x - b.x, p.z - b.z);
    if (d < (b.pi === 1 ? 0.7 : 1.1)) {
      b.pi++;
      if (b.pi >= b.path.length) b.lootT = 2 + this.arena.rand() * 4;
      return;
    }
    this.goTo(b, p.x, p.z, b.pi >= 1 ? 2.4 : b.run * 0.8, b.pi >= 1);
    if (b.st > 40) { b.state = 'rotate'; b.st = 0; }
  }
  doRotate(b, dt, needRot) {
    const A = this.arena, R = A.rand, ctx = this.ctx;
    b.rotT += dt;
    if (!b.goal || b.rotT > 9 || Math.hypot(b.goal.x - b.x, b.goal.z - b.z) < 2.5) {
      const z = ctx.next || ctx.zone;
      const a = R() * TAU, r = Math.sqrt(R()) * z.r * 0.7;
      let p = { x: z.cx + Math.cos(a) * r, z: z.cz + Math.sin(a) * r };
      if (A.blockedAt(p.x, p.z, 0.8, 0, 3.4)) p = { x: z.cx + Math.cos(a + 0.7) * r * 0.8, z: z.cz + Math.sin(a + 0.7) * r * 0.8 };
      b.goal = p; b.rotT = 0;
    }
    const inside = Math.hypot(b.x - ctx.zone.cx, b.z - ctx.zone.cz) < ctx.zone.r - 6 && (!ctx.next || Math.hypot(b.x - ctx.next.cx, b.z - ctx.next.cz) < ctx.next.r - 5 || !ctx.zoneSoon);
    this.goTo(b, b.goal.x, b.goal.z, needRot ? b.run + 0.8 : b.run * 0.85);
    if (!needRot && inside && b.st > 6) { b.state = 'loot'; b.st = 0; this.chooseLoot(b); }
  }
  pickCover(b) {
    const A = this.arena;
    const thr = b.lastSeen || { x: b.x - 10, z: b.z };
    let best = null, bs = 1e9;
    const near = A.groupsNear ? A.groupsNear(b.x, b.z, 32, this._near || (this._near = [])) : A.groups;
    for (let gi = 0; gi < near.length; gi++) {
      const g = near[gi];
      const cx = (g.x0 + g.x1) / 2, cz = (g.z0 + g.z1) / 2;
      const d0 = Math.hypot(cx - b.x, cz - b.z);
      if (d0 > 30 || d0 < 1) continue;
      const hw = (g.x1 - g.x0) / 2, hd = (g.z1 - g.z0) / 2;
      let ux = cx - thr.x, uz = cz - thr.z; const ul = Math.hypot(ux, uz) || 1; ux /= ul; uz /= ul;
      const px = cx + ux * (hw + 1.4), pz = cz + uz * (hd + 1.4);
      if (A.blockedAt(px, pz, 0.5, 0, 3.4)) continue;
      const sc = d0 + (A.los(px, 1.4, pz, thr.x, 1.4, thr.z) ? 40 : 0);
      if (sc < bs) { bs = sc; best = { x: px, z: pz }; }
    }
    b.goal = best || { x: b.x + (b.x - thr.x), z: b.z + (b.z - thr.z) };
  }
  doCover(b, dt) {
    b.coverT += dt;
    if (!b.goal) this.pickCover(b);
    const d = Math.hypot(b.goal.x - b.x, b.goal.z - b.z);
    if (d > 1.2 && b.coverT < 7) this.goTo(b, b.goal.x, b.goal.z, b.run + 0.4);
    else { b.state = 'heal'; b.healT = 0; b.desired = null; }
  }

  doEngage(b, dt, W) {
    const A = this.arena, R = A.rand, t = b.tgt;
    if (!t) { b.state = 'hunt'; return; }
    const dx = t.x - b.x, dz = t.z - b.z, d = Math.hypot(dx, dz) || 0.01;
    const ux = dx / d, uz = dz / d;
    b.seenT += dt;
    b.react -= dt;

    // arah bidik: lacak titik dada/kepala dengan kecepatan sudut terbatas
    const lead = Math.min(0.35, d / 380) * (0.3 + b.skill * 0.7) * this.diff.lead;
    const tx = t.x + (t.vx || 0) * lead, tz = t.z + (t.vz || 0) * lead;
    const wantYaw = yawOf(tx - b.x, tz - b.z);
    const aimSpeed = (5 + 9 * b.skill) * (b.react > 0 ? 0.6 : 1) * this.diff.aim;
    // sedikit goyang manusiawi
    const wob = Math.sin(this.time * 3.1 + b.id * 2.3) * 0.012 * (1.2 - b.skill);
    b.aimYaw = turnTo(b.aimYaw, wantYaw + wob, aimSpeed * dt);
    const aimErr = Math.abs(angDiff(wantYaw, b.aimYaw));
    const ty = t.y || 0, dy = ty + (R() < 0.12 * b.skill ? 1.58 : 1.18) - 1.4;
    b.aimPitch += (Math.atan2(dy, d) - b.aimPitch) * Math.min(1, dt * 9);

    // gerakan tempur
    b.strafeT -= dt;
    if (b.strafeT <= 0) { b.strafe = R() < 0.5 ? 1 : -1; b.strafeT = 0.6 + R() * 1.1; if (R() < 0.18 + b.skill * 0.15) b.pauseT = 0.35 + R() * 0.4; }
    const [lo, hi] = W.pref;
    let fwd = 0;
    if (d > hi) fwd = 1; else if (d < lo) fwd = -1;
    const stand = b.pauseT > 0 || (b.burst > 0 && b.skill > 0.6 && R() < 0.02);
    const sp = stand ? 0 : 2.5;
    let vx = -uz * b.strafe * sp * (b.wid === 'amr' ? 0.2 : 1) + ux * fwd * (d > hi + 25 ? b.run : 3.0);
    let vz = ux * b.strafe * sp * (b.wid === 'amr' ? 0.2 : 1) + uz * fwd * (d > hi + 25 ? b.run : 3.0);
    if (b.wid === 'shotgun' && d > 8) { vx = ux * b.run + -uz * b.strafe * 1.4; vz = uz * b.run + ux * b.strafe * 1.4; }
    b.desired = { vx, vz, steer: Math.hypot(vx, vz) > 0.1 };
    b.crouch = b.wid === 'amr' && d > 50 ? 0.6 : 0;

    // menembak
    if (b.reloadT > 0) return;
    if (b.mag <= 0) { b.reloadT = W.reload * (1.15 - 0.25 * b.skill); b.burst = 0; return; }
    if (b.react > 0 || b.cd > 0) return;
    const needErr = b.wid === 'amr' ? 0.012 : 0.07 + 0.05 * b.skill;
    if (aimErr > needErr) return;
    if (b.burstPause > 0) { b.burstPause -= dt; return; }
    if (!A.los(b.x, 1.4, b.z, t.x, ty + 1.2, t.z) && !A.los(b.x, 1.4, b.z, t.x, ty + 1.6, t.z)) return;
    this.fire(b, W, d);
    b.cd = 1 / W.rate * (0.9 + R() * 0.25);
    if (b.wid === 'ar') { b.burst++; if (b.burst >= 3 + ((R() * 5) | 0)) { b.burst = 0; b.burstPause = (0.18 + R() * 0.45 * (1.2 - b.skill)) * this.diff.pause; } }
    else if (b.wid === 'pistol') { b.cd += 0.05 + (1 - b.skill) * 0.25; }
    else b.burst = 0;
  }

  fire(b, W, dist) {
    const A = this.arena, R = A.rand;
    b.mag--; b.fireAnim = 1;
    const sx = b.x, sy = 1.38 - b.crouch * 0.4, sz = b.z;
    const moveF = Math.min(1.5, b.speed / 3.5);
    const spreadBase = W.spread * this.diff.spread * (1 + 2.4 * (1 - b.skill)) * (1 + moveF * 1.3) * (1 + 1.6 * Math.exp(-b.seenT * 1.4));
    const cp = Math.cos(b.aimPitch), spch = Math.sin(b.aimPitch);
    const [fx, fz] = dirOf(b.aimYaw);
    let hitPlayer = 0, shown = 0;
    for (let p = 0; p < W.pellets; p++) {
      // sampel acak dalam kerucut
      const a = R() * TAU, r = spreadBase * Math.sqrt(R());
      let dx = fx * cp, dy = spch, dz = fz * cp;
      // sumbu sisi
      const rx = -fz, rz = fx;
      dx += (Math.cos(a) * rx) * r; dz += (Math.cos(a) * rz) * r; dy += Math.sin(a) * r;
      const l = Math.hypot(dx, dy, dz); dx /= l; dy /= l; dz /= l;
      // rintangan
      let tObs = A.ray(sx, sy, sz, dx, dy, dz, 260);
      if (dy < -1e-5) { const tg = -sy / dy; if (tg < tObs) tObs = tg; }
      // korban terdekat
      let bestT = tObs, victim = null, vhead = false;
      const consider = (e) => {
        if (!e.alive || e === b || e.air > 0) return;
        const h = hitBody(e, sx, sy, sz, dx, dy, dz);
        if (h && h.t < bestT) { bestT = h.t; victim = e; vhead = h.head; }
      };
      consider(this.pl);
      for (let i = 0; i < this.bots.length; i++) consider(this.bots[i]);
      const ex = sx + dx * bestT, ey = sy + dy * bestT, ez = sz + dz * bestT;
      if (victim) {
        const mul = victim.isPlayer ? 0.58 * this.diff.pd : 0.36;
        const dm = dmgAt(b.wid, bestT, vhead) * mul;
        if (victim.isPlayer) { hitPlayer += dm; if (this.h.hitPlayer) this.h.hitPlayer(dm, b, vhead, bestT); }
        else this.damage(victim, dm, vhead, b, b.wid);
      } else if (this.pl.alive) {
        // peluru lewat dekat pemain: desing
        const ph = (this.pl.y || 0) + 1.3, px = this.pl.x - sx, py = ph - sy, pz = this.pl.z - sz;
        const tc = px * dx + py * dy + pz * dz;
        if (tc > 2 && tc < bestT) {
          const cx = sx + dx * tc - this.pl.x, cy = sy + dy * tc - ph, cz = sz + dz * tc - this.pl.z;
          if (cx * cx + cy * cy + cz * cz < 2.6 && this.h.whiz) this.h.whiz(sx, sz, Math.sqrt(cx * cx + cy * cy + cz * cz));
        }
      }
      if (this.h.shot && shown < 3) { shown++; this.h.shot(b, sx, sy, sz, ex, ey, ez, victim ? (victim.isPlayer ? 2 : 1) : 0, p); }
    }
    this.noise(b.x, b.z, 42, b);
    void hitPlayer; void dist;
  }

  // -------------------------------------------------------------- gerak
  goTo(b, gx, gz, speed, noAvoid) {
    const dx = gx - b.x, dz = gz - b.z, d = Math.hypot(dx, dz);
    if (d < 0.05) { b.desired = null; return; }
    let ux = dx / d, uz = dz / d;
    if (!noAvoid && d > 1.8) {
      b.steerT -= 1 / 60;
      if (b.steerT <= 0) {
        b.steerT = 0.1 + this.arena.rand() * 0.05;
        const A = this.arena, base = Math.atan2(uz, ux);
        let bestOff = 0, bs = -1e9;
        for (const off of [0, 0.45, -0.45, 0.9, -0.9, 1.4, -1.4, 2.0, -2.0]) {
          const ca = Math.cos(base + off), sa = Math.sin(base + off);
          let clear = 0;
          for (let k = 1; k <= 4; k++) { if (A.blockedAt(b.x + ca * k * 0.8, b.z + sa * k * 0.8, 0.45, 0.25, 1.7)) break; clear = k; }
          const sc = clear * 1.0 - Math.abs(off) * 0.55 + (off === b.steerOff ? 0.5 : 0);
          if (sc > bs) { bs = sc; bestOff = off; }
        }
        b.steerOff = bestOff;
      }
      const a = Math.atan2(uz, ux) + b.steerOff;
      ux = Math.cos(a); uz = Math.sin(a);
    }
    b.desired = { vx: ux * speed, vz: uz * speed, steer: false };
  }

  move(b, dt) {
    const A = this.arena;
    const des = b.desired;
    let tvx = 0, tvz = 0;
    if (des) { tvx = des.vx; tvz = des.vz; }
    // percepatan terbatas: gerak terasa berbobot, bukan "meluncur"
    const ax = tvx - b.vx, az = tvz - b.vz, al = Math.hypot(ax, az);
    const acc = (Math.hypot(tvx, tvz) > Math.hypot(b.vx, b.vz) ? 13 : 20) * dt;
    if (al > acc) { b.vx += (ax / al) * acc; b.vz += (az / al) * acc; } else { b.vx = tvx; b.vz = tvz; }
    const sp = Math.hypot(b.vx, b.vz);
    b.speed = sp;
    b.x += b.vx * dt; b.z += b.vz * dt;
    // tabrakan
    const o = this._o || (this._o = { x: 0, z: 0 });
    o.x = b.x; o.z = b.z;
    A.push(o, 0.38);
    // tetap di dalam pulau/arena, sama seperti pemain
    const lim = (A.R || 150) - 1.2, rr = Math.hypot(o.x, o.z);
    if (rr > lim) { o.x *= lim / rr; o.z *= lim / rr; }
    b.x = o.x; b.z = o.z;
    // arah badan: mengikuti bidik saat bertarung, mengikuti gerak saat berjalan
    if (b.state === 'engage' || b.state === 'heal') b.yaw = turnTo(b.yaw, b.aimYaw, 9 * dt);
    else if (sp > 0.4) { const wy = yawOf(b.vx, b.vz); b.yaw = turnTo(b.yaw, wy, 7 * dt); b.aimYaw = turnTo(b.aimYaw, wy, 8 * dt); }
    b.aimYaw = b.state === 'engage' ? b.aimYaw : turnTo(b.aimYaw, b.yaw, 8 * dt);
    b.phase += sp * dt * 2.3;
    b.moveMag += (clamp(sp / 4.5, 0, 1) - b.moveMag) * Math.min(1, dt * 10);
    // deteksi macet
    b.stuckT += dt;
    if (b.stuckT > 0.9) {
      const moved = Math.hypot(b.x - b.sx, b.z - b.sz);
      if (des && Math.hypot(des.vx, des.vz) > 1 && moved < 0.35) { b.steerOff = (A.rand() < 0.5 ? 1 : -1) * (1.2 + A.rand()); b.steerT = 0.6; if (b.state === 'rotate') b.goal = null; if (b.state === 'loot' && b.st > 8) { b.state = 'rotate'; b.st = 0; } }
      b.sx = b.x; b.sz = b.z; b.stuckT = 0;
    }
  }
}
