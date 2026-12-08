// Data emas untuk server mabar: peta, sinar, dan badan menurut kode game. Uji Go (go/internal/mabar) harus
// memberi jawaban yang sama persis. Jalankan ulang setelah mengubah arena.js atau hitBody: npm run golden
import fs from 'node:fs';
import { createArena, mkRng, MAP, FH } from '../src/arena.js';
import { WIDS, hitBody, dmgAt } from '../src/ai.js';
import { mapSum } from '../src/net.js';

const maps = [];
for (const [kind, seeds] of [['dm', [1500, 1507, 1515]], ['br', [1000, 1007, 1015]]]) {
  for (const seed of seeds) {
    const a = createArena(seed, { R: MAP[kind], kind });
    const rnd = mkRng(seed ^ 0x5a5a), rays = [], boxes = [];
    for (let i = 0; i < 160; i++) {
      const o = [(rnd() - 0.5) * a.R * 1.6, 0.4 + rnd() * 9, (rnd() - 0.5) * a.R * 1.6];
      const th = rnd() * 6.28, ph = (rnd() - 0.6) * 0.5, d = [Math.cos(th) * Math.cos(ph), Math.sin(ph), Math.sin(th) * Math.cos(ph)];
      const t = a.ray(...o, ...d, 400);
      rays.push([...o, ...d, t === Infinity ? -1 : t]);
      const x = (rnd() - 0.5) * a.R, z = (rnd() - 0.5) * a.R, y = rnd() * 11;
      boxes.push([x, z, y, a.blockedAt(x, z, 0.45, y, y + 1.5) ? 1 : 0, a.floorAt(x, z, 0.3, y)]);
    }
    const routes = []; // rute bot dari pintu ke lantai teratas, di beberapa bangunan
    for (let i = 0; i < a.buildings.length; i += 9) { const b = a.buildings[i]; routes.push({ b: i, f: b.nf - 1, up: a.route(-1, 0, 0, 0, i, b.nf - 1).map((p) => [p.x, p.z]), lip: b.nf > 1 ? a.route(i, FH, ...Object.values(b.at(b.su0 * 1.7, b.sv0 * (b.IV - 0.7))), -1, 0).map((p) => [p.x, p.z]) : [], mid: a.route(i, 1.3, b.cx, b.cz, -1, 0).map((p) => [p.x, p.z]), down: a.route(i, (b.nf - 1) * FH, b.cx + 1, b.cz, -1, 0).map((p) => [p.x, p.z]) }); }
    maps.push({ kind, seed, sum: mapSum(a), solids: a.solids.length, buildings: a.buildings.length, trees: a.trees.length, doors: a.doors.length, loot: a.loot.map((p) => [p.x, p.y, p.z, p.b, p.gun ? 1 : 0]).slice(0, 40), lootN: a.loot.length, rays, boxes, routes });
  }
}
const rnd = mkRng(77), bodies = [];
for (let i = 0; i < 300; i++) {
  const e = { x: rnd() * 4 - 2, y: rnd() * 2, z: -5 - rnd() * 20, crouch: rnd() < 0.3 ? 1 : 0, sc: 1.12 };
  const o = [0, 1.6, 0], t = [e.x + (rnd() - 0.5) * 1.2 - o[0], e.y + rnd() * 2.2 - o[1], e.z - o[2]], l = Math.hypot(...t), d = t.map((v) => v / l);
  const h = hitBody(e, ...o, ...d);
  bodies.push([e.x, e.y, e.z, e.crouch, ...d, h ? h.t : -1, h && h.head ? 1 : 0]);
}
const dmg = [];
for (const [i, w] of WIDS.entries()) for (const d of [1, 20, 60, 110, 350]) dmg.push([i, d, dmgAt(w, d, false), dmgAt(w, d, true)]);
const out = new URL('../../../../go/internal/mabar/testdata/golden.json', import.meta.url);
fs.mkdirSync(new URL('.', out), { recursive: true });
fs.writeFileSync(out, JSON.stringify({ maps, bodies, dmg }));
process.stdout.write(`OK ${maps.length} peta, ${bodies.length} badan\n`);
