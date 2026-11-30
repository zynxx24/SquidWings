// Screenshot semua layar di beberapa ukuran, plus cek teks kepotong / overflow horizontal.
// Pakai: node tests/shots.mjs <file html> <folder keluaran>
import puppeteer from 'puppeteer-core';
import fs from 'node:fs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const [file, outDir] = process.argv.slice(2);
fs.mkdirSync(outDir, { recursive: true });
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const sizes = [[740, 360, 'hp-kecil'], [892, 411, 'hp'], [1280, 720, 'desktop']];
const errs = [];
for (const [w, h, tag] of sizes) {
  const page = await browser.newPage();
  await page.setViewport({ width: w, height: h, deviceScaleFactor: 1, isMobile: tag !== 'desktop', hasTouch: tag !== 'desktop' });
  page.on('pageerror', (e) => errs.push(tag + ': ' + e.message));
  await page.goto('file://' + file);
  await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
  await sleep(900);
  const snap = async (name) => page.screenshot({ path: `${outDir}/${tag}-${name}.png` });
  const overflow = () => page.evaluate(() => {
    const bad = [];
    document.querySelectorAll('.screen.on *, .wrap.on *, #hud.on *').forEach((n) => {
      const r = n.getBoundingClientRect(); if (!r.width || getComputedStyle(n).display === 'none') return;
      if (r.right > innerWidth + 1 || r.left < -1) bad.push((n.id || n.className || n.tagName) + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
      if (n.scrollWidth > n.clientWidth + 2 && getComputedStyle(n).overflowX === 'hidden') bad.push('clip:' + (n.id || n.className));
    });
    return bad.slice(0, 8);
  });
  await snap('menu'); console.log(tag, 'menu overflow', await overflow());
  await page.click('#btnSet'); await sleep(500); await snap('settings'); console.log(tag, 'settings overflow', await overflow());
  await page.click('#sBack'); await sleep(200);
  await page.click('#btnTimed'); await sleep(4200); await snap('range'); console.log(tag, 'range overflow', await overflow());
  await page.evaluate(() => { const r = window.__riso; for (let i = 0; i < 6; i++) r.shoot(); r.G.timeLeft = 0.05; }); await sleep(2200);
  await snap('result'); console.log(tag, 'result overflow', await overflow());
  await page.evaluate(() => window.__riso.startBattle('br')); await sleep(1500); await snap('drop');
  await page.evaluate(() => { const r = window.__riso; r.battle.plane.t = r.battle.plane.len * 0.3; r.battle.jump(r.P); r.P.h = 0.5; });
  await page.waitForFunction('window.__riso.battle.phase === "play"', { timeout: 90000, polling: 200 }); await sleep(1500);
  await snap('battle'); console.log(tag, 'battle overflow', await overflow());
  await page.evaluate(() => window.__riso.pause()); await sleep(500); await snap('pause');
  await page.close();
}
console.log(errs.join('\n') || 'no page errors');
await browser.close();
