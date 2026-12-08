// Ray grid (DDA) harus sama persis dengan ray brute-force di semua ukuran peta, dan jauh lebih cepat di peta besar.
// Pakai: node tests/arena_test.mjs
import { createArena, MAP, FH } from '../src/arena.js';
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + JSON.stringify(info) : '')); if (!ok) fail++; };
function brute(A, ox, oy, oz, dx, dy, dz, maxT) {
  let best = Infinity;
  const ix = dx !== 0 ? 1 / dx : 1e30, iy = dy !== 0 ? 1 / dy : 1e30, iz = dz !== 0 ? 1 / dz : 1e30;
  for (const s of [...A.solids, ...A.doors.filter((q) => !q.open).map((q) => q.s)]) {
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
    const ox = Math.cos(a) * r, oz = Math.sin(a) * r, oy = rnd() < 0.1 ? 40 + rnd() * 110 : 0.3 + rnd() * (rnd() < 0.5 ? 2.5 : 14);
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

// Bangunan bertingkat: badan seukuran pemain dan bot berjalan dari luar ke setiap lantai dan kembali keluar, hanya dengan
// tabrakan, pijakan, dan pintu yang dipakai game.
function walk(A, p, path, r, step) {
  for (const w of path) {
    let t = 0;
    for (; t < 600; t++) {
      const dx = w.x - p.x, dz = w.z - p.z, d = Math.hypot(dx, dz);
      if (d < 0.3) break;
      const sp = 4.5 / 60, vx = (dx / d) * 4.5, vz = (dz / d) * 4.5, q = { x: p.x + (dx / d) * Math.min(d, sp), z: p.z + (dz / d) * Math.min(d, sp) };
      const o = A.doorPush(p.x, p.z, vx, vz, p.y, r); if (o && o.dir) A.setDoor(o.id, o.dir);
      A.push(q, r, p.y + step, p.y + 1.7); p.x = q.x; p.z = q.z;
      const f = A.floorAt(p.x, p.z, r - 0.06, p.y + step); p.y = f > p.y ? f : Math.max(f, p.y - 6 / 60);
      A.tickDoors(1 / 60, [p], () => {});
    }
    if (t === 600) return false;
  }
  return true;
}
for (const [kind, seeds] of [['br', [3, 77, 4242]], ['dm', [1, 2, 3, 4, 5, 6, 7, 8]]]) {
  for (const [who, r, step] of [['pemain', 0.36, 0.38], ['bot', 0.45, 0.38]]) {
    let trips = 0; const stuck = [], wrong = [];
    for (const seed of seeds) {
      const A = createArena(seed, { R: MAP[kind], kind });
      A.buildings.forEach((b, i) => {
        for (let f = 0; f < (b.flat ? b.nf + 1 : b.nf); f++) {
          const p = { x: b.door.ox, z: b.door.oz, y: 0 };
          trips++;
          if (!walk(A, p, A.route(-1, 0, p.x, p.z, i, f), r, step)) { stuck.push([seed, i, f, 'naik']); continue; }
          if (Math.abs(p.y - f * FH) > 0.05) { wrong.push([seed, i, f, +p.y.toFixed(2)]); continue; }
          for (const l of b.loot) if (l.f === f && !walk(A, p, [l], r, step)) stuck.push([seed, i, f, 'barang']);
          if (!walk(A, p, A.route(i, p.y, p.x, p.z, -1, 0), r, step) || p.y > 0.05) stuck.push([seed, i, f, 'turun']);
        }
      });
    }
    check(`${kind}: ${who} mencapai setiap lantai dan barang, lalu keluar lagi`, !stuck.length && !wrong.length, { perjalanan: trips, macet: stuck.length, salahLantai: wrong.length, contoh: [...stuck, ...wrong].slice(0, 4) });
  }
}

// Pintu: didorong terbuka menjauhi pendorong, menahan peluru saat tertutup, menutup sendiri, tidak menjepit orang.
{
  const A = createArena(5, { R: MAP.dm, kind: 'dm' }), q = A.doors[0], shot = () => A.ray(q.ox, 1.2, q.oz, -q.nx, 0, -q.nz, 3.6);
  const body = { x: q.x + q.nx * 0.5, z: q.z + q.nz * 0.5, y: 0 }, tick = (sec, list) => { for (let i = 0; i < sec * 60; i++) A.tickDoors(1 / 60, list, () => {}); };
  check('pintu tertutup menahan peluru', shot() < 3.4, shot());
  check('berdiri diam tidak membuka pintu', !A.doorPush(body.x, body.z, 0, 0, 0, 0.36));
  const o = A.doorPush(body.x, body.z, -q.nx * 3, -q.nz * 3, 0, 0.36);
  check('didorong dari luar: terbuka ke dalam', o && o.dir === -1, o);
  A.setDoor(o.id, o.dir);
  check('pintu terbuka meloloskan peluru', shot() === Infinity, shot());
  tick(6, [{ x: q.x, z: q.z, y: 0 }]);
  check('tidak menutup selama ada orang di ambang', q.open === -1);
  tick(2.5, []); const early = q.open; tick(1, []);
  check('menutup sendiri setelah 3 detik kosong', early === -1 && q.open === 0);
  tick(1, []); A.setDoor(q.id, 1); tick(1, []);
  const h = -q.wd / 2 - 0.3, bx = q.x + q.nx * 0.8 + (q.nx ? 0 : h), bz = q.z + q.nz * 0.8 + (q.nx ? h : 0);
  const c = A.doorPush(bx, bz, q.nx ? 0 : 3, q.nx ? 3 : 0, 0, 0.36);
  check('daun terbuka didorong dari belakang: menutup', c && c.dir === 0, c);
  A.setDoor(q.id, 0);
  const p = { x: q.x + q.nx * 0.1, z: q.z + q.nz * 0.1 }; A.push(p, 0.36, 0.38, 1.7);
  const n = (p.x - q.x) * q.nx + (p.z - q.z) * q.nz;
  check('tertutup saat ada badan: keluar ke sisinya sendiri', n > 0.36 && n < 0.6, +n.toFixed(2));
}
// celah di dalam rumah: antara perabot dan dinding atau perabot lain harus rapat atau cukup untuk badan (0,76 m)
{
  const FURN = new Set(['crate', 'table', 'shelf', 'sofa', 'bed']); let n = 0; const tight = [];
  for (let k = 1; k <= 80; k++) {
    const kind = k % 4 ? 'dm' : 'br', A = createArena(k * 7919, { R: MAP[kind], kind });
    for (const a of A.solids) {
      const i = FURN.has(a.kind) ? A.buildingAt((a.x0 + a.x1) / 2, (a.z0 + a.z1) / 2) : -1; if (i < 0) continue;
      n++;
      for (const t of A.solids) {
        if (t === a || t.y0 > a.y1 - 0.05 || t.y1 < a.y0 + 0.45) continue;
        const gx = Math.max(t.x0 - a.x1, a.x0 - t.x1), gz = Math.max(t.z0 - a.z1, a.z0 - t.z1), gap = Math.max(gx, gz);
        if (Math.min(gx, gz) < -0.05 && gap > 0.12 && gap < 0.8) tight.push([k * 7919, kind, a.kind, t.kind, +gap.toFixed(2)]);
      }
    }
  }
  check(`tidak ada celah sempit di sekitar ${n} perabot`, n > 1000 && !tight.length, tight.slice(0, 4));
}
process.exit(fail ? 1 : 0);
