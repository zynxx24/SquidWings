import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { LIGHT, MATS, SURFACE_PARS, matTable, modelGeometry } from './models.js';

// Barang di tanah: senjata memakai model aslinya, sisanya kotak amunisi, tas medis, rompi, dan helm. Hanya yang dekat yang
// digambar, dari daftar padat per bentuk, jadi pulau dengan seribu barang tetap beberapa draw call kecil.
const SEE = 85, CAP = 160;

const VERT = `
attribute vec2 aMat; attribute float aAo;
uniform vec3 uMatC[${MATS.length}]; uniform vec3 uMatP[${MATS.length}]; uniform float uScale;
varying vec3 vN, vW, vC, vM; varying float vA;
#include <common>
#include <fog_pars_vertex>
void main(){
  int m = int(aMat.x + 0.5);
  vC = uMatC[m]; vM = uMatP[m]; vA = aAo;
  #ifdef USE_INSTANCING_COLOR
    if (m == 4) vC = instanceColor;
  #endif
  vec4 w = modelMatrix * instanceMatrix * vec4(position * uScale, 1.0);
  vW = w.xyz; vN = mat3(instanceMatrix) * normal;
  vec4 mvPosition = viewMatrix * w;
  gl_Position = projectionMatrix * mvPosition;
  #include <fog_vertex>
}`;
const FRAG = `
varying vec3 vN, vW, vC, vM; varying float vA;
#include <common>
#include <fog_pars_fragment>
${SURFACE_PARS}
void main(){
  gl_FragColor = vec4(surface(vC, vM, normalize(vN), normalize(cameraPosition - vW), uSun, vA), 1.0);
  #include <colorspace_fragment>
  #include <fog_fragment>
}`;

const paint = (g, mat) => {
  const n = g.attributes.position.count, a = new Float32Array(n * 2), o = new Float32Array(n).fill(1);
  for (let i = 0; i < n; i++) a[i * 2] = MATS.indexOf(mat);
  g.setAttribute('aMat', new THREE.BufferAttribute(a, 2)); g.setAttribute('aAo', new THREE.BufferAttribute(o, 1)); g.deleteAttribute('uv');
  return g;
};
const box = (w, h, d, x, y, z, mat, rx = 0) => paint(new THREE.BoxGeometry(w, h, d).rotateX(rx).translate(x, y, z), mat);
const cyl = (r0, r1, h, n, x, y, z, mat, turn) => { const g = new THREE.CylinderGeometry(r0, r1, h, n); if (turn) g.rotateX(Math.PI / 2); return paint(g.translate(x, y, z), mat); };
// bahan "accent" diwarnai per barang
const SHAPES = {
  ammo: () => [box(0.42, 0.2, 0.26, 0, 0, 0, 'accent'), box(0.46, 0.05, 0.3, 0, 0.12, 0, 'dark'), box(0.1, 0.12, 0.02, 0, 0.02, 0.14, 'steel'),
    ...[-0.12, -0.04, 0.04, 0.12].map((x) => cyl(0.02, 0.028, 0.14, 8, x, 0.2, 0, 'steel'))],
  med: () => [box(0.4, 0.28, 0.16, 0, 0, 0, 'shell'), box(0.42, 0.05, 0.18, 0, 0.1, 0, 'accent'), box(0.16, 0.05, 0.02, 0, -0.03, 0.085, 'accent'), box(0.05, 0.16, 0.022, 0, -0.03, 0.085, 'accent'),
    box(0.16, 0.05, 0.02, 0, -0.03, -0.085, 'accent'), box(0.05, 0.16, 0.022, 0, -0.03, -0.085, 'accent'), box(0.16, 0.03, 0.04, 0, 0.19, 0, 'dark')],
  vest: () => [box(0.4, 0.42, 0.09, 0, 0, 0.09, 'accent'), box(0.4, 0.42, 0.09, 0, 0, -0.09, 'accent'), box(0.08, 0.06, 0.26, -0.14, 0.23, 0, 'dark'), box(0.08, 0.06, 0.26, 0.14, 0.23, 0, 'dark'),
    ...[-0.12, 0, 0.12].map((x) => box(0.1, 0.13, 0.05, x, -0.08, 0.15, 'mid')), box(0.2, 0.05, 0.02, 0, 0.1, 0.14, 'shell')],
  helm: () => [paint(new THREE.SphereGeometry(0.2, 14, 8, 0, Math.PI * 2, 0, Math.PI / 1.9), 'accent'), cyl(0.205, 0.215, 0.05, 14, 0, -0.01, 0, 'dark'), box(0.22, 0.09, 0.05, 0, 0.03, 0.19, 'visor', -0.15)],
};
const GUNS = { pistol: 1.5, ar: 1.15, shotgun: 1.15, amr: 1.05, smg: 1.3, revolver: 1.5, dmr: 1.1 }; // sedikit lebih besar dari aslinya supaya terbaca dari jauh

