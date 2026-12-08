import * as THREE from 'three';
import { mkRng } from './arena.js';
import { buildGround } from './ground.js';
import { drawHouses } from './houses.js';
import { Geo, LAY, rgbOf, shade, surfaceMaterial } from './surface.js';

// Isi peta yang diam. Cahaya dihitung sekali per titik (arah matahari, terhalang atau tidak, celah gelap), jadi
// fragment shader hanya mengalikan warna dengan satu pola (surface.js): murah, penting di layar 1440p dan 4K.
// Tanah dan bayangannya ada di ground.js, bangunan di houses.js.

export const SUN = new THREE.Vector3(-0.46, 0.76, -0.46).normalize();
const TILE = 96, FINE = 48; // petak cangkang, dan petak hiasan kecil yang hanya digambar dari dekat

// bola satuan dengan titik dipakai bersama
function ball(detail) {
  const a = new THREE.IcosahedronGeometry(1, detail).attributes.position.array, seen = new Map(), p = [], ix = [];
  for (let i = 0; i < a.length; i += 3) {
    const key = a[i].toFixed(3) + ',' + a[i + 1].toFixed(3) + ',' + a[i + 2].toFixed(3);
    if (!seen.has(key)) { seen.set(key, p.length / 3); p.push(a[i], a[i + 1], a[i + 2]); }
    ix.push(seen.get(key));
  }
  return { p, ix };
}
const SMALL = ball(1), TINY = ball(0);

