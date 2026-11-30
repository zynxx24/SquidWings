import * as THREE from 'three';
import { HEX } from './tex.js';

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

function box(g, mat, w, h, d, x, y, z, rx = 0, ry = 0, rz = 0) {
  const m = new T.Mesh(new T.BoxGeometry(w, h, d), mat);
  m.position.set(x, y, z); m.rotation.set(rx, ry, rz);
  g.add(m); return m;
}
// silinder sepanjang sumbu z; rFront di sisi moncong (-z)
function cyl(g, mat, rFront, rBack, len, x, y, z, seg = 10) {
  const geo = new T.CylinderGeometry(rBack, rFront, len, seg);
  geo.rotateX(Math.PI / 2);
  const m = new T.Mesh(geo, mat);
  m.position.set(x, y, z);
  g.add(m); return m;
}

function buildPistol(M) {
  const g = new T.Group(), parts = {};
  const slide = new T.Group(); g.add(slide); parts.slide = slide;
  box(slide, M.blue, 0.034, 0.04, 0.21, 0, 0.05, -0.07);
  box(slide, M.ink, 0.02, 0.012, 0.2, 0, 0.076, -0.07);
  box(slide, M.orange, 0.006, 0.016, 0.012, 0, 0.09, -0.168);
  box(slide, M.orange, 0.008, 0.014, 0.012, -0.011, 0.09, 0.024);
  box(slide, M.orange, 0.008, 0.014, 0.012, 0.011, 0.09, 0.024);
  box(g, M.ink, 0.03, 0.022, 0.17, 0, 0.016, -0.045);
  box(g, M.paper, 0.034, 0.1, 0.05, 0, -0.04, 0.035, 0.22, 0, 0);
  box(g, M.ink, 0.008, 0.008, 0.05, 0, -0.004, -0.04);
  box(g, M.pink, 0.052, 0.078, 0.064, 0.004, -0.044, 0.04, 0.22, 0, 0);
  box(g, M.pink, 0.036, 0.03, 0.05, 0, 0.002, 0.07);
  return {
    group: g, parts, muzzle: new T.Vector3(0, 0.05, -0.18), eject: new T.Vector3(0.02, 0.06, -0.02),
    hip: new T.Vector3(0.17, -0.165, -0.42), ads: new T.Vector3(0, -0.108, -0.28), scale: 0.8, hipYaw: 0.05,
    kickBack: 0.03, kickRot: 0.1, kickDecay: 9,
  };
}

function buildAR(M) {
  const g = new T.Group(), parts = {};
  box(g, M.ink, 0.046, 0.066, 0.26, 0, 0, -0.09);
  box(g, M.blue, 0.03, 0.022, 0.22, 0, 0.044, -0.09);
  box(g, M.ink, 0.008, 0.034, 0.014, -0.014, 0.078, 0.0);
  box(g, M.ink, 0.008, 0.034, 0.014, 0.014, 0.078, 0.0);
  box(g, M.orange, 0.004, 0.04, 0.006, 0, 0.074, -0.5);
  box(g, M.orange, 0.054, 0.058, 0.26, 0, 0.004, -0.34);
  box(g, M.ink, 0.04, 0.012, 0.26, 0, 0.038, -0.34);
  cyl(g, M.ink, 0.011, 0.011, 0.2, 0, 0.012, -0.57);
  cyl(g, M.orange, 0.019, 0.017, 0.06, 0, 0.012, -0.67);
  const mag = new T.Group(); mag.position.set(0, 0, 0); g.add(mag); parts.mag = mag;
  box(mag, M.paper, 0.032, 0.13, 0.052, 0, -0.09, -0.11, -0.12, 0, 0);
  box(g, M.ink, 0.036, 0.09, 0.042, 0, -0.075, 0.035, 0.35, 0, 0);
  const rear = new T.Group(); g.add(rear); parts.rear = rear;
  box(rear, M.blue, 0.04, 0.07, 0.12, 0, -0.012, 0.14);
  box(rear, M.orange, 0.044, 0.082, 0.02, 0, -0.012, 0.205);
  box(g, M.pink, 0.05, 0.075, 0.06, 0.012, -0.082, 0.04, 0.35, 0, 0);
  box(g, M.pink, 0.062, 0.058, 0.1, -0.012, -0.03, -0.34);
  return {
    group: g, parts, muzzle: new T.Vector3(0, 0.012, -0.7), eject: new T.Vector3(0.028, 0.02, -0.04),
    hip: new T.Vector3(0.17, -0.185, -0.44), ads: new T.Vector3(0, -0.11, -0.3), scale: 0.85, hipYaw: 0.05,
    kickBack: 0.022, kickRot: 0.05, kickDecay: 14,
  };
}

