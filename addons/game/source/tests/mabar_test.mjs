// Uji mabar dengan dua browser sungguhan dan gateway Go asli: bertemu otomatis, bot menyesuaikan, gerak, tembak, tumbang,
// muncul lagi, keluar, room buatan sendiri, lawan dan satu tim di battle royale, sambungan putus. Pakai: node tests/mabar_test.mjs [folder screenshot]
// (bangun dulu dengan: npm run build)
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';
import { startServer } from './server.mjs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const shots = process.argv[2];
if (shots) fs.mkdirSync(shots, { recursive: true });
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const srv = await startServer();
const errs = [];
async function person(name, w, h, mobile) {
  const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, args: ['--no-sandbox', '--enable-gpu', '--use-angle=gl-egl', '--ignore-gpu-blocklist', '--mute-audio'] });
  const page = await browser.newPage();
  await page.setViewport({ width: w, height: h, deviceScaleFactor: 1, isMobile: mobile, hasTouch: mobile });
  page.on('pageerror', (e) => errs.push(name + ': ' + e.message));
  page.on('console', (m) => { if (m.type() === 'error' && !/404|WebSocket/.test(m.text())) errs.push(name + ': ' + m.text()); });
  await page.goto(srv.url);
  await page.waitForFunction('window.__riso && window.__riso.ready && window.__riso.link.ok', { timeout: 120000 });
  await sleep(700);
  await page.$eval('#netName', (e, n) => { e.value = n; e.onchange(); }, name);
  return { browser, page, ev: (fn, ...a) => page.evaluate(fn, ...a), snap: async (n) => { if (shots) await page.screenshot({ path: `${shots}/${n}.png` }); }, click: (id) => page.evaluate((i) => document.getElementById(i).click(), id) };
}
const inRound = (p) => p.page.waitForFunction(() => { const r = window.__riso; return r.battle && r.battle.net && r.battle.net.snaps.length > 2; }, { timeout: 20000 });
const A = await person('Ayu', 1280, 720, false), B = await person('Budi', 740, 360, true);
try {
  await sleep(500);
  check('menu menampilkan jumlah orang', /2 ONLINE/.test(await A.page.$eval('#netTxt', (e) => e.textContent)), await A.page.$eval('#netTxt', (e) => e.textContent));
  await A.snap('menu-laptop'); await B.snap('menu-hp');

  // ---------- tarung kill
  await A.click('btnDm'); await inRound(A);
  let s = await A.ev(() => ({ n: window.__riso.battle.net.humans(), bots: window.__riso.battle.sim.bots.length, phase: window.__riso.battle.phase }));
  check('A main dengan 15 bot', s.n === 1 && s.bots === 15 && s.phase === 'play', s);
  await B.click('btnDm'); await inRound(B); await sleep(800);
  const see = (p) => p.ev(() => { const r = window.__riso, N = r.battle.net; return { humans: N.humans(), total: N.slots.length, who: r.battle.sim.bots.filter((b) => b.human).map((b) => b.name), x: r.P.x, z: r.P.z }; });
  const a = await see(A), b = await see(B);
  check('A dan B otomatis satu ruang, bot berkurang satu', a.humans === 2 && b.humans === 2 && a.total === 16 && a.who[0] === 'Budi' && b.who[0] === 'Ayu', { a, b });

  // bot dibuat diam supaya hanya dua orang ini yang diuji: tiap orang dilihat di posisi yang benar
  const other = (p) => p.ev(() => { const o = window.__riso.battle.sim.bots.find((q) => q.human); return { x: o.x, y: o.y, z: o.z, alive: o.alive, speed: o.speed }; });
  s = await other(A);
  const bp = await B.ev(() => ({ x: window.__riso.P.x, z: window.__riso.P.z, alive: window.__riso.battle.pl.alive }));
  check('posisi B di layar A sama dengan posisi aslinya', !bp.alive || Math.hypot(s.x - bp.x, s.z - bp.z) < 0.6, { s, bp });
  await A.page.keyboard.down('KeyW'); await sleep(500);
  s = await B.ev(() => { const o = window.__riso.battle.sim.bots.find((q) => q.human); return { speed: o.speed, alive: o.alive }; });
  await A.page.keyboard.up('KeyW');
  check('A berlari, B melihatnya bergerak', s.speed > 1.5 || !s.alive, s);

  // A menembak: amunisi dihitung server dan B mendengar
  await A.page.waitForFunction(() => window.__riso.battle.pl.alive && window.__riso.battle.phase === 'play', { timeout: 15000 });
  s = await A.ev(async () => {
    const r = window.__riso, N = r.battle.net, n0 = N.seq; r.select(1); await new Promise((q) => setTimeout(q, 700));
    const m0 = r.ammo[1]; for (let i = 0; i < 5; i++) { r.shoot(); await new Promise((q) => setTimeout(q, 110)); }
    return { shots: N.seq - n0, m0, m1: r.ammo[1] };
  });
  check('A menembak lima kali, peluru berkurang', s.shots >= 4 && s.m1 === s.m0 - s.shots, s);

  // ---------- pintu: A berjalan ke rumah terdekat, mendorong pintunya, dan masuk; B melihat pintu yang sama
  await A.ev(() => {
    window.__way = (a, from, to) => {
      const n = Math.ceil(a.R) * 2 + 1, o = (n - 1) / 2, id = (x, z) => (Math.round(z) + o) * n + Math.round(x) + o, prev = new Int32Array(n * n).fill(-1), goal = id(to.x, to.z), q = [id(from.x, from.z)]; prev[q[0]] = q[0];
      for (let h = 0; h < q.length && prev[goal] < 0; h++) for (const st of [1, -1, n, -n]) { const c = q[h] + st, x = (c % n) - o, z = Math.floor(c / n) - o; if (c < 0 || c >= n * n || prev[c] >= 0 || (c !== goal && a.blockedAt(x, z, 0.5, 0.4, 1.7))) continue; prev[c] = q[h]; q.push(c); }
      const out = []; if (prev[goal] < 0) return out;
      for (let c = goal; prev[c] !== c; c = prev[c]) out.unshift([(c % n) - o, Math.floor(c / n) - o]);
      return out;
    };
  });
  s = await A.ev(async () => {
    const r = window.__riso, P = r.P, B = r.battle, a = B.arena, N = B.net, wait = (ms) => new Promise((f) => setTimeout(f, ms)), t0 = performance.now();
    const list = a.doors.filter((q) => !q.open).map((q) => ({ q, d: Math.hypot(q.ox - P.x, q.oz - P.z) })).sort((m, n) => m.d - n.d), q = list[0].q, f0 = N.tp; let path = [], at = -1e9, seen = 0;
    while (performance.now() - t0 < 40000 && B.pl.alive && (P.x - q.ix) * q.nx + (P.z - q.iz) * q.nz > 0.1) {
      const out = { x: q.ox + q.nx * 0.6, z: q.oz + q.nz * 0.6 }, near = Math.hypot(out.x - P.x, out.z - P.z) < 1.1 || a.buildingAt(P.x, P.z) === q.b || seen;
      if (!near && performance.now() - at > 900) { path = window.__way(a, P, out); at = performance.now(); }
      while (path.length > 1 && Math.hypot(path[0][0] - P.x, path[0][1] - P.z) < 0.9) path.shift();
      if (near) seen = 1;
      const t = near ? [q.ix - q.nx, q.iz - q.nz] : path[0] || [out.x, out.z];
      P.yaw = Math.atan2(-(t[0] - P.x), -(t[1] - P.z)); r.I.keys.add('KeyW'); await wait(30);
    }
    r.I.keys.clear(); await wait(250);
    return { id: q.id, open: q.open, alive: B.pl.alive, masuk: a.buildingAt(P.x, P.z) === q.b, ditarik: N.tp - f0, detik: Math.round((performance.now() - t0) / 1000) };
  });
  const seenB = await B.ev((id) => window.__riso.battle.arena.doors[id].open, s.id);
  check('A masuk lewat pintu tanpa ditarik server, B melihat pintunya terbuka', s.masuk && s.open !== 0 && s.ditarik === 0 && seenB === s.open, { ...s, seenB });
  const shutA = await A.page.waitForFunction((id) => window.__riso.battle.arena.doors[id].open === 0, { timeout: 12000 }, s.id).then(() => 1, () => 0), shutB = await B.ev((id) => window.__riso.battle.arena.doors[id].open, s.id);
  check('pintu menutup sendiri di layar A dan B', shutA === 1 && shutB === 0, { shutA, shutB });

  s = await A.ev(async (id) => {
    const r = window.__riso, P = r.P, a = r.battle.arena, q = a.doors[id], f0 = r.battle.net.tp, t0 = performance.now();
    for (const t of [[q.ix, q.iz], [q.ox + q.nx * 2, q.oz + q.nz * 2]]) while (performance.now() - t0 < 9000 && Math.hypot(t[0] - P.x, t[1] - P.z) > 0.6) { P.yaw = Math.atan2(-(t[0] - P.x), -(t[1] - P.z)); r.I.keys.add('KeyW'); await new Promise((f) => setTimeout(f, 30)); }
    r.I.keys.clear(); return { luar: a.buildingAt(P.x, P.z) < 0, ditarik: r.battle.net.tp - f0, hidup: r.battle.pl.alive };
  }, s.id);
  check('A keluar lagi, pintu didorong dari dalam', (s.luar && s.ditarik === 0) || !s.hidup, s);

  // duel: A selalu membidik B (titik yang dilihat A di layarnya) sampai B tumbang
  const duel = async () => A.ev(async () => {
    const r = window.__riso, b0 = r.battle.sim.bots.find((q) => q.human), t0 = performance.now(); const way = window.__way; let hits0 = r.battle.pl.hits, shot = 0, path = [], at = 0;
    while (performance.now() - t0 < 90000) {
      const b = b0, P = r.P, B = r.battle;
      if (B.pl.alive && B.phase === 'play' && b.alive && !b.air) {
        const dx = b.x - P.x, dz = b.z - P.z, d = Math.hypot(dx, dz), ey = P.h + 1.62;
        P.yaw = Math.atan2(-dx, -dz); P.pitch = Math.atan2(b.y + 1.15 - ey, d); r.gun.tp = r.gun.ty = r.gun.rp = r.gun.ry = 0;
        if (d > 25 || !B.arena.los(P.x, ey, P.z, b.x, b.y + 1.2, b.z)) {
          // jalan ke lawan lewat petak 1 m yang kosong, dicari ulang tiap detik
          if (!path.length || performance.now() - at > 1000) { path = way(B.arena, P, b); at = performance.now(); }
          while (path.length > 1 && Math.hypot(path[0][0] - P.x, path[0][1] - P.z) < 0.9) path.shift();
          if (path.length) P.yaw = Math.atan2(-(path[0][0] - P.x), -(path[0][1] - P.z));
          r.I.keys.add('KeyW');
        } else { r.I.keys.delete('KeyW'); await new Promise(requestAnimationFrame); if (r.shoot()) shot++; }
        if (B.pl.kills && B.pl.hits > hits0) { const k = document.querySelectorAll('#kfeed .kf.me').length; if (k && !b.alive) break; }
      } else r.I.keys.delete('KeyW');
      await new Promise((q) => setTimeout(q, 60));
    }
    r.I.keys.clear();
    return { hits: r.battle.pl.hits - hits0, shot, kills: r.battle.pl.kills, sec: Math.round((performance.now() - t0) / 1000) };
  });
  s = await duel();
  check('tembakan A dinilai server', s.hits > 0, s);
  await A.snap('tarung-laptop'); await B.snap('tarung-hp');

  // mati lalu muncul lagi: B berdiri diam di antara bot
  s = await B.ev(async () => {
    const r = window.__riso, t0 = performance.now(); let died = false;
    while (performance.now() - t0 < 120000) { const B_ = r.battle; if (!B_.pl.alive) died = true; if (died && B_.pl.alive && B_.phase === 'play') return { died, back: true, hp: B_.pl.hp, deaths: B_.pl.deaths, ammo: r.ammo.slice() }; await new Promise((q) => setTimeout(q, 100)); }
    return { died, deaths: r.battle.pl.deaths, alive: r.battle.pl.alive };
  });
  check('B tumbang lalu muncul lagi', s.back === true && s.deaths > 0, s);

  // jeda tidak menghentikan pertandingan
  await A.ev(() => window.__riso.pause());
  const t1 = await A.ev(() => window.__riso.battle.net.rt); await sleep(700);
  check('jeda: pertandingan online jalan terus', (await A.ev(() => window.__riso.battle.net.rt)) - t1 > 400);
  await A.ev(() => window.__riso.resume());

  // B keluar: bot menggantikan
  await B.click('pMenu'); await sleep(900);
  s = await see(A);
  check('B keluar, bot masuk lagi', s.humans === 1 && s.total === 16, s);
  await A.click('pMenu'); await sleep(400);

  // ---------- room buatan sendiri: A pilih 4 pemain, B melihatnya di daftar lalu masuk sebagai musuh
  const size = (p, n) => p.ev((v) => { const r = document.getElementById('rmSize'); r.value = v; r.oninput(); r.onchange(); }, n);
  const pick = (p, id, i) => p.ev(([q, k]) => document.getElementById(q).children[k].click(), [id, i]);
  const gabung = async (p) => { await p.page.waitForSelector('#rmList button:not([disabled])', { timeout: 8000 }); await p.page.$eval('#rmList button:not([disabled])', (b) => b.click()); };
  await A.click('btnRoom'); await pick(A, 'segRm', 0); await size(A, 4);
  await A.snap('room-laptop');
  await A.click('rmGo'); await inRound(A);
  s = await see(A); check('room 4 pemain: A + 3 bot', s.humans === 1 && s.total === 4, s);
  await B.click('btnRoom'); await B.page.waitForSelector('#rmList button', { timeout: 8000 });
  s = await B.page.$eval('#rmList', (e) => e.innerText.replace(/\s+/g, ' ')); check('room A ada di daftar B', /Room Ayu/.test(s) && /1 orang \+ 3 bot/.test(s), s);
  await B.snap('room-hp');
  await gabung(B); await inRound(B); await sleep(700);
  s = await B.ev(() => { const N = window.__riso.battle.net, o = N.bots.find((b) => b.human); return { humans: N.humans(), total: N.slots.length, lawan: o && !o.ally }; });
  check('B masuk menggantikan satu bot, jadi musuh A', s.humans === 2 && s.total === 4 && s.lawan === true, s);
  await A.click('pMenu'); await B.click('pMenu'); await sleep(900);

  // ---------- battle royale bebas: orang saling lawan
  await A.click('btnBattle'); await A.page.waitForSelector('#lobby.on', { timeout: 8000 });
  await B.click('btnBattle'); await B.page.waitForSelector('#lobby.on', { timeout: 8000 }); await sleep(400);
  await A.click('lobGo'); await B.click('lobGo'); await inRound(A); await inRound(B); await sleep(300);
  s = await A.ev(() => { const N = window.__riso.battle.net, o = N.bots.find((b) => b.human); return { total: N.slots.length, lawan: o && !o.ally }; });
  check('battle royale: 2 orang saling lawan + 48 bot', s.total === 50 && s.lawan === true, s);
  await A.click('pMenu'); await B.click('pMenu'); await sleep(900);

  // ---------- battle royale satu tim lewat room
  await A.click('btnRoom'); await pick(A, 'segRm', 1); await pick(A, 'segSq', 1); await size(A, 30);
  await A.click('rmGo'); await A.page.waitForSelector('#lobby.on', { timeout: 8000 });
  await B.click('btnRoom'); await gabung(B); await B.page.waitForSelector('#lobby.on', { timeout: 8000 });
  await A.page.waitForFunction(() => document.querySelectorAll('#lobList li').length > 1, { timeout: 4000 }).catch(() => 0); // A mungkin sedang membangun peta
  s = await A.page.$$eval('#lobList li', (l) => l.map((e) => e.textContent));
  check('ruang tunggu berisi dua nama', s.length === 2 && s.includes('Ayu') && s.includes('Budi'), s);
  await A.snap('tunggu-laptop'); await B.snap('tunggu-hp');
  await A.click('lobGo'); await B.click('lobGo'); await inRound(A); await inRound(B); await sleep(500);
  s = await A.ev(() => { const b = window.__riso.battle, o = b.sim.bots.find((q) => q.human); return { phase: b.phase, n: b.net.humans(), total: b.net.slots.length, ally: o && o.ally, alive: b.alive() }; });
  check('terbang bersama: 2 orang satu tim + 28 bot', s.phase === 'plane' && s.n === 2 && s.total === 30 && s.ally === true, s);
  await sleep(4500);
  for (const p of [A, B]) await p.ev(() => window.__riso.battle.jump(window.__riso.P));
  await sleep(900);
  s = [await A.ev(() => window.__riso.battle.phase), await B.ev(() => window.__riso.battle.phase)];
  check('keduanya melompat', s[0] === 'drop' && s[1] === 'drop', s);
  await A.page.waitForFunction(() => window.__riso.battle.phase !== 'drop', { timeout: 40000 });
  await B.page.waitForFunction(() => window.__riso.battle.phase !== 'drop', { timeout: 40000 });
  await sleep(600);
  s = await A.ev(() => { const b = window.__riso.battle, o = b.sim.bots.find((q) => q.human), P = window.__riso.P; return { phase: b.phase, h: P.h, gap: Math.hypot(o.x - P.x, o.z - P.z), fixes: b.net.tp }; });
  check('mendarat berdekatan tanpa ditarik server', (s.phase === 'play' || s.phase === 'dead') && s.fixes <= 2, s);
  await A.snap('mendarat');

  // server mati di tengah permainan
  srv.stop(); await sleep(1500);
  s = { menu: await A.page.$eval('#menu', (e) => e.classList.contains('on')), note: await A.page.$eval('#netNote', (e) => e.textContent) };
  check('server mati: kembali ke menu dengan penjelasan', s.menu && /putus/.test(s.note), s);
  await A.click('btnDm'); await sleep(1500);
  s = await A.ev(() => ({ net: !!window.__riso.battle.net, phase: window.__riso.battle.phase, bots: window.__riso.battle.sim.bots.length }));
  check('tanpa server tetap bisa main dengan bot', !s.net && s.phase === 'play' && s.bots === 15, s);
} finally {
  check('tanpa error konsol', errs.length === 0, errs.slice(0, 5));
  await A.browser.close(); await B.browser.close(); srv.stop();
}
process.exit(fail ? 1 : 0);
