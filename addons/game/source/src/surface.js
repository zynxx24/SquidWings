import * as THREE from 'three';
import { mkRng } from './arena.js';
import { LIGHT } from './models.js';

// Permukaan benda diam: warna per titik dikali satu dari 12 pola (tembok, bata, papan, genteng, ...). Semua pola ada di satu
// tekstur berlapis yang dibuat di sini tanpa unduhan, jadi seluruh kota tetap satu bahan dan satu pengambilan tekstur per piksel.
export const LAY = { none: 0, plaster: 1, brick: 2, siding: 3, concrete: 4, tiles: 5, floor: 6, ceramic: 7, metal: 8, wood: 9, stone: 10, cloth: 11 };
const SIZE = [1, 2.4, 1, 1.2, 3.2, 2, 1.6, 1.6, 1, 1, 1.4, 0.5]; // lebar satu ulangan (m)
const N = 256, FULL = 1.6; // nilai pola 0..1,6 disimpan di 0..255; 1 = warna asli

const smooth = (a, b, x) => { const t = Math.max(0, Math.min(1, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

// derau halus yang bisa diulang tanpa sambungan, n petak per sisi, nilainya -1..1
function noise(R, n) {
  const g = Float32Array.from({ length: n * n }, () => R() * 2 - 1), out = new Float32Array(N * N);
  for (let y = 0; y < N; y++) {
    const fy = (y / N) * n, y0 = fy | 0, ty = smooth(0, 1, fy - y0), r0 = (y0 % n) * n, r1 = ((y0 + 1) % n) * n;
    for (let x = 0; x < N; x++) {
      const fx = (x / N) * n, x0 = fx | 0, tx = smooth(0, 1, fx - x0), x1 = (x0 + 1) % n, a = g[r0 + x0], b = g[r0 + x1], c = g[r1 + x0], d = g[r1 + x1];
      out[y * N + x] = a + (b - a) * tx + (c - a) * ty + (a - b - c + d) * tx * ty;
    }
  }
  return out;
}

function bakeLayers() {
  const R = mkRng(41), big = noise(R, 5), mid = noise(R, 19), fine = noise(R, 90), L = Object.keys(LAY).length, out = new Uint8Array(N * N * 4 * L);
  const rnd = Float32Array.from({ length: 1024 }, () => R()), at = (i, j) => rnd[(((i * 37 + j * 101) % 1024) + 1024) % 1024];
  // serat kayu: derau halus yang ditarik memanjang; x sepanjang serat
  const grain = (x, y, k) => mid[(((y * 3 + k * 53) & 255) * N) + ((x >> 2) & 255)] * 0.6 + fine[(((y * 2 + k * 91) & 255) * N) + ((x >> 3) & 255)] * 0.4;
  const pts = []; for (let j = 0; j < 6; j++) for (let i = 0; i < 5; i++) pts.push([(i + 0.5 + (R() - 0.5) * 0.75) / 5, (j + 0.5 + (R() - 0.5) * 0.6) / 6, 0.8 + R() * 0.35]);
  const cell = (u, v) => {
    let a = 9, b = 9, s = 1;
    for (const p of pts) { let dx = Math.abs(u - p[0]), dy = Math.abs(v - p[1]); if (dx > 0.5) dx = 1 - dx; if (dy > 0.5) dy = 1 - dy; const d = Math.hypot(dx, dy * 1.2); if (d < a) { b = a; a = d; s = p[2]; } else if (d < b) b = d; }
    return [b - a, s];
  };
  // v diukur dari bawah dinding ke atas
  const PAT = {
    none: () => [1, 1, 1],
    plaster: (x, y, o) => { const v = 1 + big[o] * 0.05 + mid[o] * 0.03 + fine[o] * 0.045; return [v, v, v * (1 - Math.max(0, big[o]) * 0.02)]; },
    brick: (x, y, o) => {
      const row = y >> 4, ox = x + (row & 1 ? 32 : 0), bx = (ox >> 6) & 3, px = ox & 63, py = y & 15, e = Math.min(px, 63 - px, (py + 0.5) * 1.1, (15.5 - py) * 1.1), m = 1 - smooth(1, 2.4, e);
      const t = at(bx, row), v = 0.8 + t * 0.34 + fine[o] * 0.09 + (py > 12 ? 0.06 : py < 3 ? -0.07 : 0), warm = at(row, bx + 9) * 0.1;
      return [v + (1.12 - v) * m, (v - warm) + (1.4 - v) * m, (v - warm) + (1.52 - v) * m];
    },
    siding: (x, y, o) => { const k = y >> 5, p = y & 31, v = 0.97 + at(k, 3) * 0.08 + grain(x, y, k) * 0.05 + (p / 31) * 0.05; const s = p < 3 ? 0.62 + p * 0.1 : 1; return [v * s, v * s, v * s * 1.01]; },
    concrete: (x, y, o) => {
      const e = Math.min(x, N - 1 - x, y, N - 1 - y), h = Math.min(Math.hypot(x - 64, y - 64), Math.hypot(x - 192, y - 64), Math.hypot(x - 64, y - 192), Math.hypot(x - 192, y - 192));
      const v = (1 + big[o] * 0.09 + mid[o] * 0.04 + fine[o] * 0.04) * (e < 1.5 ? 0.68 : e < 3 ? 0.92 : 1) * (h < 3 ? 0.7 : 1); return [v, v, v];
    },
    tiles: (x, y, o) => {
      const row = y >> 5, ox = x + (row & 1 ? 16 : 0), k = (ox >> 5) & 7, px = (ox & 31) / 31, py = (y & 31) / 31, t = at(k, row + 5);
      const v = (0.72 + 0.3 * Math.sin(px * Math.PI)) * (0.86 + t * 0.24) * (py < 0.14 ? 0.66 : 0.92 + py * 0.14) + fine[o] * 0.05; return [v, v * (0.96 + t * 0.06), v * 0.97];
    },
    floor: (x, y, o) => {
      const k = y >> 5, ox = x + Math.floor(at(k, 7) * 256), j = (ox >> 7) & 1, px = ox & 127, p = y & 31, t = at(k, j + 20), v = 0.84 + t * 0.26 + grain(ox, y, k + j * 8) * 0.13; const g = p < 1.5 || px < 1.5 ? 0.6 : 1;
      return [v * g, v * g * (0.97 + t * 0.03), v * g * 0.96];
    },
    ceramic: (x, y, o) => { const px = x & 63, py = y & 63, e = Math.min(px, py), t = at(x >> 6, (y >> 6) + 31), v = e < 2 ? 0.74 : 0.97 + t * 0.07 + big[o] * 0.03; return [v, v, v]; },
    metal: (x, y, o) => { const s = Math.sin((x / N) * Math.PI * 20), rust = smooth(0.45, 0.95, big[o] + mid[o] * 0.5), v = 0.92 + s * 0.2 + fine[o] * 0.03; return [v, v * (1 - rust * 0.3), v * (1 - rust * 0.48)]; },
    wood: (x, y, o) => { const k = y >> 6, p = y & 63, t = at(k, 44), v = (0.87 + t * 0.2 + grain(x, y, k) * 0.17) * (p < 2 ? 0.58 : 1); return [v, v * 0.98, v * 0.95]; },
    stone: (x, y, o) => { const [e, s] = cell(x / N, y / N), m = 1 - smooth(0.012, 0.04, e), v = s * (0.96 + mid[o] * 0.08 + fine[o] * 0.07); return [v + (0.66 - v) * m, v + (0.66 - v) * m, v + (0.68 - v) * m]; },
    cloth: (x, y, o) => { const v = 0.97 + (((x >> 2) + (y >> 2)) & 1 ? 0.05 : -0.05) + fine[o] * 0.06; return [v, v, v]; },
  };
  for (const [name, k] of Object.entries(LAY)) for (let y = 0, f = PAT[name], q = k * N * N * 4; y < N; y++) for (let x = 0; x < N; x++, q += 4) {
    const c = f(x, y, y * N + x);
    out[q] = Math.max(0, Math.min(255, (c[0] / FULL) * 255)); out[q + 1] = Math.max(0, Math.min(255, (c[1] / FULL) * 255)); out[q + 2] = Math.max(0, Math.min(255, (c[2] / FULL) * 255)); out[q + 3] = 255;
  }
  const t = new THREE.DataArrayTexture(out, N, N, L);
  Object.assign(t, { format: THREE.RGBAFormat, wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping, magFilter: THREE.LinearFilter, minFilter: THREE.LinearMipmapLinearFilter, generateMipmaps: true, needsUpdate: true });
  t.userData.shared = true; // peta berikutnya memakai yang sama
  return t;
}
let layers = null; // dipakai semua peta, dibuat sekali

const VERT = `
attribute vec4 aL;
uniform vec3 uSun, uSunCol, uSky, uGnd; uniform float uSize[${SIZE.length}];
varying vec3 vC, vT;
#include <fog_pars_vertex>
void main(){
  vec3 N = normal, p = position, base = color.rgb * color.rgb * (color.rgb * 0.305 + 0.695);
  vec3 a = abs(N);
  // pola menempel di bidang datar, tegak, atau miring (atap: baris genteng melintang, menumpuk ke bawah)
  vec2 uv = a.y > 0.97 ? p.xz : a.y > 0.3 ? (a.x > a.z ? vec2(p.z, -p.x * sign(N.x)) : vec2(p.x, -p.z * sign(N.z))) : a.x > a.z ? p.zy : p.xy;
  int k = int(aL.z * 255.0 + 0.5);
  vT = vec3(uv / uSize[k], float(k));
  vec4 w = vec4(p, 1.0);
  #ifdef USE_INSTANCING
    w = instanceMatrix * w; N = normalize(mat3(instanceMatrix) * N);
    #ifdef USE_INSTANCING_COLOR
      base *= instanceColor;
    #endif
  #endif
  float d = max(dot(N, uSun), 0.0);
  vC = base * (mix(uGnd, uSky, N.y * 0.5 + 0.5) * aL.x * 1.02 + uSunCol * d * aL.y * (0.5 + 0.5 * aL.x) * 1.12 + vec3(0.5, 0.4, 0.26) * aL.w * aL.x);
  vec4 mvPosition = viewMatrix * w;
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const FRAG = `
precision highp sampler2DArray;
uniform sampler2DArray uLay;
varying vec3 vC, vT;
#include <common>
#include <fog_pars_fragment>
void main(){
  gl_FragColor = vec4(vC * texture(uLay, vT).rgb * ${FULL.toFixed(2)}, 1.0);
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;
export function surfaceMaterial(mobile) {
  if (!layers) { layers = bakeLayers(); layers.anisotropy = mobile ? 2 : 8; }
  return new THREE.ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, vertexColors: true, fog: true, uniforms: { ...THREE.UniformsUtils.clone(THREE.UniformsLib.fog), ...LIGHT, uLay: { value: layers }, uSize: { value: SIZE } } });
}

export const rgbOf = (hex) => [(hex >> 16) & 255, (hex >> 8) & 255, hex & 255];
export const shade = (c, k) => [Math.min(255, c[0] * k), Math.min(255, c[1] * k), Math.min(255, c[2] * k)];

// Kumpulan titik: posisi, normal, warna, lalu gelap celah, kena matahari, dan pola cahaya lampu (lay dan lamp berlaku untuk titik berikutnya)
export class Geo {
  constructor() { this.room = 512; this.p = new Float32Array(1536); this.n = new Int8Array(2048); this.c = new Uint8ClampedArray(2048); this.l = new Uint8ClampedArray(2048); this.ix = []; this.k = 0; this.lay = 0; this.lamp = 0; }
  grow() { this.room *= 2; for (const q of ['p', 'n', 'c', 'l']) { const o = this[q], a = new o.constructor(o.length * 2); a.set(o); this[q] = a; } }
  v(x, y, z, nx, ny, nz, rgb, ao, sun) {
    if (this.k === this.room) this.grow();
    const { p, n, c, l, k } = this, i = k * 3, j = k * 4;
    p[i] = x; p[i + 1] = y; p[i + 2] = z;
    n[j] = nx * 127; n[j + 1] = ny * 127; n[j + 2] = nz * 127;
    c[j] = rgb[0]; c[j + 1] = rgb[1]; c[j + 2] = rgb[2]; c[j + 3] = 255;
    l[j] = ao * 255; l[j + 1] = sun * 255; l[j + 2] = this.lay; l[j + 3] = this.lamp * 255;
    return this.k++;
  }
  quad(a, b, c, d) { this.ix.push(a, b, c, a, c, d); }
  geometry() {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(this.p.slice(0, this.k * 3), 3));
    g.setAttribute('normal', new THREE.BufferAttribute(this.n.slice(0, this.k * 4), 4, true));
    g.setAttribute('color', new THREE.BufferAttribute(new Uint8Array(this.c.subarray(0, this.k * 4)), 4, true));
    g.setAttribute('aL', new THREE.BufferAttribute(new Uint8Array(this.l.subarray(0, this.k * 4)), 4, true));
    g.setIndex(this.k > 65535 ? new THREE.Uint32BufferAttribute(this.ix, 1) : new THREE.Uint16BufferAttribute(this.ix, 1));
    g.computeBoundingSphere();
    return g;
  }
}
