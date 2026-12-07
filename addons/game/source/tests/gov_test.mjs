// Uji pengatur kualitas (turun saat lambat, naik lagi saat lega) dan hemat render saat jeda/menu.
// Pakai: node tests/gov_test.mjs <file html>
import puppeteer from 'puppeteer-core';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const file = process.argv[2];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage();
await page.setViewport({ width: 640, height: 300, deviceScaleFactor: 3, isMobile: true, hasTouch: true });
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
await page.goto(/^https?:/.test(file) ? file : 'file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(1500);
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };

const r0 = await page.evaluate(() => ({ mobile: window.__riso.MOBILE, aa: window.__riso.renderer.getContext().getContextAttributes().antialias, pr: window.__riso.pr }));
check('HP terdeteksi, antialias canvas mati, resolusi dibatasi 1.25', r0.mobile && !r0.aa && r0.pr === 1.25, r0);

// menu: sekitar 30 fps, bukan setiap refresh
const menu = await page.evaluate(async () => { const r = window.__riso; const f0 = r.renderer.info.render.frame; await new Promise((s) => setTimeout(s, 2000)); return (r.renderer.info.render.frame - f0) / (r.post.on ? 2 : 1) / 2; });
check('menu dirender <= 32 fps', menu <= 32, { fps: +menu.toFixed(1) });

await page.evaluate(() => window.__riso.start('free')); await sleep(800);
const gov = await page.evaluate(() => {
  const r = window.__riso, g = r.gov, log = [];
  g.reset(); g.settle = 0;
  const feed = (k, windows) => { for (let i = 0; i < windows * 40; i++) g.sample(Math.min(99, g.target() * k)); };
  const now = (n) => log.push([n, +r.rs.toFixed(2), r.post.on, r.pr]);
  const cap = r.rs;
  feed(2, 1); now('lambat 1x');
  feed(2, 24); now('lambat terus'); const low = [r.rs, r.post.on, r.pr];
  feed(0.95, 900); now('lega lama');
  return { log, cap, low, back: [r.rs, r.post.on, r.pr] };
});
check('langkah pertama: kunci 60 fps atau resolusi internal, kanvas dan efek tetap', gov.log[0][2] === true && gov.log[0][3] === 1.25, gov.log);
check('turun bertahap sampai batas bawah', gov.low[0] <= 0.51 && gov.low[1] === false && gov.low[2] <= 0.8, gov.low);
check('naik lagi setelah lama lega', gov.back[0] >= gov.cap - 0.01 && gov.back[1] === true && gov.back[2] === 1.25, gov.back);

// jeda: berhenti menggambar
const paused = await page.evaluate(async () => { const r = window.__riso; r.pause(); await new Promise((s) => setTimeout(s, 300)); const f0 = r.renderer.info.render.frame; await new Promise((s) => setTimeout(s, 1500)); return r.renderer.info.render.frame - f0; });
check('saat jeda tidak ada render', paused === 0, { renders: paused });
// ganti tema saat jeda: satu kali gambar ulang
const redraw = await page.evaluate(async () => { const r = window.__riso; const f0 = r.renderer.info.render.frame; r.applyTheme('malam'); await new Promise((s) => setTimeout(s, 400)); return r.renderer.info.render.frame - f0; });
check('ganti tema saat jeda menggambar ulang sekali', redraw >= 1 && redraw <= 2, { renders: redraw });
await page.evaluate(() => window.__riso.applyTheme('lila'));
console.log(errs.join('|') || 'no page errors');
await browser.close();
process.exit(fail ? 1 : 0);
