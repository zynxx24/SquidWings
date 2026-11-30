import * as THREE from 'three';
import { HEX } from './tex.js';

const TAU = Math.PI * 2;
const R = Math.random;

// Efek: partikel (satu InstancedMesh), jejak peluru (pool), selongsong (pool).
export class FX {
  constructor(scene) {
    this.scene = scene;
    const N = (this.N = 160);
    const geo = new THREE.TetrahedronGeometry(1, 0);
    const mat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    this.mesh = new THREE.InstancedMesh(geo, mat, N);
    this.mesh.frustumCulled = false;
    this.mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    const zero = new THREE.Matrix4().makeScale(0, 0, 0);
    const c = new THREE.Color(0xffffff);
    for (let i = 0; i < N; i++) { this.mesh.setMatrixAt(i, zero); this.mesh.setColorAt(i, c); }
    this.mesh.instanceColor.setUsage(THREE.DynamicDrawUsage);
    scene.add(this.mesh);

    this.p = new Float32Array(N * 3);
    this.v = new Float32Array(N * 3);
    this.life = new Float32Array(N);
    this.maxLife = new Float32Array(N).fill(1);
    this.size = new Float32Array(N);
    this.grav = new Float32Array(N);
    this.rot = new Float32Array(N);
    this.spin = new Float32Array(N);
    this.next = 0;
    this.active = false;
    this.colorDirty = false;
    this._d = new THREE.Object3D();
    this._c = new THREE.Color();
    this._zero = zero;


    // cincin kejut: satu InstancedMesh + shader kecil (usia 0..1 per instans)
    const RN = (this.RN = 14);
    this.ringAge = new Float32Array(RN).fill(1);
    this.ringDur = new Float32Array(RN).fill(0.4);
    const rg = new THREE.PlaneGeometry(1, 1);
    this.ringAttr = new THREE.InstancedBufferAttribute(this.ringAge, 1);
    this.ringAttr.setUsage(THREE.DynamicDrawUsage);
    rg.setAttribute('aAge', this.ringAttr);
    const rmat = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false,
      vertexShader: `
        attribute float aAge;
        varying vec2 vUv; varying float vAge; varying vec3 vC;
        void main(){
          vUv = uv; vAge = aAge;
          #ifdef USE_INSTANCING_COLOR
            vC = instanceColor;
          #else
            vC = vec3(1.0);
          #endif
          gl_Position = projectionMatrix * modelViewMatrix * instanceMatrix * vec4(position, 1.0);
        }`,
      fragmentShader: `
        varying vec2 vUv; varying float vAge; varying vec3 vC;
        void main(){
          if (vAge >= 1.0) discard;
          float d = length(vUv - 0.5) * 2.0;
          float k = 1.0 - pow(1.0 - vAge, 2.6);
          float r = 0.18 + 0.82 * k;
          float th = 0.2 * (1.0 - vAge) + 0.03;
          float a = (1.0 - smoothstep(th * 0.35, th, abs(d - r))) * (1.0 - vAge);
          if (a < 0.02) discard;
          gl_FragColor = vec4(vC, a);
          #include <colorspace_fragment>
        }`,
    });
    this.rings = new THREE.InstancedMesh(rg, rmat, RN);
    this.rings.frustumCulled = false;
    this.rings.visible = false;
    for (let i = 0; i < RN; i++) { this.rings.setMatrixAt(i, zero); this.rings.setColorAt(i, c); }
    this.rings.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    scene.add(this.rings);
    this.rn = 0; this.ringOn = 0;

    // jejak peluru
    this.tracers = [];
    const tg = new THREE.BoxGeometry(1, 1, 1);
    const tm = new THREE.MeshBasicMaterial({ color: 0xfff3c4 });
    for (let i = 0; i < 12; i++) {
      const m = new THREE.Mesh(tg, tm);
      m.visible = false; m.frustumCulled = false;
      scene.add(m);
      this.tracers.push({ mesh: m, life: 0, max: 1, w: 0.02 });
    }
    this.tn = 0;

    // selongsong
    this.shells = [];
    const sg = new THREE.BoxGeometry(1, 1, 2.2);
    this.shellMats = {
      brass: new THREE.MeshBasicMaterial({ color: HEX.yellow }),
      red: new THREE.MeshBasicMaterial({ color: HEX.orange }),
    };
    for (let i = 0; i < 8; i++) {
      const m = new THREE.Mesh(sg, this.shellMats.brass);
      m.visible = false;
      scene.add(m);
      this.shells.push({ mesh: m, vx: 0, vy: 0, vz: 0, life: 0, bounced: false, s: 0.02 });
    }
    this.sn = 0;
  }

  emit(x, y, z, n, o = {}) {
    const colors = o.colors || [HEX.paper];
    const speed = o.speed ?? 2, up = o.up ?? 1.5, life = o.life ?? 0.5;
    const size = o.size ?? 0.06, grav = o.grav ?? 9, jit = o.jit ?? 0.04;
    const bx = o.bx ?? 0, by = o.by ?? 0, bz = o.bz ?? 0;
    for (let k = 0; k < n; k++) {
      const i = this.next;
      this.next = (i + 1) % this.N;
      const j = i * 3;
      const a = R() * TAU, s = speed * (0.35 + R() * 0.85);
      this.p[j] = x + (R() - 0.5) * jit; this.p[j + 1] = y + (R() - 0.5) * jit; this.p[j + 2] = z + (R() - 0.5) * jit;
      this.v[j] = Math.cos(a) * s + bx; this.v[j + 1] = up * (0.3 + R() * 0.9) + by; this.v[j + 2] = Math.sin(a) * s + bz;
      this.life[i] = this.maxLife[i] = life * (0.7 + R() * 0.6);
      this.size[i] = size * (0.6 + R() * 0.8);
      this.grav[i] = grav;
      this.rot[i] = R() * 6; this.spin[i] = (R() - 0.5) * 16;
      this.mesh.setColorAt(i, this._c.set(colors[(R() * colors.length) | 0]));
    }
    this.colorDirty = true;
    this.active = true;
  }

  dust(x, y, z) {
    this.emit(x, y, z, 6, { colors: [HEX.paper, HEX.pink, 0xffb08a], speed: 1.4, up: 2.4, life: 0.55, size: 0.07, grav: 6, jit: 0.1 });
  }
  chips(x, y, z) {
    this.emit(x, y, z, 5, { colors: [HEX.paper, HEX.blue, HEX.orange], speed: 1.2, up: 1.2, life: 0.5, size: 0.04, grav: 7, bz: 2.2 });
  }
  sparks(x, y, z) {
    this.emit(x, y, z, 8, { colors: [HEX.yellow, HEX.paper, HEX.orange], speed: 2.6, up: 1.6, life: 0.35, size: 0.035, grav: 10, bz: 2.4 });
  }
  clay(x, y, z) {
    this.emit(x, y, z, 14, { colors: [HEX.orange, HEX.paper, HEX.ink, HEX.pink], speed: 3.4, up: 2.8, life: 0.8, size: 0.11, grav: 9, jit: 0.25 });
  }

  tracer(x0, y0, z0, x1, y1, z1, w = 0.02, life = 0.06) {
    const dx = x1 - x0, dy = y1 - y0, dz = z1 - z0;
    const len = Math.hypot(dx, dy, dz);
    if (len < 0.2) return;
    const t = this.tracers[this.tn];
    this.tn = (this.tn + 1) % this.tracers.length;
    const m = t.mesh;
    m.visible = true;
    m.position.set(x0 + dx / 2, y0 + dy / 2, z0 + dz / 2);
    m.lookAt(x1, y1, z1);
    m.scale.set(w, w, len);
    t.life = t.max = life; t.w = w; t.len = len;
  }

  shell(pos, vel, kind) {
    const s = this.shells[this.sn];
    this.sn = (this.sn + 1) % this.shells.length;
    s.mesh.material = kind === 'red' ? this.shellMats.red : this.shellMats.brass;
    s.mesh.visible = true;
    s.s = kind === 'red' ? 0.034 : 0.016;
    s.mesh.scale.setScalar(s.s);
    s.mesh.position.copy(pos);
    s.vx = vel.x; s.vy = vel.y; s.vz = vel.z;
    s.life = 1.6; s.bounced = false;
    s.mesh.rotation.set(R() * 3, R() * 3, R() * 3);
  }

  // cincin kejut: pada bidang target (menghadap +z) atau rata di tanah
  ring(x, y, z, size, color, flat = false, dur = 0.4) {
    const i = this.rn;
    this.rn = (i + 1) % this.RN;
    const d = this._d;
    d.position.set(x, y, z);
    d.rotation.set(flat ? -Math.PI / 2 : 0, 0, 0);
    d.scale.setScalar(size);
    d.updateMatrix();
    this.rings.setMatrixAt(i, d.matrix);
    this.rings.setColorAt(i, this._c.set(color));
    this.rings.instanceMatrix.needsUpdate = true;
    this.rings.instanceColor.needsUpdate = true;
    this.ringAge[i] = 0.001; this.ringDur[i] = dur;
    this.ringAttr.needsUpdate = true;
    this.rings.visible = true; this.ringOn++;
  }

  warm(v) {
    this.tracers.forEach((t) => { t.mesh.visible = v; });
    this.shells.forEach((t) => { t.mesh.visible = v; });
    this.rings.visible = v || this.ringOn > 0;
  }

  update(dt) {
    for (const t of this.tracers) {
      if (!t.mesh.visible) continue;
      t.life -= dt;
      if (t.life <= 0) { t.mesh.visible = false; continue; }
      const k = t.life / t.max;
      t.mesh.scale.set(t.w * k, t.w * k, t.len);
    }
    for (const s of this.shells) {
      if (!s.mesh.visible) continue;
      s.life -= dt;
      if (s.life <= 0) { s.mesh.visible = false; continue; }
      s.vy -= 9.8 * dt;
      const m = s.mesh;
      m.position.x += s.vx * dt; m.position.y += s.vy * dt; m.position.z += s.vz * dt;
      m.rotation.x += 9 * dt; m.rotation.z += 6 * dt;
      if (m.position.y < 0.05) {
        m.position.y = 0.05;
        if (!s.bounced) { s.vy *= -0.35; s.vx *= 0.4; s.vz *= 0.4; s.bounced = true; } else { s.vx = s.vy = s.vz = 0; }
      }
    }
    if (this.ringOn > 0) {
      let live = 0;
      for (let i = 0; i < this.RN; i++) {
        if (this.ringAge[i] >= 1) continue;
        this.ringAge[i] = Math.min(1, this.ringAge[i] + dt / this.ringDur[i]);
        if (this.ringAge[i] < 1) live++;
      }
      this.ringAttr.needsUpdate = true;
      this.ringOn = live;
      if (!live) this.rings.visible = false;
    }
    if (!this.active) return;
    const d = this._d;
    let any = false;
    for (let i = 0; i < this.N; i++) {
      if (this.life[i] <= 0) continue;
      this.life[i] -= dt;
      if (this.life[i] <= 0) { this.mesh.setMatrixAt(i, this._zero); continue; }
      any = true;
      const j = i * 3;
      this.v[j + 1] -= this.grav[i] * dt;
      this.p[j] += this.v[j] * dt; this.p[j + 1] += this.v[j + 1] * dt; this.p[j + 2] += this.v[j + 2] * dt;
      if (this.p[j + 1] < 0.03) {
        this.p[j + 1] = 0.03; this.v[j + 1] *= -0.3; this.v[j] *= 0.6; this.v[j + 2] *= 0.6;
      }
      this.rot[i] += this.spin[i] * dt;
      const k = this.life[i] / this.maxLife[i];
      const s = this.size[i] * (k < 0.3 ? k / 0.3 : 1);
      d.position.set(this.p[j], this.p[j + 1], this.p[j + 2]);
      d.rotation.set(this.rot[i], this.rot[i] * 0.7, 0);
      d.scale.setScalar(s);
      d.updateMatrix();
      this.mesh.setMatrixAt(i, d.matrix);
    }
    this.mesh.instanceMatrix.needsUpdate = true;
    if (this.colorDirty) { this.mesh.instanceColor.needsUpdate = true; this.colorDirty = false; }
    if (!any) this.active = false;
  }
}
