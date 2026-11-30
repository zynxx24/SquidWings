import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { HEX, makeBullseye, makeSilhouette, stampHole } from './tex.js';
import { Batch, envHit } from './world.js';

const TAU = Math.PI * 2;
const rnd = (a, b) => a + Math.random() * (b - a);
const lerp = (a, b, t) => a + (b - a) * t;

// Semua target planar menghadap +z (ke arah pemain), jadi uji tembakan cukup perpotongan bidang.
class Planar {
  constructor() { this.px = 0; this.py = 0; this.pz = 0; this.lx = 0; this.ly = 0; this.tmark = 0; }
  plane(ox, oy, oz, dx, dy, dz) {
    if (dz > -1e-5) return -1;
    const t = (this.pz - oz) / dz;
    if (t < 0.1) return -1;
    this.lx = ox + dx * t - this.px;
    this.ly = oy + dy * t - this.py;
    return t;
  }
}

// papan bullseye (diam / di rel)
class Board extends Planar {
  constructor(parent, M, { x, z, R, cy, rail = null, bonus = 1, life = 10 }) {
    super();
    this.kind = 'board';
    this.R = R; this.S = (R * 2) / 0.92;
    this.px = x; this.py = cy; this.pz = z;
    this.cy = cy; this.bonus = bonus; this.lifeMax = life; this.life = life;
    this.flip = 0; this.rail = rail; this.railT = rail ? rnd(0, 10) : 0;
    this.skin = makeBullseye(512);
    this.group = new THREE.Group();
    this.group.position.set(x, cy, z);
    parent.add(this.group);
    this.face = new THREE.Mesh(
      new THREE.PlaneGeometry(this.S, this.S),
      new THREE.MeshBasicMaterial({ map: this.skin.tex, alphaTest: 0.5 })
    );
    this.group.add(this.face);
    if (rail) {
      const hp = cy - R * 0.9;
      const pole = new THREE.Mesh(new THREE.BoxGeometry(0.08, hp, 0.08), M.ink);
      pole.position.set(0, -cy + hp / 2, -0.05);
      const base = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.16, 0.7), M.orange);
      base.position.set(0, -cy + 0.08, -0.05);
      this.group.add(pole, base);
    }
  }
  test(ox, oy, oz, dx, dy, dz) {
    const t = this.plane(ox, oy, oz, dx, dy, dz);
    if (t < 0) return -1;
    return (this.lx * this.lx + this.ly * this.ly <= this.R * this.R) ? t : -1;
  }
  hit(t, ctx) {
    if (this.flip > 0) return { kind: 'board', noScore: true };
    const r = Math.hypot(this.lx, this.ly);
    const ring = Math.max(1, 10 - Math.floor(r / (this.R / 10)));
    const isX = r <= this.R * 0.05;
    stampHole(this.skin, 0.5 + this.lx / this.S, 0.5 + this.ly / this.S, ctx.hole);
    if (--this.life <= 0) this.flip = 0.0001;
    return {
      kind: 'board', ring, bull: ring >= 9,
      base: (isX ? 150 : ring * 10) * this.bonus,
      label: isX ? 'X' : ring === 10 ? '10' : '',
    };
  }
  update(dt, time) {
    if (this.rail) {
      const { x0, x1, v } = this.rail;
      const L = x1 - x0;
      this.railT += dt * v * this.rail.mul;
      const u = this.railT % (2 * L);
      this.px = x0 + (u < L ? u : 2 * L - u);
      this.group.position.x = this.px;
    }
    if (this.flip > 0) {
      const prev = this.flip;
      this.flip += dt / 0.55;
      this.face.rotation.y = this.flip * TAU;
      if (prev < 0.5 && this.flip >= 0.5) { this.skin.reprint(); this.life = this.lifeMax; }
      if (this.flip >= 1) { this.flip = 0; this.face.rotation.y = 0; }
    }
  }
  reset() { this.skin.reprint(); this.life = this.lifeMax; this.flip = 0; this.face.rotation.y = 0; }
}

