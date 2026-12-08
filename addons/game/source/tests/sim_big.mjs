// Simulasi AI tanpa render: 49 bot di peta battle royale besar dan 15 bot di arena tarung (dengan respawn).
// Mengukur biaya CPU per update dan memastikan bot tidak tersangkut di dinding. Pakai: node tests/sim_big.mjs
import { createArena, MAP, FH } from '../src/arena.js';
import { BotSim } from '../src/ai.js';
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + '  ' + JSON.stringify(info)); if (!ok) fail++; };
function run(kind, seed) {
  const A = createArena(seed, { R: MAP[kind], kind });
  let kills = 0, far = 0, shots = 0, longest = 0, doors = 0;
  const sim = new BotSim(A, { death: () => { kills++; }, door: () => { doors++; }, shot: (b, x0, y0, z0, x1, y1, z1, k, p) => { if (p || !b.tgt) return; shots++; const d = Math.hypot(b.tgt.x - b.x, b.tgt.z - b.z); if (d >= 110) far++; longest = Math.max(longest, d); } });
  sim.setDiff(1);
  sim.spawn(kind === 'br' ? 49 : 15, { air: kind === 'br' });
  const start = sim.bots.map((b) => b.wid);
  sim.pl.alive = false; sim.pl.x = 9999; sim.pl.z = 9999;
  const zone = { cx: 0, cz: 0, r: A.R + 60 };
  const dt = 1 / 30, T = kind === 'br' ? 240 : 180;
  let t = 0, worst = 0, stuck = 0, samples = 0, respawns = 0, up = 0, frozen = 0, armed60 = 0, guns = {};
  const floors = new Set(), last = new Map();
  const t0 = performance.now();
  while (t < T) {
    t += dt;
    const a = performance.now();
    sim.update(dt, { zone, next: null, zoneSoon: false, drops: [] });
    worst = Math.max(worst, performance.now() - a);
    if (kind === 'dm') for (const b of sim.bots) if (!b.alive && b.deathT > 4) { sim.respawn(b); respawns++; }
    for (const b of sim.bots) if (b.alive && b.air <= 0) {
      samples++; if (A.blockedAt(b.x, b.z, 0.25, b.y + 0.4, b.y + 1.6)) stuck++;
      if (b.y > 2.5) { up++; floors.add(Math.round(b.y / FH)); }
      // ingin berjalan, tetapi 8 detik tidak berpindah = macet sungguhan
      const l = last.get(b) || { x: b.x, y: b.y, z: b.z, t };
      if (!b.desired || Math.hypot(b.x - l.x, b.z - l.z) > 0.8 || Math.abs(b.y - l.y) > 0.5 || b.state === 'engage') { last.set(b, { x: b.x, y: b.y, z: b.z, t }); } else { last.set(b, l); if (t - l.t > 8) { frozen++; last.delete(b); if (process.env.V) console.log(seed, b.state, b.x.toFixed(1), b.y.toFixed(1), b.z.toFixed(1), A.buildingAt(b.x, b.z), JSON.stringify(b.nav), JSON.stringify(b.goal)); } }
    }
    if (t >= 60 && t - dt < 60) { const on = sim.bots.filter((b) => b.alive); armed60 = on.filter((b) => b.wid !== 'fist').length / on.length; for (const b of on) guns[b.wid] = (guns[b.wid] || 0) + 1; }
  }
  const avg = (performance.now() - t0) / (T / dt);
  const top = Math.max(...sim.bots.map((b) => b.kills));
  return { seed, avg: +avg.toFixed(3), worst: +worst.toFixed(2), kills, respawns, top, stuck: +(100 * stuck / samples).toFixed(2), alive: sim.alive(), atas: +(100 * up / samples).toFixed(1), lantai: [...floors].sort().join(), macet: frozen, pintu: doors, tembakan: shots, jauh: far, terjauh: Math.round(longest), bersenjata60: +armed60.toFixed(2), start, guns };
}
for (const seed of [5, 31, 900]) {
  const { start, guns, ...br } = run('br', seed);
  check('BR 49 bot di peta 420 m: AI < 1 ms per update, tidak di dalam dinding', br.avg < 1 && br.stuck < 0.5, br);
  check('BR: mendarat tanpa senjata, lalu hampir semua menemukan senjata, tidak ada AMR', start.every((w) => w === 'fist') && br.bersenjata60 > 0.8 && !guns.amr, guns);
  check('BR: bot naik ke lantai atas, membuka pintu, tidak macet, menembak dari 110 m lebih', br.atas > 2 && br.pintu > 50 && br.macet <= 2 && br.jauh > 0, { atas: br.atas, pintu: br.pintu, macet: br.macet, jauh: br.jauh, terjauh: br.terjauh });
}
const { start: s2, guns: g2, ...dm } = run('dm', 5);
check('DM 15 bot + respawn: kill terus terjadi', dm.kills > 20 && dm.respawns > 15 && dm.alive >= 10 && dm.macet <= 2 && dm.stuck < 0.5, dm);
check('DM: semua bot bersenjata, tanpa AMR', !s2.includes('fist') && !s2.includes('amr') && !g2.amr, g2);
console.log(`   perkiraan laju: pemimpin ${dm.top} kill dalam 3 menit simulasi`);
process.exit(fail ? 1 : 0);