function buildShotgun(M) {
  const g = new T.Group(), parts = {};
  box(g, M.blue, 0.054, 0.074, 0.2, 0, 0, -0.02);
  cyl(g, M.ink, 0.016, 0.016, 0.62, 0, 0.026, -0.43);
  cyl(g, M.ink, 0.013, 0.013, 0.46, 0, -0.016, -0.36);
  box(g, M.ink, 0.007, 0.007, 0.5, 0, 0.046, -0.44);
  box(g, M.orange, 0.012, 0.016, 0.012, 0, 0.054, -0.73);
  const rear = new T.Group(); g.add(rear); parts.rear = rear;
  box(rear, M.paper, 0.044, 0.085, 0.16, 0, -0.03, 0.15, 0.08, 0, 0);
  box(g, M.ink, 0.04, 0.08, 0.04, 0, -0.065, 0.05, 0.3, 0, 0);
  box(g, M.pink, 0.05, 0.075, 0.06, 0.012, -0.075, 0.045, 0.3, 0, 0);
  const pump = new T.Group(); g.add(pump); parts.pump = pump;
  box(pump, M.orange, 0.058, 0.052, 0.17, 0, -0.016, -0.33);
  box(pump, M.pink, 0.066, 0.056, 0.095, -0.006, -0.05, -0.33);
  return {
    group: g, parts, muzzle: new T.Vector3(0, 0.026, -0.745), eject: new T.Vector3(0.03, 0.02, -0.02),
    hip: new T.Vector3(0.17, -0.18, -0.4), ads: new T.Vector3(0, -0.077, -0.27), scale: 0.8, hipYaw: 0.05,
    kickBack: 0.06, kickRot: 0.16, kickDecay: 6,
  };
}