// siluet pop-up
class Popup extends Planar {
  constructor(parent, { x, z, h }) {
    super();
    this.kind = 'popup';
    this.h = h; this.px = x; this.pz = z; this.py = 0.02 + h / 2;
    this.skin = makeSilhouette(384);
    this.hinge = new THREE.Group();
    this.hinge.position.set(x, 0.02, z);
    parent.add(this.hinge);
    const face = new THREE.Mesh(
      new THREE.PlaneGeometry(h, h),
      new THREE.MeshBasicMaterial({ map: this.skin.tex, alphaTest: 0.5 })
    );
    face.position.y = h / 2;
    this.hinge.add(face);
    this.state = 'down';
    this.timer = rnd(0.4, 3.0);
    this.angle = -Math.PI / 2;
    this.hinge.visible = false;
    this.zone = 'body';
    this.upMin = 1.8; this.upMax = 3.0;
  }
  test(ox, oy, oz, dx, dy, dz) {
    if (this.state !== 'up') return -1;
    const t = this.plane(ox, oy, oz, dx, dy, dz);
    if (t < 0) return -1;
    const h = this.h, lx = this.lx, ly = this.ly;
    if (Math.hypot(lx, ly - 0.30 * h) <= 0.115 * h) { this.zone = 'head'; return t; }
    if (Math.abs(lx) <= 0.24 * h && ly >= -0.5 * h && ly <= 0.17 * h) {
      this.zone = Math.hypot(lx, ly) <= 0.12 * h ? 'chest' : 'body';
      return t;
    }
    return -1;
  }
  hit(t, ctx) {
    stampHole(this.skin, 0.5 + this.lx / this.h, 0.5 + this.ly / this.h, ctx.hole);
    this.state = 'falling';
    const z = this.zone;
    return z === 'head'
      ? { kind: 'popup', head: true, base: 150, label: 'HEADSHOT' }
      : { kind: 'popup', base: z === 'chest' ? 80 : 60, label: z === 'chest' ? 'DADA' : '' };
  }
  update(dt, diff) {
    switch (this.state) {
      case 'down':
        this.timer -= dt;
        if (this.timer <= 0) { this.state = 'rising'; this.skin.reprint(); this.hinge.visible = true; }
        break;
      case 'rising':
        this.angle += dt * (Math.PI / 2) / 0.2;
        if (this.angle >= 0) {
          this.angle = 0; this.state = 'up';
          this.timer = rnd(lerp(this.upMin, this.upMin * 0.55, diff), lerp(this.upMax, this.upMax * 0.55, diff));
        }
        break;
      case 'up':
        this.timer -= dt;
        if (this.timer <= 0) this.state = 'falling';
        break;
      case 'falling':
        this.angle -= dt * (Math.PI / 2) / 0.17;
        if (this.angle <= -Math.PI / 2) {
          this.angle = -Math.PI / 2; this.state = 'down'; this.hinge.visible = false;
          this.timer = rnd(lerp(0.8, 0.35, diff), lerp(2.4, 1.1, diff));
        }
        break;
    }
    this.hinge.rotation.x = this.angle;
  }
  reset() { this.state = 'down'; this.timer = rnd(0.4, 2.2); this.angle = -Math.PI / 2; this.hinge.visible = false; }
}

