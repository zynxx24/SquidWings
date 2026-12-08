// Uji kombinasi gerak di game sungguhan: lari, lompat, jongkok, bidik, tembak, isi ulang, ganti senjata, medkit, dan kamera
// ditekan bersamaan, pertama yang sudah pernah bermasalah, lalu ribuan kombinasi acak. Tiap frame diperiksa: laras searah
// peluru, tidak membidik sambil isi ulang, tidak lari sambil menembak, dan seterusnya.
// Pakai: node tests/combo_test.mjs <file html> [jumlah frame acak] [benih]
import puppeteer from 'puppeteer-core';
const [file, frames = 24000, seed = 7] = process.argv.slice(2);
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, protocolTimeout: 900000,
  args: ['--no-sandbox', '--enable-gpu', '--use-angle=gl-egl', '--ignore-gpu-blocklist', '--mute-audio'] });
const page = await browser.newPage();
await page.setViewport({ width: 640, height: 360, deviceScaleFactor: 1 });
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
// jam game dipegang tes: satu panggilan = satu frame 1/60 detik, jadi hasilnya tidak bergantung pada cepatnya komputer
await page.evaluateOnNewDocument(() => {
  let q = []; const real = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (f) => (window.__hand ? q.push(f) : real((t) => { if (window.__hand) q.push(f); else f(t); }));
  window.__tick = () => { window.__now = (window.__now || performance.now()) + 1000 / 60; const l = q; q = []; l.forEach((f) => f(window.__now)); };
});
await page.goto(/^https?:/.test(file) ? file : 'file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await new Promise((r) => setTimeout(r, 1500));
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };

await page.evaluate(() => {
  const r = window.__riso, vm = r.vm, T = (window.__T = { S: null, shots: [], log: [] });
  r.settings.online = false; r.link.close(); r.settings.assist = 0; r.settings.auto = 0; r.settings.fps = 'max'; r.settings.diff = 0; r.settings.snd = false;
  const up = vm.update.bind(vm), fi = vm.fire.bind(vm);
  vm.update = (dt, S) => { T.S = { ...S }; up(dt, S); };
  // sudut laras terhadap arah pandang tepat saat peluru keluar (pose yang sedang tampil di layar)
  vm.fire = (a) => { const e = vm.defs[vm.cur].group.matrix.elements; T.shots.push({ off: Math.acos(Math.min(1, e[10] / Math.hypot(e[8], e[9], e[10]))), S: T.S, hidden: !vm.root.visible }); fi(a); };
  T.run = (n, each) => { for (let i = 0; i < n; i++) { window.__tick(); const b = r.battle; b.pl.hp = 100; if (each) each(i); } };
  T.fresh = () => { r.I.keys.clear(); r.I.fire = false; r.I.onAimHold(false); r.startBattle('dm'); r.I.reset(); r.battle.sim.bots.forEach((b) => { b.alive = false; b.deathT = -1e9; }); r.settings.view = 'fps'; r.own.fill(true); r.res.fill(99); const p = r.battle.arena; r.P.x = 0; r.P.z = 0; for (let i = 0; i < 400 && p.blockedAt(r.P.x, r.P.z, 5, 0, 3); i++) { r.P.x = Math.cos(i) * i * 0.18; r.P.z = Math.sin(i) * i * 0.18; } r.P.yaw = 0; T.run(50); T.shots.length = 0; };
  T.key = (c, on) => window.dispatchEvent(new KeyboardEvent(on ? 'keydown' : 'keyup', { code: c }));
  T.fire = (on) => { if (on) { r.I.fire = true; r.I.fireEdge++; } else r.I.fire = false; };
  T.speed = () => Math.hypot(r.P.vx, r.P.vz);
  T.pitch = () => r.camera.rotation.x;
  window.__hand = true;
});
await new Promise((r) => setTimeout(r, 200));
const ev = (fn, ...a) => page.evaluate(fn, ...a);
let s;
const MAG = [12, 30, 6, 5, 32, 6, 12];

