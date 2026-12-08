// Mabar lewat jaringan jelek (bawaan 60-140 ms sekali jalan): lari, lompat, dan menembak tanpa ditarik balik server.
// Pakai: node tests/lag_test.mjs [lag] [jitter]
import puppeteer from 'puppeteer-core';
import { startServer } from './server.mjs';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const lag = +(process.argv[2] || 60), jit = +(process.argv[3] || 80), srv = await startServer({ lag, jit });
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + '  ' + JSON.stringify(info)); if (!ok) fail++; };
const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: true, args: ['--no-sandbox', '--enable-gpu', '--use-angle=gl-egl', '--ignore-gpu-blocklist', '--mute-audio'] });
const page = await b.newPage();
await page.setViewport({ width: 960, height: 540 });
await page.goto(srv.url);
await page.waitForFunction('window.__riso && window.__riso.ready && window.__riso.link.ok', { timeout: 120000 });
await page.evaluate(() => window.__riso.startBattle('dm'));
await page.waitForFunction(() => { const x = window.__riso.battle; return x && x.net && x.net.snaps.length > 2; }, { timeout: 20000 });
const s = await page.evaluate(async () => {
  const r = window.__riso, N = r.battle.net, wait = (ms) => new Promise((q) => setTimeout(q, ms));
  let fixes = 0, walked = 0, jumps = 0, seen = 0, shots = 0, jerk = 0, n = 0; const place = N.place.bind(N), why = [];
  N.place = (m) => { if (m.why === 'fix') { fixes++; why.push([+(m.x - r.P.x).toFixed(1), +(m.y - r.P.h).toFixed(1), +(m.z - r.P.z).toFixed(1)]); } place(m); };
  // yang terlihat kena di layar penembak, dibandingkan dengan keputusan server
  // (peluru ke lawan yang di server sudah tumbang tidak dihitung: kabarnya memang belum sampai ke penembak)
  let late = 0; const seenHits = [], death = N.death.bind(N), shot = N.shot.bind(N), hs = [];
  N.shot = (w, d) => { shots++; r.battle.ctl(N.ctl); const c = N.ctl; for (let i = 0; i < d.length; i += 3) { r.battle.trace(c.ex, c.ey, c.ez, d[i], d[i + 1], d[i + 2], 1, hs); if (hs.length) { seenHits.push([hs[0].bot, performance.now()]); break; } } shot(w, d); };
  N.death = (e) => {
    const v = N.slots[e[1]], since = performance.now() - r.link.rtt - (e[2] === N.you ? 0 : performance.now() + N.off - N.rt);
    for (let i = seenHits.length - 1; i >= 0; i--) if (seenHits[i][0] === v && seenHits[i][1] > since) { seenHits.splice(i, 1); late++; }
    death(e);
  };
  let px = r.P.x, pz = r.P.z; const t0 = performance.now(), last = new Map();
  r.I.keys.add('KeyW');
  while (performance.now() - t0 < 30000) {
    const P = r.P, B = r.battle;
    if (B.pl.alive && B.phase === 'play') {
      walked += Math.min(1, Math.hypot(P.x - px, P.z - pz)); P.yaw += 0.02;
      if (Math.random() < 0.03) { r.I.onKey('Space'); jumps++; }
      let best = null, bd = 40;
      for (const o of B.sim.bots) { const d = Math.hypot(o.x - P.x, o.z - P.z); if (o.alive && !o.air && d < bd && B.arena.los(P.x, P.h + 1.6, P.z, o.x, o.y + 1.2, o.z)) { best = o; bd = d; } }
      if (best) { seen++; P.yaw = Math.atan2(-(best.x - P.x), -(best.z - P.z)); P.pitch = Math.atan2(best.y + 1.1 - P.h - 1.62, bd); r.gun.tp = r.gun.ty = r.gun.rp = r.gun.ry = 0; }
      r.I.fire = !!best; // pelatuk ditahan: laju tembak mengikuti senjata, seperti pemain biasa
    }
    if (!B.pl.alive) r.I.fire = false;
    px = P.x; pz = P.z;
    // gerak orang lain harus mulus: hitung loncatan lebih dari 1 m antarframe
    for (const o of B.sim.bots) { const q = last.get(o); if (q && o.alive && q[2]) { n++; if (Math.hypot(o.x - q[0], o.z - q[1]) > 1) jerk++; } last.set(o, [o.x, o.z, o.alive]); }
    await wait(33);
  }
  r.I.keys.clear(); r.I.fire = false; await wait(900);
  return { fixes, why, walked: Math.round(walked), jumps, shots, onScreen: seenHits.length, late, hits: r.battle.pl.hits, kills: r.battle.pl.kills, rtt: Math.round(r.link.rtt), jerk, n, delay: Math.round(performance.now() + N.off - N.rt) };
});
check('lari dan lompat 30 detik tanpa ditarik balik', s.fixes <= 1 && s.walked > 60, s);
check('tembakan tetap kena walau telat', s.onScreen < 10 || s.hits / s.onScreen > 0.8, { tembakan: s.shots, kenaDiLayar: s.onScreen, sudahTumbang: s.late, kenaMenurutServer: s.hits });
check('pemain lain bergerak mulus', s.jerk / Math.max(1, s.n) < 0.002, { loncat: s.jerk, dari: s.n });
await sleep(100); await b.close(); srv.stop();
process.exit(fail ? 1 : 0);