function buildAMR(M) {
  const g = new T.Group(), parts = {};
  box(g, M.blue, 0.062, 0.078, 0.36, 0, 0, -0.04);
  cyl(g, M.ink, 0.018, 0.018, 0.62, 0, 0.012, -0.62);
  cyl(g, M.orange, 0.022, 0.022, 0.02, 0, 0.012, -0.45);
  cyl(g, M.orange, 0.022, 0.022, 0.02, 0, 0.012, -0.6);
  box(g, M.orange, 0.05, 0.042, 0.13, 0, 0.012, -0.97);
  box(g, M.ink, 0.054, 0.01, 0.02, 0, 0.012, -0.95);
  box(g, M.ink, 0.054, 0.01, 0.02, 0, 0.012, -0.99);
  cyl(g, M.ink, 0.026, 0.026, 0.3, 0, 0.092, -0.06);
  cyl(g, M.ink, 0.036, 0.03, 0.07, 0, 0.092, -0.235);
  cyl(g, M.ink, 0.03, 0.03, 0.06, 0, 0.092, 0.11);
  box(g, M.ink, 0.02, 0.034, 0.03, 0, 0.06, -0.1);
  box(g, M.ink, 0.02, 0.034, 0.03, 0, 0.06, 0.02);
  box(g, M.orange, 0.02, 0.022, 0.02, 0, 0.122, -0.06);
  box(g, M.orange, 0.022, 0.02, 0.02, 0.04, 0.092, -0.06);
  const rear = new T.Group(); g.add(rear); parts.rear = rear;
  box(rear, M.ink, 0.05, 0.1, 0.16, 0, -0.03, 0.2);
  box(rear, M.paper, 0.04, 0.03, 0.12, 0, 0.04, 0.2);
  box(rear, M.orange, 0.056, 0.11, 0.02, 0, -0.03, 0.29);
  box(g, M.ink, 0.04, 0.095, 0.05, 0, -0.075, 0.08, 0.3, 0, 0);
  box(g, M.paper, 0.046, 0.09, 0.12, 0, -0.088, -0.04);
  box(g, M.ink, 0.012, 0.012, 0.22, -0.034, -0.045, -0.5);
  box(g, M.ink, 0.012, 0.012, 0.22, 0.034, -0.045, -0.5);
  const bolt = new T.Group(); bolt.position.set(0.04, 0.022, 0.05); g.add(bolt); parts.bolt = bolt;
  box(bolt, M.ink, 0.05, 0.01, 0.012, 0.022, 0, 0);
  box(bolt, M.orange, 0.026, 0.026, 0.026, 0.056, 0, 0);
  box(g, M.pink, 0.05, 0.075, 0.06, 0.01, -0.08, 0.085, 0.3, 0, 0);
  box(g, M.pink, 0.066, 0.06, 0.11, -0.005, -0.06, -0.3);
  return {
    group: g, parts, muzzle: new T.Vector3(0, 0.012, -1.04), eject: new T.Vector3(0.04, 0.03, 0.05),
    hip: new T.Vector3(0.19, -0.2, -0.46), ads: new T.Vector3(0, -0.12, -0.32), scale: 0.72, hipYaw: 0.06,
    kickBack: 0.07, kickRot: 0.14, kickDecay: 4.5,
  };
}

export class Viewmodels {
  constructor(camera, M) {
    this.root = new T.Group();
    camera.add(this.root);
    this.defs = [buildPistol(M), buildAR(M), buildShotgun(M), buildAMR(M)];
    this.defs.forEach((d) => { this.root.add(d.group); d.group.visible = false; });

    const star = new T.Shape();
    const n = 10;
    for (let i = 0; i < n * 2; i++) {
      const r = i % 2 ? 0.03 : 0.085, a = (i / (n * 2)) * TAU;
      if (i) star.lineTo(Math.cos(a) * r, Math.sin(a) * r); else star.moveTo(Math.cos(a) * r, Math.sin(a) * r);
    }
    star.closePath();
    const sg = new T.ShapeGeometry(star);
    this.flash = new T.Group();
    const o = new T.Mesh(sg, new T.MeshBasicMaterial({ color: HEX.yellow, depthTest: false, fog: false }));
    const inn = new T.Mesh(sg, new T.MeshBasicMaterial({ color: HEX.cream, depthTest: false, fog: false }));
    inn.scale.setScalar(0.5); inn.position.z = 0.001;
    o.renderOrder = 20; inn.renderOrder = 21;
    this.flash.add(o, inn);
    this.flash.visible = false;
    this.flashT = 0;

    this.cur = 0; this.nextW = 0; this.phase = ''; this.sw = 1;
    this.kick = 0; this.swx = 0; this.swy = 0;
    this.use(0);
    this._v = new T.Vector3();
  }

  use(i) {
    this.defs.forEach((d, k) => { d.group.visible = k === i; });
    this.cur = i;
    const d = this.defs[i];
    d.group.add(this.flash);
    this.flash.position.copy(d.muzzle);
    this.flash.visible = false;
  }

  showAll(v) { this.defs.forEach((d, k) => { d.group.visible = v ? true : k === this.cur; }); }

  switchTo(i) {
    if (i === this.cur && !this.phase) return false;
    this.nextW = i; this.phase = 'down';
    return true;
  }
  get switching() { return this.phase !== ''; }

  fire(ads) {
    const d = this.defs[this.cur];
    this.kick = 1;
    this.flashT = 0.05;
    this.flash.visible = true;
    this.flash.rotation.z = Math.random() * TAU;
    this.flash.scale.setScalar(WEAPONS[this.cur].flash * (ads > 0.5 ? 0.5 : 1));
  }