// ---------- yang dilaporkan
s = await ev(() => { const T = window.__T; T.fresh(); T.key('KeyW', true); T.run(40); const run = T.speed(); T.key('Space', true); T.key('Space', false); T.run(6); T.fire(true); T.run(40); const r = { lari: run, shots: T.shots.length, offMax: Math.max(0, ...T.shots.map((x) => x.off)), air: window.__riso.P.air }; T.fire(false); T.key('KeyW', false); return r; });
check('lari + lompat + tembak: laras searah peluru', s.shots > 2 && s.offMax < 0.22, s);
s = await ev(() => { const T = window.__T; T.fresh(); T.key('KeyW', true); T.run(40); const run = T.speed(); T.fire(true); let off = 0, sprint = 0; T.run(50, (i) => { if (i > 1 && T.S.sprint) sprint++; }); const sp = T.speed(); off = Math.max(...T.shots.map((x) => x.off)); T.fire(false); T.run(60); const r = { lari: run, sambilTembak: sp, sesudah: T.speed(), off, sprint }; T.key('KeyW', false); return r; });
check('menembak sambil lari jadi lambat, lalu lari lagi', s.lari > 6 && s.sambilTembak < 3.6 && s.sesudah > 6 && s.sprint === 0 && s.off < 0.22, s);
s = await ev(() => { const T = window.__T, r = window.__riso; const out = []; for (const w of [0, 1, 2, 3, 4, 5, 6]) { T.fresh(); if (r.vm.cur !== w) r.select(w); T.run(40); T.fire(true); T.run(3); T.fire(false); T.run(90); r.I.onAimHold(true); T.run(30); const ads = T.S.ads; T.key('KeyR', true); T.key('KeyR', false); T.run(14); const reload = T.S.reload >= 0; let worst = 0; T.run(8, () => { if (T.S.reload >= 0) worst = Math.max(worst, T.S.ads); }); T.run(320); out.push({ w, ads, reload, bidikSaatIsi: worst, bidikLagi: T.S.ads, isi: r.ammo[w] }); r.I.onAimHold(false); } return out; });
check('isi ulang menurunkan bidikan, klik kanan yang ditahan membidik lagi sesudahnya', s.every((x) => x.ads === 1 && x.reload && x.bidikSaatIsi < 0.05 && x.bidikLagi === 1 && x.isi === MAG[x.w]), s);
s = await ev(() => { const T = window.__T, r = window.__riso; const out = []; for (const w of [1, 3, 5, 6]) { T.fresh(); if (r.vm.cur !== w) r.select(w); T.run(40); T.fire(true); T.run(3); T.fire(false); T.run(90); T.key('KeyR', true); T.key('KeyR', false); T.run(5); T.key('Space', true); T.key('Space', false); r.I.onAimHold(true); let both = 0, lens = 0; T.run(60, () => { if (T.S.reload >= 0 && T.S.ads > 0.05) both++; if (T.S.reload >= 0 && T.S.scoped) lens++; }); r.I.onAimHold(false); out.push({ w, both, lens }); } return out; });
check('lompat + bidik + isi ulang: tidak pernah bersamaan', s.every((x) => !x.both && !x.lens), s);
s = await ev(() => { const T = window.__T, r = window.__riso; const out = {}; for (const w of [0, 1, 2, 3, 4, 5, 6]) { T.fresh(); if (r.vm.cur !== w) r.select(w); T.run(60); const p0 = T.pitch(); let top = 0; const auto = w === 1 || w === 4; if (auto) T.fire(true); T.run(auto ? 62 : 20, (i) => { if (!auto && i === 0) { T.fire(true); T.fire(false); } top = Math.max(top, T.pitch() - p0); }); T.fire(false); const n = T.shots.length; T.run(90); out[w] = { tembakan: n, naikDerajat: +(top * 57.3).toFixed(2), sisa: +((T.pitch() - p0) * 57.3).toFixed(2) }; } return out; });
check('recoil: bidikan naik lalu kembali', s[0].naikDerajat > 0.7 && s[1].naikDerajat > 4 && s[2].naikDerajat > 2 && s[3].naikDerajat > 3 && s[4].naikDerajat > 2 && s[5].naikDerajat > 1.5 && s[6].naikDerajat > 1 && [0, 1, 2, 3, 4, 5, 6].every((w) => Math.abs(s[w].sisa) < 0.3), s);
s = await ev(() => { const T = window.__T, r = window.__riso; T.fresh(); r.I.onAimHold(true); T.run(40); T.key('Space', true); T.key('Space', false); let worst = 0; const d = r.vm.defs[1]; T.run(45, () => { const e = d.group.matrix.elements; worst = Math.max(worst, Math.abs(Math.atan2(e[13] + d.sight / 100, -e[14]))); }); r.I.onAimHold(false); return +(worst * 57.3).toFixed(2); });
check('lompat sambil bidik: pejera tetap di tengah layar', s < 2, s + ' derajat');

