// Memanggang model Forma (assets/*.forma) menjadi src/models.data.js: normal halus di tepi serong, AO per titik,
// posisi 16 bit. Jalankan setelah mengubah model: npm run models
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const root = path.join(path.dirname(new URL(import.meta.url).pathname), '..');
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'riso-models-'));
const CREASE = Math.cos((52 * Math.PI) / 180);

// Urutan bahan = indeks di shader (src/models.js: MATS).
export const MATS = ['shell', 'dark', 'mid', 'steel', 'accent', 'glow', 'rubber', 'glass', 'lens', 'glove', 'sleeve',
  'skin', 'hair', 'shirt', 'shirt2', 'pants', 'vest', 'helm', 'pack', 'packb', 'boot', 'sole', 'visor', 'accent2'];
const BONES = ['hips', 'chest', 'head', 'uarmL', 'farmL', 'uarmR', 'farmR', 'thighL', 'shinL', 'footL', 'thighR', 'shinR', 'footR', 'gun'];
const GRP = { base: 0, vest: 1, helm: 2, hair: 3 };

function loadForma(name, edit) {
  const out = path.join(tmp, name + '.glb');
  let src = path.join(root, 'assets', name + '.forma');
  if (edit) { const t = path.join(tmp, name + '.forma'); fs.writeFileSync(t, edit(fs.readFileSync(src, 'utf8'))); src = t; }
  execFileSync(process.execPath, [path.join(root, 'node_modules/.bin/forma-3d'), 'eval', '--strict', '--scene', '--out', out, src], { stdio: ['ignore', 'ignore', 'inherit'] });
  const buf = fs.readFileSync(out), jl = buf.readUInt32LE(12), G = JSON.parse(buf.toString('utf8', 20, 20 + jl)), bin = buf.subarray(28 + jl);
  const SIZE = { 5121: 1, 5123: 2, 5125: 4, 5126: 4 }, NC = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };
  const acc = (i) => {
    const a = G.accessors[i], v = G.bufferViews[a.bufferView], nc = NC[a.type], sz = SIZE[a.componentType], st = v.byteStride || nc * sz, o0 = (v.byteOffset || 0) + (a.byteOffset || 0);
    const r = new Array(a.count * nc);
    for (let k = 0; k < a.count; k++) for (let c = 0; c < nc; c++) { const o = o0 + k * st + c * sz; r[k * nc + c] = a.componentType === 5126 ? bin.readFloatLE(o) : a.componentType === 5125 ? bin.readUInt32LE(o) : a.componentType === 5123 ? bin.readUInt16LE(o) : bin[o]; }
    return r;
  };
  const parts = [];
  const visit = (ni, par) => {
    const n = G.nodes[ni];
    const t = (n.translation || [0, 0, 0]).map((v, i) => v + par.t[i]), s = (n.scale || [1, 1, 1]).map((v, i) => v * par.s[i]);
    let q = n.rotation || [0, 0, 0, 1];
    if (par.q[3] !== 1 && q[3] === 1) q = par.q;
    if (n.mesh !== undefined) {
      const m = G.meshes[n.mesh];
      for (const p of m.primitives) {
        const P = acc(p.attributes.POSITION), I = p.indices !== undefined ? acc(p.indices) : P.map((_, i) => i).slice(0, P.length / 3);
        parts.push({ name: n.name || m.name, mat: p.material !== undefined ? G.materials[p.material].name : '', P, I, t, s, q });
      }
    }
    (n.children || []).forEach((c) => visit(c, { t, s, q }));
  };
  G.scenes[G.scene || 0].nodes.forEach((n) => visit(n, { t: [0, 0, 0], s: [1, 1, 1], q: [0, 0, 0, 1] }));
  return parts;
}

