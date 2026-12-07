import * as THREE from 'three';
import { DATA } from './models.data.js';

// Model hasil panggang (assets/*.forma -> tools/bake_models.mjs) dan bahan bersamanya. Warna dan sifat permukaan
// dihitung per titik dari tabel bahan, jadi satu program shader cukup untuk semua senjata, tangan, dan karakter.

export const MATS = ['shell', 'dark', 'mid', 'steel', 'accent', 'glow', 'rubber', 'glass', 'lens', 'glove', 'sleeve',
  'skin', 'hair', 'shirt', 'shirt2', 'pants', 'vest', 'helm', 'pack', 'packb', 'boot', 'sole', 'visor', 'accent2'];

// [warna, metal, kasar, pijar]
const BASE = {
  shell: [0xe9ecf8, 0.08, 0.38, 0], dark: [0x23263a, 0.35, 0.42, 0], mid: [0x4a4f6e, 0.3, 0.42, 0], steel: [0x9aa1b8, 0.95, 0.26, 0],
  accent: [0x8c55c1, 0.15, 0.3, 0], glow: [0xb98cff, 0, 0.4, 1.5], rubber: [0x1c1e2b, 0, 0.72, 0], glass: [0x9cc4ff, 0.2, 0.06, 0], lens: [0x5a3fd0, 0.7, 0.05, 0.1],
  glove: [0x2a2d42, 0, 0.6, 0], sleeve: [0x627acf, 0, 0.72, 0], skin: [0xf0b49b, 0, 0.6, 0], hair: [0x2b2333, 0, 0.5, 0], shirt: [0xff5a2a, 0, 0.75, 0], shirt2: [0xcc4822, 0, 0.75, 0],
  pants: [0x2b2f4a, 0, 0.8, 0], vest: [0x627acf, 0.05, 0.6, 0], helm: [0x8c55c1, 0.1, 0.4, 0], pack: [0x33364c, 0, 0.75, 0], packb: [0x4d526f, 0, 0.7, 0],
  boot: [0x1f2230, 0, 0.55, 0], sole: [0xe9ecf8, 0, 0.6, 0], visor: [0x191a2a, 0.6, 0.12, 0], accent2: [0x8c90b3, 0.1, 0.5, 0],
};

const geoCache = new Map();
export const rangesOf = (name) => DATA[name].ranges || {};
export function modelGeometry(name) {
  if (geoCache.has(name)) return geoCache.get(name);
  const d = DATA[name], s = atob(d.data), b = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) b[i] = s.charCodeAt(i);
  const vb = b.buffer.slice(0, d.n * 12), g = new THREE.BufferGeometry();
  const i16 = new THREE.InterleavedBuffer(new Int16Array(vb), 6), u8 = new THREE.InterleavedBuffer(new Uint8Array(vb), 12), i8 = new THREE.InterleavedBuffer(new Int8Array(vb), 12);
  g.setAttribute('position', new THREE.InterleavedBufferAttribute(i16, 3, 0, false));
  g.setAttribute('aMat', new THREE.InterleavedBufferAttribute(u8, 2, 6, false));
  g.setAttribute('normal', new THREE.InterleavedBufferAttribute(i8, 3, 8, true));
  g.setAttribute('aAo', new THREE.InterleavedBufferAttribute(u8, 1, 11, true));
  g.setIndex(new THREE.BufferAttribute(new Uint16Array(b.buffer.slice(d.n * 12)), 1));
  g.userData.scale = d.scale;
  g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), d.scale * 32767 * 1.8);
  geoCache.set(name, g);
  return g;
}

// cahaya bersama semua model; diisi world.setTheme
export const LIGHT = {
  uSun: { value: new THREE.Vector3(-0.4, 0.75, 0.4).normalize() }, uSunCol: { value: new THREE.Color(1, 1, 1) }, uSky: { value: new THREE.Color(1, 1, 1) }, uGnd: { value: new THREE.Color(0.6, 0.6, 0.7) },
  uHor: { value: new THREE.Color(1, 1, 1) }, uRim: { value: new THREE.Color(1, 1, 1) },
};