// ---------- kombinasi acak
s = await ev((N, seed0) => {
  const T = window.__T, r = window.__riso, P = r.P, I = r.I; T.fresh();
  let a = seed0 >>> 0; const R = () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const held = {}, bad = {}, seen = new Set(), last = []; let shots = 0, aim = false, adsWas = 0;
  const hold = ['KeyW', 'KeyA', 'KeyS', 'KeyD', 'ShiftLeft'], tap = ['Space', 'Space', 'KeyC', 'KeyR', 'KeyR', 'KeyH', 'KeyF', 'KeyY', 'KeyZ', 'KeyV', 'Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8'];
  const no = (why, x) => { (bad[why] = bad[why] || { n: 0, contoh: { x, tombol: last.slice(-6) } }).n++; };
  for (let f = 0; f < N; f++) {
    if (R() < 0.16) {
      const k = R();
      if (k < 0.34) { const c = hold[(R() * hold.length) | 0]; held[c] = !held[c]; T.key(c, held[c]); last.push(f + (held[c] ? '+' : '-') + c); }
      else if (k < 0.62) { const c = tap[(R() * tap.length) | 0]; T.key(c, true); T.key(c, false); last.push(f + ' ' + c); }
      else if (k < 0.82) { const on = !I.fire; T.fire(on); last.push(f + (on ? '+' : '-') + 'TEMBAK'); }
      else { aim = !aim; I.onAimHold(aim); last.push(f + (aim ? '+' : '-') + 'BIDIK'); }
      if (last.length > 40) last.splice(0, 20);
    }
    I.lookDX += (R() - 0.5) * 30; I.lookDY += (R() - 0.5) * 12;
    if (f % 900 === 0) { r.res.fill(99); r.own.fill(true); r.battle.pl.meds = 5; }
    r.battle.pl.hp = f % 300 < 150 ? 60 : 100;
    T.shots.length = 0;
    window.__tick();
    const S = T.S, tps = r.settings.view === 'tps';
    seen.add([S.sprint | 0, S.ads > 0 | 0, S.reload >= 0 | 0, S.cycle >= 0 | 0, P.air | 0, I.fire | 0, r.vm.phase ? 1 : 0, r.vm.cur].join(''));
    // x.S = keadaan satu frame sebelum peluru keluar
    for (const x of T.shots) { shots++; if (x.off > 0.3 && !tps && r.vm.cur !== 7) no('laras tidak searah peluru', +x.off.toFixed(2)); if ((x.S.run ?? +x.S.sprint) > 0.16) no('menembak sambil lari', x.S.run); if (x.S.reload >= 0 && x.S.reload < 0.96) no('menembak sambil isi ulang', 0); if (r.vm.phase) no('menembak sambil ganti senjata', 0); }
    if (S.reload >= 0 && S.ads > adsWas) no('membidik sambil isi ulang', +S.ads.toFixed(2));
    if (S.sprint && S.ads > adsWas) no('lari sambil membidik', +S.ads.toFixed(2));
    if (S.sprint && S.reload >= 0) no('lari sambil isi ulang', 0);
    if (T.shots.length && Math.hypot(P.vx, P.vz) > 6.6) no('terlalu cepat saat menembak', Math.hypot(P.vx, P.vz));
    for (const v of [P.x, P.z, P.h, P.yaw, P.pitch, P.vx, P.vz, P.vy, r.camera.rotation.x, r.camera.position.y, r.vm.defs[r.vm.cur].group.position.x]) if (!Number.isFinite(v)) no('angka rusak', String(v));
    for (let w = 0; w < 8; w++) if (r.ammo[w] < 0 || r.ammo[w] > [12, 30, 6, 5, 32, 6, 12, 1][w] || r.res[w] < 0) no('amunisi di luar batas', [w, r.ammo[w], r.res[w]]);
    if (Math.abs(r.camera.rotation.x) > 1.56) no('kamera terbalik', r.camera.rotation.x);
    adsWas = S.ads;
  }
  // lepas semuanya: harus kembali siap menembak
  for (const c of hold) T.key(c, false); T.fire(false); I.onAimHold(false); r.settings.view = 'fps'; r.res.fill(99); r.battle.pl.hp = 100;
  T.run(420); const S = T.S; T.shots.length = 0; T.fire(true); T.run(20); T.fire(false);
  return { bad, shots, kombinasi: seen.size, pulih: { tembak: T.shots.length, isi: S.reload, lari: !!S.sprint, off: T.shots[0] && +T.shots[0].off.toFixed(3) } };
}, +frames, +seed);
check(`${frames} frame acak (${s.kombinasi} keadaan berbeda, ${s.shots} tembakan): tidak ada aturan dilanggar`, Object.keys(s.bad).length === 0 && s.shots > frames / 400, s.bad);
check('setelah semua tombol dilepas senjata siap lagi', s.pulih.tembak > 0 && s.pulih.isi < 0 && !s.pulih.lari && s.pulih.off < 0.22, s.pulih);

// ---------- room tanpa server
s = await ev(() => { const r = window.__riso, $ = (i) => document.getElementById(i); $('pMenu').click(); $('btnRoom').click(); $('segRm').children[0].click(); $('rmSize').value = 5; $('rmSize').oninput(); const o = { mati: $('rmGo').disabled, info: $('rmInfo').textContent }; $('rmGo').click(); window.__T.run(5); return { ...o, main: r.G.state, orang: r.battle.sim.bots.length + 1 }; });
check('room tanpa server tetap jadi: 5 pemain, sisanya bot', !s.mati && s.main === 'playing' && s.orang === 5, s);
check('tanpa error halaman', errs.length === 0, errs.slice(0, 4));
await browser.close();
process.exit(fail ? 1 : 0);
