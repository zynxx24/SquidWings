import * as THREE from 'three';
import { HEX } from './tex.js';
import { modelGeometry, rangesOf, vmMaterial, vmMesh, VM, LIGHT } from './models.js';

const T = THREE;
const TAU = Math.PI * 2;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const ease = (t) => t * t * (3 - 2 * t);

export const WEAPONS = [
  {
    id: 'pistol', name: 'PISTOL', mag: 12, auto: false, interval: 0.17, pellets: 1,
    base: 0.010, adsMul: 0.35, bloomShot: 0.008, bloomMax: 0.04, bloomRec: 0.08,
    kickP: 0.011, kickY: 0.003, kickRec: 14, zooms: [1.5], reload: 1.15,
    pen: 1, ptsMul: 1, boardMul: 1, hole: 0.011, vib: 12, tracerW: 0.014, flash: 0.55,
  },
  {
    id: 'ar', name: 'AR', mag: 30, auto: true, interval: 0.095, pellets: 1,
    base: 0.013, adsMul: 0.4, bloomShot: 0.0035, bloomMax: 0.05, bloomRec: 0.09,
    kickP: 0.0075, kickY: 0.0035, kickRec: 9, zooms: [2, 3, 4], reload: 1.9,
    pen: 1, ptsMul: 1, boardMul: 1, hole: 0.010, vib: 8, tracerW: 0.014, flash: 0.7,
  },
  {
    id: 'shotgun', name: 'SHOTGUN', mag: 6, auto: false, interval: 0.85, pellets: 8,
    base: 0.034, adsMul: 0.7, bloomShot: 0, bloomMax: 0, bloomRec: 0.1,
    kickP: 0.05, kickY: 0.012, kickRec: 7, zooms: [1.4], reload: 0.46, perShell: true,
    pen: 1, ptsMul: 1, boardMul: 0.4, hole: 0.008, vib: 40, tracerW: 0.012, flash: 1.15, shell: 'red',
  },
  {
    id: 'amr', name: 'AMR', mag: 5, auto: false, interval: 1.35, pellets: 1,
    base: 0.04, adsMul: 0.035, bloomShot: 0, bloomMax: 0, bloomRec: 0.1,
    kickP: 0.06, kickY: 0.012, kickRec: 5.5, zooms: [4, 8], reload: 2.6,
    pen: 3, ptsMul: 1.25, boardMul: 1.25, hole: 0.02, vib: 60, tracerW: 0.035, flash: 1.5, shell: 'brass',
  },
];

// Model Forma memakai cm dengan X = depan, Z = atas, Y = kiri. Di game: x = kanan, y = atas, z = belakang.
const F = (x, y, z) => new T.Vector3(-y / 100, z / 100, -x / 100);
const V3 = (x, y, z) => new T.Vector3(x, y, z);

