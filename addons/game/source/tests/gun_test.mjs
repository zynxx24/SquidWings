// Uji aturan senjata (src/gun.js) tanpa browser: ratusan ribu langkah dengan tombol acak di berbagai fps, semua senjata.
// Pakai: node tests/gun_test.mjs [langkah per fps] [benih]
import fs from 'node:fs';
import { Gun, WEAPONS } from '../src/gun.js';
const [steps = 120000, seed = 1] = process.argv.slice(2).map(Number);
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const rng = (a) => () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
// satu pemain tiruan: urutannya sama dengan main.js (plan, gerak, settle, trigger)
function player(R, onShot) {
  const g = new Gun({ shoot: (w) => onShot && onShot(g, w), dry() {}, reload() {}, changed() {} }, R);
  g.endless = false; g.own.fill(true); g.res.fill(40);
  const c = { w: false, crouch: false, quiet: false, fire: false, edge: false, auto: false, air: 0, healing: 0, alive: true };
  g.tick = (dt) => {
    g.plan({ run: c.w && !c.crouch && !c.quiet, fire: c.fire, alive: c.alive });
    g.v = c.w ? g.pace(c.crouch, c.quiet) : 0;
    c.air = Math.max(0, c.air - dt); c.healing = Math.max(0, c.healing - dt);
    g.settle(dt, { live: c.alive && !c.healing, healing: c.healing > 0, air: c.air > 0, aim: c.alive });
    g.trigger(dt, { live: c.alive && !c.healing, fire: c.fire, edge: c.edge, auto: c.auto, crouch: c.crouch ? 1 : 0, move: Math.min(1, g.v / 4.3), zoom: 2 });
    c.edge = false;
  };
  g.press = () => { c.fire = true; c.edge = true; };
  return { g, c };
}

for (const fps of [20, 30, 60, 144, 240]) {
  const R = rng(seed * 1000 + fps), bad = {}, seen = new Set(); let shots = 0, punches = 0, lastShot = -9, t = 0, lastW = -1;
  const no = (why, x) => { (bad[why] = bad[why] || { n: 0, x }).n++; };
  const { g, c } = player(R, (q, w) => {
    shots++; if (w.melee) punches++; // tinju tidak memakai peluru
    if (q.sprinting || q.runP > 0) no('menembak sambil lari', q.runP);
    if (q.reloading || q.relP > 0) no('menembak sambil isi ulang', q.relP);
    if (q.swT > 0) no('menembak sambil ganti senjata', q.swT);
    if (q.healing) no('menembak sambil memakai medkit', 1);
    if (q.lookP > 0) no('menembak sambil melihat senjata', q.lookP);
    if (q.v > 4.3 + 1e-9) no('terlalu cepat saat menembak', q.v);
    if (lastW === q.cur && t - lastShot < w.interval - 0.031 - 1 / fps) no('lebih cepat dari laju senjata', [w.id, t - lastShot]);
    lastShot = t; lastW = q.cur;
  });
  let total = 0; const sum = () => g.ammo.reduce((a, b) => a + b, 0) + g.res.reduce((a, b) => a + b, 0); total = sum();
  for (let i = 0; i < steps; i++) {
    const dt = (1 / fps) * (0.7 + R() * 0.6); t += dt;
    if (R() < 9 / fps) {
      const k = R();
      if (k < 0.14) c.w = !c.w; else if (k < 0.18) c.crouch = !c.crouch; else if (k < 0.21) c.quiet = !c.quiet;
      else if (k < 0.42) { if (c.fire) c.fire = false; else g.press(); } else if (k < 0.45) c.auto = !c.auto;
      else if (k < 0.57) g.holdAim(!g.hold); else if (k < 0.61) g.toggleAim(); else if (k < 0.74) g.startReload();
      else if (k < 0.84) { const n = (R() * WEAPONS.length) | 0; g.select(n); } else if (k < 0.92) c.air = 0.73; else if (k < 0.95) g.inspect();
      else if (k < 0.975) { c.healing = c.healing ? 0 : 2.6; if (c.healing) { g.stop(); g.healing = true; } } else { c.alive = !c.alive; if (!c.alive) g.stop(); }
    }
    const a0 = g.adsT, s0 = shots, p0 = punches, before = sum();
    g.tick(dt);
    if (sum() !== before - (shots - s0) + punches - p0) no('peluru muncul atau hilang', [before, sum(), shots - s0]);
    if (g.reloading && (g.ads || g.adsT > a0)) no('membidik sambil isi ulang', g.adsT);
    if (g.sprinting && (g.ads || g.reloading || g.healing)) no('lari sambil membidik, isi ulang, atau medkit', 1);
    for (const k of ['rp', 'ry', 'tp', 'ty', 'bloom', 'cd', 'adsT', 'runP', 'relP']) if (!Number.isFinite(g[k])) no('angka rusak', k);
    if (g.rp > 0.16 || g.rp < -1e-6 || Math.abs(g.ry) > 0.071) no('recoil di luar batas', [g.rp, g.ry]);
    g.ammo.forEach((n, w) => { if (n < 0 || n > WEAPONS[w].mag || g.res[w] < 0) no('amunisi di luar batas', [w, n, g.res[w]]); });
    if (g.w.melee && (g.ads || g.reloading)) no('tinju membidik atau isi ulang', 1);
    if (sum() < 120) { g.res.fill(40); }
    seen.add([g.sprinting, g.ads, g.reloading, g.switching, g.healing, c.air > 0, c.fire, g.cycleT >= 0, g.cur].map(Number).join(''));
  }
  check(`${fps} fps: ${steps} langkah, ${seen.size} kombinasi keadaan, ${shots} tembakan`, !Object.keys(bad).length && shots > steps / fps / 20, bad);
  // semua dilepas: senjata apa pun harus bisa menembak lagi
  Object.assign(c, { w: false, fire: false, auto: false, healing: 0, alive: true, crouch: false }); g.holdAim(false); g.res.fill(40);
  for (let i = 0; i < 4 * fps; i++) g.tick(1 / fps);
  const n0 = shots; g.press(); for (let i = 0; i < fps; i++) g.tick(1 / fps);
  check(`${fps} fps: tidak ada keadaan macet`, shots > n0);
}

