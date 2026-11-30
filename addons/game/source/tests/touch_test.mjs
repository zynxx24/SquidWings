// Uji kontrol sentuh HP lewat event touch asli: joystick kiri, geser kanan untuk bidik, tombol tembak, multi-jari.
// Pakai: node tests/touch_test.mjs <file html>
import puppeteer from 'puppeteer-core';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const file = process.argv[2];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage();
await page.setViewport({ width: 740, height: 360, deviceScaleFactor: 1, isMobile: true, hasTouch: true });
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
await page.goto(/^https?:/.test(file) ? file : 'file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(800);
const cdp = await page.createCDPSession();
const touch = (type, pts) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: pts.map(([x, y, id]) => ({ x, y, id, radiusX: 4, radiusY: 4, force: 1 })) });
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const center = (sel) => page.$eval(sel, (e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, r.width, r.height]; });

// tap tombol menu dengan jari
const [bx, by] = await center('#btnFree');
await touch('touchStart', [[bx, by, 1]]); await touch('touchEnd', []);
await page.waitForFunction('window.__riso.G.state === "playing"', { timeout: 10000 }).catch(() => {});
check('tap LATIHAN BEBAS memulai game', await page.evaluate(() => window.__riso.G.state) === 'playing');
await sleep(600);

// ukuran tombol utama cukup untuk jempol (>= 44px)
for (const sel of ['#fire', '#fire2', '#aim', '#rld', '#pauseBtn', '.wb', '#gyrob']) { const [, , w, h] = await center(sel); check('ukuran ' + sel + ' >= 44px', Math.min(w, h) >= 44, { w: Math.round(w), h: Math.round(h) }); }

// joystick kiri + geser kanan + tahan tembak, tiga jari sekaligus
const s0 = await page.evaluate(() => { const r = window.__riso; return { x: r.P.x, z: r.P.z, yaw: r.P.yaw, shots: r.G.shots }; });
const [fx, fy] = await center('#fire');
await touch('touchStart', [[120, 250, 1]]);
await touch('touchMove', [[120, 200, 1]]);
await touch('touchStart', [[120, 200, 1], [470, 150, 2]]);
await touch('touchStart', [[120, 200, 1], [470, 150, 2], [fx, fy, 3]]);
for (let i = 0; i < 12; i++) { await touch('touchMove', [[120, 195, 1], [470 + i * 6, 150, 2], [fx, fy, 3]]); await sleep(60); }
await sleep(500);
const s1 = await page.evaluate(() => { const r = window.__riso; return { x: r.P.x, z: r.P.z, yaw: r.P.yaw, shots: r.G.shots, stick: document.getElementById('stick').classList.contains('on') }; });
await touch('touchEnd', []);
await sleep(200);
const s2 = await page.evaluate(() => ({ fire: window.__riso.I.fire, mx: window.__riso.I.mx, stick: document.getElementById('stick').classList.contains('on') }));
check('joystick menggerakkan pemain maju', s1.z < s0.z - 0.05, { z0: s0.z, z1: s1.z });
check('geser kanan memutar kamera', Math.abs(s1.yaw - s0.yaw) > 0.05, { yaw0: s0.yaw, yaw1: s1.yaw });
check('tombol tembak menembak saat jari lain bergerak', s1.shots > s0.shots, { shots: s1.shots - s0.shots });
check('lepas semua jari: diam, tidak menembak', !s2.fire && s2.mx === 0 && !s2.stick, s2);

// jeda lewat tombol dan lanjut
const [px, py] = await center('#pauseBtn');
await touch('touchStart', [[px, py, 5]]); await touch('touchEnd', []); await sleep(300);
check('tombol jeda', await page.evaluate(() => window.__riso.G.state) === 'paused');
const [rx, ry] = await center('#pResume');
await touch('touchStart', [[rx, ry, 6]]); await touch('touchEnd', []); await sleep(300);
check('tombol lanjut', await page.evaluate(() => window.__riso.G.state) === 'playing');
console.log(errs.join('|') || 'no page errors');
await browser.close();
process.exit(fail ? 1 : 0);
