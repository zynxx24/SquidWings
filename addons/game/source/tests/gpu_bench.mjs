// Biaya satu frame render (scene + pasca-proses) di layar HP, dipaksa sinkron dengan readPixels.
// SwiftShader menggambar di CPU, jadi angkanya naik-turun sebanding jumlah piksel dan biaya shader.
// Pakai: node tests/gpu_bench.mjs <file html>
import puppeteer from 'puppeteer-core';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const file = process.argv[2];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const page = await browser.newPage();
await page.setViewport({ width: 892, height: 411, deviceScaleFactor: 3, isMobile: true, hasTouch: true });
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
await page.goto('file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(500);
await page.evaluate(() => window.__riso.startBattle('br'));
// lewati pesawat dan terjun
await page.evaluate(() => { const r = window.__riso; r.battle.plane.t = r.battle.plane.len * 0.3; r.battle.jump(r.P); r.P.h = 0.5; });
await page.waitForFunction('window.__riso.battle.phase === "play"', { timeout: 90000, polling: 200 });
await sleep(800);
const out = await page.evaluate(async () => {
  const r = window.__riso; r.pause();
  await new Promise((res) => setTimeout(res, 300));
  const gl = r.renderer.getContext(), px = new Uint8Array(4), sc = r.camera.parent;
  const size = r.renderer.getDrawingBufferSize(new (r.post.size.constructor)());
  const t = [];
  for (let i = 0; i < 25; i++) {
    const t0 = performance.now();
    r.post.render(sc, r.camera);
    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    t.push(performance.now() - t0);
  }
  t.sort((a, b) => a - b);
  return { ms: +t[t.length >> 1].toFixed(1), pr: r.renderer.getPixelRatio(), buf: size.x + 'x' + size.y, post: r.post.on,
    samples: r.post.rt ? r.post.rt.samples : 0, canvasAA: gl.getContextAttributes().antialias };
});
console.log(JSON.stringify(out), errs.join('|') || 'no page errors');
await browser.close();