export function buildScenery(arena, group, { mobile = false } = {}) {
  const mat = surfaceMaterial(mobile);
  const R = mkRng(91);
  const tiles = new Map(), fines = new Map();
  const tile = (map, size) => (x, z) => {
    const k = Math.floor(x / size) + ',' + Math.floor(z / size);
    let t = map.get(k);
    if (!t) map.set(k, (t = new Geo()));
    return t;
  };
  const at = tile(tiles, TILE), fine = tile(fines, FINE);
  const lit = (x, y, z, nx, ny, nz) => (nx * SUN.x + ny * SUN.y + nz * SUN.z <= 0 ? 0 : arena.ray(x + nx * 0.06, y + ny * 0.06, z + nz * 0.06, SUN.x, SUN.y, SUN.z, 40) === Infinity ? 1 : 0);

  // kotak dengan sudut dipapas (b) dan gradasi gelap di dekat tanah; cuts = ketinggian tambahan untuk gradasi
  function box(G, x0, x1, y0, y1, z0, z1, rgb, { b = 0, aoLo = 0.62, aoHi = 1, cuts = [], top = 1, bottom = y0 > 0.3, sun = true, lay = 0 } = {}) {
    G.lay = lay;
    const ys = [y0 + (y0 > 0.3 ? b : 0), ...cuts.filter((c) => c > y0 + 0.05 && c < y1 - b - 0.05), y1 - b];
    const ao = (y) => { const g = Math.min(1, y / 0.8); return (aoLo + (1 - aoLo) * g) * (y > y1 - 0.5 && aoHi < 1 ? aoHi : 1); };
    const X0 = x0 + b, X1 = x1 - b, Z0 = z0 + b, Z1 = z1 - b;
    const side = (ax, az, bx, bz, nx, nz) => {
      let pa = -1, pb = -1;
      for (const y of ys) {
        const ma = [ax + (bx - ax) * 0.04, az + (bz - az) * 0.04], mb = [bx - (bx - ax) * 0.04, bz - (bz - az) * 0.04], yy = Math.max(y, 0.05) - (y === ys[ys.length - 1] ? 0.05 : 0);
        const a = G.v(ax, y, az, nx, 0, nz, rgb, ao(y), sun ? lit(ma[0], yy, ma[1], nx, 0, nz) : 0), c = G.v(bx, y, bz, nx, 0, nz, rgb, ao(y), sun ? lit(mb[0], yy, mb[1], nx, 0, nz) : 0);
        if (pa >= 0) G.quad(pa, pb, c, a);
        pa = a; pb = c;
      }
    };
    side(X0, z1, X1, z1, 0, 1); side(X1, z0, X0, z0, 0, -1); side(x1, Z1, x1, Z0, 1, 0); side(x0, Z0, x0, Z1, -1, 0);
    const T = shade(rgb, top), ts = sun ? lit((x0 + x1) / 2, y1, (z0 + z1) / 2, 0, 1, 0) : 0, ta = 1;
    G.quad(G.v(X0, y1, Z1, 0, 1, 0, T, ta, ts), G.v(X1, y1, Z1, 0, 1, 0, T, ta, ts), G.v(X1, y1, Z0, 0, 1, 0, T, ta, ts), G.v(X0, y1, Z0, 0, 1, 0, T, ta, ts));
    if (bottom) G.quad(G.v(X0, y0, Z0, 0, -1, 0, rgb, 0.7, 0), G.v(X1, y0, Z0, 0, -1, 0, rgb, 0.7, 0), G.v(X1, y0, Z1, 0, -1, 0, rgb, 0.7, 0), G.v(X0, y0, Z1, 0, -1, 0, rgb, 0.7, 0));
    if (b > 0) {
      const q = 0.7071, E = shade(rgb, 1.14), yl = y1 - b, yb = ys[0];
      // rusuk atas
      const e = (p1, p2, p3, p4, n) => { const s = ts; G.quad(G.v(...p1, ...n, E, 1, s), G.v(...p2, ...n, E, 1, s), G.v(...p3, ...n, E, 1, s), G.v(...p4, ...n, E, 1, s)); };
      e([X0, yl, z1], [X1, yl, z1], [X1, y1, Z1], [X0, y1, Z1], [0, q, q]); e([X1, yl, z0], [X0, yl, z0], [X0, y1, Z0], [X1, y1, Z0], [0, q, -q]);
      e([x1, yl, Z1], [x1, yl, Z0], [X1, y1, Z0], [X1, y1, Z1], [q, q, 0]); e([x0, yl, Z0], [x0, yl, Z1], [X0, y1, Z1], [X0, y1, Z0], [-q, q, 0]);
      // rusuk tegak + sudut atas
      for (const [ax, az, bx, bz, tx, tz, nx, nz] of [[X1, z1, x1, Z1, X1, Z1, q, q], [x1, Z0, X1, z0, X1, Z0, q, -q], [X0, z0, x0, Z0, X0, Z0, -q, -q], [x0, Z1, X0, z1, X0, Z1, -q, q]]) {
        const s = sun ? lit((ax + bx) / 2, (yb + yl) / 2, (az + bz) / 2, nx, 0, nz) : 0;
        G.quad(G.v(ax, yb, az, nx, 0, nz, E, ao(yb), s), G.v(bx, yb, bz, nx, 0, nz, E, ao(yb), s), G.v(bx, yl, bz, nx, 0, nz, E, 1, s), G.v(ax, yl, az, nx, 0, nz, E, 1, s));
        G.ix.push(G.v(ax, yl, az, nx, 0.5, nz, E, 1, s), G.v(bx, yl, bz, nx, 0.5, nz, E, 1, s), G.v(tx, y1, tz, nx, 0.5, nz, E, 1, s));
      }
    }
    G.lay = 0;
  }
  // benda putar: profil [[r, y], ...] dari bawah ke atas, normal halus
  function lathe(G, cx, cz, prof, n, rgb, { jit = 0, sun = 1, aoLo = 0.65, ry = 0, yb = 0, flat = false } = {}) {
    const J = Array.from({ length: n }, () => 1 + (R() - 0.5) * jit);
    for (let i = 0; i + 1 < prof.length; i++) {
      const [r0, y0] = prof[i], [r1, y1] = prof[i + 1], sl = Math.hypot(r1 - r0, y1 - y0) || 1, ny = (r0 - r1) / sl, nr = (y1 - y0) / sl;
      const base = G.k;
      for (let k = 0; k <= n; k++) {
        const a = ry + (k / n) * Math.PI * 2, c = Math.cos(a), s = Math.sin(a), j = J[k % n];
        for (const [r, y] of [[r0, y0], [r1, y1]]) G.v(cx + c * r * j, y, cz + s * r * j, c * nr, ny, s * nr, rgb, y - yb < 0.05 ? aoLo : flat ? 0.95 : i % 2 && r === r0 ? 0.72 : 1, sun);
      }
      for (let k = 0; k < n; k++) { const q = base + k * 2; G.ix.push(q, q + 1, q + 2, q + 2, q + 1, q + 3); }
    }
  }
  // batu: bola yang dipahat agar pas di kotak tabrakannya, permukaan bersegi
  const ICO = new THREE.IcosahedronGeometry(1, 1).attributes.position.array;
  function rock(G, s, rgb) {
    const cx = (s.x0 + s.x1) / 2, cz = (s.z0 + s.z1) / 2, hx = (s.x1 - s.x0) / 2, hz = (s.z1 - s.z0) / 2, h = s.y1, P = [];
    const off = new Map();
    for (let i = 0; i < ICO.length; i += 3) {
      let x = ICO[i], y = ICO[i + 1], z = ICO[i + 2];
      const key = x.toFixed(2) + y.toFixed(2) + z.toFixed(2);
      let o = off.get(key); if (!o) off.set(key, (o = 0.9 + R() * 0.22));
      // dari bola menuju kotak bersudut tumpul
      const m = Math.max(Math.abs(x), Math.abs(y), Math.abs(z)), k = (0.45 + 0.55 / m) * o;
      P.push(cx + x * k * hx, Math.max(0, Math.min(h, h * 0.42 + y * k * h * 0.6)), cz + z * k * hz);
    }
    for (let i = 0; i < P.length; i += 9) {
      const ux = P[i + 3] - P[i], uy = P[i + 4] - P[i + 1], uz = P[i + 5] - P[i + 2], vx = P[i + 6] - P[i], vy = P[i + 7] - P[i + 1], vz = P[i + 8] - P[i + 2];
      let nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx; const l = Math.hypot(nx, ny, nz);
      if (l < 1e-5) continue;
      nx /= l; ny /= l; nz /= l;
      const sh = shade(rgb, 0.94 + R() * 0.12);
      G.ix.push(...[0, 3, 6].map((q) => G.v(P[i + q], P[i + q + 1], P[i + q + 2], nx, ny, nz, sh, 0.6 + 0.4 * Math.min(1, P[i + q + 1] / 0.7), 1)));
    }
  }

  const INK = rgbOf(0x2a2d42), PAPER = rgbOf(0xf4f7ff), WOOD = { lay: LAY.wood }, CON = { lay: LAY.concrete };
  for (const s of arena.solids) {
    const cx = (s.x0 + s.x1) / 2, cz = (s.z0 + s.z1) / 2, w = s.x1 - s.x0, d = s.z1 - s.z0, G = at(cx, cz), rgb = rgbOf(s.col);
    if (s.kind === 'crate') {
      // peti: panel sedikit masuk, bingkai di rusuk
      const t = 0.09, i = 0.035, y0 = s.y0, y1 = s.y1, inside = arena.buildingAt(cx, cz) >= 0, H = inside ? fine(cx, cz) : G, F = shade(rgb, 0.82), sun = !inside;
      box(H, s.x0 + i, s.x1 - i, y0, y1 - i, s.z0 + i, s.z1 - i, rgb, { aoLo: 0.7, bottom: false, sun, ...WOOD });
      for (const [a, b2] of [[s.x0, s.x0 + t], [s.x1 - t, s.x1]]) for (const [c, e] of [[s.z0, s.z0 + t], [s.z1 - t, s.z1]]) box(H, a, b2, y0, y1, c, e, F, { bottom: false, sun });
      for (const [a, b2] of [[y0, y0 + t], [y1 - t, y1]]) {
        for (const [c, e] of [[s.z0, s.z0 + t], [s.z1 - t, s.z1]]) box(H, s.x0 + t, s.x1 - t, a, b2, c, e, F, { aoLo: 0.75, sun });
        for (const [c, e] of [[s.x0, s.x0 + t], [s.x1 - t, s.x1]]) box(H, c, e, a, b2, s.z0 + t, s.z1 - t, F, { aoLo: 0.75, sun });
      }
    } else if (s.kind === 'rock') { G.lay = LAY.plaster; rock(G, s, rgb); G.lay = 0; }
    else if (s.kind === 'barrier') {
      // pembatas jalan: kaki lebar, badan menyempit
      const lx = w > d, y = s.y1;
      box(G, s.x0, s.x1, 0, 0.24, s.z0, s.z1, rgb, { b: 0.05, ...CON });
      if (lx) box(G, s.x0 + 0.04, s.x1 - 0.04, 0.24, y, s.z0 + 0.11, s.z1 - 0.11, rgb, { b: 0.05, aoLo: 0.8, cuts: [0.7], ...CON });
      else box(G, s.x0 + 0.11, s.x1 - 0.11, 0.24, y, s.z0 + 0.04, s.z1 - 0.04, rgb, { b: 0.05, aoLo: 0.8, cuts: [0.7], ...CON });
      // garis peringatan di punggungnya
      box(fine(cx, cz), s.x0 + 0.1, s.x1 - 0.1, y - 0.02, y + 0.03, s.z0 + 0.1, s.z1 - 0.1, rgbOf(0xe88a55), { aoLo: 1 });
    } else if (s.kind === 'tank') {
      const r = w / 2 + 0.06, h = s.y1, C = rgbOf(0x5f86c4), D = shade(C, 0.78);
      lathe(G, cx, cz, [[r, 0], [r, 0.12], [r * 0.97, 0.16], [r * 0.97, h * 0.48], [r, h * 0.5], [r, h * 0.54], [r * 0.97, h * 0.56], [r * 0.97, h - 0.2], [r * 0.9, h - 0.05], [r * 0.5, h + 0.06], [0.001, h + 0.08]], 18, C, { flat: true });
      lathe(G, cx, cz, [[r * 0.22, h], [r * 0.22, h + 0.22], [0.001, h + 0.24]], 10, D, { yb: -1, flat: true });
      const H = fine(cx, cz);
      box(H, cx + r - 0.04, cx + r + 0.05, 0.1, h, cz - 0.2, cz - 0.15, INK, {}); box(H, cx + r - 0.04, cx + r + 0.05, 0.1, h, cz + 0.15, cz + 0.2, INK, {});
      for (let y = 0.35; y < h - 0.1; y += 0.34) box(H, cx + r - 0.02, cx + r + 0.04, y, y + 0.04, cz - 0.15, cz + 0.15, INK, {});
    }
  }
  drawHouses(arena, { base: at, fine, box, lathe, lit, mobile });
  // pohon: cemara, kelapa di pinggir pulau, dan pohon rindang. Satu kelompok memakai jenis yang sama.
  const BARK = rgbOf(0x6b4f5c), PALMBARK = rgbOf(0xb08d78), NUT = rgbOf(0x8a5a3c), leafC = [0x2f9e7e, 0x43b088, 0x1f8a78, 0x5dbb7f].map(rgbOf), palmC = [0x37a875, 0x58bd74].map(rgbOf);
  const hash = (x, z) => { const v = Math.sin(x * 127.1 + z * 311.7) * 43758.5453; return v - Math.floor(v); };
  const CROWN = ball(mobile ? 1 : 2);
  const blob = (G, x, y, z, rx, ry, rgb, B = CROWN) => {
    const ph = R() * 6, k = G.k, A = B.p;
    for (let i = 0; i < A.length; i += 3) {
      const X = A[i], Y = A[i + 1], Z = A[i + 2], w = 1 + 0.09 * Math.sin(X * 5 + ph) * Math.cos(Z * 5 + Y * 4 + ph), up = Y * 0.5 + 0.5;
      G.v(x + X * rx * w, y + Y * ry * w, z + Z * rx * w, X, Y, Z, shade(rgb, 0.9 + 0.2 * up), 0.6 + 0.4 * up, 1);
    }
    for (const i of B.ix) G.ix.push(k + i);
  };
  const palm = (G, t, h) => {
    const a = hash(t.z, t.x) * 6.283, bx = Math.cos(a) * h * 0.1, bz = Math.sin(a) * h * 0.1, n = 7, S = 7, rings = [];
    for (let i = 0; i <= S; i++) {
      const u = i / S, r = 0.19 - 0.09 * u + (i === 0 ? 0.09 : 0), ring = [];
      for (let j = 0; j <= n; j++) { const b = (j / n) * 6.283, c = Math.cos(b), s = Math.sin(b); ring.push(G.v(t.x + bx * u * u + c * r, h * u, t.z + bz * u * u + s * r, c, 0.1, s, shade(PALMBARK, i % 2 ? 0.86 : 1.04), 0.6 + 0.4 * Math.min(1, u * 3), 1)); }
      rings.push(ring);
    }
    for (let i = 0; i < S; i++) for (let j = 0; j < n; j++) G.ix.push(rings[i][j], rings[i + 1][j], rings[i][j + 1], rings[i][j + 1], rings[i + 1][j], rings[i + 1][j + 1]);
    const tx = t.x + bx, tz = t.z + bz, F = 9, L = h * 0.42;
    for (let f = 0; f < F; f++) {
      const b = a + (f / F) * 6.283 + (hash(f, t.x) - 0.5) * 0.4, c = Math.cos(b), s = Math.sin(b), lift = 0.5 + hash(f, t.z) * 0.35, rgb = palmC[f % 2];
      let p = null;
      for (let i = 0; i <= 5; i++) {
        const u = i / 5, r = L * u, y = h + L * (lift * u - 1.05 * u * u), w = L * 0.17 * Math.sin(Math.min(1, u * 1.15 + 0.12) * 2.9), x = tx + c * r, z = tz + s * r, d = w * 0.45, e = shade(rgb, 0.85 + u * 0.35);
        const q = [G.v(x - s * w, y - d, z + c * w, -s * 0.5, 0.8, c * 0.5, e, 0.8, 1), G.v(x, y, z, 0, 1, 0, shade(e, 1.1), 0.95, 1), G.v(x + s * w, y - d, z - c * w, s * 0.5, 0.8, -c * 0.5, e, 0.8, 1)];
        if (p) for (const k of [0, 1]) G.ix.push(p[k], q[k], p[k + 1], p[k + 1], q[k], q[k + 1], p[k], p[k + 1], q[k], p[k + 1], q[k + 1], q[k]);
        p = q;
      }
    }
    for (let i = 0; i < 3; i++) blob(G, tx + Math.cos(a + i * 2.1) * 0.2, h - 0.2, tz + Math.sin(a + i * 2.1) * 0.2, 0.15, 0.17, NUT, SMALL);
    t.shade = [[0.1, 0, h, bx, bz], [L * 0.62, h * 0.97, h * 0.97]];
  };
  const leafy = (G, t, h) => {
    const r = h * 0.3, c = leafC[(hash(t.x, t.z) * 4) | 0];
    lathe(G, t.x, t.z, [[0.33, 0], [0.22, 0.35], [0.18, h * 0.55]], 8, BARK, { flat: true });
    blob(G, t.x, h * 0.66, t.z, r, r * 0.82, c);
    for (let i = 0; i < 4; i++) { const a = i * 1.571 + hash(t.z, i) * 1.2, q = r * (0.5 + hash(i, t.x) * 0.22); blob(G, t.x + Math.cos(a) * r * 0.72, h * (0.58 + hash(i, t.z) * 0.16), t.z + Math.sin(a) * r * 0.72, q, q * 0.85, shade(c, 0.92 + i * 0.05)); }
    t.shade = [[0.2, 0, h * 0.5], [r * 1.2, h * 0.55, h * 0.8]];
  };
  const pine = (G, t, h) => {
    const k = h / 4, c = rgbOf([0x1f8f82, 0x2a7f8f, 0x3a6fb0][(hash(t.x, t.z) * 3) | 0]), n = mobile ? 9 : 12;
    lathe(G, t.x, t.z, [[0.3, 0], [0.21, 0.3], [0.17, h * 0.5]], 8, BARK, { flat: true });
    const tier = (r, y, hh, m) => lathe(G, t.x, t.z, [[r * 0.35, y + 0.12 * k], [r, y], [r * 0.46, y + hh * 0.55], [0.001, y + hh]], n, shade(c, m), { jit: 0.22, ry: R() * 6, yb: -9, sun: 1 });
    tier(1.2 * k, h * 0.26, h * 0.34, 0.88); tier(0.98 * k, h * 0.42, h * 0.32, 0.98); tier(0.74 * k, h * 0.57, h * 0.3, 1.08); tier(0.46 * k, h * 0.73, h * 0.29, 1.2);
    t.shade = [[0.2, 0, h * 0.4], [1.1 * k, h * 0.3, h * 0.45], [0.7 * k, h * 0.55, h * 0.7], [0.3 * k, h * 0.8, h * 0.95]];
  };
  for (const t of arena.trees) {
    const rim = Math.hypot(t.x, t.z) / arena.R, kind = rim > 0.78 ? 0 : hash(Math.floor(t.x / 46), Math.floor(t.z / 46)), G = at(t.x, t.z);
    if (kind < 0.2) palm(G, t, t.h * 1.25); else if (kind < 0.68) leafy(G, t, t.h); else pine(G, t, t.h * 1.12);
  }
  // garis jalan dan karpet: datar, sedikit di atas tanah
  const flat = (x, z, ux, uz, l, w, y, rgb) => {
    const G = at(x, z), c = [[-l, -w], [-l, w], [l, w], [l, -w]].map(([a, b]) => { const X = x + ux * a - uz * b, Z = z + uz * a + ux * b; return G.v(X, y, Z, 0, 1, 0, rgb, 1, lit(X, 0.05, Z, 0, 1, 0)); });
    G.quad(...c);
  };
  for (const r of arena.roads) {
    const l = Math.hypot(r.x1 - r.x0, r.z1 - r.z0), ux = (r.x1 - r.x0) / l, uz = (r.z1 - r.z0) / l;
    for (let t = 3; t < l - 3; t += 4.8) { const x = r.x0 + ux * t, z = r.z0 + uz * t; if (!arena.roads.some((q) => { if (q === r) return false; const dx = q.x1 - q.x0, dz = q.z1 - q.z0, u = Math.max(0, Math.min(1, ((x - q.x0) * dx + (z - q.z0) * dz) / (dx * dx + dz * dz))); return Math.hypot(x - q.x0 - dx * u, z - q.z0 - dz * u) < 4; })) flat(x, z, ux, uz, 1.1, 0.09, 0.02, PAPER); }
  }
  const blobLow = (G, x, y, z, r, rgb, sun) => { const { p, ix } = r > 0.1 ? SMALL : TINY, k = G.k; for (let i = 0; i < p.length; i += 3) G.v(x + p[i] * r, Math.max(0, y + p[i + 1] * r), z + p[i + 2] * r, p[i], p[i + 1], p[i + 2], rgb, 0.65 + 0.35 * Math.max(0, p[i + 1]), sun); for (const i of ix) G.ix.push(k + i); };
  // rumput pendek dan kerikil: hanya hiasan, tidak menutupi pemain
  const nT = Math.round(Math.min(arena.R * arena.R * 0.055, mobile ? 2600 : 7000)), TC = [0x7cc6a3, 0x5fb091, 0xa5dfb6, 0x4fa58e, 0xb6e3a8].map(rgbOf), FL = [0xff8fb8, 0xffd23f, 0xffffff, 0xff7a4a].map(rgbOf);
  for (let i = 0; i < nT; i++) {
    const a = R() * 6.283, r = Math.sqrt(R()) * (arena.R + 6), x = Math.cos(a) * r, z = Math.sin(a) * r;
    if (arena.blockedAt(x, z, 0.35, 0, 1) || arena.roads.some((q) => { const dx = q.x1 - q.x0, dz = q.z1 - q.z0, l2 = dx * dx + dz * dz, u = Math.max(0, Math.min(1, ((x - q.x0) * dx + (z - q.z0) * dz) / l2)); return Math.hypot(x - q.x0 - dx * u, z - q.z0 - dz * u) < 2.4; })) continue;
    if (arena.buildings.some((b) => Math.abs(x - b.cx) < b.w / 2 + 0.3 && Math.abs(z - b.cz) < b.d / 2 + 0.3)) continue;
    const G = fine(x, z), c = TC[(R() * TC.length) | 0], s = lit(x, 0.1, z, 0, 1, 0);
    for (let k = 0, m = 3 + ((R() * 3) | 0); k < m; k++) {
      const b = R() * 6.283, w = 0.022 + R() * 0.02, h = 0.13 + R() * 0.17, ox = x + (R() - 0.5) * 0.28, oz = z + (R() - 0.5) * 0.28, cx = Math.cos(b) * w, cz = Math.sin(b) * w, lx = (R() - 0.5) * 0.14, lz = (R() - 0.5) * 0.14;
      const p = G.v(ox - cx, 0, oz - cz, 0, 1, 0, c, 0.62, s), q = G.v(ox + cx, 0, oz + cz, 0, 1, 0, c, 0.62, s), t = G.v(ox + lx, h, oz + lz, 0, 1, 0, c, 1.0, s);
      G.ix.push(p, q, t, q, p, t);
    }
    // bunga, dan semak setinggi lutut yang tidak bisa menyembunyikan orang
    if (i % 9 === 0) { const f = FL[(R() * 4) | 0]; for (let j = 0; j < 3; j++) blobLow(G, x + (R() - 0.5) * 0.7, 0.2 + R() * 0.12, z + (R() - 0.5) * 0.7, 0.055, f, s); }
    if (i % 23 === 0 && !arena.blockedAt(x, z, 0.8, 0, 1)) for (let j = 0; j < 3; j++) blobLow(G, x + (R() - 0.5) * 0.8, 0.14, z + (R() - 0.5) * 0.8, 0.26 + R() * 0.14, leafC[(R() * 4) | 0], s);
  }
  const out = [], see = mobile ? 62 : 105;
  for (const [map, far] of [[tiles, Infinity], [fines, see]]) for (const G of map.values()) {
    if (!G.ix.length) continue;
    const m = new THREE.Mesh(G.geometry(), mat), bs = m.geometry.boundingSphere;
    m.matrixAutoUpdate = false;
    out.push({ m, x: bs.center.x, z: bs.center.z, r: bs.radius, far });
    group.add(m);
  }
  const ground = buildGround(arena, SUN, mobile);
  group.add(ground);
  return { tiles: out, ground };
}