// glTF: y ke atas. Di game: depan = -z, kanan = +x. Forma X (depan) tetap x di glTF, Forma Y (kiri) menjadi -z.
const toGame = (x, y, z) => [z, y, -x];
function trisOf(p) {
  const rotq = (v) => { const [x, y, z, w] = p.q, [a, b, c] = v; const ix = w * a + y * c - z * b, iy = w * b + z * a - x * c, iz = w * c + x * b - y * a, iw = -x * a - y * b - z * c; return [ix * w - iw * x - iy * z + iz * y, iy * w - iw * y - iz * x + ix * z, iz * w - iw * z - ix * y + iy * x]; };
  const V = [];
  for (let i = 0; i < p.P.length; i += 3) { const v = rotq([p.P[i] * p.s[0], p.P[i + 1] * p.s[1], p.P[i + 2] * p.s[2]]); V.push(toGame(v[0] + p.t[0], v[1] + p.t[1], v[2] + p.t[2])); }
  const T = [];
  for (let i = 0; i < p.I.length; i += 3) T.push([V[p.I[i]], V[p.I[i + 1]], V[p.I[i + 2]]]);
  return T;
}
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const len = (a) => Math.hypot(a[0], a[1], a[2]);
const mirror = (T) => T.map(([a, b, c]) => [[-a[0], a[1], a[2]], [-c[0], c[1], c[2]], [-b[0], b[1], b[2]]]);

// normal berbobot luas, dipisah di sudut tajam: bidang besar tetap rata, tepi serong terlihat membulat
function corners(T) {
  const key = (v) => v.map((c) => Math.round(c * 2e4)).join();
  const F = T.map((t) => { const n = cross(sub(t[1], t[0]), sub(t[2], t[0])), l = len(n); return { t, l, n: l > 1e-12 ? n.map((c) => c / l) : null }; }).filter((f) => f.n);
  const at = new Map();
  for (const f of F) for (const v of f.t) { const k = key(v); if (!at.has(k)) at.set(k, []); at.get(k).push(f); }
  return F.map((f) => f.t.map((v) => {
    const s = [0, 0, 0];
    for (const g of at.get(key(v))) if (dot(g.n, f.n) > CREASE) for (let c = 0; c < 3; c++) s[c] += g.n[c] * g.l;
    const l = len(s);
    return { p: v, n: l > 1e-12 ? s.map((c) => c / l) : f.n };
  }));
}