// respons: klik saat lari jadi tembakan dalam waktu singkat, dan klik pendek tidak hilang
for (const i of WEAPONS.keys()) {
  let at = -1, t = 0; const { g, c } = player(Math.random, () => { at = t; });
  g.cur = i; c.w = true; for (let k = 0; k < 60; k++) g.tick(1 / 60);
  g.press(); g.tick(1 / 60); c.fire = false;
  for (let k = 0; k < 40 && at < 0; k++) { t += 1 / 60; g.tick(1 / 60); }
  check(`${WEAPONS[i].name}: klik pendek saat lari tetap jadi tembakan`, at >= 0 && at <= 0.15, +at.toFixed(3));
}
// menarik mouse melawan recoil: setelah berhenti bidikan kembali ke titik semula, tidak turun melewatinya
{
  const { g, c } = player(rng(3)); g.cur = 1; let pitch = 0;
  g.press(); for (let k = 0; k < 90; k++) { g.tick(1 / 60); pitch += g.counter(-Math.max(0, pitch + g.rp), 0); }
  c.fire = false; for (let k = 0; k < 120; k++) g.tick(1 / 60);
  check('recoil yang sudah dilawan tidak menarik bidikan ke bawah', Math.abs(pitch + g.rp) < 0.004, +(pitch + g.rp).toFixed(5));
}
// diam lebih akurat daripada jalan, jalan lebih akurat daripada lompat; membidik selalu membantu
for (const i of WEAPONS.keys()) {
  if (WEAPONS[i].melee) continue;
  const { g } = player(Math.random); g.cur = i; const still = g.spread(0, 0), walk = g.spread(0.7, 0), low = g.spread(0, 1);
  g.airP = 1; const air = g.spread(0.7, 0); g.adsT = 1; const airAim = g.spread(0.7, 0); g.airP = 0; const aim = g.spread(0, 0);
  check(`${WEAPONS[i].name}: sebaran bidik <= jongkok < diam < jalan < lompat`, aim <= low + 1e-9 && low < still && still < walk && walk < air && airAim < air, [aim, low, still, walk, air].map((v) => +v.toFixed(4)));
}
// server mabar memakai angka senjata yang sama; kalau beda, tembakan atau isi ulang ditolak di tengah permainan
{
  const go = fs.readFileSync(new URL('../../../../go/internal/mabar/rules.go', import.meta.url), 'utf8');
  for (const w of WEAPONS) {
    const v = new RegExp(`\\n\\t${w.id}:\\s+\\{([^}]+)\\}`).exec(go)[1].split(',').map(Number);
    const server = { pellets: v[5], mag: v[6], interval: v[13], reload: v[14], cone: v[15], pen: v[16] }, widest = w.base + w.bloomMax + w.moveSp + w.airSp;
    check(`${w.name}: angkanya sama dengan server`, ['pellets', 'mag', 'interval', 'reload', 'pen'].every((k) => server[k] === w[k]) && (w.pellets === 1 || widest <= server.cone * 1.6), { ...server, widest: +widest.toFixed(3) });
  }
}
process.exit(fail ? 1 : 0);
