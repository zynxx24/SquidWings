// Benchmark render di GPU asli: biaya satu frame di 720p sampai 4K, di tiga titik kamera yang sama setiap kali.
// Pakai: node tests/bench.mjs <file html | alamat> [label] [--sw]   (--sw = SwiftShader, untuk mesin tanpa GPU)
// Angka "ms" = median waktu per frame dari 6 frame berturut-turut yang dipaksa selesai (readPixels); enam sekaligus
// supaya biaya menunggu GPU tidak ikut terhitung sebagai biaya gambar. "cpu" = waktu JavaScript per frame.
import puppeteer from 'puppeteer-core';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const args = process.argv.slice(2).filter((a) => !a.startsWith('--')), SW = process.argv.includes('--sw');
const [file, label = 'bench'] = args;
const gpu = SW ? ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : ['--use-gl=angle', '--use-angle=gl-egl', '--ignore-gpu-blocklist', '--enable-gpu'];
const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, args: ['--no-sandbox', ...gpu] });
const RES = [[1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]];
const out = { label, gpu: '', rows: [] };
for (const [w, h] of RES) {
  const page = await browser.newPage();
  const errs = []; page.on('pageerror', (e) => errs.push(e.message));
  await page.setViewport({ width: w / 2, height: h / 2, deviceScaleFactor: 2 });
  await page.evaluateOnNewDocument(() => {
    let a = 20261207; // acak yang sama di setiap jalan: peta, bot, dan loot identik
    Math.random = () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
    localStorage.setItem('riso.settings', JSON.stringify({ v: 99, q: 'high', snd: false, gyro: 'off', online: false }));
  });
  await page.goto(/^https?:/.test(file) ? file : 'file://' + file);
  await page.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
  await sleep(400);
  const r = await page.evaluate(async () => {
    const r = window.__riso, wait = (ms) => new Promise((f) => setTimeout(f, ms));
    r.startBattle('dm'); await wait(2500);
    r.pause(); await wait(200);
    const gl = r.renderer.getContext(), px = new Uint8Array(4), scene = r.camera.parent;
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    const size = r.renderer.getDrawingBufferSize(new (r.post.size.constructor)());
    const one = () => { const t0 = performance.now(); for (let k = 0; k < 6; k++) { r.renderer.info.reset(); r.post.render(scene, r.camera); } const t1 = performance.now(); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); return [(performance.now() - t0) / 6, (t1 - t0) / 6]; };
    const views = [[0, 1.7, 40, 0, 0], [30, 1.7, -30, 2.4, 0], [0, 22, 60, 0, -0.35]], ms = [], cpu = [];
    for (const [x, y, z, yaw, pitch] of views) {
      r.camera.position.set(x, y, z); r.camera.rotation.set(pitch, yaw, 0); r.camera.updateMatrixWorld();
      for (let i = 0; i < 8; i++) one();
      const t = []; for (let i = 0; i < 31; i++) t.push(one());
      ms.push(t.map((a) => a[0]).sort((a, b) => a - b)[15]); cpu.push(t.map((a) => a[1]).sort((a, b) => a - b)[15]);
    }
    return { gpu: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : '', buf: `${size.x}x${size.y}`, inner: r.post.rt ? `${r.post.rt.width}x${r.post.rt.height}` : '-', ms: ms.map((v) => +v.toFixed(2)), cpu: +Math.max(...cpu).toFixed(2), calls: r.renderer.info.render.calls, tris: r.renderer.info.render.triangles };
  });
  out.gpu = r.gpu; delete r.gpu;
  const avg = r.ms.reduce((a, b) => a + b, 0) / r.ms.length;
  out.rows.push({ layar: `${w}x${h}`, ...r, rata: +avg.toFixed(2), fps: Math.round(1000 / avg), err: errs.length });
  await page.close();
}
console.log(out.label + ' · ' + out.gpu);
console.table(out.rows.map((r) => ({ ...r, ms: r.ms.join(' / ') })));
await browser.close();