// Setiap senjata: warna kulit, titik penting di model, tempat kedua tangan, dan pose.
//  hip/ads: posisi titik (0,0,0) model di depan mata; hipR: putaran saat tidak membidik
const DEFS = [
  {
    id: 'pistol', skin: { shell: [0xf4f0ff], accent: [0xff6f9f], glow: [0xff9cc0] },
    muzzle: F(16.6, 0, 3.5), eject: F(3.4, -1.8, 5.2), sight: 6.55,
    grip: { p: F(-4.4, 0, 0.4), tilt: 0.21 }, sup: { p: F(-4.2, 0.6, -4.6), cup: true, off: F(0.5, 0.5, 0) }, mag: F(-5, 0, -9),
    hip: V3(0.12, -0.13, -0.44), hipR: [0.02, 0.06, 0.02], adsZ: -0.3, kick: { z: 1.5, rx: 7.5, y: 0.35 }, mass: 1.15, sprint: [-0.35, 0.18, 0.1],
  },
  {
    id: 'ar', skin: {},
    muzzle: F(65.4, 0, 1.7), eject: F(8, -2.4, 3), sight: 9.6,
    grip: { p: F(-6.6, 0, -4.0), tilt: 0.2 }, sup: { p: F(32, 0, -1.7) }, mag: F(8, 0, -12),
    hip: V3(0.135, -0.17, -0.42), hipR: [0.015, 0.045, 0.02], adsZ: -0.19, kick: { z: 1.25, rx: 2.6, y: 0.12 }, mass: 1, sprint: [-0.22, 0.62, 0.28],
  },
  {
    id: 'shotgun', skin: { shell: [0xff6a3d], accent: [0xffd23f], glow: [0xffe27a] },
    muzzle: F(65.2, 0, 2.6), eject: F(7, -2.7, 2.6), sight: 6.9,
    grip: { p: F(-8.2, 0, -3.9), tilt: 0.2 }, sup: { p: F(33.4, 0, -2.9), pump: true }, mag: F(6, 0, -5),
    hip: V3(0.135, -0.155, -0.42), hipR: [0.02, 0.05, 0.02], adsZ: -0.2, kick: { z: 3.6, rx: 8.5, y: 0.5 }, mass: 0.8, sprint: [-0.2, 0.6, 0.3],
  },
  {
    id: 'amr', skin: { shell: [0x3a4bc9], accent: [0x16d0b4], glow: [0x7dffe6], mid: [0x27306b] },
    muzzle: F(107, 0, 1.4), eject: F(-3.6, -2.9, 2.6), sight: 10.2,
    grip: { p: F(-8.8, 0, -3.9), tilt: 0.2 }, sup: { p: F(37, 0, -1.3) }, mag: F(11, 0, -9),
    hip: V3(0.15, -0.205, -0.44), hipR: [0.015, 0.05, 0.02], adsZ: -0.17, kick: { z: 4.4, rx: 7.2, y: 0.4 }, mass: 0.62, sprint: [-0.18, 0.55, 0.3],
  },
];
const ELBOW_R = V3(0.3, -0.46, 0.06), ELBOW_L = V3(-0.3, -0.5, -0.02);
const WRIST_R = F(-4.4, -2.2, -4.0), WRIST_L = F(-4.4, 2.0, -3.9);
// telapak kiri memegang gagang pistol dari kiri: telapak menghadap kanan, jari melingkar ke depan
const CUP = new T.Quaternion().setFromRotationMatrix(new T.Matrix4().makeBasis(V3(0, 0, -1), V3(-1, 0, 0), V3(0, 1, 0)).transpose());

// pegas teredam: gerak terus halus walau target melompat (tembakan, mendarat, menoleh cepat)
class Spring {
  constructor(k, c) { this.k = k; this.c = c; this.x = 0; this.v = 0; }
  step(dt, to = 0) { for (let n = Math.max(1, Math.ceil(dt / 0.008)), h = dt / n; n > 0; n--) { this.v += (-(this.x - to) * this.k - this.v * this.c) * h; this.x += this.v * h; } return this.x; }
}
const seg = (t, a, b) => ease(clamp((t - a) / (b - a), 0, 1));

const VM_FOV = 56;

