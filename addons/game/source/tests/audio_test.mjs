// Uji suara: tiap suara berbunyi, biaya thread audio tidak menumpuk saat baku tembak lama (dulu naik terus sampai suaranya hilang),
// jumlah suara dibatasi, dan suara hidup lagi sendiri setelah browser menghentikannya.
// Pakai: node tests/audio_test.mjs [file html]   (dengan file: juga satu menit Tarung Kill di game sungguhan)
import puppeteer from 'puppeteer-core';
import { build } from 'esbuild';
import path from 'node:path';
const root = path.join(path.dirname(new URL(import.meta.url).pathname), '..');
const js = (await build({ entryPoints: [path.join(root, 'src/audio.js')], bundle: true, write: false, format: 'iife', globalName: 'A' })).outputFiles[0].text + ';window.A=A;';
const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, protocolTimeout: 600000,
  args: ['--no-sandbox', '--mute-audio', '--autoplay-policy=no-user-gesture-required', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
const errs = [];
// alat dengar di keluaran suara
const tap = () => {
  const connect = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (d, ...r) {
    if (d instanceof AudioDestinationNode && this.context instanceof AudioContext) { const an = this.context.createAnalyser(); an.fftSize = 16384; connect.call(this, an); window.__an = an; }
    return connect.call(this, d, ...r);
  };
  window.wait = (ms) => new Promise((r) => setTimeout(r, ms));
  window.peak = () => { const a = new Float32Array(window.__an.fftSize); window.__an.getFloatTimeDomainData(a); let m = 0; for (const v of a) m = Number.isFinite(v) ? Math.max(m, Math.abs(v)) : NaN; return +m.toFixed(3); };
};
// offline = detik: konteks dirender secepat mungkin supaya biayanya bisa diukur
const open = async (offline = 0) => {
  const p = await b.newPage(); p.on('pageerror', (e) => errs.push(e.message)); p.on('console', (m) => { if (['warn', 'error'].includes(m.type())) errs.push(m.text()); });
  await p.goto('about:blank'); await p.bringToFront();
  await p.evaluate(offline ? (n) => { const O = OfflineAudioContext; window.AudioContext = function () { const c = new O(2, 48000 * n, 48000); Object.defineProperty(c, 'state', { get: () => 'running' }); window.octx = c; return c; }; } : tap, offline);
  await p.addScriptTag({ content: js });
  return p;
};

// ---------- tiap suara
let p = await open(), s;
s = await p.evaluate(async () => {
  const t0 = performance.now(); await A.ready; const bake = Math.round(performance.now() - t0);
  A.unlock(); await wait(300);
  const calls = { ui: [], tick: [], go: [], end: [], record: [], dry: [], launch: [], heart: [], eliminated: [], win: [], pickup: [], heal: [], healStart: [], siren: [], chute: [], land: [], plane: [] };
  const list = Object.keys(calls).map((k) => [k, () => A[k]()]);
  for (const k of ['pistol', 'ar', 'shotgun', 'amr']) list.push(['shot ' + k, () => A.shot(k)], ['shotAt ' + k, () => A.shotAt(k, 20, -0.5, -1)], ['reload ' + k, () => A.reload(k, 1)]);
  for (const k of ['shotgun', 'amr']) list.push(['cycle ' + k, () => A.cycle(k)]);
  for (const k of ['paper', 'bull', 'steel', 'head', 'clay']) list.push(['hit ' + k, () => A.hit(k)]);
  list.push(['whiz', () => A.whiz(1)], ['step', () => A.step(3, 0, true)], ['stepSelf', () => A.stepSelf(false)], ['hitFlesh', () => A.hitFlesh(false)], ['hitFlesh kepala', () => A.hitFlesh(true)], ['kill', () => A.kill(true)], ['hurt', () => A.hurt(true)]);
  const silent = [];
  for (const [n, f] of list) { f(); let m = 0; for (let i = 0; i < 6 && !(m > 0.01); i++) { await wait(120); m = peak(); } if (!(m > 0.01)) silent.push(n + ' ' + m); for (let i = 0; i < 60 && A.debug().voices; i++) await wait(100); await wait(400); }
  return { suara: list.length, silent, sisa: A.debug().voices, bake };
});
check('semua suara berbunyi dan dilepas sesudahnya', !s.silent.length && s.sisa === 0, s);

// ---------- angka rusak dan keramaian
s = await p.evaluate(async () => {
  for (const x of [NaN, Infinity, undefined]) { A.shotAt('ar', x, 0, 1); A.shotAt('ar', 10, NaN, NaN); A.step(x, x); A.whiz(NaN); }
  let most = 0, top = 0; A.windOn(); A.windLevel(0.6);
  for (let i = 0; i < 150; i++) { for (let k = 0; k < 12; k++) A.shotAt(['ar', 'amr', 'shotgun', 'pistol'][k % 4], 5 + k * 15, 0.2, 1); A.shot('amr'); A.hurt(true); most = Math.max(most, A.debug().voices); await wait(20); if (i % 10 === 0) top = Math.max(top, peak()); }
  for (let i = 0; i < 60 && A.debug().voices; i++) await wait(100);
  await wait(500); A.shot('ar'); await wait(100);
  return { most, top, sesudah: peak(), sisa: A.debug().voices };
});
check('keramaian: jumlah suara dibatasi, tidak pecah, tetap berbunyi sesudahnya', s.most <= 28 && s.top <= 1 && s.sesudah > 0.05 && s.sisa <= 1, s);

// ---------- dihentikan browser
const alive = () => p.evaluate(async () => { const t = performance.now(); while (performance.now() - t < 9000) { A.shot('ar'); await wait(90); if (A.debug().state === 'running' && peak() > 0.1) return Math.round(performance.now() - t); } return -1; });
await p.evaluate(async () => { A.windOff(); await wait(900); A.windOn(); A.windLevel(0.1); await A.debug().ctx.suspend(); });
s = await alive(); check('konteks dihentikan browser: menyambung sendiri', s >= 0 && s < 3000, s + ' ms');
await p.evaluate(async () => { await A.debug().ctx.close(); });
s = await alive(); check('konteks ditutup: dibuat ulang', s >= 0 && s < 3000, s + ' ms');
await p.evaluate(() => { const c = A.debug().ctx, t = c.currentTime; Object.defineProperty(c, 'currentTime', { get: () => t }); window.__stuck = c; });
s = await p.evaluate(async () => { const t = performance.now(); while (A.debug().ctx === window.__stuck && performance.now() - t < 9000) await wait(100); return Math.round(performance.now() - t); });
check('jam audio macet: dibuat ulang', s < 5000, s + ' ms');
s = await alive(); check('berbunyi lagi sesudahnya, angin ikut kembali', s >= 0 && await p.evaluate(() => A.debug().wind), s + ' ms');
await p.close();

// ---------- biaya thread audio, 60 detik baku tembak
p = await open(60);
s = await p.evaluate(async () => {
  await A.ready; A.unlock(); const c = octx, K = ['ar', 'ar', 'shotgun', 'amr', 'pistol'], cost = []; let n = 0, i = 0, last = performance.now();
  A.windOn(); A.windLevel(0.12);
  for (let t = 0.128; t < 59.9; t += 0.128) { const k = ++i; c.suspend(t).then(() => { for (let q = 0; q < 6; q++) A.shotAt(K[n++ % 5], 10 + (n * 37) % 200, 0.3, 1); A.shot('ar'); if (k % 78 === 0) { const x = performance.now(); cost.push(Math.round((x - last) / 10)); last = x; } c.resume(); }); }
  await c.startRendering(); return cost;
});
check('47 tembakan musuh per detik selama 1 menit: biaya rata dan ringan (ms CPU per detik suara)', Math.max(...s) < 250 && s.at(-1) < s[0] * 1.6 + 10, s);
await p.close();

// ---------- game sungguhan
const file = process.argv[2];
if (file) {
  p = await b.newPage(); p.on('pageerror', (e) => errs.push(e.message));
  await p.setViewport({ width: 480, height: 270 }); await p.evaluateOnNewDocument(tap);
  await p.goto(/^https?:/.test(file) ? file : 'file://' + file);
  await p.waitForFunction('window.__riso && window.__riso.ready', { timeout: 120000 });
  s = await p.evaluate(async () => {
    const r = window.__riso, A = r.A; r.settings.online = false; r.link.close(); r.settings.snd = true; await A.ready; r.startBattle('dm');
    let most = 0, quiet = 0, worst = 0, n = 0; const c0 = A.debug().ctx.currentTime, t0 = performance.now();
    while (performance.now() - t0 < 60000) { await wait(250); if (r.battle.pl.alive) r.battle.pl.hp = 100; n++; A.shot('ar'); await wait(80); const m = peak(); if (m > 0.05) quiet = 0; else worst = Math.max(worst, ++quiet); most = Math.max(most, A.debug().voices); }
    return { cek: n, bisuBerturut: worst, suaraTerbanyak: most, jamAudio: +((A.debug().ctx.currentTime - c0) / ((performance.now() - t0) / 1000)).toFixed(3) };
  });
  check('Tarung Kill 1 menit: suara tidak pernah hilang', s.bisuBerturut < 2 && s.suaraTerbanyak <= 28 && s.jamAudio > 0.97, s);
  await p.close();
}
check('tanpa error', !errs.length, errs.slice(0, 4));
await b.close();
process.exit(fail ? 1 : 0);
