import * as THREE from 'three';
import { rangesOf, vmMaterial, vmMesh, VM, LIGHT } from './models.js';
import { WEAPONS } from './gun.js';

const T = THREE;
const TAU = Math.PI * 2;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const ease = (t) => t * t * (3 - 2 * t);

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
    rack: [11, 3.4, 5.6], grip: { p: F(-6.6, 0, -4.0), tilt: 0.2 }, sup: { p: F(32, 0, -1.7) }, mag: F(8, 0, -12),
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
    hip: V3(0.15, -0.205, -0.44), hipR: [0.015, 0.05, 0.02], adsZ: -0.17, kick: { z: 4.4, rx: 7.2, y: 0.4 }, mass: 0.62, sprint: [-0.18, 0.55, 0.3], turnBolt: true,
  },
  {
    id: 'smg', skin: { shell: [0x2f8f86], accent: [0xffd23f], glow: [0xffe27a] },
    muzzle: F(39, 0, 1.8), eject: F(5.6, -2.4, 3.2), sight: 8.6, rack: [13, 4.2, 4.6],
    grip: { p: F(-5.6, 0, -3.9), tilt: 0.2 }, sup: { p: F(23.6, 0, -2.4) }, mag: F(6, 0, -14),
    hip: V3(0.13, -0.16, -0.4), hipR: [0.015, 0.05, 0.02], adsZ: -0.2, kick: { z: 0.9, rx: 2.0, y: 0.1 }, mass: 1.1, sprint: [-0.25, 0.6, 0.28],
  },
  {
    id: 'revolver', skin: { shell: [0xb9c0d4, 0.75, 0.28], accent: [0xb3364a], glow: [0xff8f9f], rubber: [0x5a3526] },
    muzzle: F(23.6, 0, 4.3), eject: F(2, -2, 3), sight: 7.55, cylinder: { at: F(0, 0, 2.9), hinge: F(0, 1.3, 0.2) },
    grip: { p: F(-4.6, 0, -0.1), tilt: 0.21 }, sup: { p: F(-4.6, 0.6, -5.2), cup: true }, mag: F(1, 5.5, -3.5),
    hip: V3(0.12, -0.135, -0.44), hipR: [0.02, 0.06, 0.02], adsZ: -0.32, kick: { z: 2.6, rx: 12, y: 0.5 }, mass: 1.05, sprint: [-0.35, 0.18, 0.1],
  },
  {
    id: 'dmr', skin: { shell: [0xb59a6c], accent: [0xff6a3d], glow: [0xffb27a] },
    muzzle: F(83.4, 0, 1.6), eject: F(6.4, -2.6, 3), sight: 9.4,
    grip: { p: F(-7, 0, -4), tilt: 0.2 }, sup: { p: F(35, 0, -2) }, mag: F(8, 0, -10),
    hip: V3(0.14, -0.18, -0.42), hipR: [0.015, 0.045, 0.02], adsZ: -0.18, kick: { z: 2.6, rx: 5, y: 0.3 }, mass: 0.8, sprint: [-0.2, 0.58, 0.3],
  },
  {
    // tangan kosong: kedua kepalan di depan dada, bergantian meninju
    id: 'fist', skin: {}, bare: true,
    muzzle: F(30, 0, 0), eject: F(0, 0, 0), sight: 0,
    grip: { p: V3(0.02, 0, 0), tilt: 0 }, sup: { p: V3(-0.27, 0.005, -0.05) }, mag: F(0, 0, 0),
    hip: V3(0.125, -0.175, -0.42), hipR: [0, 0, 0], adsZ: -0.4, kick: { z: 0, rx: 0, y: 0 }, mass: 1.2, sprint: [-0.15, 0, 0],
  },
];
const PUNCH_T = 0.34;
const ELBOW_R = V3(0.3, -0.46, 0.06), ELBOW_L = V3(-0.3, -0.5, -0.02);
const WRIST_R = F(-4.4, -2.2, -4.0), WRIST_L = F(-4.4, 2.0, -3.9), WRIST_F = F(-6.4, 0, 0);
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
    this.fistR = vmMesh('fist', this.handMat); this.fistL = vmMesh('fist', this.handMat); this.fistL.scale.x = -1;
    this.hands.add(this.handR, this.handL, this.fistR, this.fistL, this.armR, this.armL);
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
    this.sp = { kz: new Spring(260, 24), krx: new Spring(240, 20), kry: new Spring(200, 20), krz: new Spring(180, 18), ky: new Spring(220, 22), lx: new Spring(150, 17), ly: new Spring(150, 17), roll: new Spring(90, 15), land: new Spring(150, 15), slide: new Spring(900, 46) };
    this.relT = 0; this.lookT = 0; this.punch = 0; this.side = 1;
    this._v = V3(0, 0, 0); this._w = V3(0, 0, 0); this._q = new T.Quaternion(); this._e = new T.Euler(0, 0, 0, 'YXZ'); this._m = new T.Matrix4(); this._z = V3(0, 0, 1);
    this.aspect = 16 / 9; this.setAspect(this.aspect);
    this.use(0);
  }

  build(D) {
    const g = new T.Group(), parts = {}, mat = vmMaterial(D.skin, this.camera), R = D.bare ? {} : rangesOf(D.id);
    let glass = null;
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
    this.handR.visible = this.handL.visible = !d.bare; this.fistR.visible = this.fistL.visible = !!d.bare;
    // warna sarung tangan mengikuti aksen senjata
    this.handMat.uniforms.uMatC.value[4].copy(d.mat.uniforms.uMatC.value[4]);
  }

  showAll(v) { this.defs.forEach((d, k) => { d.group.visible = v ? true : k === this.cur; }); }

  switchTo(i) {
    if (i === this.cur && !this.phase) return false;
    this.nextW = i; this.phase = 'down';
    return true;
  }
  get switching() { return this.phase !== ''; }
  land(v) { this.sp.land.v -= clamp(v, 0, 12) * 0.16; }

  fire(ads) {
    const d = this.defs[this.cur], s = this.sp, k = ads > 0.5 ? 0.55 : 1, r = () => Math.random() - 0.5;
    if (d.bare) { this.punch = 1; this.side = -this.side; return; }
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

  // S: { ads, mv, lx, ly, reload(-1..1), relP(0..1), cycle(-1..1), scoped, hide, time, bob, strafe(-1..1), sprint, run(0..1), look(-1..1), lookP(0..1), vy }
  // run, relP, dan lookP dipegang gun.js: peluru baru keluar saat semuanya 0, jadi laras yang tampil selalu searah tembakan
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
    const roll = s.roll.step(dt, -(S.strafe || 0) * 0.075), run = ease(S.run || 0);
    const land = s.land.step(dt, clamp(-(S.vy || 0) * 0.005, -0.03, 0.03));
    const kz = s.kz.step(dt), krx = s.krx.step(dt), kry = s.kry.step(dt), krz = s.krz.step(dt), ky = s.ky.step(dt), sl = clamp(s.slide.step(dt), 0, 1);

    // langkah: angka delapan; napas saat diam
    const b = S.bob || 0, bobA = S.mv * (0.12 + 0.88 * h) * (1 + run * 0.9);
    const bx = Math.sin(b) * 0.0075 * bobA, by = -Math.abs(Math.cos(b)) * 0.0085 * bobA + Math.sin(S.time * 1.7) * 0.0013 * h;

    let px = d.hip.x * h + bx + lx * 0.32 * (0.12 + 0.88 * h), py = d.hip.y * h - (d.sight / 100) * a + by - ly * 0.3 * (0.12 + 0.88 * h) + land * (0.08 + 0.92 * h) + ky * 0.35, pz = d.hip.z * h + d.adsZ * a + kz;
    let rx = d.hipR[0] * h + krx + ly * 1.1 * (0.1 + 0.9 * h), ry = d.hipR[1] * h + kry + lx * 1.25 * (0.1 + 0.9 * h), rz = d.hipR[2] * h + krz + roll * (0.2 + 0.8 * h) + lx * 0.7 + Math.sin(b) * 0.014 * bobA;

    // lari: laras turun dan menyilang
    rx += run * d.sprint[0]; ry += run * d.sprint[1]; rz += run * d.sprint[2]; py -= run * 0.018; px -= run * 0.015;

    // keluar/masuk: diputar dari bawah, sedikit melewati lalu kembali
    const sw = this.phase === 'down' ? ease(this.sw) : 1 - (1 - this.sw) ** 3, os = this.phase === 'up' ? Math.sin(this.sw * Math.PI) * 0.09 : 0;
    py -= (1 - sw) * 0.26; rx -= (1 - sw) * 0.95 - os; rz += (1 - sw) * 0.5; ry += (1 - sw) * 0.3;

    // isi ulang
    // dibatalkan di tengah jalan (menembak, ganti senjata): pose terakhir memudar, tidak meloncat
    if (S.reload >= 0) this.relT = S.reload;
    const rw = ease(S.relP || 0), r = rw > 0 ? this.relT : -1, P = d.parts;
    let mag = 0, magOut = 0, handK = 0, boltK = 0, shell = 0;
    if (r >= 0) {
      if (WEAPONS[this.cur].perShell) {
        const t = r, up = 0.85 * rw;
        rx += 0.2 * up; rz += -0.5 * up; py += 0.012 * rw; ry += 0.1 * rw;
        handK = Math.sin(t * Math.PI) ** 0.8 * rw; shell = handK;
      } else {
        const tilt = seg(r, 0, 0.14) * (1 - seg(r, 0.8, 0.97)) * rw;
        rx += tilt * 0.3; rz += tilt * (d.sup.cup ? 0.42 : -0.34); py += tilt * 0.018; px -= tilt * 0.02; ry += tilt * 0.12;
        mag = seg(r, 0.16, 0.34) * (1 - seg(r, 0.5, 0.66)) * rw; magOut = !d.cylinder && S.reload > 0.36 && S.reload < 0.48 ? 1 : 0;
        handK = seg(r, 0.06, 0.18) * (1 - seg(r, 0.7, 0.82)) * rw;
        const tap = Math.exp(-(((r - 0.67) / 0.022) ** 2)) * rw; py += tap * 0.014; rx += tap * 0.05;
        boltK = seg(r, 0.76, 0.84) * (1 - seg(r, 0.86, 0.9)) * rw;
        rz += boltK * 0.1; pz += boltK * 0.012;
      }
    }

    // lihat senjata (tombol Y)
    if (S.look >= 0) this.lookT = S.look;
    if (S.lookP > 0) {
      const t = this.lookT, lw = ease(S.lookP), i1 = seg(t, 0, 0.2) * (1 - seg(t, 0.46, 0.6)) * lw, i2 = seg(t, 0.46, 0.6) * (1 - seg(t, 0.86, 1)) * lw;
      ry += i1 * 0.85 - i2 * 0.5; rz += i1 * 0.35 + i2 * -1.0; rx += i1 * 0.2 + i2 * 0.28; px -= (i1 + i2) * 0.07; py += (i1 + i2) * 0.035; pz -= (i1 + i2) * 0.07;
    }

    g.position.set(px, py, pz);
    g.rotation.set(rx, ry, rz, 'YXZ');

    // bagian bergerak
    const cyc = S.cycle >= 0 ? clamp(S.cycle, 0, 1) : -1;
    const pumpK = cyc >= 0 ? Math.sin(seg(cyc, 0.18, 0.92) * Math.PI) : 0;
    if (P.rear) P.rear.visible = a < 0.35 || S.scoped;
    if (P.slide) P.slide.position.z = Math.max(sl * 0.042, boltK * 0.042);
    if (P.pump) P.pump.position.z = pumpK * 0.1;
    if (P.bolt) {
      if (d.turnBolt) { const lift = cyc >= 0 ? seg(cyc, 0.12, 0.3) * (1 - seg(cyc, 0.78, 0.95)) : boltK; const back = cyc >= 0 ? Math.sin(seg(cyc, 0.26, 0.84) * Math.PI) : boltK; this.turn(P.bolt, lift * 1.0, F(0, -1.6, 2.6)); P.bolt.position.z += back * 0.085; } else P.bolt.position.z = Math.max(sl, boltK, pumpK) * 0.06;
    }
    if (P.charge) P.charge.position.z = boltK * 0.07;
    if (d.cylinder) this.swing(P.mag, d.cylinder, mag * 1.5, sl * (TAU / 6));
    else if (P.mag) { P.mag.position.set(-mag * 0.03, -mag * 0.2, mag * 0.05); P.mag.visible = !magOut; }

    // tangan
    g.updateMatrix();
    const gq = g.quaternion, hR = this.handR, hL = this.handL;
    hR.position.copy(d.grip.p); hR.rotation.set(d.grip.tilt, 0, 0);
    let boltHand = 0;
    if (d.turnBolt && cyc >= 0) boltHand = seg(cyc, 0.02, 0.14) * (1 - seg(cyc, 0.88, 1));
    if (boltHand) { const back = Math.sin(seg(cyc, 0.26, 0.84) * Math.PI), lift = seg(cyc, 0.12, 0.3) * (1 - seg(cyc, 0.78, 0.95)); this._v.copy(F(-9, -5.6 - lift * 1.2, 4.2 + lift * 4.6)); this._v.z += back * 0.085; hR.position.lerp(this._v, boltHand); hR.rotation.set(d.grip.tilt, 0, -boltHand * 0.9); }
    hR.position.applyMatrix4(g.matrix); hR.quaternion.premultiply(gq);
    const L = d.sup, p = this._v.copy(L.p);
    if (L.pump) p.z += pumpK * 0.1;
    if (handK) {
      if (shell) p.lerp(this._w.copy(d.mag).add(F(0, 2, -9 * (1 - shell))), shell);
      else if (d.cylinder) p.lerp(d.mag, handK);
      else { this._w.copy(d.mag); this._w.y -= mag * 0.2; this._w.x -= mag * 0.03; this._w.z += mag * 0.05; p.lerp(this._w, handK); }
    }
    if (boltK && d.rack) p.lerp(this._w.copy(F(d.rack[0] - boltK * 7, d.rack[1], d.rack[2])), seg(r, 0.72, 0.78) * (1 - seg(r, 0.88, 0.96)) * rw);
    hL.position.copy(p).applyMatrix4(g.matrix);
    hL.quaternion.copy(gq);
    if (L.cup) { hL.quaternion.multiply(CUP); } else if (handK && !shell) hL.quaternion.multiply(this._q.setFromEuler(this._e.set(0, 0, -handK * 0.9, 'YXZ')));
    if (L.cup) hL.position.add(this._w.set(-0.006 - handK * 0.02, 0, 0));
    if (d.bare) this.boxing(dt, g, d);
    else { this.placeArm(this.armR, hR, WRIST_R, ELBOW_R); this.placeArm(this.armL, hL, WRIST_L, ELBOW_L); }

    VM.uFlashV.value *= Math.exp(-dt * 34);
    // cahaya kunci: separuh matahari dunia, separuh lampu tetap dari kiri atas, supaya senjata tidak pernah gelap total
    this._w.copy(LIGHT.uSun.value).applyQuaternion(this._q.copy(this.camera.quaternion).invert());
    VM.uSunV.value.set(-0.45, 0.8, 0.55).normalize().addScaledVector(this._w, 0.8).normalize();
    if (this.flashT > 0) { this.flashT -= dt; if (this.flashT <= 0) this.flash.visible = false; }
    this.root.visible = !(S.scoped || S.hide);
  }
  // dua kepalan siap di depan dada; yang meninju maju ke tengah sambil memutar, yang lain mundur sedikit
  boxing(dt, g, d) {
    this.punch = Math.max(0, this.punch - dt / PUNCH_T);
    const t = 1 - this.punch, out = this.punch > 0 ? (t < 0.3 ? ease(t / 0.3) : 1 - ease((t - 0.3) / 0.7)) : 0;
    for (const s of [1, -1]) {
      const h = s > 0 ? this.fistR : this.fistL, k = s === this.side ? out : 0, back = s === this.side ? 0 : out;
      h.position.copy(s > 0 ? d.grip.p : d.sup.p).applyMatrix4(g.matrix);
      h.position.x -= s * k * 0.1; h.position.y += k * 0.09; h.position.z -= k * 0.26 - back * 0.05;
      h.quaternion.setFromEuler(this._e.set(0.5 - k * 0.45, s * (0.3 - k * 0.2), s * (0.75 - k * 0.75), 'YXZ')).premultiply(g.quaternion);
      this.placeArm(s > 0 ? this.armR : this.armL, h, WRIST_F, s > 0 ? ELBOW_R : ELBOW_L);
    }
  }
  // silinder revolver: berputar di porosnya (spin) dan mengayun keluar lewat engsel (a)
  swing(m, c, a, spin) {
    const co = Math.cos(a), si = Math.sin(a), x = c.at.x - c.hinge.x, y = c.at.y - c.hinge.y;
    m.rotation.set(0, 0, a + spin);
    this._v.copy(c.at).applyQuaternion(m.quaternion);
    m.position.set(c.hinge.x + x * co - y * si - this._v.x, c.hinge.y + x * si + y * co - this._v.y, 0);
  }
  // putar bagian di sekitar sumbu laras yang lewat titik c
  turn(m, ang, c) {
    m.rotation.set(0, 0, -ang);
    this._v.copy(c).applyQuaternion(m.quaternion);
    m.position.set(c.x - this._v.x, c.y - this._v.y, 0);
  }
}