export class Viewmodels {
  constructor(camera) {
    this.camera = camera;
    this.root = new T.Group();
    camera.add(this.root);
    this.handMat = vmMaterial({}, camera);
    this.hands = new T.Group(); this.root.add(this.hands);
    this.handR = vmMesh('handR', this.handMat); this.handL = vmMesh('handL', this.handMat);
    this.armR = vmMesh('arm', this.handMat); this.armL = vmMesh('arm', this.handMat);
    this.hands.add(this.handR, this.handL, this.armR, this.armL);
    this.defs = DEFS.map((D) => this.build(D));

    // kilatan moncong: dua bintang tipis berputar acak
    const star = new T.Shape(), n = 8;
    for (let i = 0; i < n * 2; i++) {
      const r = i % 2 ? 0.022 : i % 4 ? 0.06 : 0.095, a = (i / (n * 2)) * TAU;
      if (i) star.lineTo(Math.cos(a) * r, Math.sin(a) * r); else star.moveTo(Math.cos(a) * r, Math.sin(a) * r);
    }
    star.closePath();
    const sg = new T.ShapeGeometry(star);
    const fm = (color, o) => new T.ShaderMaterial({
      uniforms: { ...VM, uC: { value: new T.Color(color) } }, depthTest: false, depthWrite: false, transparent: true, blending: T.AdditiveBlending,
      vertexShader: 'uniform mat4 uVmProj; void main(){ gl_Position = uVmProj * modelViewMatrix * vec4(position, 1.0); gl_Position.z = -gl_Position.w; }',
      fragmentShader: `uniform vec3 uC; void main(){ gl_FragColor = vec4(uC, ${o}); \n#include <colorspace_fragment>\n}`,
    });
    this.flash = new T.Group();
    const o = new T.Mesh(sg, fm(0xffa24a, '0.8')), inn = new T.Mesh(sg, fm(0xfff3cf, '0.95'));
    inn.scale.setScalar(0.5); o.renderOrder = 20; inn.renderOrder = 21; o.frustumCulled = inn.frustumCulled = false;
    this.flash.add(o, inn);
    this.flash.visible = false;
    this.flashT = 0;

    this.cur = 0; this.nextW = 0; this.phase = ''; this.sw = 1;
    this.sp = { kz: new Spring(260, 24), krx: new Spring(240, 20), kry: new Spring(200, 20), krz: new Spring(180, 18), ky: new Spring(220, 22), lx: new Spring(150, 17), ly: new Spring(150, 17), roll: new Spring(90, 15), land: new Spring(150, 15), run: new Spring(90, 17), slide: new Spring(900, 46) };
    this.inspT = -1;
    this._v = V3(0, 0, 0); this._w = V3(0, 0, 0); this._q = new T.Quaternion(); this._e = new T.Euler(0, 0, 0, 'YXZ'); this._m = new T.Matrix4(); this._z = V3(0, 0, 1);
    this.aspect = 16 / 9; this.setAspect(this.aspect);
    this.use(0);
  }

  build(D) {
    const g = new T.Group(), parts = {}, mat = vmMaterial(D.skin, this.camera), R = rangesOf(D.id);
    let glass = null;
    modelGeometry(D.id);
    for (const k of Object.keys(R)) {
      const m = vmMesh(D.id, k === 'glass' ? (glass = vmMaterial(D.skin, this.camera, true)) : mat, R[k]);
      g.add(m); parts[k] = m;
      if (k === 'glass') m.renderOrder = 10;
    }
    g.visible = false;
    this.root.add(g);
    return { ...D, group: g, parts, mat, glass };
  }

  // FOV senjata tetap; di layar sempit dilebarkan supaya senjata tidak memenuhi layar
  setAspect(a) {
    this.aspect = a;
    const f = a < 1.5 ? VM_FOV + (1.5 - a) * 16 : VM_FOV;
    const n = 0.012, top = n * Math.tan((f * Math.PI) / 360);
    VM.uVmProj.value.makePerspective(-top * a, top * a, top, -top, n, 6);
    this.tan = Math.tan((f * Math.PI) / 360);
  }

  use(i) {
    this.defs.forEach((d, k) => { d.group.visible = k === i; });
    this.cur = i;
    const d = this.defs[i];
    d.group.add(this.flash);
    this.flash.position.copy(d.muzzle);
    this.flash.visible = false;
    this.inspT = -1;
    // warna sarung tangan mengikuti aksen senjata
    this.handMat.uniforms.uMatC.value[4].copy(d.mat.uniforms.uMatC.value[4]);
  }

  showAll(v) { this.defs.forEach((d, k) => { d.group.visible = v ? true : k === this.cur; }); }

  switchTo(i) {
    if (i === this.cur && !this.phase) return false;
    this.nextW = i; this.phase = 'down'; this.inspT = -1;
    return true;
  }
  get switching() { return this.phase !== ''; }
  inspect() { if (!this.phase && this.inspT < 0) this.inspT = 0; }
  land(v) { this.sp.land.v -= clamp(v, 0, 12) * 0.16; }

