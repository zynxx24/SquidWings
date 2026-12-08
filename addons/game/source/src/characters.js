import * as THREE from 'three';
import { WIDS } from './ai.js';
import { modelGeometry, matTable, LIGHT, SURFACE_PARS, MATS } from './models.js';

// Semua pemain dan bot digambar dari satu kerangka: 14 tulang per karakter disimpan sebagai baris di tekstur float,
// lalu vertex shader memindahkan setiap titik. 50 karakter = 2 draw call badan (dekat, jauh) + senjata yang dipakai.
// Kaki dan tangan memakai IK dua ruas, jadi telapak menapak saat jalan ke arah mana pun dan tangan memegang senjatanya.

const NB = 14, PAL = NB * 3, W = PAL + 8; // texel per baris: tulang, 7 warna, 1 penanda
const [HIPS, CHEST, HEAD, UAL, FAL, UAR, FAR, THL, SHL, FTL, THR, SHR, FTR, GUN] = Array.from({ length: NB }, (_, i) => i);
const FAR_D = 24;
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;
const ease = (t) => t * t * (3 - 2 * t);
export const WID = Object.fromEntries(WIDS.map((w, i) => [w, i]));
const GUNS = WIDS.filter((w) => w !== 'fist').map((w) => w + 'Far');

// titik pegang di model senjata (meter, sumbu game), letak senjata terhadap bahu saat membidik, dan moncong [y, z]. Urutannya WIDS.
const HOLD = [
  { grip: [0, -0.045, 0.05], sup: [0.005, -0.06, 0.035], at: [0.0, -0.04, -0.5], tip: [0.035, -0.17] },
  { grip: [0, -0.085, 0.075], sup: [0, -0.03, -0.3], at: [0.1, -0.06, -0.3], tip: [0.017, -0.65], long: 1 },
  { grip: [0, -0.085, 0.09], sup: [0, -0.05, -0.32], at: [0.1, -0.06, -0.3], tip: [0.026, -0.65], long: 1 },
  { grip: [0, -0.085, 0.095], sup: [0, -0.03, -0.34], at: [0.1, -0.06, -0.28], tip: [0.014, -1.07], long: 1 },
  { grip: [0, -0.085, 0.07], sup: [0, -0.04, -0.23], at: [0.1, -0.06, -0.3], tip: [0.018, -0.39], long: 1 },
  { grip: [0, -0.045, 0.05], sup: [0.005, -0.06, 0.035], at: [0.0, -0.04, -0.5], tip: [0.043, -0.24] },
  { grip: [0, -0.085, 0.085], sup: [0, -0.04, -0.34], at: [0.1, -0.06, -0.3], tip: [0.016, -0.83], long: 1 },
  { grip: [0.13, 0, 0.1], sup: [-0.13, 0.02, 0.06], at: [0.0, -0.12, -0.36], tip: [0, -0.1], bare: 1 },
];
const S_R = [0.19, 1.405, 0], S_L = [-0.19, 1.405, 0], H_R = [0.088, 0.9, 0], H_L = [-0.088, 0.9, 0];
const REST = { elbow: 1.18, wrist: 0.93, knee: 0.505, ankle: 0.09, armX: 0.214, legX: 0.094 };
const UA = 0.228, FA = 0.3, TH = 0.395, SH = 0.415;

// Irama langkah: kaki yang menapak harus diam di tanah, jadi kecepatan fase diturunkan dari kecepatan gerak,
// panjang langkah, dan porsi waktu menapak (lari lebih singkat menapak daripada jalan).
const stance = (sp) => lerp(0.52, 0.32, clamp((sp - 1.5) / 4, 0, 1)), stepLen = (sp) => clamp(0.2 + sp * 0.065, 0, 0.54);
export const cadence = (sp) => (sp < 0.15 ? 0 : (Math.PI * sp * stance(sp)) / stepLen(sp));