// ---- AO: sinar pendek ke belahan bola, lewat BVH
function bvh(T) {
  const items = T.map((t) => { const lo = [0, 1, 2].map((c) => Math.min(t[0][c], t[1][c], t[2][c])), hi = [0, 1, 2].map((c) => Math.max(t[0][c], t[1][c], t[2][c])); return { t, lo, hi, m: lo.map((v, c) => (v + hi[c]) / 2) }; });
  const make = (a) => {
    const lo = [0, 1, 2].map((c) => Math.min(...a.map((i) => i.lo[c]))), hi = [0, 1, 2].map((c) => Math.max(...a.map((i) => i.hi[c])));
    if (a.length <= 4) return { lo, hi, a };
    const ax = [0, 1, 2].sort((x, y) => hi[y] - lo[y] - (hi[x] - lo[x]))[0];
    a.sort((x, y) => x.m[ax] - y.m[ax]);
    return { lo, hi, l: make(a.slice(0, a.length >> 1)), r: make(a.slice(a.length >> 1)) };
  };
  return make(items);
}
function rayTri(o, d, [a, b, c]) {
  const e1 = sub(b, a), e2 = sub(c, a), h = cross(d, e2), k = dot(e1, h);
  if (Math.abs(k) < 1e-12) return Infinity;
  const f = 1 / k, s = sub(o, a), u = f * dot(s, h);
  if (u < 0 || u > 1) return Infinity;
  const q = cross(s, e1), v = f * dot(d, q);
  if (v < 0 || u + v > 1) return Infinity;
  const t = f * dot(e2, q);
  return t > 1e-5 ? t : Infinity;
}
function nearest(n, o, d, max) {
  let t0 = 0, t1 = max;
  for (let c = 0; c < 3; c++) { const i = 1 / (d[c] || 1e-12); let a = (n.lo[c] - o[c]) * i, b = (n.hi[c] - o[c]) * i; if (a > b) [a, b] = [b, a]; t0 = Math.max(t0, a); t1 = Math.min(t1, b); }
  if (t0 > t1) return max;
  if (n.a) { for (const i of n.a) max = Math.min(max, rayTri(o, d, i.t)); return max; }
  return nearest(n.r, o, d, nearest(n.l, o, d, max));
}
const DIRS = Array.from({ length: 48 }, (_, i) => { const z = 1 - (i + 0.5) / 48, r = Math.sqrt(1 - z * z), a = i * 2.399963; return [r * Math.cos(a), r * Math.sin(a), z]; });
function ao(tree, p, n, dist) {
  const up = Math.abs(n[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0]; let x = cross(up, n); const l = len(x); x = x.map((c) => c / l); const y = cross(n, x);
  const o = p.map((c, i) => c + n[i] * dist * 0.02);
  let s = 0, w = 0;
  for (const d of DIRS) { const r = [0, 1, 2].map((c) => x[c] * d[0] + y[c] * d[1] + n[c] * d[2]); const t = nearest(tree, o, r, dist); s += d[2] * (t / dist); w += d[2]; }
  return s / w;
}

// ---- menulis: i16 posisi ×3, u8 a, u8 b, i8 normal ×3, u8 AO = 12 byte per titik
function pack(list, occ, dist) {
  const tree = bvh(occ);
  let m = 0;
  for (const c of list) for (const v of c.tri) for (const q of v.p) m = Math.max(m, Math.abs(q));
  const scale = m / 32767, map = new Map(), verts = [], idx = [], cache = new Map();
  for (const c of list) for (const v of c.tri) {
    const q = v.p.map((x) => Math.round(x / scale)), nn = v.n.map((x) => Math.round(x * 127)), ak = q.join() + nn.join();
    if (!cache.has(ak)) cache.set(ak, Math.round(255 * Math.min(1, Math.max(0, ao(tree, v.p, v.n, dist)))));
    const k = ak + '|' + c.a + '|' + c.b;
    if (!map.has(k)) { map.set(k, verts.length); verts.push([q, c.a, c.b, nn, cache.get(ak)]); }
    idx.push(map.get(k));
  }
  if (verts.length > 65535) throw new Error('terlalu banyak titik untuk indeks 16 bit');
  const b = Buffer.alloc(verts.length * 12 + idx.length * 2);
  verts.forEach(([q, A, B, nn, o], i) => { const p = i * 12; q.forEach((x, c) => b.writeInt16LE(x, p + c * 2)); b[p + 6] = A; b[p + 7] = B; nn.forEach((x, c) => b.writeInt8(x, p + 8 + c)); b[p + 11] = o; });
  idx.forEach((x, i) => b.writeUInt16LE(x, verts.length * 12 + i * 2));
  return { scale, n: verts.length, i: idx.length, data: b.toString('base64') };
}
const matId = (p, where) => { const i = MATS.indexOf(p.mat); if (i < 0) throw new Error(`${where}: bahan "${p.mat}" tidak dikenal (bagian ${p.name})`); return i; };

// senjata: bagian bergerak disimpan sebagai rentang indeks sendiri
const MOVING = { pistol: ['slide', 'mag', 'hammer'], ar: ['mag', 'bolt', 'charge'], shotgun: ['pump', 'bolt'], amr: ['bolt', 'mag'], smg: ['mag', 'bolt', 'charge'], revolver: ['mag', 'hammer'], dmr: ['mag', 'bolt'] };
const out = {}, farGuns = [];
for (const w of Object.keys(MOVING)) {
  const parts = loadForma(w), groups = new Map(), occ = [];
  for (const p of parts) {
    const T = trisOf(p); if (p.mat !== 'glass') occ.push(...T);
    const mv = MOVING[w].find((m) => p.name === m || p.name.startsWith(m + '_')) || (p.name.startsWith('rear') ? 'rear' : 'base');
    const g = p.mat === 'glass' ? 'glass' : mv;
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(...corners(T).map((tri) => ({ tri, a: matId(p, w), b: 0 })));
  }
  const list = [], ranges = {};
  for (const [g, l] of groups) { ranges[g] = [list.length * 3, l.length * 3]; list.push(...l); }
  out[w] = { ...pack(list, occ, 0.05), ranges };
  farGuns.push({ w, parts });
  process.stdout.write(`${w}: ${list.length} segitiga\n`);
}
{
  const parts = loadForma('hands'), list = [], ranges = {}, occ = { r: [], l: [], fist: [], arm: [] };
  const by = { r: [], l: [], fist: [], arm: [] };
  for (const p of parts) { const k = p.name.split('_')[0], T = trisOf(p); occ[k].push(...T); by[k].push(...corners(T).map((tri) => ({ tri, a: matId(p, 'hands'), b: 0 }))); }
  for (const k of ['r', 'l', 'fist', 'arm']) { ranges[k] = [list.length * 3, by[k].length * 3]; list.push(...by[k]); }
  // tangan kanan dan kiri dibuat di titik yang sama, jadi AO dihitung per tangan
  const packed = {};
  for (const k of ['r', 'l', 'fist', 'arm']) packed[k] = pack(by[k], occ[k], 0.04);
  Object.assign(out, { handR: packed.r, handL: packed.l, fist: packed.fist, arm: packed.arm });
  process.stdout.write(`tangan: ${list.length} segitiga\n`);
}
// badan dekat, dan versi jauh: sisi lebih sedikit, tanpa detail kecil, senjata tinggal siluetnya
const FAR_BODY_SKIP = ['chest_zip', 'hips_belt', 'hips_pouch', 'uarm_band', 'thigh_strap', 'head_ear', 'vest_pouch', 'pack_pocket', 'helm_brim', 'foot_sole', 'hand_fing', 'farm_elbow', 'shin_pad'];
const FAR_GUN_KEEP = ['frame', 'slide', 'grip', 'upper', 'lower', 'guard', 'mag', 'rear', 'barrel', 'body', 'shroud', 'pump', 'tube_', 'scope_', 'body_low', 'sidep', 'rear_pad', 'rear_cheek', 'slide_cap', 'mag_base', 'clamp_', 'choke'];
for (const [key, far] of [['body', false], ['bodyFar', true]]) {
  const parts = loadForma('body', far ? (t) => t.replaceAll('segs=12', 'segs=8').replaceAll('ball(r, n=12)', 'ball(r, n=8)') : null).filter((p) => !far || !FAR_BODY_SKIP.includes(p.name));
  const list = [], occ = [];
  const SIDE = { uarm: 'uarm', farm: 'farm', hand: 'farm', thigh: 'thigh', shin: 'shin', foot: 'foot' };
  const ROOT = { hips: 'hips', chest: 'chest', vest: 'chest', pack: 'chest', head: 'head', helm: 'head' };
  for (const p of parts) {
    const k = p.name.split('_')[0], T = trisOf(p), a = matId(p, 'body');
    const grp = k === 'vest' ? GRP.vest : k === 'helm' ? GRP.helm : p.mat === 'hair' ? GRP.hair : GRP.base;
    const put = (tris, bone) => { if (grp === GRP.base) occ.push(...tris); list.push(...corners(tris).map((tri) => ({ tri, a, b: BONES.indexOf(bone) | (grp << 4) }))); };
    if (ROOT[k]) put(T, ROOT[k]);
    else if (SIDE[k]) { put(T, SIDE[k] + 'L'); put(mirror(T), SIDE[k] + 'R'); } else throw new Error('tulang tidak dikenal: ' + p.name);
  }
  out[key] = pack(list, occ, 0.09);
  process.stdout.write(`${key}: ${list.length} segitiga\n`);
}
// senjata di tangan pemain lain: siluet dan panel besar saja, melekat di tulang "gun"
for (const { w, parts } of farGuns) {
  const list = [], occ = [];
  for (const p of parts.filter((q) => FAR_GUN_KEEP.includes(q.name))) { const T = trisOf(p); occ.push(...T); list.push(...corners(T).map((tri) => ({ tri, a: matId(p, w), b: BONES.indexOf('gun') }))); }
  out[w + 'Far'] = pack(list, occ, 0.05);
  process.stdout.write(`${w} di tangan pemain lain: ${list.length} segitiga\n`);
}
const body = Object.entries(out).map(([k, v]) => `  ${k}: ${JSON.stringify(v)},`).join('\n');
fs.writeFileSync(path.join(root, 'src/models.data.js'), `// Dibuat oleh tools/bake_models.mjs dari assets/*.forma. Jangan diedit tangan: ubah modelnya, lalu "npm run models".\nexport const DATA = {\n${body}\n};\n`);
fs.rmSync(tmp, { recursive: true });
process.stdout.write(`OK src/models.data.js ${(fs.statSync(path.join(root, 'src/models.data.js')).size / 1024).toFixed(0)} KB\n`);