  fire(ads) {
    const d = this.defs[this.cur], s = this.sp, k = ads > 0.5 ? 0.55 : 1, r = () => Math.random() - 0.5;
    this.inspT = -1;
    s.kz.v += d.kick.z * k; s.krx.v += d.kick.rx * k * (0.9 + Math.random() * 0.2); s.ky.v += d.kick.y * k;
    s.kry.v += r() * d.kick.rx * 0.35 * k; s.krz.v += r() * d.kick.rx * 0.7 * k;
    s.slide.x = 1; s.slide.v = 0;
    this.flashT = 0.045;
    this.flash.visible = true;
    this.flash.rotation.z = Math.random() * TAU;
    this.flash.scale.setScalar((0.8 + Math.random() * 0.4) * WEAPONS[this.cur].flash * (ads > 0.5 ? 0.55 : 1));
    VM.uFlashV.value = 0.9 * WEAPONS[this.cur].flash;
  }

  // titik di model -> titik di dunia yang jatuh di piksel yang sama (FOV senjata berbeda dari FOV dunia)
  toWorld(out, p) {
    const d = this.defs[this.cur], cam = this.camera;
    this.root.updateWorldMatrix(true, false); d.group.updateMatrix();
    out.copy(p).applyMatrix4(d.group.matrix);
    const k = Math.tan((cam.fov * Math.PI) / 360) / this.tan;
    out.x *= k; out.y *= k;
    return out.applyMatrix4(cam.matrixWorld);
  }
  muzzleWorld(out) { return this.toWorld(out, this.defs[this.cur].muzzle); }
  ejectWorld(out) { return this.toWorld(out, this.defs[this.cur].eject); }

  placeArm(arm, hand, wrist, elbow) {
    hand.updateMatrix();
    this._v.copy(wrist).applyMatrix4(hand.matrix);
    arm.position.copy(this._v);
    this._w.copy(elbow).sub(this._v).normalize();
    arm.quaternion.setFromUnitVectors(this._z, this._w);
  }