// plat besi gantung
let plateGeoCache = new Map();
class Plate extends Planar {
  constructor(parent, M, { x, z, topY, R, chain }) {
    super();
    this.kind = 'plate';
    this.R = R;
    this.px = x; this.pz = z; this.py = topY - chain - R;
    this.pivot = new THREE.Group();
    this.pivot.position.set(x, topY, z);
    parent.add(this.pivot);
    const key = R.toFixed(2) + '_' + chain.toFixed(2);
    let geo = plateGeoCache.get(key);
    if (!geo) {
      const parts = [];
      const paint = (g, hex) => {
        const n = g.attributes.position.count, c = new THREE.Color(hex), a = new Float32Array(n * 3);
        for (let i = 0; i < n; i++) { a[i * 3] = c.r; a[i * 3 + 1] = c.g; a[i * 3 + 2] = c.b; }
        g.setAttribute('color', new THREE.BufferAttribute(a, 3));
        const ng = g.index ? g.toNonIndexed() : g;
        for (const k of Object.keys(ng.attributes)) if (!['position', 'normal', 'uv', 'color'].includes(k)) ng.deleteAttribute(k);
        parts.push(ng);
      };
      const body = new THREE.CylinderGeometry(R, R, 0.04, 28); body.rotateX(Math.PI / 2); body.translate(0, -(chain + R), 0); paint(body, HEX.ink);
      const f1 = new THREE.CircleGeometry(R * 0.93, 28); f1.translate(0, -(chain + R), 0.022); paint(f1, HEX.paper);
      const f2 = new THREE.CircleGeometry(R * 0.62, 28); f2.translate(0, -(chain + R), 0.024); paint(f2, HEX.orange);
      const f3 = new THREE.CircleGeometry(R * 0.25, 20); f3.translate(0, -(chain + R), 0.026); paint(f3, HEX.blue);
      const c1 = new THREE.BoxGeometry(0.03, chain, 0.03); c1.translate(-R * 0.55, -chain / 2, 0); paint(c1, HEX.ink);
      const c2 = new THREE.BoxGeometry(0.03, chain, 0.03); c2.translate(R * 0.55, -chain / 2, 0); paint(c2, HEX.ink);
      geo = mergeGeometries(parts);
      plateGeoCache.set(key, geo);
    }
    this.mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ vertexColors: true }));
    this.pivot.add(this.mesh);
    this.angle = 0; this.vel = 0; this.cool = 0;
  }
  test(ox, oy, oz, dx, dy, dz) {
    const t = this.plane(ox, oy, oz, dx, dy, dz);
    if (t < 0) return -1;
    return (this.lx * this.lx + this.ly * this.ly <= this.R * this.R) ? t : -1;
  }
  hit() {
    if (this.cool > 0) { this.vel += 2.5; return { kind: 'plate', noScore: true }; }
    this.cool = 0.9; this.vel = 7;
    return { kind: 'plate', base: 100, label: 'PLAT' };
  }
  update(dt) {
    this.cool = Math.max(0, this.cool - dt);
    this.vel += (-42 * this.angle - 2.6 * this.vel) * dt;
    this.angle += this.vel * dt;
    this.pivot.rotation.x = this.angle;
  }
  reset() { this.angle = 0; this.vel = 0; this.cool = 0; this.pivot.rotation.x = 0; }
}

// piring tanah liat
class Clay {
  constructor(scene, M) {
    this.kind = 'clay';
    this.tmark = 0;
    this.active = false;
    this.x = this.y = this.z = 0; this.vx = this.vy = this.vz = 0;
    this.group = new THREE.Group();
    const disc = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.26, 0.07, 14), M.orange);
    const dome = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.30, 0.05, 14), M.paper);
    dome.position.y = 0.055;
    this.group.add(disc, dome);
    this.group.visible = false;
    this.spin = 0;
    scene.add(this.group);
  }
  launch(x, y, z, vx, vy, vz) {
    this.active = true; this.x = x; this.y = y; this.z = z; this.vx = vx; this.vy = vy; this.vz = vz;
    this.group.visible = true; this.spin = rnd(0, 6);
  }
  test(ox, oy, oz, dx, dy, dz) {
    if (!this.active) return -1;
    const mx = this.x - ox, my = this.y - oy, mz = this.z - oz;
    const tca = mx * dx + my * dy + mz * dz;
    if (tca < 0.1) return -1;
    const d2 = mx * mx + my * my + mz * mz - tca * tca;
    const r2 = 0.62 * 0.62;
    if (d2 > r2) return -1;
    return tca - Math.sqrt(r2 - d2);
  }
  hit() {
    this.active = false; this.group.visible = false;
    return { kind: 'clay', base: 120, label: 'PIRING', fx: [this.x, this.y, this.z] };
  }
  update(dt) {
    if (!this.active) return false;
    this.x += this.vx * dt; this.y += this.vy * dt; this.z += this.vz * dt;
    this.vy -= 9.8 * dt;
    this.spin += dt * 14;
    this.group.position.set(this.x, this.y, this.z);
    this.group.rotation.set(0.35 * Math.sin(this.spin * 0.25), this.spin, 0.3 * Math.cos(this.spin * 0.2));
    if (this.y < 0.1 || Math.abs(this.x) > 18) { this.active = false; this.group.visible = false; return 'land'; }
    return true;
  }
}

