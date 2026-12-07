// Menyerang port game seperti orang iseng di internet. Port ini yang dibagikan ke teman, jadi isi lain SquidWings tidak boleh
// terlihat dari sini. Pakai: node tests/attack_test.mjs
import http from 'node:http';
import { startServer } from './server.mjs';
const srv = await startServer(), U = new URL(srv.url), sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let fail = 0;
const check = (name, ok, info) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + '  ' + JSON.stringify(info)); if (!ok) fail++; };
const raw = (path, method = 'GET', headers = {}) => new Promise((ok) => { const q = http.request({ host: U.hostname, port: U.port, path, method, headers }, (r) => { let n = 0; r.on('data', (d) => (n += d.length)); r.on('end', () => ok({ s: r.statusCode, n, h: r.headers })); }); q.on('error', (e) => ok({ s: 0, e: e.message })); q.end(); });
const page = await raw('/game/play');
check('halaman game terbuka dengan header keamanan', page.s === 200 && /script-src 'self'/.test(page.h['content-security-policy'] || '') && page.h['x-content-type-options'] === 'nosniff', { s: page.s, csp: (page.h['content-security-policy'] || '').slice(0, 60) });
const leak = [];
for (const p of ['/api/sessions', '/api/cache', '/ws', '/chat', '/static/app.js', '/static/game/../../../.env', '/static/game/%2e%2e/%2e%2e/.env', '/static/game/..%2f..%2fweb/app.py', '//etc/passwd', '/game/play/../../api/cache', '/a/x/', '/static/game/', '/.git/config', '/game/../api/mt5']) { const r = await raw(p); if (r.s < 300 && r.s !== 0) leak.push([p, r.s, r.n]); }
check('tidak ada yang lain bisa dibuka dari port game', leak.length === 0, leak);
const wrong = []; for (const m of ['POST', 'PUT', 'DELETE', 'PATCH']) { const r = await raw('/game/play', m); if (r.s < 400) wrong.push([m, r.s]); }
check('hanya GET dan HEAD', wrong.length === 0, wrong);

// satu orang membuat room terus menerus
const W = `ws://${U.host}/game/ws`, open = () => new Promise((ok, no) => { const w = new WebSocket(W); w.rooms = []; w.seen = []; w.onmessage = (e) => { if (typeof e.data !== 'string') return; const m = JSON.parse(e.data); w.seen.push(m.t + (m.why ? ':' + m.why : '')); if (m.t === 'on') w.rooms = m.rooms; }; w.onopen = () => ok(w); w.onerror = no; });
const bad = await open(), good = await open(); let peak = 0;
for (let i = 0; i < 40; i++) { bad.send(JSON.stringify({ t: 'join', mode: i % 2 ? 'dm' : 'br', make: true, size: 50, name: '<img src=x onerror=alert(1)>' })); await sleep(320); peak = Math.max(peak, good.rooms.length); }
await sleep(600);
good.send(JSON.stringify({ t: 'join', mode: 'dm', name: 'Baik' })); await sleep(700);
check('spam room: paling banyak satu room per orang, pemain lain tetap bisa masuk', peak <= 2 && good.seen.includes('room'), { peak, kabar: [...new Set(good.seen)] });
const nm = good.rooms.map((r) => r.owner).join('|');
check('nama dibersihkan', !/[<>="()]/.test(nm), nm);
// 60 sambungan dari satu alamat: dibatasi 40
let okN = 0; const more = []; for (let i = 0; i < 60; i++) { try { more.push(await open()); okN++; } catch { /* ditolak */ } }
check('sambungan per alamat dibatasi', okN <= 40, { diterima: okN });
for (const w of [...more, bad, good]) w.close();
await sleep(500);
check('server masih sehat', (await raw('/game/play')).s === 200, {});
srv.stop(); process.exit(fail ? 1 : 0);
