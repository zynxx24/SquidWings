// Ray grid (DDA) harus sama persis dengan ray brute-force di semua ukuran peta, dan jauh lebih cepat di peta besar.
// Pakai: node tests/arena_test.mjs
import { createArena, MAP } from '../src/arena.js';
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
function brute(A, ox, oy, oz, dx, dy, dz, maxT) {
  let best = Infinity;
  const ix = dx !== 0 ? 1 / dx : 1e30, iy = dy !== 0 ? 1 / dy : 1e30, iz = dz !== 0 ? 1 / dz : 1e30;
  for (const s of A.solids) {
    let lo = Math.min((s.x0 - ox) * ix, (s.x1 - ox) * ix), hi = Math.max((s.x0 - ox) * ix, (s.x1 - ox) * ix);
    lo = Math.max(lo, Math.min((s.y0 - oy) * iy, (s.y1 - oy) * iy)); hi = Math.min(hi, Math.max((s.y0 - oy) * iy, (s.y1 - oy) * iy));
    lo = Math.max(lo, Math.min((s.z0 - oz) * iz, (s.z1 - oz) * iz)); hi = Math.min(hi, Math.max((s.z0 - oz) * iz, (s.z1 - oz) * iz));
    if (hi >= Math.max(lo, 0) && lo < best && lo <= maxT) best = Math.max(lo, 0);
  }
  return best;
}
let seed = 1;
const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
for (const [name, opt] of [['lama 150', {}], ['br ' + MAP.br, { R: MAP.br, kind: 'br' }], ['dm ' + MAP.dm, { R: MAP.dm, kind: 'dm' }]]) {
  const t0 = performance.now();
  const A = createArena(11, opt);
  const build = performance.now() - t0;
  let bad = 0, hitN = 0; const N = 4000;
  const rays = [];
  for (let i = 0; i < N; i++) {
    const a = rnd() * 6.283, r = Math.sqrt(rnd()) * A.R;
    const ox = Math.cos(a) * r, oz = Math.sin(a) * r, oy = rnd() < 0.1 ? 40 + rnd() * 110 : 0.3 + rnd() * 2.5;
    let dx = rnd() - 0.5, dy = (rnd() - 0.5) * (oy > 10 ? 2 : 0.3), dz = rnd() - 0.5;
    if (i % 50 === 0) dx = 0; if (i % 70 === 0) dz = 0; if (i % 40 === 0) dy = 0;
    const l = Math.hypot(dx, dy, dz) || 1; rays.push([ox, oy, oz, dx / l, dy / l, dz / l, 20 + rnd() * 380]);
  }
  for (const q of rays) {
    const g = A.ray(...q), b = brute(A, ...q);
    if (g !== Infinity) hitN++;
    if (!(g === b || Math.abs(g - b) < 1e-6)) bad++;
  }
  let t1 = performance.now(); for (const q of rays) A.ray(...q); const tg = performance.now() - t1;
  t1 = performance.now(); for (const q of rays) brute(A, ...q); const tb = performance.now() - t1;
  check(`${name}: ray grid = brute force`, bad === 0, { rays: N, hits: hitN, beda: bad });
  console.log(`   ${name}: build ${build.toFixed(0)}ms, bangunan ${A.buildings.length}, grup ${A.groups.length}, pohon ${A.trees.length}, loot ${A.loot.length}, ray grid ${(1000 * tg / N).toFixed(1)}us vs brute ${(1000 * tb / N).toFixed(1)}us`);
  let doorBad = 0;
  for (const b of A.buildings) if (A.blockedAt(b.door.ox, b.door.oz, 0.4, 0, 3.4) || A.blockedAt(b.door.ix, b.door.iz, 0.4, 0.25, 1.7)) doorBad++;
  check(`${name}: pintu bangunan bebas`, doorBad <= A.buildings.length * 0.03, { tertutup: doorBad, dari: A.buildings.length });
}
process.exit(fail ? 1 : 0);