  muzzleWorld(out) { const d = this.defs[this.cur]; d.group.updateWorldMatrix(true, false); return d.group.localToWorld(out.copy(d.muzzle)); }
  ejectWorld(out) { const d = this.defs[this.cur]; d.group.updateWorldMatrix(true, false); return d.group.localToWorld(out.copy(d.eject)); }

  // S: { ads(0..1), mv(0..1), lx, ly, reload(-1..1), cycle(-1..1), scoped, time }
  update(dt, S) {
    if (this.phase === 'down') {
      this.sw -= dt / 0.11;
      if (this.sw <= 0) { this.sw = 0; this.use(this.nextW); this.phase = 'up'; }
    } else if (this.phase === 'up') {
      this.sw += dt / 0.16;
      if (this.sw >= 1) { this.sw = 1; this.phase = ''; }
    }
    const d = this.defs[this.cur], g = d.group;
    const a = ease(clamp(S.ads, 0, 1));
    const px = d.hip.x + (d.ads.x - d.hip.x) * a;
    const py = d.hip.y + (d.ads.y - d.hip.y) * a;
    const pz = d.hip.z + (d.ads.z - d.hip.z) * a;

    const k = 1 - Math.exp(-dt * 9);
    this.swx += (clamp(-S.lx * 0.0009, -0.05, 0.05) - this.swx) * k;
    this.swy += (clamp(S.ly * 0.0009, -0.05, 0.05) - this.swy) * k;
    const bobA = S.mv * (1 - a * 0.85);
    const bx = Math.cos(S.time * 6) * 0.006 * bobA;
    const by = Math.abs(Math.sin(S.time * 6)) * 0.009 * bobA;
    const kk = this.kick * this.kick;
    this.kick = Math.max(0, this.kick - dt * d.kickDecay);

    const sw = ease(this.sw);
    let oy = -(1 - sw) * 0.32, rx = -(1 - sw) * 0.8, rz = 0;
    if (S.reload >= 0) {
      const e = Math.sin(clamp(S.reload, 0, 1) * Math.PI);
      oy -= 0.1 * e; rx -= 0.45 * e; rz += 0.3 * e;
      if (d.parts.mag) {
        const p = S.reload;
        d.parts.mag.position.y = p < 0.5 ? -0.16 * ease(clamp(p / 0.25, 0, 1)) : -0.16 * (1 - ease(clamp((p - 0.55) / 0.25, 0, 1)));
      }
    } else if (d.parts.mag) d.parts.mag.position.y = 0;

    // komp. zoom: senjata dijauhkan sebesar faktor zoom kamera agar ukurannya di layar tetap
    const zc = S.zoom || 1;
    g.position.set((px + bx + this.swx * 0.5) * zc, (py + by + oy - this.swy * 0.5) * zc, (pz + kk * d.kickBack) * zc);
    g.rotation.set(rx + kk * d.kickRot + this.swy * 1.2, this.swx * 1.5 + d.hipYaw * (1 - a), rz);
    g.scale.setScalar(d.scale * zc);

    if (d.parts.rear) d.parts.rear.visible = a < 0.3;
    if (d.parts.slide) d.parts.slide.position.z = kk * 0.045;
    if (d.parts.pump) d.parts.pump.position.z = S.cycle >= 0 ? 0.14 * Math.sin(clamp(S.cycle, 0, 1) * Math.PI) : 0;
    if (d.parts.bolt) {
      const c = S.cycle >= 0 ? Math.sin(clamp(S.cycle, 0, 1) * Math.PI) : 0;
      d.parts.bolt.position.z = 0.05 + 0.11 * c;
      d.parts.bolt.rotation.z = 0.9 * Math.min(1, c * 2.2);
    }

    if (this.flashT > 0) { this.flashT -= dt; if (this.flashT <= 0) this.flash.visible = false; }
    this.root.visible = !(S.scoped || S.hide);
  }
}
