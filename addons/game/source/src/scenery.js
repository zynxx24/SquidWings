import * as THREE from 'three';
import { LIGHT } from './models.js';
import { mkRng } from './arena.js';
import { buildGround } from './ground.js';

// Isi peta yang diam. Cahaya dihitung sekali per titik (arah matahari, terhalang atau tidak, celah gelap), jadi
// fragment shader hanya menulis warna dan kabut: biaya per piksel hampir nol, penting di layar 1440p dan 4K.
// Tanah dan bayangannya ada di ground.js.

export const SUN = new THREE.Vector3(-0.46, 0.76, -0.46).normalize();
const TILE = 96;

class Geo {
  constructor() { this.p = []; this.n = []; this.c = []; this.l = []; this.ix = []; this.k = 0; }
  v(x, y, z, nx, ny, nz, rgb, ao, sun) {
    this.p.push(x, y, z); this.n.push(nx * 127, ny * 127, nz * 127, 0); this.c.push(rgb[0], rgb[1], rgb[2], 255); this.l.push(ao * 255, sun * 255);
    return this.k++;
  }
  quad(a, b, c, d) { this.ix.push(a, b, c, a, c, d); }
  build(mat) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(this.p, 3));
    g.setAttribute('normal', new THREE.BufferAttribute(new Int8Array(this.n), 4, true));
    g.setAttribute('color', new THREE.BufferAttribute(new Uint8Array(this.c), 4, true));
    g.setAttribute('aL', new THREE.BufferAttribute(new Uint8Array(this.l), 2, true));
    g.setIndex(this.k > 65535 ? new THREE.Uint32BufferAttribute(this.ix, 1) : new THREE.Uint16BufferAttribute(this.ix, 1));
    g.computeBoundingSphere();
    return new THREE.Mesh(g, mat);
  }
}

const VERT = `
attribute vec2 aL;
uniform vec3 uSun, uSunCol, uSky, uGnd;
varying vec3 vC;
#include <fog_pars_vertex>
void main(){
  vec3 N = normal, base = color.rgb * color.rgb * (color.rgb * 0.305 + 0.695);
  float d = max(dot(N, uSun), 0.0);
  vC = base * (mix(uGnd, uSky, N.y * 0.5 + 0.5) * aL.x * 1.02 + uSunCol * d * aL.y * (0.5 + 0.5 * aL.x) * 1.12);
  vec4 mvPosition = viewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const FRAG = `