  // S: { ads, mv, lx, ly, reload(-1..1), cycle(-1..1), scoped, hide, time, bob, strafe(-1..1), sprint, vy, shells }
  update(dt, S) {
    if (this.phase === 'down') {
      this.sw -= dt / 0.12;
      if (this.sw <= 0) { this.sw = 0; this.use(this.nextW); this.phase = 'up'; }
    } else if (this.phase === 'up') {
      this.sw += dt / 0.24;
      if (this.sw >= 1) { this.sw = 1; this.phase = ''; }
    }
    const d = this.defs[this.cur], g = d.group, s = this.sp, a = ease(clamp(S.ads, 0, 1)), h = 1 - a;

    // ayunan mouse: senjata tertinggal sedikit lalu menyusul; gerak samping memiringkan
    const iv = dt > 0 ? 1 / Math.max(dt, 1 / 240) : 0;
    const lx = s.lx.step(dt, clamp(-S.lx * iv * 0.000022, -0.075, 0.075) * d.mass), ly = s.ly.step(dt, clamp(S.ly * iv * 0.000022, -0.06, 0.06) * d.mass);
    const roll = s.roll.step(dt, -(S.strafe || 0) * 0.075), run = s.run.step(dt, S.sprint && !a && S.reload < 0 && !this.phase ? 1 : 0);
    const land = s.land.step(dt, clamp(-(S.vy || 0) * 0.005, -0.03, 0.03));
    const kz = s.kz.step(dt), krx = s.krx.step(dt), kry = s.kry.step(dt), krz = s.krz.step(dt), ky = s.ky.step(dt), sl = clamp(s.slide.step(dt), 0, 1);

    // langkah: angka delapan; napas saat diam
    const b = S.bob || 0, bobA = S.mv * (0.12 + 0.88 * h) * (1 + run * 0.9);
    const bx = Math.sin(b) * 0.0075 * bobA, by = -Math.abs(Math.cos(b)) * 0.0085 * bobA + Math.sin(S.time * 1.7) * 0.0013 * h;

    let px = d.hip.x * h + bx + lx * 0.32 * (0.3 + 0.7 * h), py = d.hip.y * h - (d.sight / 100) * a + by - ly * 0.3 * (0.3 + 0.7 * h) + land + ky * 0.35, pz = d.hip.z * h + d.adsZ * a + kz;
    let rx = d.hipR[0] * h + krx + ly * 1.1 * (0.25 + 0.75 * h), ry = d.hipR[1] * h + kry + lx * 1.25 * (0.25 + 0.75 * h), rz = d.hipR[2] * h + krz + roll * (0.2 + 0.8 * h) + lx * 0.7 + Math.sin(b) * 0.014 * bobA;

    // lari: laras turun dan menyilang
    rx += run * d.sprint[0]; ry += run * d.sprint[1]; rz += run * d.sprint[2]; py -= run * 0.018; px -= run * 0.015;

    // keluar/masuk: diputar dari bawah, sedikit melewati lalu kembali
    const sw = this.phase === 'down' ? ease(this.sw) : 1 - (1 - this.sw) ** 3, os = this.phase === 'up' ? Math.sin(this.sw * Math.PI) * 0.09 : 0;
    py -= (1 - sw) * 0.26; rx -= (1 - sw) * 0.95 - os; rz += (1 - sw) * 0.5; ry += (1 - sw) * 0.3;

    // isi ulang
    const r = S.reload, P = d.parts;
    let mag = 0, magOut = 0, handK = 0, boltK = 0, shell = 0;
    if (r >= 0) {
      if (WEAPONS[this.cur].perShell) {
        const t = clamp(S.shells ?? r, 0, 1), up = 0.85;
        rx += 0.2 * up; rz += -0.5 * up; py += 0.012; ry += 0.1;
        handK = Math.sin(t * Math.PI) ** 0.8; shell = handK;
      } else {
        const tilt = seg(r, 0, 0.14) * (1 - seg(r, 0.8, 0.97));
        rx += tilt * 0.3; rz += tilt * (d.id === 'pistol' ? 0.42 : -0.34); py += tilt * 0.018; px -= tilt * 0.02; ry += tilt * 0.12;
        mag = seg(r, 0.16, 0.34) * (1 - seg(r, 0.5, 0.66)); magOut = r > 0.36 && r < 0.48 ? 1 : 0;
        handK = seg(r, 0.06, 0.18) * (1 - seg(r, 0.7, 0.82));
        const tap = Math.exp(-(((r - 0.67) / 0.022) ** 2)); py += tap * 0.014; rx += tap * 0.05;
        boltK = seg(r, 0.76, 0.84) * (1 - seg(r, 0.86, 0.9));
        rz += boltK * 0.1; pz += boltK * 0.012;
      }
    }

    // lihat senjata (tombol Y)
    if (this.inspT >= 0) {
      this.inspT += dt / 3.2;
      if (this.inspT >= 1 || a > 0.1 || r >= 0 || S.sprint) this.inspT = -1;
      else { const t = this.inspT, i1 = seg(t, 0, 0.2) * (1 - seg(t, 0.46, 0.6)), i2 = seg(t, 0.46, 0.6) * (1 - seg(t, 0.86, 1)); ry += i1 * 0.85 - i2 * 0.5; rz += i1 * 0.35 + i2 * -1.0; rx += i1 * 0.2 + i2 * 0.28; px -= (i1 + i2) * 0.07; py += (i1 + i2) * 0.035; pz -= (i1 + i2) * 0.07; }
    }

    g.position.set(px, py, pz);
    g.rotation.set(rx, ry, rz, 'YXZ');

    // bagian bergerak
    const cyc = S.cycle >= 0 ? clamp(S.cycle, 0, 1) : -1;
    const pumpK = cyc >= 0 ? Math.sin(seg(cyc, 0.18, 0.92) * Math.PI) : 0;
    if (P.rear) P.rear.visible = a < 0.35 || S.scoped;
    if (P.slide) P.slide.position.z = Math.max(sl * 0.042, boltK * 0.042);
    if (P.hammer) P.hammer.rotation.x = 0;
    if (P.pump) P.pump.position.z = pumpK * 0.1;
    if (P.bolt) {
      if (d.id === 'amr') { const lift = cyc >= 0 ? seg(cyc, 0.12, 0.3) * (1 - seg(cyc, 0.78, 0.95)) : boltK; const back = cyc >= 0 ? Math.sin(seg(cyc, 0.26, 0.84) * Math.PI) : boltK; this.turn(P.bolt, lift * 1.0, F(0, -1.6, 2.6)); P.bolt.position.z += back * 0.085; } else P.bolt.position.z = Math.max(sl, boltK, d.id === 'shotgun' ? pumpK : 0) * 0.06;
    }
    if (P.charge) P.charge.position.z = boltK * 0.07;
    if (P.mag) { P.mag.position.set(-mag * 0.03, -mag * 0.2, mag * 0.05); P.mag.visible = !magOut; }

    // tangan
    g.updateMatrix();
    const gq = g.quaternion, hR = this.handR, hL = this.handL;
    hR.position.copy(d.grip.p); hR.rotation.set(d.grip.tilt, 0, 0);
    let boltHand = 0;
    if (d.id === 'amr' && cyc >= 0) boltHand = seg(cyc, 0.02, 0.14) * (1 - seg(cyc, 0.88, 1));
    if (boltHand) { const back = Math.sin(seg(cyc, 0.26, 0.84) * Math.PI), lift = seg(cyc, 0.12, 0.3) * (1 - seg(cyc, 0.78, 0.95)); this._v.copy(F(-9, -5.6 - lift * 1.2, 4.2 + lift * 4.6)); this._v.z += back * 0.085; hR.position.lerp(this._v, boltHand); hR.rotation.set(d.grip.tilt, 0, -boltHand * 0.9); }
    hR.position.applyMatrix4(g.matrix); hR.quaternion.premultiply(gq);
    const L = d.sup, p = this._v.copy(L.p);
    if (L.pump) p.z += pumpK * 0.1;
    if (handK) {
      if (shell) p.lerp(this._w.copy(d.mag).add(F(0, 2, -9 * (1 - shell))), shell);
      else { this._w.copy(d.mag); this._w.y -= mag * 0.2; this._w.x -= mag * 0.03; this._w.z += mag * 0.05; p.lerp(this._w, handK); }
    }
    if (boltK && d.id === 'ar') p.lerp(this._w.copy(F(11 - boltK * 7, 3.4, 5.6)), seg(S.reload, 0.72, 0.78) * (1 - seg(S.reload, 0.88, 0.96)));
    hL.position.copy(p).applyMatrix4(g.matrix);
    hL.quaternion.copy(gq);
    if (L.cup) { hL.quaternion.multiply(CUP); } else if (handK && !shell) hL.quaternion.multiply(this._q.setFromEuler(this._e.set(0, 0, -handK * 0.9, 'YXZ')));
    if (L.cup && d.id === 'pistol') hL.position.add(this._w.set(-0.006 - handK * 0.02, 0, 0));
    this.placeArm(this.armR, hR, WRIST_R, ELBOW_R);
    this.placeArm(this.armL, hL, WRIST_L, ELBOW_L);

    VM.uFlashV.value *= Math.exp(-dt * 34);
    // cahaya kunci: separuh matahari dunia, separuh lampu tetap dari kiri atas, supaya senjata tidak pernah gelap total
    this._w.copy(LIGHT.uSun.value).applyQuaternion(this._q.copy(this.camera.quaternion).invert());
    VM.uSunV.value.set(-0.45, 0.8, 0.55).normalize().addScaledVector(this._w, 0.8).normalize();
    if (this.flashT > 0) { this.flashT -= dt; if (this.flashT <= 0) this.flash.visible = false; }
    this.root.visible = !(S.scoped || S.hide);
  }
  // putar bagian di sekitar sumbu laras yang lewat titik c
  turn(m, ang, c) {
    m.rotation.set(0, 0, -ang);
    this._v.copy(c).applyQuaternion(m.quaternion);
    m.position.set(c.x - this._v.x, c.y - this._v.y, 0);
  }
}