// ---- matriks 3x4 (baris per baris) di Float32Array
const mul = (o, a, b) => {
  for (let r = 0; r < 3; r++) {
    const a0 = a[r * 4], a1 = a[r * 4 + 1], a2 = a[r * 4 + 2], a3 = a[r * 4 + 3];
    o[r * 4] = a0 * b[0] + a1 * b[4] + a2 * b[8]; o[r * 4 + 1] = a0 * b[1] + a1 * b[5] + a2 * b[9];
    o[r * 4 + 2] = a0 * b[2] + a1 * b[6] + a2 * b[10]; o[r * 4 + 3] = a0 * b[3] + a1 * b[7] + a2 * b[11] + a3;
  }
  return o;
};
const tf = (o, m, x, y, z) => { o[0] = m[0] * x + m[1] * y + m[2] * z + m[3]; o[1] = m[4] * x + m[5] * y + m[6] * z + m[7]; o[2] = m[8] * x + m[9] * y + m[10] * z + m[11]; return o; };
// putaran YXZ di sekitar titik p, lalu digeser t
const rotAt = (o, rx, ry, rz, px, py, pz, tx, ty, tz) => {
  const a = Math.cos(rx), b = Math.sin(rx), c = Math.cos(ry), d = Math.sin(ry), e = Math.cos(rz), f = Math.sin(rz);
  o[0] = c * e + d * f * b; o[1] = d * e * b - c * f; o[2] = a * d;
  o[4] = a * f; o[5] = a * e; o[6] = -b;
  o[8] = c * f * b - d * e; o[9] = d * f + c * e * b; o[10] = a * c;
  o[3] = px + tx - (o[0] * px + o[1] * py + o[2] * pz); o[7] = py + ty - (o[4] * px + o[5] * py + o[6] * pz); o[11] = pz + tz - (o[8] * px + o[9] * py + o[10] * pz);
  return o;
};
// ruas lurus: titik diam (rx,ry,rz) dengan arah diam -Y dipasang ke p dengan arah d dan depan f
const boneAlong = (o, rx, ry, rz, p, d, f) => {
  const ux = -d[0], uy = -d[1], uz = -d[2];
  let bx = -f[0], by = -f[1], bz = -f[2];
  const k = bx * ux + by * uy + bz * uz; bx -= ux * k; by -= uy * k; bz -= uz * k;
  const l = Math.hypot(bx, by, bz) || 1; bx /= l; by /= l; bz /= l;
  const sx = uy * bz - uz * by, sy = uz * bx - ux * bz, sz = ux * by - uy * bx;
  o[0] = sx; o[1] = ux; o[2] = bx; o[4] = sy; o[5] = uy; o[6] = by; o[8] = sz; o[9] = uz; o[10] = bz;
  o[3] = p[0] - (sx * rx + ux * ry + bx * rz); o[7] = p[1] - (sy * rx + uy * ry + by * rz); o[11] = p[2] - (sz * rx + uz * ry + bz * rz);
  return o;
};
const d1 = [0, 0, 0], d2 = [0, 0, 0], mid = [0, 0, 0], fw = [0, 0, 0];
// IK dua ruas: dari s ke t, sendi menekuk ke arah pole. Mengisi mid, d1, d2.
function ik(s, t, a, b, pole) {
  let x = t[0] - s[0], y = t[1] - s[1], z = t[2] - s[2], l = Math.hypot(x, y, z) || 1e-4;
  x /= l; y /= l; z /= l; l = clamp(l, Math.abs(a - b) + 0.01, a + b - 0.002);
  const c = (a * a + l * l - b * b) / (2 * a * l), h = a * Math.sqrt(Math.max(0, 1 - c * c));
  let px = pole[0], py = pole[1], pz = pole[2]; const k = px * x + py * y + pz * z; px -= x * k; py -= y * k; pz -= z * k;
  const pl = Math.hypot(px, py, pz) || 1; px /= pl; py /= pl; pz /= pl;
  mid[0] = s[0] + x * a * c + px * h; mid[1] = s[1] + y * a * c + py * h; mid[2] = s[2] + z * a * c + pz * h;
  d1[0] = (mid[0] - s[0]) / a; d1[1] = (mid[1] - s[1]) / a; d1[2] = (mid[2] - s[2]) / a;
  d2[0] = (s[0] + x * l - mid[0]) / b; d2[1] = (s[1] + y * l - mid[1]) / b; d2[2] = (s[2] + z * l - mid[2]) / b;
}