export class ItemView {
  constructor(parent) {
    this.L = {};
    const mk = (geo, scale) => {
      const mat = new THREE.ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, fog: true, uniforms: { ...THREE.UniformsUtils.clone(THREE.UniformsLib.fog), ...LIGHT, ...matTable(), uScale: { value: scale } } });
      return this.mesh(parent, geo, mat);
    };
    for (const k of Object.keys(GUNS)) { const g = modelGeometry(k + 'Far'); this.L[k] = mk(g.clone(), g.userData.scale); }
    for (const k of Object.keys(SHAPES)) this.L[k] = mk(mergeGeometries(SHAPES[k]()), 1);
    // lingkar cahaya di tanah + tiang tipis: penanda yang terlihat di balik rumput
    const ring = new THREE.PlaneGeometry(1.15, 1.15).rotateX(-Math.PI / 2);
    this.ring = this.mesh(parent, ring, new THREE.ShaderMaterial({ transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
      vertexShader: 'varying vec2 vU; varying vec3 vC; void main(){ vU = uv - 0.5; vC = instanceColor; gl_Position = projectionMatrix * viewMatrix * instanceMatrix * vec4(position, 1.0); }',
      fragmentShader: 'varying vec2 vU; varying vec3 vC; void main(){ float d = length(vU) * 2.0; float a = smoothstep(0.62, 0.8, d) * (1.0 - smoothstep(0.86, 1.0, d)) * 0.9 + (1.0 - smoothstep(0.0, 0.8, d)) * 0.28; gl_FragColor = vec4(vC, a); #include <colorspace_fragment>\n}' .replace('; #include', ';\n#include') }));
    this.ring.renderOrder = 3;
    this._m = new THREE.Matrix4(); this._q = new THREE.Quaternion(); this._e = new THREE.Euler(); this._v = new THREE.Vector3(); this._s = new THREE.Vector3(1, 1, 1); this._c = new THREE.Color();
  }
  mesh(parent, geo, mat) {
    const m = new THREE.InstancedMesh(geo, mat, CAP);
    m.setColorAt(0, new THREE.Color(1, 1, 1));
    m.frustumCulled = false; m.count = 0; m.visible = false;
    m.instanceMatrix.setUsage(THREE.DynamicDrawUsage); m.instanceColor.setUsage(THREE.DynamicDrawUsage);
    parent.add(m);
    return m;
  }
  begin() { for (const k in this.L) this.L[k].count = 0; this.ring.count = 0; }
  // dist2: jarak kuadrat ke kamera; kembalikan false kalau terlalu jauh untuk digambar
  put(it, col, t, dist2) {
    if (dist2 > SEE * SEE) return false;
    const gun = GUNS[it.type], L = this.L[gun ? it.type : it.type.replace(/\d$/, '')];
    if (L.count >= CAP || this.ring.count >= CAP) return false;
    const bob = Math.sin(t * 2.1 + it.ph) * 0.05, near = 1 - Math.max(0, Math.sqrt(dist2) - SEE + 10) / 10, sc = (gun || 1) * near;
    this._q.setFromEuler(this._e.set(0, t * 0.9 + it.ph, gun ? 0.35 : 0));
    this._m.compose(this._v.set(it.x, it.y + 0.52 + bob, it.z), this._q, this._s.setScalar(sc));
    this._c.setHex(col);
    L.setMatrixAt(L.count, this._m); L.setColorAt(L.count++, this._c);
    this._m.compose(this._v.set(it.x, it.y + 0.03, it.z), this._q.identity(), this._s.setScalar(near));
    this.ring.setMatrixAt(this.ring.count, this._m); this.ring.setColorAt(this.ring.count++, this._c);
    return true;
  }
  end() {
    for (const m of [...Object.values(this.L), this.ring]) {
      m.visible = m.count > 0;
      if (!m.count) continue;
      m.instanceMatrix.needsUpdate = true; m.instanceColor.needsUpdate = true;
    }
  }
}