export const SURFACE_PARS = `
uniform vec3 uSun, uSunCol, uSky, uGnd, uHor, uRim;
vec3 surface(vec3 base, vec3 mp, vec3 N, vec3 V, vec3 L, float ao){
  float metal = mp.x, rough = mp.y, nv = clamp(dot(N, V), 0.0, 1.0), nl = dot(N, L);
  vec3 amb = mix(uGnd, uSky, N.y * 0.5 + 0.5) * (0.35 + 0.65 * ao);
  float d = smoothstep(-0.12, 0.62, nl);
  vec3 col = base * (1.0 - metal * 0.72) * (amb * 0.62 + uSunCol * d * (0.55 + 0.45 * ao));
  vec3 H = normalize(L + V);
  float nh = clamp(dot(N, H), 0.0, 1.0), a = rough * rough, a2 = a * a + 0.0006, k = nh * nh * (a2 - 1.0) + 1.0;
  vec3 F0 = mix(vec3(0.045), base, metal);
  col += F0 * uSunCol * min(a2 / (k * k), 14.0) * 0.16 * step(0.0, nl);
  // pantulan sekitar: tanah, cakrawala, langit, dan satu panel cahaya lembut di atas
  vec3 R = reflect(-V, N);
  float e = 0.06 + rough * 0.6;
  vec3 env = mix(uGnd * 0.45, uHor, smoothstep(-e, e * 0.6, R.y));
  env = mix(env, uSky, smoothstep(0.12, 0.6 + rough * 0.4, R.y));
  env += uHor * smoothstep(0.5 - e, 0.5 + e, R.y) * (1.0 - smoothstep(0.78 - e, 0.78 + e, R.y)) * (1.0 - rough) * 0.9;
  float f = pow(1.0 - nv, 4.0);
  col += env * (F0 + (1.0 - F0) * f * (1.0 - rough) * 0.75) * ao * (1.0 - rough * 0.55);
  col += uRim * smoothstep(0.66, 0.96, 1.0 - nv) * 0.2 * (0.4 + 0.6 * max(N.y, 0.0)) * ao;
  return col + base * mp.z;
}`;

export function matTable(over = {}) {
  const C = [], P = [];
  for (const k of MATS) {
    const [c, m, r, e] = over[k] ? [over[k][0] ?? BASE[k][0], over[k][1] ?? BASE[k][1], over[k][2] ?? BASE[k][2], over[k][3] ?? BASE[k][3]] : BASE[k];
    C.push(new THREE.Color(c)); P.push(new THREE.Vector3(m, r, e));
  }
  return { uMatC: { value: C }, uMatP: { value: P } };
}

// ---------------------------------------------------------------- bahan senjata di tangan sendiri
// Proyeksi sendiri (FOV senjata tetap walau FOV dunia lebar atau dizoom) dan kedalaman dipipihkan ke depan,
// jadi senjata tidak pernah menembus dinding dan tidak butuh render kedua.
export const VM = { uVmProj: { value: new THREE.Matrix4() }, uSunV: { value: new THREE.Vector3(0.3, 0.8, 0.5) }, uFlashV: { value: 0 } };
const VM_VERT = `
attribute vec2 aMat; attribute float aAo;
uniform vec3 uMatC[${MATS.length}]; uniform vec3 uMatP[${MATS.length}];
uniform mat4 uVmProj; uniform float uScale;
varying vec3 vN, vP, vC, vM; varying float vA;
void main(){
  int m = int(aMat.x + 0.5);
  vC = uMatC[m]; vM = uMatP[m]; vA = aAo;
  vec4 p = modelViewMatrix * vec4(position * uScale, 1.0);
  vP = p.xyz; vN = normalMatrix * normal;
  gl_Position = uVmProj * p;
  gl_Position.z = gl_Position.z * 0.03 - gl_Position.w * 0.97;
}`;
const VM_FRAG = `
uniform mat4 uCamW; uniform vec3 uSunV; uniform float uFlashV, uAlpha;
varying vec3 vN, vP, vC, vM; varying float vA;
${SURFACE_PARS}
void main(){
  vec3 N = normalize(vN), V = normalize(-vP), L = normalize(uSunV);
  // cahaya dihitung di ruang dunia supaya pantulan bergerak saat pemain menoleh
  mat3 W = mat3(uCamW);
  vec3 col = surface(vC, vM, W * N, W * V, W * L, vA);
  col += vC * uFlashV * vec3(1.0, 0.78, 0.5) * clamp(0.5 - N.z * 0.5 + 0.35, 0.0, 1.0);
  gl_FragColor = vec4(col, uAlpha);
  #include <colorspace_fragment>
}`;
export function vmMaterial(over, camera, glass = false) {
  return new THREE.ShaderMaterial({
    vertexShader: VM_VERT, fragmentShader: VM_FRAG, transparent: glass, depthWrite: !glass,
    uniforms: { ...LIGHT, ...VM, ...matTable(over), uScale: { value: 1 }, uCamW: { value: camera.matrixWorld }, uAlpha: { value: glass ? 0.16 : 1 } },
  });
}
// satu rentang indeks model menjadi mesh; skala posisi 16 bit dipasang lewat uniform
export function vmMesh(name, mat, range) {
  const src = modelGeometry(name), g = new THREE.BufferGeometry();
  for (const k of Object.keys(src.attributes)) g.setAttribute(k, src.attributes[k]);
  g.setIndex(src.index);
  if (range) g.setDrawRange(range[0], range[1]);
  g.boundingSphere = src.boundingSphere;
  const m = new THREE.Mesh(g, mat);
  m.frustumCulled = false;
  const s = src.userData.scale;
  m.onBeforeRender = () => { if (mat.uniforms.uScale.value !== s) { mat.uniforms.uScale.value = s; mat.uniformsNeedUpdate = true; } };
  return m;
}
