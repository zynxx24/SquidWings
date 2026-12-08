// Uji dunia di game sungguhan, main sendiri: terjun tanpa senjata, memungut, tinju, pintu, tangga sampai atap, kabar tembakan
// jauh, peta baru tiap main, dan memori GPU yang tidak bertambah. Pakai: node tests/world_test.mjs <file html> [folder gambar]
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';
const [file, shots] = process.argv.slice(2);
if (shots) fs.mkdirSync(shots, { recursive: true });
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, protocolTimeout: 600000,
  args: ['--no-sandbox', '--enable-gpu', '--use-gl=angle', '--use-angle=gl-egl', '--ignore-gpu-blocklist', '--mute-audio'] });
const page = await browser.newPage();
await page.setViewport({ width: 960, height: 540 });
const errs = []; page.on('pageerror', (e) => errs.push(e.message)); page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });
await page.evaluateOnNewDocument(() => {
  localStorage.setItem('riso.settings', JSON.stringify({ v: 99, snd: false, gyro: 'off', online: false }));
  let q = []; const real = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (f) => (window.__hand ? q.push(f) : real((t) => { if (window.__hand) q.push(f); else f(t); }));
  window.__tick = () => { window.__now = (window.__now || performance.now()) + 1000 / 60; const l = q; q = []; l.forEach((f) => f(window.__now)); };
});
await page.goto('file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await new Promise((r) => setTimeout(r, 1200));
let fail = 0;
const check = (name, ok, info) => { process.stdout.write((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '') + '\n'); if (!ok) fail++; };
const ev = (fn, ...a) => page.evaluate(fn, ...a), pic = (n) => (shots ? page.screenshot({ path: `${shots}/${n}.png` }) : 0);
await ev(() => {
  const r = window.__riso, P = r.P, T = (window.__T = {}); window.__hand = true;
  T.run = (n, each) => { for (let i = 0; i < n; i++) { if (r.battle) r.battle.pl.hp = 100; window.__tick(); if (each && each(i)) return true; } return false; };
  T.key = (c, on) => window.dispatchEvent(new KeyboardEvent(on ? 'keydown' : 'keyup', { code: c }));
  T.calm = () => r.battle.sim.bots.forEach((b) => { b.alive = false; b.deathT = -1e9; });
  T.land = (x, z) => { const B = r.battle; B.plane.t = B.plane.len * 0.4; B.jump(P); P.x = x; P.z = z; P.h = 3; P.vx = P.vz = 0; T.run(400, () => B.phase === 'play'); };
  T.face = (x, z) => { P.yaw = Math.atan2(-(x - P.x), -(z - P.z)); };
  // berjalan ke titik-titik dengan tombol W seperti pemain; false kalau macet
  T.walk = (pts, each) => { T.key('KeyW', true); let ok = true; for (const p of pts) { ok = T.run(420, () => { T.face(p.x, p.z); if (each) each(); return Math.hypot(p.x - P.x, p.z - P.z) < 0.35; }); if (!ok) break; } T.key('KeyW', false); T.run(12); return ok; };
});

await new Promise((r) => setTimeout(r, 200)); // frame yang masih antre di browser pindah ke jam tes dulu

// ---------- terjun
let s = await ev(() => {
  const r = window.__riso, T = window.__T; r.startBattle('br'); T.run(5); const B = r.battle, fist = B.sim.bots.filter((b) => b.wid === 'fist').length;
  const q = B.arena.buildings[5].door; T.land(q.ox + q.nx * 4, q.oz + q.nz * 4); T.calm(); T.run(60);
  return { phase: B.phase, pegang: r.gun.w.id, punya: r.own.filter(Boolean).length, barang: B.items.filter((i) => i.alive).length, rumah: B.arena.buildings.length, botTanganKosong: fist, bot: B.sim.bots.length };
});
check('mendarat dengan tangan kosong, bot juga', s.phase === 'play' && s.pegang === 'fist' && s.punya === 1 && s.botTanganKosong === s.bot, s);
await pic('mendarat');
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, it = B.items.find((i) => i.alive && i.type === 'smg' && i.y < 0.2); r.P.x = it.x; r.P.z = it.z; r.P.h = r.P.ey = it.y; T.run(90);
  return { own: r.own[4], cur: r.gun.w.id, ammo: r.ammo[4], alive: it.alive && it.type === 'smg' };
});
check('memungut SMG: langsung dipegang dan terisi', s.own && s.cur === 'smg' && s.ammo === 32 && !s.alive, s);
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, it = B.items.find((i) => i.alive && i.y > 3 && i.type !== 'ammo'); r.P.x = it.x; r.P.z = it.z; r.P.h = r.P.ey = it.y - 3.2; T.run(30);
  return it.alive;
});
check('barang di lantai atas tidak terambil dari bawahnya', s === true);

// ---------- tinju
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, P = r.P, b = B.sim.bots[0], out = {};
  let x = 0, z = 0; for (let i = 0; i < 4000 && B.arena.blockedAt(x, z, 6, 0, 3); i++) { x = Math.cos(i) * i * 0.1; z = Math.sin(i) * i * 0.1; }
  r.select(7); P.x = x; P.z = z; P.h = P.ey = 0; P.pitch = 0; P.yaw = 0; T.run(60);
  for (const d of [1.5, 3.5]) {
    Object.assign(b, { alive: true, hp: 100, maxHp: 100, x: P.x, z: P.z - d, y: 0, air: 0 }); b.vest.lv = b.helm.lv = 0;
    const think = B.sim.update; B.sim.update = () => {}; T.run(2); const h0 = b.hp; r.shoot(); T.run(3); B.sim.update = think; out[d] = h0 - b.hp; T.run(40, () => { b.alive = false; return false; });
  }
  out.ammo = r.ammo[7]; return out;
});
check('tinju kena di 1,5 m, tidak sampai 3,5 m', s['1.5'] > 10 && s['3.5'] === 0, s);