const VERT = `
attribute vec2 aMat; attribute float aAo, aRow;
uniform highp sampler2D uRig; uniform vec3 uMatC[${MATS.length}]; uniform vec3 uMatP[${MATS.length}]; uniform float uScale;
varying vec3 vN, vW, vC, vM; varying float vA, vF;
#include <common>
#include <fog_pars_vertex>
void main(){
  int row = int(aRow + 0.5), bg = int(aMat.y + 0.5), bone = bg & 15, grp = bg >> 4, m = int(aMat.x + 0.5);
  vec4 fl = texelFetch(uRig, ivec2(${W - 1}, row), 0);
  vec4 r0 = texelFetch(uRig, ivec2(bone * 3, row), 0), r1 = texelFetch(uRig, ivec2(bone * 3 + 1, row), 0), r2 = texelFetch(uRig, ivec2(bone * 3 + 2, row), 0);
  vec4 p = vec4(position * uScale, 1.0);
  vec3 w = vec3(dot(r0, p), dot(r1, p), dot(r2, p));
  vN = vec3(dot(r0.xyz, normal), dot(r1.xyz, normal), dot(r2.xyz, normal));
  bool hide = (grp == 1 && fl.x < 0.5) || (grp == 2 && fl.y < 0.5) || (grp == 3 && fl.y > 0.5);
  vC = uMatC[m]; vM = uMatP[m];
  // warna yang beda per karakter: rambut 12, baju 13-14, celana 15, rompi 16, helm 17, aksen 4
  if (m == 4) vC = texelFetch(uRig, ivec2(${PAL}, row), 0).rgb;
  else if (m >= 12 && m <= 17) vC = texelFetch(uRig, ivec2(${PAL} + m - 11, row), 0).rgb;
  vA = aAo; vF = fl.z; vW = w;
  vec4 mvPosition = viewMatrix * vec4(w, 1.0);
  gl_Position = hide ? vec4(2.0, 2.0, 2.0, 1.0) : projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const FRAG = `
