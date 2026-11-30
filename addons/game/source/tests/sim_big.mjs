// Simulasi AI tanpa render: 49 bot di peta battle royale besar dan 15 bot di arena tarung (dengan respawn).
// Mengukur biaya CPU per update dan memastikan bot tidak tersangkut di dinding. Pakai: node tests/sim_big.mjs
import { createArena, MAP } from '../src/arena.js';
import { BotSim } from '../src/ai.js';
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + '  ' + JSON.stringify(info)); if (!ok) fail++; };
function run(kind) {
  const A = createArena(5, { R: MAP[kind], kind });
  let kills = 0;
  const sim = new BotSim(A, { death: () => { kills++; } });
  sim.setDiff(1);
  sim.spawn(kind === 'br' ? 49 : 15, { air: kind === 'br' });
  sim.pl.alive = false; sim.pl.x = 9999; sim.pl.z = 9999;
  const zone = { cx: 0, cz: 0, r: A.R + 60 };
  const dt = 1 / 30, T = kind === 'br' ? 240 : 180;
  let t = 0, worst = 0, stuck = 0, samples = 0, respawns = 0;
  const t0 = performance.now();
  while (t < T) {
    t += dt;
    const a = performance.now();
    sim.update(dt, { zone, next: null, zoneSoon: false, drops: [] });
    worst = Math.max(worst, performance.now() - a);
    if (kind === 'dm') for (const b of sim.bots) if (!b.alive && b.deathT > 4) { sim.respawn(b); respawns++; }
    for (const b of sim.bots) if (b.alive && b.air <= 0) { samples++; if (A.blockedAt(b.x, b.z, 0.25, 0.25, 1.7)) stuck++; }
  }
  const avg = (performance.now() - t0) / (T / dt);
  const top = Math.max(...sim.bots.map((b) => b.kills));
  return { avg: +avg.toFixed(3), worst: +worst.toFixed(2), kills, respawns, top, stuck: +(100 * stuck / samples).toFixed(2), alive: sim.alive() };
}
const br = run('br');
check('BR 49 bot di peta 420 m: AI < 1 ms per update', br.avg < 1 && br.stuck < 0.5, br);
const dm = run('dm');
check('DM 15 bot + respawn: kill terus terjadi', dm.kills > 20 && dm.respawns > 15 && dm.alive >= 10, dm);
console.log(`   perkiraan laju: pemimpin ${dm.top} kill dalam 3 menit simulasi`);
process.exit(fail ? 1 : 0);
