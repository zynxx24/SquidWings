// Menyalakan gateway Go asli dengan server Python tiruan, untuk uji mabar lewat browser.
import { execFileSync, spawn } from 'node:child_process';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import fs from 'node:fs';
import path from 'node:path';

const repo = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../../../..');
const freePort = () => new Promise((ok) => { const s = http.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => ok(port)); }); });
// jaringan jelek: tiap potongan data telat lag ms ditambah acak sampai jit ms, urutannya tetap (TCP)
function slowLine(target, lag, jit) {
  return new Promise((ok) => {
    const s = net.createServer((a) => {
      const b = net.connect(target, '127.0.0.1');
      for (const [x, y] of [[a, b], [b, a]]) {
        const q = []; let busy = false;
        const pump = () => { if (busy || !q.length) return; busy = true; setTimeout(() => { busy = false; const now = performance.now(); while (q.length && q[0].t <= now) { const { d } = q.shift(); if (d) y.write(d); else y.end(); } pump(); }, Math.max(0, q[0].t - performance.now())); };
        const push = (d) => { q.push({ d, t: Math.max(q.length ? q[q.length - 1].t : 0, performance.now() + lag + Math.random() * jit) }); pump(); };
        x.on('data', push); x.on('end', () => push(null)); x.on('error', () => y.destroy());
      }
    }).listen(0, '127.0.0.1', () => ok(s));
  });
}
export async function startServer({ lag = 0, jit = 0 } = {}) {
  const port = await freePort(), app = await freePort();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mabar-')), bin = path.join(dir, 'squidwings');
  execFileSync('go', ['build', '-o', bin, './cmd/squidwings'], { cwd: path.join(repo, 'go') });
  // game dibangun dari kode ini ke folder sementara: server yang sedang dipakai orang tidak ikut berubah
  const root = path.join(dir, 'root'), link = (from, to, skip) => { fs.mkdirSync(to, { recursive: true }); for (const f of fs.readdirSync(from)) if (f !== skip) fs.symlinkSync(path.join(from, f), path.join(to, f)); };
  link(repo, root, 'addons'); link(path.join(repo, 'addons'), path.join(root, 'addons'), 'game');
  link(path.join(repo, 'addons/game'), path.join(root, 'addons/game'), 'web'); link(path.join(repo, 'addons/game/web'), path.join(root, 'addons/game/web'), 'static');
  execFileSync(process.execPath, ['build.mjs', '--addon', '--out=' + path.join(root, 'addons/game/web/static')], { cwd: path.join(repo, 'addons/game/source') });
  const py = http.createServer((q, r) => { r.writeHead(q.url.startsWith('/static/game/') ? 200 : 404); r.end(); });
  await new Promise((ok) => py.listen(0, '127.0.0.1', ok));
  const gw = spawn(bin, ['--root', root, '--attach', `http://127.0.0.1:${py.address().port}`, '--port', String(app), '--game-port', String(port)], { stdio: ['ignore', 'ignore', 'pipe'] });
  const stop = () => { gw.kill(); py.close(); fs.rmSync(dir, { recursive: true, force: true }); };
  process.once('exit', stop); // juga saat ujinya gagal di tengah jalan
  let log = '';
  await new Promise((ok, no) => { gw.stderr.on('data', (d) => { log += d; if (/siap di/.test(log)) ok(); }); gw.on('exit', () => no(new Error(log))); });
  const slow = lag ? await slowLine(port, lag, jit) : null;
  if (slow) slow.unref();
  return { url: `http://127.0.0.1:${slow ? slow.address().port : port}/game/play`, log: () => log, stop };
}