// ---------- pintu
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, P = r.P, a = B.arena, q = a.doors.find((d) => a.buildings[d.b].nf === 2), out = {};
  P.x = q.ox + q.nx * 1.5; P.z = q.oz + q.nz * 1.5; P.h = P.ey = 0; P.pitch = 0; T.run(20);
  out.tertutup = q.open; out.masuk = T.walk([{ x: q.x, z: q.z }, { x: q.ix, z: q.iz }, { x: q.x - q.nx * 2, z: q.z - q.nz * 2 }]); out.terbuka = q.open; out.ayun = +B.doorView.ang[q.id].toFixed(2);
  out.detikTutup = 0; T.run(600, () => { out.detikTutup += 1 / 60; return q.open === 0; }); out.detikTutup = +out.detikTutup.toFixed(1); T.run(60); out.ayunTutup = +B.doorView.ang[q.id].toFixed(2); window.__q = q.id;
  return out;
});
check('pintu terbuka saat didorong, lalu menutup sendiri', s.tertutup === 0 && s.masuk && s.terbuka !== 0 && Math.abs(s.ayun) > 1 && s.detikTutup > 2 && s.detikTutup < 6 && s.ayunTutup === 0, s);
s = await ev(() => {
  const r = window.__riso, B = r.battle, a = B.arena, q = a.doors[window.__q]; // bidik dari luar ke dalam lewat pintu tertutup dan terbuka
  const los = () => a.los(q.x + q.nx * 3, 1.4, q.z + q.nz * 3, q.x - q.nx * 1.2, 1.4, q.z - q.nz * 1.2);
  const shut = los(); a.setDoor(q.id, 1); const open = los(); a.setDoor(q.id, 0); return { shut, open };
});
check('pintu tertutup menahan peluru dan pandangan', s.shut === false && s.open === true, s);

// ---------- tangga sampai atap, di semua bentuk bangunan
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, P = r.P, a = B.arena, out = [], seen = new Set();
  a.buildings.forEach((b, i) => {
    const k = b.nf + (b.flat ? 'G' : 'R') + (b.ux ? 'x' : 'z') + (b.su0 > 0) + (b.sv0 > 0); if (b.nf < 2 || seen.has(k)) return; seen.add(k);
    const to = b.nS, q = b.door; P.x = q.ox + q.nx; P.z = q.oz + q.nz; P.h = P.ey = 0; P.vx = P.vz = P.vy = 0; P.air = false; T.run(5);
    let inside = 0; const ok = T.walk(a.route(-1, 0, P.x, P.z, i, to), () => { if (a.blockedAt(P.x, P.z, 0.2, P.h + 0.5, P.h + 1.5)) inside++; });
    if (!ok || Math.abs(P.h - to * 3.2) > 0.1 || inside) out.push({ i, k, ok, h: +P.h.toFixed(2), mau: to * 3.2, inside });
  });
  return { bentuk: seen.size, macet: out };
});
check('pemain naik tangga sampai lantai teratas atau atap', s.bentuk > 10 && s.macet.length === 0, s);
await pic('atap');

// ---------- kabar tembakan jauh
s = await ev(() => {
  const r = window.__riso, T = window.__T, B = r.battle, b = B.sim.bots[1], f = document.getElementById('farshot'), P = r.P, out = {}; b.ally = false; b.wid = 'dmr';
  for (const d of [60, 109, 111, 200]) { T.run(200); f.children[1].textContent = ''; b.x = P.x; b.z = P.z - d; B.onBotShot(b, b.x, 1.5, b.z, b.x, 1, b.z + 5, 0, 0); out[d] = f.children[1].textContent + ' ' + f.children[2].textContent; }
  return out;
});
check('kabar muncul dari 110 m ke atas, dengan arah dan senjata', s[60].trim() === s[109].trim() && s[111].startsWith('111 M UTARA') && s[200].startsWith('200 M') && !s[109].startsWith('1'), s);
await pic('kabar');

// ---------- peta baru tiap main, GPU tidak menumpuk, tingkat bot tetap
s = await ev(() => {
  const r = window.__riso, T = window.__T, seeds = [], mem = [], ms = [], diffs = new Set(); r.settings.diff = 2;
  for (let i = 0; i < 7; i++) { const t = performance.now(); r.startBattle(i % 2 ? 'dm' : 'br'); ms.push(Math.round(performance.now() - t)); T.run(4); seeds.push(r.battle.seed); mem.push([r.renderer.info.memory.geometries, r.renderer.info.memory.textures]); diffs.add(JSON.stringify(r.battle.solo.diff)); }
  return { seeds: new Set(seeds).size, mem, ms, diff: diffs.size };
});
check('peta baru tiap main, memori GPU tetap', s.seeds === 7 && s.mem[6][1] <= s.mem[2][1] && Math.abs(s.mem[6][0] - s.mem[2][0]) < 60, s);
check('tingkat bot pilihan pemain terbawa ke peta baru', s.diff === 1);
check('peta siap dalam 2 detik', Math.max(...s.ms) < 2000, s.ms);
check('tanpa error halaman', errs.length === 0, errs.slice(0, 3));
await browser.close();
process.exit(fail ? 1 : 0);