varying vec3 vC;
#include <common>
#include <fog_pars_fragment>
void main(){
  gl_FragColor = vec4(vC, 1.0);
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;

const rgbOf = (hex) => [(hex >> 16) & 255, (hex >> 8) & 255, hex & 255];
const shade = (c, k) => [Math.min(255, c[0] * k), Math.min(255, c[1] * k), Math.min(255, c[2] * k)];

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
  const fogU = () => THREE.UniformsUtils.clone(THREE.UniformsLib.fog);
  const mat = new THREE.ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, vertexColors: true, fog: true, uniforms: { ...fogU(), ...LIGHT } });
  const R = mkRng(91);
  const tiles = new Map();
  const at = (x, z) => {
    const k = Math.floor(x / TILE) + ',' + Math.floor(z / TILE);
    let t = tiles.get(k);
    if (!t) tiles.set(k, (t = new Geo()));
    return t;
  };
  const lit = (x, y, z, nx, ny, nz) => (nx * SUN.x + ny * SUN.y + nz * SUN.z <= 0 ? 0 : arena.ray(x + nx * 0.06, y + ny * 0.06, z + nz * 0.06, SUN.x, SUN.y, SUN.z, 40) === Infinity ? 1 : 0);

  // kotak dengan sudut dipapas (b) dan gradasi gelap di dekat tanah; cuts = ketinggian tambahan untuk gradasi
  function box(G, x0, x1, y0, y1, z0, z1, rgb, { b = 0, aoLo = 0.62, aoHi = 1, cuts = [], top = 1, bottom = y0 > 0.3, sun = true } = {}) {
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

  const hashCol = (x) => [0xff7a3c, 0x3f6fe0, 0xf2c14a][Math.abs(Math.floor(x * 7)) % 3];
  const INK = rgbOf(0x2a2d42), PAPER = rgbOf(0xf4f7ff);
  for (const s of arena.solids) {
    const G = at((s.x0 + s.x1) / 2, (s.z0 + s.z1) / 2), rgb = rgbOf(s.col), w = s.x1 - s.x0, d = s.z1 - s.z0;
    if (s.kind === 'wall') box(G, s.x0, s.x1, s.y0, s.y1, s.z0, s.z1, rgb, { cuts: [0.8, 2.7], aoLo: 0.58, aoHi: 0.82, bottom: s.y0 > 0.3 });
    else if (s.kind === 'roof') { box(G, s.x0, s.x1, s.y0, s.y1, s.z0, s.z1, rgb, { b: 0.1, bottom: true }); }
    else if (s.kind === 'crate') {
      // peti: panel sedikit masuk, bingkai di rusuk
      const t = 0.09, i = 0.035, y0 = s.y0, y1 = s.y1, F = shade(rgb, 0.82);
      box(G, s.x0 + i, s.x1 - i, y0, y1 - i, s.z0 + i, s.z1 - i, rgb, { aoLo: 0.7, bottom: false });
      for (const [a, b2] of [[s.x0, s.x0 + t], [s.x1 - t, s.x1]]) for (const [c, e] of [[s.z0, s.z0 + t], [s.z1 - t, s.z1]]) box(G, a, b2, y0, y1, c, e, F, { bottom: false });
      for (const [a, b2] of [[y0, y0 + t], [y1 - t, y1]]) {
        for (const [c, e] of [[s.z0, s.z0 + t], [s.z1 - t, s.z1]]) box(G, s.x0 + t, s.x1 - t, a, b2, c, e, F, { aoLo: 0.75 });
        for (const [c, e] of [[s.x0, s.x0 + t], [s.x1 - t, s.x1]]) box(G, c, e, a, b2, s.z0 + t, s.z1 - t, F, { aoLo: 0.75 });
      }
    } else if (s.kind === 'rock') rock(G, s, rgb);
    else if (s.kind === 'barrier') {
      // pembatas jalan: kaki lebar, badan menyempit
      const lx = w > d, y = s.y1;
      box(G, s.x0, s.x1, 0, 0.24, s.z0, s.z1, rgb, { b: 0.05 });
      if (lx) box(G, s.x0 + 0.04, s.x1 - 0.04, 0.24, y, s.z0 + 0.11, s.z1 - 0.11, rgb, { b: 0.05, aoLo: 0.8, cuts: [0.7] });
      else box(G, s.x0 + 0.11, s.x1 - 0.11, 0.24, y, s.z0 + 0.04, s.z1 - 0.04, rgb, { b: 0.05, aoLo: 0.8, cuts: [0.7] });
    } else if (s.kind === 'tank') {
      const cx = (s.x0 + s.x1) / 2, cz = (s.z0 + s.z1) / 2, r = w / 2 + 0.06, h = s.y1, D = shade(rgb, 0.78);
      lathe(G, cx, cz, [[r, 0], [r, 0.12], [r * 0.97, 0.16], [r * 0.97, h * 0.48], [r, h * 0.5], [r, h * 0.54], [r * 0.97, h * 0.56], [r * 0.97, h - 0.2], [r * 0.9, h - 0.05], [r * 0.5, h + 0.06], [0.001, h + 0.08]], 18, rgb, { flat: true });
      lathe(G, cx, cz, [[r * 0.22, h], [r * 0.22, h + 0.22], [0.001, h + 0.24]], 10, D, { yb: -1, flat: true });
      box(G, cx + r - 0.04, cx + r + 0.05, 0.1, h, cz - 0.2, cz - 0.15, INK, {}); box(G, cx + r - 0.04, cx + r + 0.05, 0.1, h, cz + 0.15, cz + 0.2, INK, {});
      for (let y = 0.35; y < h - 0.1; y += 0.34) box(G, cx + r - 0.02, cx + r + 0.04, y, y + 0.04, cz - 0.15, cz + 0.15, INK, {});
    } else if (s.kind !== 'trunk') box(G, s.x0, s.x1, s.y0, s.y1, s.z0, s.z1, rgb, { b: 0.04 });
  }
  for (const v of arena.vis) if (v.y > 3 && v.h > 1) {
    // toren air di atap: kaki besi, badan bergelang
    const G = at(v.x, v.z), y = v.y - v.h / 2, r = 0.5, c = rgbOf(hashCol(v.x)), W = [[r * 0.9, y + 0.32], [r, y + 0.4]];
    for (let i = 0; i < 3; i++) W.push([r, y + 0.58 + i * 0.26], [r * 0.95, y + 0.61 + i * 0.26], [r, y + 0.64 + i * 0.26]);
    lathe(G, v.x, v.z, [[0.001, y + 0.32], ...W, [r * 0.8, y + 1.34], [r * 0.3, y + 1.44], [r * 0.28, y + 1.52], [0.001, y + 1.54]], mobile ? 12 : 18, c, { flat: true });
    for (const [ox, oz] of [[-0.36, -0.36], [0.36, -0.36], [-0.36, 0.36], [0.36, 0.36]]) box(G, v.x + ox - 0.035, v.x + ox + 0.035, y, y + 0.36, v.z + oz - 0.035, v.z + oz + 0.035, INK, { aoLo: 1 });
  } else if (v.y > 3) box(at(v.x, v.z), v.x - v.w / 2, v.x + v.w / 2, v.y - v.h / 2, v.y + v.h / 2, v.z - v.d / 2, v.z + v.d / 2, rgbOf(v.col), { b: Math.min(0.04, v.h / 4), bottom: true });
  // kusen jendela dan pintu, lis bawah dinding
  for (const b of arena.buildings) {
    const G = at(b.cx, b.cz), trim = b.roofCol === 0x1e212b ? rgbOf(0x627acf) : shade(rgbOf(b.roofCol), 0.92);
    // kaki dinding, tiang sudut, talang, dan panel atap; semuanya menempel tipis di dinding yang padat
    const wall = rgbOf(b.wallCol), foot = shade(wall, 0.66), post = shade(wall, 1.06), hw = b.w / 2 + 0.175, hd = b.d / 2 + 0.175, door = b.ops.find((o) => o.k === 'door');
    for (const [ax, f, L, n] of [['x', b.cz - hd, hw, -1], ['x', b.cz + hd, hw, 1], ['z', b.cx - hw, hd, -1], ['z', b.cx + hw, hd, 1]]) {
      const gap = door && door.ax === ax && Math.abs(f - door.f) < 0.3 ? [door.p - door.wd / 2 - 0.1, door.p + door.wd / 2 + 0.1] : null, lo = Math.min(f, f + n * 0.045), hi = Math.max(f, f + n * 0.045);
      const put = (u0, u1, y0, y1, c) => { if (u1 - u0 < 0.05) return; if (ax === 'x') box(G, b.cx + u0, b.cx + u1, y0, y1, lo, hi, c, { bottom: y0 > 0.3 }); else box(G, lo, hi, y0, y1, b.cz + u0, b.cz + u1, c, { bottom: y0 > 0.3 }); };
      for (const [u0, u1] of gap ? [[-L, gap[0]], [gap[1], L]] : [[-L, L]]) put(u0, u1, 0, 0.42, foot);
      put(-L, -L + 0.24, 0.42, 3.2, post); put(L - 0.24, L, 0.42, 3.2, post); put(-L + 0.24, L - 0.24, 2.98, 3.2, shade(wall, 0.84));
    }
    for (let i = 0, n = Math.max(3, Math.round(b.w / 1.1)); i < n; i++) { const x = b.cx - b.w / 2 + (i + 0.5) * (b.w / n); box(G, x - 0.05, x + 0.05, 3.5, 3.56, b.cz - b.d / 2 - 0.2, b.cz + b.d / 2 + 0.2, shade(rgbOf(b.roofCol), 0.82), { aoLo: 1 }); }
    for (const o of b.ops || []) {
      const f = 0.1, e = 0.06 + 0.35 / 2, a0 = o.p - o.wd / 2, a1 = o.p + o.wd / 2;
      const bar = (u0, u1, y0, y1) => { if (o.ax === 'x') box(G, b.cx + u0, b.cx + u1, y0, y1, o.f - e, o.f + e, trim, { bottom: true }); else box(G, o.f - e, o.f + e, y0, y1, b.cz + u0, b.cz + u1, trim, { bottom: true }); };
      const t = 0.015; // menonjol sedikit ke dalam bukaan, supaya tidak berebut piksel dengan sisi dinding
      bar(a0 - f, a0 + t, o.y0, o.y1 + f); bar(a1 - t, a1 + f, o.y0, o.y1 + f); bar(a0 + t, a1 - t, o.y1 - t, o.y1 + f);
      if (o.k === 'win') { if (o.ax === 'x') box(G, b.cx + a0 - f * 1.6, b.cx + a1 + f * 1.6, o.y0 - 0.09, o.y0 + t, o.f - e - 0.07, o.f + e + 0.07, PAPER, { bottom: true }); else box(G, o.f - e - 0.07, o.f + e + 0.07, o.y0 - 0.09, o.y0 + t, b.cz + a0 - f * 1.6, b.cz + a1 + f * 1.6, PAPER, { bottom: true }); }
      else {
        // kanopi kecil di atas pintu, lampu di sampingnya, dan anak tangga
        const lx = b.door.x + (o.ax === 'x' ? o.wd / 2 + 0.45 : b.door.nx * 0.24), lz = b.door.z + (o.ax === 'x' ? b.door.nz * 0.24 : o.wd / 2 + 0.45);
        box(G, lx - 0.07, lx + 0.07, 1.95, 2.2, lz - 0.07, lz + 0.07, rgbOf(0xffe08a), { b: 0.02, aoLo: 1 }); box(G, lx - 0.09, lx + 0.09, 2.2, 2.25, lz - 0.09, lz + 0.09, INK, { aoLo: 1 });
        const n = b.door.nx || b.door.nz, o0 = Math.min(o.f, o.f + n * 1.0), o1 = Math.max(o.f, o.f + n * 1.0);
        if (o.ax === 'x') box(G, b.cx + a0 - 0.35, b.cx + a1 + 0.35, 2.62, 2.74, o0, o1, trim, { bottom: true }); else box(G, o0, o1, 2.62, 2.74, b.cz + a0 - 0.35, b.cz + a1 + 0.35, trim, { bottom: true });
      }
    }
  }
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
  for (const b of arena.buildings) {
    const c = rgbOf([0xc94f6d, 0x4f6fc9, 0xd99a3c, 0x4a9c86][b.g % 4]), l = b.w * 0.26, w = b.d * 0.26;
    flat(b.cx, b.cz, 1, 0, l, w, 0.02, c); flat(b.cx, b.cz, 1, 0, l - 0.14, w - 0.14, 0.028, shade(c, 1.35)); flat(b.cx, b.cz, 1, 0, l - 0.24, w - 0.24, 0.036, c);
  }
  const blobLow = (G, x, y, z, r, rgb, sun) => { const { p, ix } = r > 0.1 ? SMALL : TINY, k = G.k; for (let i = 0; i < p.length; i += 3) G.v(x + p[i] * r, Math.max(0, y + p[i + 1] * r), z + p[i + 2] * r, p[i], p[i + 1], p[i + 2], rgb, 0.65 + 0.35 * Math.max(0, p[i + 1]), sun); for (const i of ix) G.ix.push(k + i); };
  // rumput pendek dan kerikil: hanya hiasan, tidak menutupi pemain
  const nT = Math.round(Math.min(arena.R * arena.R * 0.055, mobile ? 2600 : 7000)), TC = [0x7cc6a3, 0x5fb091, 0xa5dfb6, 0x4fa58e, 0xb6e3a8].map(rgbOf), FL = [0xff8fb8, 0xffd23f, 0xffffff, 0xff7a4a].map(rgbOf);
  for (let i = 0; i < nT; i++) {
    const a = R() * 6.283, r = Math.sqrt(R()) * (arena.R + 6), x = Math.cos(a) * r, z = Math.sin(a) * r;
    if (arena.blockedAt(x, z, 0.35, 0, 1) || arena.roads.some((q) => { const dx = q.x1 - q.x0, dz = q.z1 - q.z0, l2 = dx * dx + dz * dz, u = Math.max(0, Math.min(1, ((x - q.x0) * dx + (z - q.z0) * dz) / l2)); return Math.hypot(x - q.x0 - dx * u, z - q.z0 - dz * u) < 2.4; })) continue;
    if (arena.buildings.some((b) => Math.abs(x - b.cx) < b.w / 2 + 0.3 && Math.abs(z - b.cz) < b.d / 2 + 0.3)) continue;
    const G = at(x, z), c = TC[(R() * TC.length) | 0], s = lit(x, 0.1, z, 0, 1, 0);
    for (let k = 0, m = 3 + ((R() * 3) | 0); k < m; k++) {
      const b = R() * 6.283, w = 0.022 + R() * 0.02, h = 0.13 + R() * 0.17, ox = x + (R() - 0.5) * 0.28, oz = z + (R() - 0.5) * 0.28, cx = Math.cos(b) * w, cz = Math.sin(b) * w, lx = (R() - 0.5) * 0.14, lz = (R() - 0.5) * 0.14;
      const p = G.v(ox - cx, 0, oz - cz, 0, 1, 0, c, 0.62, s), q = G.v(ox + cx, 0, oz + cz, 0, 1, 0, c, 0.62, s), t = G.v(ox + lx, h, oz + lz, 0, 1, 0, c, 1.0, s);
      G.ix.push(p, q, t, q, p, t);
    }
    // bunga, dan semak setinggi lutut yang tidak bisa menyembunyikan orang
    if (i % 9 === 0) { const f = FL[(R() * 4) | 0]; for (let j = 0; j < 3; j++) blobLow(G, x + (R() - 0.5) * 0.7, 0.2 + R() * 0.12, z + (R() - 0.5) * 0.7, 0.055, f, s); }
    if (i % 23 === 0 && !arena.blockedAt(x, z, 0.8, 0, 1)) for (let j = 0; j < 3; j++) blobLow(G, x + (R() - 0.5) * 0.8, 0.14, z + (R() - 0.5) * 0.8, 0.26 + R() * 0.14, leafC[(R() * 4) | 0], s);
  }
  const out = [];
  for (const G of tiles.values()) {
    const m = G.build(mat), bs = m.geometry.boundingSphere;
    m.matrixAutoUpdate = false;
    out.push({ m, x: bs.center.x, z: bs.center.z, r: bs.radius });
    group.add(m);
  }
  const ground = buildGround(arena, SUN, mobile);
  group.add(ground);
  return { tiles: out, ground };
}
