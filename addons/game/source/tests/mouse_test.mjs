// Uji kontrol mouse ala FPS di laptop: kursor terkunci, gerak = bidik tanpa seret, klik kiri tembak,
// klik kanan bidik, roda ganti senjata, lepas kunci = jeda, LANJUT mengunci lagi.
// Pakai: node tests/mouse_test.mjs <file html>   (butuh layar: pointer lock tidak jalan di headless)
import puppeteer from 'puppeteer-core';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const file = process.argv[2];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: false,
  args: ['--no-sandbox', '--window-size=1100,700'], defaultViewport: { width: 1080, height: 600 } });
const page = await browser.newPage();
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
await page.goto('file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(800);
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const st = () => page.evaluate(() => { const r = window.__riso; return { state: r.G.state, locked: r.I.locked, yaw: r.P.yaw, pitch: r.P.pitch, shots: r.G.shots, cur: r.vm.cur ?? null, hint: document.body.classList.contains('needlock'), fireVis: getComputedStyle(document.getElementById('fire')).display }; });

check('mode laptop (bukan HP)', !(await page.evaluate(() => window.__riso.MOBILE)));
const b = await page.$('#btnFree'); await b.click(); await sleep(900);
let s = await st();
check('klik MULAI langsung mengunci kursor', s.locked && s.state === 'playing', s);
check('bidikan tidak meloncat saat kursor terkunci', Math.abs(s.yaw) < 0.02 && Math.abs(s.pitch) < 0.02, { yaw: s.yaw, pitch: s.pitch });
check('tombol sentuh disembunyikan di laptop', s.fireVis === 'none', { fire: s.fireVis });

// gerak mouse tanpa menekan tombol
const y0 = s.yaw, p0 = s.pitch;
for (let i = 0; i < 10; i++) { await page.mouse.move(540 + (i + 1) * 15, 300 + (i + 1) * 4); await sleep(30); }
await sleep(200); s = await st();
check('gerak mouse (tanpa klik) memutar bidikan', Math.abs(s.yaw - y0) > 0.05 && Math.abs(s.pitch - p0) > 0.005, { dyaw: +(s.yaw - y0).toFixed(3), dpitch: +(s.pitch - p0).toFixed(3) });

const sh0 = s.shots; await page.mouse.down(); await sleep(150); await page.mouse.up(); await sleep(300);
s = await st(); check('klik kiri menembak', s.shots > sh0, { shots: s.shots - sh0 });

await page.mouse.down({ button: 'right' }); await sleep(400);
const ads = await page.evaluate(() => document.getElementById('aim').classList.contains('on'));
await page.mouse.up({ button: 'right' }); await sleep(200);
const adsOff = await page.evaluate(() => document.getElementById('aim').classList.contains('on'));
check('klik kanan tahan = bidik, lepas = berhenti', ads && !adsOff, { ads, adsOff });

const w0 = await page.evaluate(() => document.getElementById('wn').textContent);
await page.mouse.wheel({ deltaY: 120 }); await sleep(700);
const w1 = await page.evaluate(() => document.getElementById('wn').textContent);
check('roda mouse ganti senjata', w0 !== w1, { w0, w1 });

await page.evaluate(() => document.exitPointerLock()); await sleep(400);
s = await st(); check('lepas kunci (Esc) = jeda', s.state === 'paused' && !s.locked, s);
await sleep(1300); // Chrome menolak kunci ulang tepat setelah dilepas
await (await page.$('#pResume')).click(); await sleep(700);
s = await st(); check('LANJUT mengunci kursor lagi', s.state === 'playing' && s.locked, s);

await page.keyboard.press('KeyP'); await sleep(300);
s = await st(); check('tombol P menjeda dan melepas kursor', s.state === 'paused' && !s.locked, s);
await (await page.$('#pMenu')).click(); await sleep(300);
check('kembali ke menu', (await st()).state === 'menu');
console.log(errs.join('|') || 'no page errors');
await browser.close();
process.exit(fail ? 1 : 0);
