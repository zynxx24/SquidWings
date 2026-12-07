// Uji alur mode baru: battle royale peta besar (pesawat, lompat, rompi/helm, paket suplai) dan tarung kill
// (leaderboard, tumbang lalu muncul lagi, target kill, layar akhir). Pakai: node tests/modes_test.mjs <file html> [folder screenshot]
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const [file, shots] = process.argv.slice(2);
if (shots) fs.mkdirSync(shots, { recursive: true });
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage();
await page.setViewport({ width: 740, height: 360, deviceScaleFactor: 1, isMobile: true, hasTouch: true });
const errs = []; page.on('pageerror', (e) => errs.push(e.message)); page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text()); });
await page.goto(/^https?:/.test(file) ? file : 'file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(600);
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const snap = async (n) => { if (shots) await page.screenshot({ path: `${shots}/${n}.png` }); };
const ev = (fn, ...a) => page.evaluate(fn, ...a);

// ---------- battle royale
await page.click('#btnBattle'); await sleep(1500);
let s = await ev(() => { const b = window.__riso.battle; return { mode: b.mode, R: b.R, bots: b.sim.bots.length, phase: b.phase, plane: document.body.classList.contains('plane'), tiles: b.tiles.length, vis: b.tiles.filter((t) => t.m.visible).length, jump: getComputedStyle(document.getElementById('jumpb')).display }; });
check('BR: peta 420 m, 49 bot, mulai di pesawat', s.mode === 'br' && s.R === 420 && s.bots === 49 && s.phase === 'plane' && s.plane, s);
check('BR: tombol LOMPAT tampil', s.jump !== 'none', s.jump);
check('BR: petak jauh tidak digambar', s.vis < s.tiles, { tampil: s.vis, petak: s.tiles });
await snap('br-plane');
const [jx, jy] = await page.$eval('#jumpb', (e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; });
await page.touchscreen.tap(jx, jy); await sleep(300);
check('BR: lompat ditolak saat pesawat belum di atas pulau', await ev(() => window.__riso.battle.phase) === 'plane');
await ev(() => { const b = window.__riso.battle; b.plane.t = b.plane.len * 0.3; });
await page.touchscreen.tap(jx, jy); await sleep(400);
check('BR: ketuk LOMPAT keluar dari pesawat', await ev(() => window.__riso.battle.phase) === 'drop');
await ev(() => { window.__riso.P.h = 0.5; }); await sleep(1200);
s = await ev(() => ({ phase: window.__riso.battle.phase, dropping: document.body.classList.contains('dropping'), out: document.body.classList.contains('outz') }));
check('BR: mendarat di dalam zona lalu bisa main', s.phase === 'play' && !s.dropping && !s.out, s);
// rompi & helm
s = await ev(() => { const r = window.__riso, H = r.battle.H; const a = H.pickup({ type: 'vest2' }), b = H.pickup({ type: 'helm1' }), c = H.pickup({ type: 'vest1' }); return { a, b, c, v: r.battle.pl.vest.lv, h: r.battle.pl.helm.lv }; });
check('BR: ambil rompi LV2 + helm LV1, rompi LV1 ditolak', s.v === 2 && s.h === 1 && s.c === null, s);
await page.waitForFunction(() => document.querySelector('#gVest b').textContent !== '-', { timeout: 10000, polling: 50 }).catch(() => {}); // render perangkat lunak bisa di bawah 2 fps
s = await ev(() => ({ v: document.querySelector('#gVest b').textContent, h: document.querySelector('#gHelm b').textContent }));
check('BR: HUD perlengkapan', s.v === 'LV2' && s.h === 'LV1', s);
// damage dipotong rompi
s = await ev(() => { const b = window.__riso.battle, pl = b.pl, hp0 = pl.hp, d0 = pl.vest.dur; b.hurtPlayer(20, b.sim.bots[0], false); return { lost: hp0 - pl.hp, dur: d0 - pl.vest.dur }; });
check('BR: rompi LV2 memotong 40% damage badan', Math.abs(s.lost - 12) < 0.01 && s.dur === 20, s);
// paket suplai
s = await ev(() => { const b = window.__riso.battle; b.time = 80.5; return b.drops.length; });
await sleep(600);
s = await ev(() => { const b = window.__riso.battle, P = window.__riso.P; const d = b.drops[0]; if (!d) return { none: true }; d.y = 0; d.landed = true; P.x = d.x + 1; P.z = d.z; return { id: d.id }; });
await page.waitForFunction(() => window.__riso.battle.drops[0].taken, { timeout: 10000, polling: 50 }).catch(() => {});
s = await ev(() => { const r = window.__riso, b = r.battle; return { fase: b.phase, h0: r.P.h, hp: b.pl.hp, taken: b.drops[0] && b.drops[0].taken, v: b.pl.vest.lv, h: b.pl.helm.lv, amr: r.own[3] }; });
check('BR: paket suplai muncul dan bisa direbut (LV3 + AMR)', s.taken && s.v === 3 && s.h === 3 && s.amr, s);
await snap('br-play');
// akhir BR (menang)
await ev(() => { const b = window.__riso.battle; b.pl.kills = 7; b.pl.head = 3; b.pl.longest = 112; b.pl.bestStreak = 3; b.pl.dmg = 1240; b.sim.bots.forEach((x) => { x.alive = false; }); b.phase = 'won'; b.endT = 0; b.ended = false; b.H.won(); });
await page.waitForFunction('document.getElementById("fin").classList.contains("on")', { timeout: 30000, polling: 200 }).catch(() => {});
await sleep(2200);
s = await ev(() => ({ on: document.getElementById('fin').classList.contains('on'), win: document.getElementById('fin').classList.contains('win'), title: document.getElementById('finTitle').getAttribute('aria-label'), medals: [...document.querySelectorAll('#finMedals .medal b')].map((n) => n.textContent), conf: document.querySelectorAll('#confetti i').length, stat0: document.querySelector('#finStats b').textContent }));
check('BR menang: layar akhir, medali, confetti, angka naik', s.on && s.win && s.title === 'JUARA!' && s.medals.length >= 3 && s.conf > 20 && s.stat0 === '7', s);
await snap('br-win');

// ---------- tarung kill
await ev(() => { window.__riso.settings.dmTarget = 100; });
await page.click('#brMenu'); await sleep(400);
await page.click('#btnDm'); await sleep(2500);
s = await ev(() => { const b = window.__riso.battle; return { mode: b.mode, R: b.R, bots: b.sim.bots.length, phase: b.phase, rows: document.querySelectorAll('#mboard .lb-row').length, cur: window.__riso.vm.cur, own: window.__riso.own.slice(), bz: document.getElementById('bzt').textContent }; });
check('DM: arena 82 m, 15 bot, langsung main, pistol+AR', s.mode === 'dm' && s.R === 82 && s.bots === 15 && s.phase === 'play' && s.own[0] && s.own[1] && !s.own[2], s);
check('DM: papan mini 3-4 baris, target tampil', s.rows >= 3 && s.bz === 'TARGET 100 KILL', s);
await snap('dm-play');
s = await ev(() => { const b = window.__riso.battle; const v = b.sim.bots[0]; v.helm.lv = 0; v.vest.lv = 0; b.hitBot(v, 999, false, 'ar'); return { kills: b.pl.kills, alive: v.alive }; });
check('DM: membunuh bot menambah kill', s.kills === 1 && !s.alive, s);
await ev(() => { const b = window.__riso.battle; b.hurtPlayer(500, b.sim.bots[1], false); }); await sleep(700);
s = await ev(() => ({ phase: window.__riso.battle.phase, dead: document.body.classList.contains('dead'), rsp: getComputedStyle(document.getElementById('respawn')).display, by: document.getElementById('rspBy').textContent, deaths: window.__riso.battle.pl.deaths }));
check('DM: tumbang menampilkan layar muncul lagi', s.phase === 'dead' && s.dead && s.rsp === 'flex' && s.deaths === 1, s);
await snap('dm-dead');
await ev(() => { window.__riso.battle.respawnT = 0.01; }); await page.waitForFunction(() => window.__riso.battle.phase === 'play', { timeout: 15000, polling: 20 }).catch(() => {}); // render perangkat lunak bisa di bawah 2 fps
s = await ev(() => ({ phase: window.__riso.battle.phase, dead: document.body.classList.contains('dead'), hp: window.__riso.battle.pl.hp, vest: window.__riso.battle.pl.vest.lv }));
check('DM: muncul lagi dengan HP penuh + rompi LV1', s.phase === 'play' && !s.dead && s.hp === 100 && s.vest === 1, s);
s = await ev(async () => { const b = window.__riso.battle; const v = b.sim.bots[0]; await new Promise((r) => setTimeout(r, 10)); b.sim.time += 0; return { deathT: v.deathT }; });
await ev(() => { window.__riso.battle.sim.bots[0].deathT = 5; }); await sleep(600);
check('DM: bot yang mati hidup kembali', await ev(() => window.__riso.battle.sim.bots[0].alive));
// papan penuh
const [bx, by] = await page.$eval('#mboard', (e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + 10]; });
await page.touchscreen.tap(bx, by); await sleep(700);
s = await ev(() => ({ on: document.getElementById('board').classList.contains('on'), rows: document.querySelectorAll('#board .lb-row').length }));
check('DM: ketuk papan mini membuka papan skor 16 pemain', s.on && s.rows === 16, s);
await snap('dm-board');
await page.touchscreen.tap(20, 340); await sleep(300);
// pemain mencapai target
await ev(() => { const b = window.__riso.battle; b.target = 3; b.pl.kills = 2; b.pl.deaths = 1; b.sim.bots.forEach((x, i) => { x.kills = 2 - (i % 3); }); const v = b.sim.bots.find((x) => x.alive); v.helm.lv = 0; v.vest.lv = 0; b.hitBot(v, 999, true, 'ar'); });
await sleep(300);
check('DM: mencapai target = menang', await ev(() => window.__riso.battle.phase) === 'won');
await page.waitForFunction('document.getElementById("fin").classList.contains("on")', { timeout: 30000, polling: 200 }).catch(() => {});
await sleep(2200);
s = await ev(() => ({ title: document.getElementById('finTitle').getAttribute('aria-label'), pods: document.querySelectorAll('#finLeft .pod').length, you: !!document.querySelector('#finLeft .pod.you'), medals: document.querySelectorAll('#finMedals .medal').length }));
check('DM menang: RAJA ARENA + podium 3 besar', s.title === 'RAJA ARENA' && s.pods === 3 && s.you && s.medals >= 1, s);
await snap('dm-win');
// bot mencapai target
await page.click('#brAgain'); await sleep(2500);
await ev(() => { const b = window.__riso.battle; b.target = 2; const k = b.sim.bots[2]; k.kills = 1; const v = b.sim.bots[3]; v.helm.lv = 0; v.vest.lv = 0; b.sim.damage(v, 999, false, k, 'ar'); });
await sleep(300);
check('DM: bot mencapai target = kalah', await ev(() => window.__riso.battle.phase) === 'lost');
await page.waitForFunction('document.getElementById("fin").classList.contains("on")', { timeout: 30000, polling: 200 }).catch(() => {});
await sleep(2000);
s = await ev(() => ({ title: document.getElementById('finTitle').getAttribute('aria-label'), lose: document.getElementById('fin').classList.contains('lose'), conf: document.querySelectorAll('#confetti i').length }));
check('DM kalah: judul nama pemenang, tanpa confetti', /MENANG$/.test(s.title) && s.lose && s.conf === 0, s);
await snap('dm-lose');
console.log(errs.join('\n') || 'no page errors');
await browser.close();
process.exit(fail || errs.length ? 1 : 0);