export class TargetField {
  constructor(scene, M) {
    this.scene = scene;
    this.root = new THREE.Group();
    scene.add(this.root);
    this.boards = []; this.popups = []; this.plates = [];
    this.stamp = 0;
    this.time = 0;
    this.diff = 0;
    this.silent = true;
    this.onLaunch = null;
    this.clayTimer = 2;
    const S = new Batch(); // dudukan statis

    const stand = (x, z, R, cy) => {
      const px = R * 0.62;
      S.box(0.09, cy + 0.1, 0.09, x - px, (cy + 0.1) / 2, z - 0.07, HEX.ink);
      S.box(0.09, cy + 0.1, 0.09, x + px, (cy + 0.1) / 2, z - 0.07, HEX.ink);
      S.box(R * 1.5, 0.06, 0.07, x, cy - R * 0.55, z - 0.04, HEX.ink);
      S.box(R * 1.9, 0.07, 0.5, x, 0.035, z - 0.1, HEX.orange);
    };

    // baris dekat: 4 bullseye @ 8 m (jalur tengah dikosongkan untuk tembakan jarak jauh)
    [-6.4, -3.6, 3.6, 6.4].forEach((x) => {
      this.boards.push(new Board(this.root, M, { x, z: -8, R: 0.4, cy: 1.5 }));
      stand(x, -8, 0.4, 1.5);
    });
    // 4 siluet pop-up @ 14 m
    [-6, -2, 2, 6].forEach((x) => {
      this.popups.push(new Popup(this.root, { x, z: -14, h: 1.25 }));
      S.box(0.9, 0.05, 0.6, x, 0.03, -14.05, HEX.blue);
    });
    // papan di rel @ 20 m
    this.boards.push(new Board(this.root, M, { x: 0, z: -20, R: 0.5, cy: 1.5, bonus: 1.5, rail: { x0: -8, x1: 8, v: 2.8, mul: 1 } }));
    S.box(18.5, 0.03, 0.6, 0, 0.015, -20.05, HEX.ink);
    // rak plat besi @ 28 m
    const topY = 2.7;
    S.box(11.5, 0.12, 0.12, 0, topY + 0.06, -28.05, HEX.ink);
    S.box(0.14, topY + 0.1, 0.14, -5.8, (topY + 0.1) / 2, -28.05, HEX.ink);
    S.box(0.14, topY + 0.1, 0.14, 5.8, (topY + 0.1) / 2, -28.05, HEX.ink);
    [-4, -2, 0, 2, 4].forEach((x) => this.plates.push(new Plate(this.root, M, { x, z: -28, topY, R: 0.25, chain: 0.3 })));
    // 2 bullseye @ 42 m
    [-4.5, 4.5].forEach((x) => {
      this.boards.push(new Board(this.root, M, { x, z: -42, R: 0.62, cy: 1.6 }));
      stand(x, -42, 0.62, 1.6);
    });
    // papan di rel cepat @ 62 m
    this.boards.push(new Board(this.root, M, { x: 0, z: -62, R: 0.85, cy: 1.9, bonus: 1.5, rail: { x0: -11, x1: 11, v: 4.2, mul: 1 } }));
    S.box(24.5, 0.03, 0.8, 0, 0.015, -62.05, HEX.ink);
    // papan jarak jauh @ 100 m + 2 gong
    this.boards.push(new Board(this.root, M, { x: 0, z: -100, R: 1.35, cy: 2.3, life: 14 }));
    stand(0, -100, 1.35, 2.3);
    const top2 = 4.4;
    S.box(15, 0.2, 0.2, 0, top2 + 0.1, -92.05, HEX.ink);
    S.box(0.22, top2 + 0.2, 0.22, -7.5, (top2 + 0.2) / 2, -92.05, HEX.ink);
    S.box(0.22, top2 + 0.2, 0.22, 7.5, (top2 + 0.2) / 2, -92.05, HEX.ink);
    [-5.5, 5.5].forEach((x) => this.plates.push(new Plate(this.root, M, { x, z: -92, topY: top2, R: 0.62, chain: 0.5 })));

    this.root.add(S.build(M.toonVC));

    this.clays = [new Clay(scene, M), new Clay(scene, M), new Clay(scene, M)];
    this.all = [...this.boards, ...this.popups, ...this.plates, ...this.clays];
  }

