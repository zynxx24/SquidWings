// Mengukur beban CPU per frame di mode battle dengan layar HP dan CPU diperlambat.
// Pakai: node tests/perf_profile.mjs [file html] [throttle]
import puppeteer from 'puppeteer-core';
import path from 'node:path';
import fs from 'node:fs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const root = path.dirname(path.dirname(new URL(import.meta.url).pathname));
const file = process.argv[2] || path.join(root, 'dist/debug.html');
const rate = +(process.argv[3] || 4);
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--autoplay-policy=no-user-gesture-required'] });
const page = await browser.newPage();
await page.setViewport({ width: 892, height: 411, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
const errs = []; page.on('pageerror', (e) => errs.push(e.message));
await page.goto('file://' + file);
await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
await sleep(800);
await page.evaluate(() => window.__riso.startBattle('br'));
// lewati pesawat dan terjun
await page.evaluate(() => { const r = window.__riso; r.battle.plane.t = r.battle.plane.len * 0.3; r.battle.jump(r.P); r.P.h = 0.5; });
// lewati fase terjun
await page.waitForFunction('window.__riso.battle.phase === "play"', { timeout: 90000, polling: 200 }).catch(() => {});
await sleep(1000);
const cdp = await page.createCDPSession();
await cdp.send('Emulation.setCPUThrottlingRate', { rate });
await cdp.send('Profiler.enable'); await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
await cdp.send('Profiler.start');
const stats = await page.evaluate(async () => {
  const r = window.__riso; const out = { calls: [], tris: [], dts: [], heap: 0 };
  // jalan berkeliling sambil menembak supaya beban mirip permainan
  r.I.my = 1; r.I.fire = true;
  let last = performance.now();
  await new Promise((res) => {
    let n = 0;
    const tick = (now) => {
      out.dts.push(now - last); last = now;
      r.I.lookDX += 6;
      out.calls.push(r.renderer.info.render.calls); out.tris.push(r.renderer.info.render.triangles);
      if (++n < 240) requestAnimationFrame(tick); else res();
    };
    requestAnimationFrame(tick);
  });
  r.I.my = 0; r.I.fire = false;
  out.heap = performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1e6) : 0;
  return out;
});
const { profile } = await cdp.send('Profiler.stop');
// waktu mandiri per fungsi
const self = new Map(); const byId = new Map(profile.nodes.map((n) => [n.id, n]));
const dtUs = profile.timeDeltas; const total = dtUs.reduce((a, b) => a + b, 0);
profile.samples.forEach((id, i) => { const n = byId.get(id); const k = `${n.callFrame.functionName || '(anon)'} ${n.callFrame.url.split('/').pop()}:${n.callFrame.lineNumber + 1}`; self.set(k, (self.get(k) || 0) + dtUs[i]); });
const top = [...self.entries()].sort((a, b) => b[1] - a[1]).slice(0, 25).map(([k, v]) => `${(100 * v / total).toFixed(1).padStart(5)}%  ${k}`);
const s = stats.dts.slice(20).sort((a, b) => a - b), med = s[s.length >> 1], p95 = s[Math.floor(s.length * 0.95)];
const avg = (a) => Math.round(a.reduce((x, y) => x + y, 0) / a.length);
console.log(`throttle x${rate} frame median ${med.toFixed(1)}ms p95 ${p95.toFixed(1)}ms  drawcalls ~${avg(stats.calls)} tris ~${avg(stats.tris)} heap ${stats.heap}MB`);
console.log(top.join('\n'));
console.log(errs.join('|') || 'no page errors');
await browser.close();