varying vec3 vN, vW, vC, vM; varying float vA, vF;
#include <common>
#include <fog_pars_fragment>
${SURFACE_PARS}
void main(){
  vec3 N = normalize(vN), V = normalize(cameraPosition - vW);
  vec3 col = surface(vC, vM, N, V, uSun, vA);
  col = mix(col, vec3(1.0, 0.95, 0.9), vF);
  gl_FragColor = vec4(col, 1.0);
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;

export class Crowd {
  dispose() { this.tex.dispose(); }
  constructor(parent, cap) {
    this.cap = cap;
    this.data = new Float32Array(W * cap * 4);
    this.tex = new THREE.DataTexture(this.data, W, cap, THREE.RGBAFormat, THREE.FloatType);
    this.tex.needsUpdate = true;
    const mk = (name) => {
      const src = modelGeometry(name), g = new THREE.InstancedBufferGeometry();
      for (const k of Object.keys(src.attributes)) g.setAttribute(k, src.attributes[k]);
      g.setIndex(src.index);
      const rows = new THREE.InstancedBufferAttribute(new Float32Array(cap), 1);
      rows.setUsage(THREE.DynamicDrawUsage);
      g.setAttribute('aRow', rows);
      g.instanceCount = 0;
      const mat = new THREE.ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, fog: true, uniforms: { ...THREE.UniformsUtils.clone(THREE.UniformsLib.fog), ...LIGHT, ...matTable(), uRig: { value: this.tex }, uScale: { value: src.userData.scale } } });
      const m = new THREE.Mesh(g, mat);
      m.frustumCulled = false; m.visible = false;
      parent.add(m);
      return { m, g, rows, n: 0 };
    };
    this.near = mk('body'); this.far = mk('bodyFar'); this.guns = GUNS.map(mk);
    // bayangan bulat di bawah kaki
    const sg = new THREE.PlaneGeometry(1, 1); sg.rotateX(-Math.PI / 2);
    const sm = new THREE.ShaderMaterial({ transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
      vertexShader: 'varying vec2 vU; void main(){ vU = uv - 0.5; gl_Position = projectionMatrix * viewMatrix * instanceMatrix * vec4(position, 1.0); }',
      fragmentShader: 'varying vec2 vU; void main(){ float a = 1.0 - smoothstep(0.12, 0.5, length(vU)); gl_FragColor = vec4(0.09, 0.09, 0.2, a * 0.42); }' });
    this.blob = new THREE.InstancedMesh(sg, sm, cap); this.blob.frustumCulled = false; this.blob.count = 0; this.blob.renderOrder = 3;
    this.blob.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    parent.add(this.blob);
    this.M = Array.from({ length: NB }, () => new Float32Array(12)); this.R = new Float32Array(12); this.T = new Float32Array(12); this.root = new Float32Array(12);
    this._c = new THREE.Color(); this._mm = new THREE.Matrix4();
    this.a = [0, 0, 0]; this.b = [0, 0, 0]; this.c = [0, 0, 0]; this.pole = [0, 0, 0];
    this.max = 0;
  }

  // warna tetap satu karakter: baju, celana, rambut, aksen
  paint(i, { shirt, pants, hair = 0x2b2333, accent = 0x8c55c1, vest = 0x627acf, helm = 0x8c55c1 }) {
    const put = (k, hex, f = 1) => { this._c.setHex(hex); const o = (i * W + PAL + k) * 4; this.data[o] = this._c.r * f; this.data[o + 1] = this._c.g * f; this.data[o + 2] = this._c.b * f; this.data[o + 3] = 1; };
    put(0, accent); put(1, hair); put(2, shirt); put(3, shirt, 0.68); put(4, pants); put(5, vest); put(6, helm);
  }
  gear(i, vest, helm) { const put = (k, hex) => { this._c.setHex(hex); const o = (i * W + PAL + k) * 4; this.data[o] = this._c.r; this.data[o + 1] = this._c.g; this.data[o + 2] = this._c.b; }; put(5, vest); put(6, helm); }

  begin() { this.near.n = this.far.n = 0; for (const g of this.guns) g.n = 0; this.blob.count = 0; this.max = 0; }

  // s: { x, y, z, yaw, pitch, vx, vz, phase, mv, crouch, aim, wid, vest, helm, flash, fire, reload, sc, dead(0..1), deadDir, air, vis }
  pose(i, s, dist) {
    const M = this.M, T = this.T, R = this.root, H = HOLD[s.wid], sc = s.sc || 1, far = dist > FAR_D;
    const cy = Math.cos(s.yaw), sy = Math.sin(s.yaw), dead = s.dead ? ease(clamp(s.dead, 0, 1)) : 0, live = 1 - dead;
    const mv = s.mv * live, cr = s.crouch * live, air = s.air ? 1 : 0;
    // arah gerak di ruang badan
    const sp = Math.hypot(s.vx, s.vz), ux = sp > 0.1 ? (s.vx * cy - s.vz * sy) / sp : 0, uz = sp > 0.1 ? (s.vx * sy + s.vz * cy) / sp : -1;
    const ph = s.phase, run = clamp((sp - 3) / 3, 0, 1) * live;

    // akar: rebah ke belakang atau ke depan saat tumbang
    rotAt(R, dead * 1.5 * (s.deadDir || 1), 0, dead * 0.12, 0, 0.05, 0, 0, 0, 0);
    for (let r = 0; r < 3; r++) for (let c = 0; c < 4; c++) R[r * 4 + c] *= sc;
    { const a = R[0], b = R[1], c = R[2], d = R[3], e = R[8], f = R[9], g = R[10], h = R[11]; R[0] = cy * a + sy * e; R[1] = cy * b + sy * f; R[2] = cy * c + sy * g; R[3] = cy * d + sy * h + s.x; R[8] = -sy * a + cy * e; R[9] = -sy * b + cy * f; R[10] = -sy * c + cy * g; R[11] = -sy * d + cy * h + s.z; R[7] += s.y; }

    // panggul naik turun dua kali per siklus, condong ke arah gerak
    const bob = Math.abs(Math.sin(ph)) * 0.035 * mv - 0.02 * mv, drop = cr * 0.46 + mv * 0.025 + run * 0.02, lean = (0.06 + 0.1 * run) * mv;
    const hy = bob - drop, sway = Math.sin(ph) * 0.025 * mv;
    rotAt(M[HIPS], lean * uz * -1 * -0.6 - cr * 0.1, Math.sin(ph) * 0.1 * mv * -uz, -lean * ux * 0.5, 0, 0.94, 0, sway, hy, cr * 0.04);
    const pit = clamp(s.pitch, -1.1, 1.1) * live, aim = s.aim * live, tw = -Math.sin(ph) * 0.14 * mv * (1 - aim * 0.7);
    rotAt(T, pit * 0.4 * aim - lean * 1.1 * Math.max(0, -uz) - cr * 0.26 - 0.03, tw - 0.32 * aim * (H.long ? 1 : 0.15), 0, 0, 1.02, 0.01, 0, 0, 0);
    mul(M[CHEST], M[HIPS], T);
    rotAt(T, pit * 0.5 + lean * 0.8 + cr * 0.22 - dead * 0.3, -tw + 0.32 * aim * (H.long ? 1 : 0.15), aim * (H.long ? 0.1 : 0), 0, 1.48, 0.0, 0, 0, 0);
    mul(M[HEAD], M[CHEST], T);

    // senjata: siap (silang di dada) -> membidik (menempel bahu, searah pandangan)
    const kick = s.fire * (H.bare ? -0.2 : 0.04), rel = s.reload > 0 ? Math.sin(Math.min(1, s.reload) * Math.PI) : 0;
    const A = this.a, B = this.b, C = this.c;
    tf(A, M[CHEST], S_R[0], S_R[1], S_R[2]);
    const gx = lerp(0.1, H.at[0] * 0.9, aim), gy = lerp(1.14 + hy + (H.long ? 0 : -0.05), A[1] + 0.06 + H.at[1] + pit * 0.28, aim) - dead * 0.3, gz = lerp(-0.22, H.at[2] - 0.02 + kick, aim);
    const g0 = lerp(H.bare ? 0 : -0.5 - run * 0.15, pit, aim) + (H.bare ? 0 : kick * 1.5) - rel * 0.35, g1 = lerp(H.long ? 0.7 : H.bare ? 0 : 0.25, 0, aim) + dead * 0.4, g2 = lerp(H.bare ? 0 : 0.25, 0, aim) + rel * 0.5;
    rotAt(M[GUN], g0, g1, g2, 0, 0, 0, gx + Math.sin(ph) * 0.02 * mv, gy + Math.sin(ph * 2) * 0.012 * mv, gz);

    // lengan kanan ke gagang, kiri ke pelindung laras (atau ke magasin saat isi ulang)
    tf(B, M[GUN], H.grip[0], H.grip[1], H.grip[2]);
    this.pole[0] = 0.75; this.pole[1] = -0.9; this.pole[2] = 0.35;
    ik(A, B, UA, FA, this.pole); fw[0] = -0.3; fw[1] = 0; fw[2] = -1;
    boneAlong(M[UAR], REST.armX, REST.elbow, 0, mid, d1, fw); boneAlong(M[FAR], REST.armX, REST.elbow, 0, mid, d2, fw);
    tf(A, M[CHEST], S_L[0], S_L[1], S_L[2]);
    tf(B, M[GUN], H.sup[0], H.sup[1] - rel * 0.12, H.sup[2] + rel * 0.14);
    if (dead) { B[0] = lerp(B[0], -0.55, dead); B[1] = lerp(B[1], 1.5, dead); B[2] = lerp(B[2], 0.1, dead); }
    this.pole[0] = -0.55; this.pole[1] = -1; this.pole[2] = 0.2;
    ik(A, B, UA, FA, this.pole); fw[0] = 0.4;
    boneAlong(M[UAL], -REST.armX, REST.elbow, 0, mid, d1, fw); boneAlong(M[FAL], -REST.armX, REST.elbow, 0, mid, d2, fw);

    // kaki: separuh siklus menapak (mundur lurus), separuh mengayun (terangkat)
    const step = stepLen(sp) * mv * (1 - cr * 0.35), st = stance(sp);
    for (let k = 0; k < 2; k++) {
      const L = k === 0, q = (((ph / (Math.PI * 2)) + (L ? 0 : 0.5)) % 1 + 1) % 1;
      let along, lift, toe;
      if (q < st) { along = 1 - (q / st) * 2; lift = 0; toe = q > st * 0.75 ? (q / st - 0.75) * 1.6 : 0; } else { const t = (q - st) / (1 - st); along = -1 + 2 * ease(t); lift = Math.sin(t * Math.PI); toe = 0.5 * (1 - t) - 0.25 * t; }
      const HJ = L ? H_L : H_R, sx = L ? -1 : 1;
      tf(A, M[HIPS], HJ[0], HJ[1], HJ[2]);
      C[0] = HJ[0] * (1.15 + cr * 0.5) + ux * along * step; C[2] = 0.01 + uz * along * step + (L ? -1 : 1) * (0.1 * (1 - mv) + cr * 0.12); C[1] = REST.ankle + lift * (0.1 + 0.2 * run) * mv;
      if (air) { C[0] = HJ[0] * 1.3; C[2] = L ? -0.16 : 0.18; C[1] = 0.3 + (L ? 0.12 : 0); }
      if (dead) { C[1] = lerp(C[1], 0.12, dead); C[0] += dead * sx * 0.08; }
      this.pole[0] = sx * (0.18 + cr * 0.3); this.pole[1] = 0; this.pole[2] = -1;
      ik(A, C, TH, SH, this.pole); fw[0] = sx * 0.12; fw[1] = 0; fw[2] = -1;
      const lx = sx * REST.legX, t = L ? THL : THR;
      boneAlong(M[t], lx, REST.knee, 0, mid, d1, fw); boneAlong(M[t + 1], lx, REST.knee, 0, mid, d2, fw);
      tf(B, M[t + 1], lx, REST.ankle, 0);
      rotAt(M[t + 2], -toe * mv * (uz < 0.3 ? 1 : -0.5) - air * 0.4, sx * -0.12, 0, lx, REST.ankle, 0, B[0] - lx, B[1] - REST.ankle, B[2]);
    }

    let o = i * W * 4;
    const out = this.T, D = this.data;
    for (let b = 0; b < NB; b++) { mul(out, R, M[b]); D.set(out, o); o += 12; }
    o = (i * W + W - 1) * 4;
    D[o] = s.vest ? 1 : 0; D[o + 1] = s.helm ? 1 : 0; D[o + 2] = s.flash > 0 ? Math.min(0.75, s.flash * 6) : 0; D[o + 3] = 1;
    if (i >= this.max) this.max = i + 1;
    const L = far ? this.far : this.near;
    L.rows.array[L.n++] = i;
    const G = this.guns[s.wid]; if (G) G.rows.array[G.n++] = i; // tinju: tidak ada senjatanya
    if (dist < 70 && this.blob.count < this.cap) {
      const z = (s.ground || 0) + 0.03, r = (0.95 + dead * 0.7) * sc * (1 - clamp((s.y - (s.ground || 0)) * 0.25, 0, 0.7));
      this._mm.makeScale(r, 1, r).setPosition(s.x + Math.sin(s.yaw) * dead * 0.7 * (s.deadDir || 1), z, s.z + Math.cos(s.yaw) * dead * 0.7 * (s.deadDir || 1));
      this.blob.setMatrixAt(this.blob.count++, this._mm);
    }
  }

  // titik moncong senjata karakter i di dunia (untuk jejak peluru)
  muzzle(i, wid, out) {
    const [y, z] = HOLD[wid].tip, o = (i * W + GUN * 3) * 4, D = this.data;
    for (let r = 0; r < 3; r++) out[r] = D[o + r * 4 + 1] * y + D[o + r * 4 + 2] * z + D[o + r * 4 + 3];
    return out;
  }

  end() {
    for (const L of [this.near, this.far, ...this.guns]) {
      L.g.instanceCount = L.n; L.m.visible = L.n > 0;
      if (L.n) { L.rows.clearUpdateRanges(); L.rows.addUpdateRange(0, L.n); L.rows.needsUpdate = true; }
    }
    this.blob.instanceMatrix.needsUpdate = true; this.blob.visible = this.blob.count > 0;
    if (this.max) this.tex.needsUpdate = true;
  }
}