  setDiff(d) {
    this.diff = d;
    for (const b of this.boards) if (b.rail) b.rail.mul = 1 + d * 0.45;
  }

  resetAll() {
    this.all.forEach((t) => t.reset && t.reset());
    this.clays.forEach((c) => { c.active = false; c.group.visible = false; });
    this.clayTimer = 1.6;
    this.setDiff(0);
  }

  activeClays() { let n = 0; for (const c of this.clays) if (c.active) n++; return n; }

  update(dt) {
    this.time += dt;
    for (const b of this.boards) b.update(dt, this.time);
    for (const p of this.popups) p.update(dt, this.diff);
    for (const p of this.plates) p.update(dt);
    for (const c of this.clays) c.update(dt);
    this.clayTimer -= dt;
    if (this.clayTimer <= 0 && this.activeClays() < 2) {
      const c = this.clays.find((k) => !k.active);
      if (c) {
        const left = Math.random() < 0.5;
        const sx = left ? -10.4 : 10.4;
        const vx = (left ? 1 : -1) * rnd(6.2, 9.2);
        c.launch(sx, 1.5, -17 + rnd(-2, 2), vx, rnd(8.4, 11), rnd(-5.5, -1.5));
        if (this.onLaunch) this.onLaunch(sx, 1.5, -17);
      }
      this.clayTimer = lerp(3.2, 1.7, this.diff) * rnd(0.8, 1.25);
    }
  }

  // Tembakkan satu sinar. Mengisi `hits` dengan hasil (maks. `pen` target). Mengembalikan data lingkungan.
  trace(ox, oy, oz, dx, dy, dz, pen, ctx, hits) {
    hits.length = 0;
    const env = envHit(ox, oy, oz, dx, dy, dz);
    const envT = env.t, envType = env.type;
    const stamp = ++this.stamp;
    for (let n = 0; n < pen; n++) {
      let best = null, bt = 1e9;
      for (let i = 0; i < this.all.length; i++) {
        const tg = this.all[i];
        if (tg.tmark === stamp) continue;
        const t = tg.test(ox, oy, oz, dx, dy, dz);
        if (t > 0 && t < bt && t < envT) { bt = t; best = tg; }
      }
      if (!best) break;
      best.tmark = stamp;
      const r = best.hit(bt, ctx);
      r.t = bt; r.x = ox + dx * bt; r.y = oy + dy * bt; r.z = oz + dz * bt;
      hits.push(r);
    }
    return { envT, envType };
  }
}
