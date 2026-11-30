import * as THREE from 'three';
import { Batch } from './world.js';
import { rimify } from './shaders.js';
import { createArena, MAP } from './arena.js';
import { BotSim, WSTAT, hitBody, WNAME, BODY_S, VEST, HELM, absorb, newGear } from './ai.js';
import * as A from './audio.js';
import { HEX } from './tex.js';

const TAU = Math.PI * 2;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

// Dua mode memakai mesin yang sama:
//  br: peta luas, pesawat, terjun, zona 7 fase, paket suplai, satu pemenang
//  dm: arena padat, semua hidup kembali, menang saat ada yang mencapai target kill
const MODES = {
  br: { R: MAP.br, nb: 49, kind: 'br' },
  dm: { R: MAP.dm, nb: 15, kind: 'dm' },
};
const PHASES = [
  { wait: 60, shrink: 45, r: 270, dps: 1 },
  { wait: 45, shrink: 40, r: 170, dps: 2 },
  { wait: 40, shrink: 35, r: 100, dps: 3 },
  { wait: 32, shrink: 30, r: 55, dps: 5 },
  { wait: 25, shrink: 25, r: 28, dps: 7 },
  { wait: 20, shrink: 20, r: 12, dps: 10 },
  { wait: 15, shrink: 18, r: 3, dps: 13 },
];
const DROP_AT = [80, 175, 270, 360]; // detik sejak mulai: paket suplai berikutnya
const PLANE_H = 150, PLANE_V = 38;
const TILE = 96; // ukuran petak peta: petak di balik kabut tidak digambar

const GEAR_COL = { vest: [0, 0x9db2f2, 0x627acf, 0x1e212b], helm: [0, 0xd6e1ff, 0x8c55c1, 0x1e212b] };
const ITEM = {
  ammo: { col: 0xffd23f, label: 'AMUNISI' },
  med: { col: 0xff8fb8, label: 'MEDKIT' },
  pistol: { col: 0xf4f7ff, label: 'PISTOL' },
  ar: { col: 0x8c55c1, label: 'AR' },
  shotgun: { col: 0x16a596, label: 'SHOTGUN' },
  amr: { col: 0x1e212b, label: 'AMR' },
  vest1: { col: GEAR_COL.vest[1], label: 'ROMPI LV1' }, vest2: { col: GEAR_COL.vest[2], label: 'ROMPI LV2' }, vest3: { col: GEAR_COL.vest[3], label: 'ROMPI LV3' },
  helm1: { col: GEAR_COL.helm[1], label: 'HELM LV1' }, helm2: { col: GEAR_COL.helm[2], label: 'HELM LV2' }, helm3: { col: GEAR_COL.helm[3], label: 'HELM LV3' },
};
const WEIGHT = {
  br: [['ammo', 30], ['med', 15], ['ar', 15], ['shotgun', 10], ['amr', 4], ['pistol', 6], ['vest1', 7], ['vest2', 4], ['vest3', 1], ['helm1', 7], ['helm2', 4], ['helm3', 1]],
  dm: [['ammo', 34], ['med', 18], ['shotgun', 12], ['amr', 6], ['vest1', 6], ['vest2', 5], ['helm1', 6], ['helm2', 5], ['vest3', 1], ['helm3', 1]],
};

export class Battle {
  constructor(env, mode = 'br') {
    Object.assign(this, env); // scene, camera, fx, toon, rim, mini, H (hooks)
    this.mode = mode;
    this.cfg = MODES[mode];
    this.R = this.cfg.R;
    this.NB = this.cfg.nb;
    this.target = 100;
    this.ready = false;
    this.phase = 'idle';
    this.pl = this.freshPl();
    this.items = [];
    this.shotMarks = [];
    this.drops = [];
    this.time = 0;
  }
  freshPl() {
    return { hp: 100, vest: newGear(0, VEST), helm: newGear(0, HELM), meds: 1, alive: true, kills: 0, deaths: 0, dmg: 0, head: 0, shots: 0, hits: 0,
      place: 0, streak: 0, bestStreak: 0, longest: 0, taken: 0, dropsTaken: 0, isPlayer: true, name: 'KAMU' };
  }

  // ---------------------------------------------------------------- bangun (sekali per mode)
  ensure() {
    if (this.ready) return;
    this.ready = true;
    const seed = (Math.random() * 1e6) | 0;
    const arena = (this.arena = createArena(seed, { R: this.R, kind: this.cfg.kind }));
    this.group = new THREE.Group();
    this.group.visible = false;
    this.scene.add(this.group);
    this.buildStatic();
    this.buildZone();
    this.buildItems();
    this.buildBots();
    this.buildDrops();
    if (this.mode === 'br') this.buildPlane();
    this.sim = new BotSim(arena, {
      shot: (b, x0, y0, z0, x1, y1, z1, kind, p) => this.onBotShot(b, x0, y0, z0, x1, y1, z1, kind, p),
      death: (v, k, w, h) => this.onBotDeath(v, k, w, h),
      hitPlayer: (dm, b, head) => this.hurtPlayer(dm, b, head),
      whiz: (x, z, d) => this.onWhiz(x, z, d),
      claim: (b, d) => this.claimDrop(b, d),
    });
    this.buildMini();
  }

  // geometri statis dipecah per petak supaya yang jauh (tertutup kabut) dan di luar layar tidak digambar
  buildStatic() {
    const arena = this.arena, tiles = new Map();
    const tileOf = (x, z) => {
      const k = Math.floor(x / TILE) + ',' + Math.floor(z / TILE);
      let t = tiles.get(k);
      if (!t) { t = { B: new Batch(), n: 0 }; tiles.set(k, t); }
      t.n++;
      return t.B;
    };
    for (const s of arena.solids) tileOf((s.x0 + s.x1) / 2, (s.z0 + s.z1) / 2).box(s.x1 - s.x0, s.y1 - s.y0, s.z1 - s.z0, (s.x0 + s.x1) / 2, (s.y0 + s.y1) / 2, (s.z0 + s.z1) / 2, s.col);
    for (const v of arena.vis) tileOf(v.x, v.z).box(v.w, v.h, v.d, v.x, v.y, v.z, v.col);
    for (const t of arena.trees) {
      const h = t.h, B = tileOf(t.x, t.z);
      B.cone(0.95 * h / 4, h * 0.5, t.x, h * 0.3, t.z, t.col, 7);
      B.cone(0.7 * h / 4, h * 0.45, t.x, h * 0.3 + h * 0.3, t.z, t.col, 7);
      B.cone(0.42 * h / 4, h * 0.38, t.x, h * 0.3 + h * 0.58, t.z, t.col, 7);
    }
    this.tiles = [];
    for (const t of tiles.values()) {
      const m = t.B.build(this.toon);
      m.geometry.computeBoundingSphere();
      const bs = m.geometry.boundingSphere;
      this.tiles.push({ m, x: bs.center.x, z: bs.center.z, r: bs.radius });
      this.group.add(m);
    }
    if (arena.roads.length) {
      const B = new Batch();
      for (const r of arena.roads) {
        const dx = r.x1 - r.x0, dz = r.z1 - r.z0, len = Math.hypot(dx, dz);
        B.box(len, 0.05, 4.2, (r.x0 + r.x1) / 2, 0.04, (r.z0 + r.z1) / 2, 0xe9cfa4, Math.atan2(-dz, dx));
        B.box(len, 0.06, 0.18, (r.x0 + r.x1) / 2, 0.05, (r.z0 + r.z1) / 2, 0xf4f7ff, Math.atan2(-dz, dx));
      }
      this.roads = B.build(this.toon);
      this.group.add(this.roads);
    }
    this.tileT = 0;
  }
  cullTiles(cam) {
    const far = (this.scene.fog ? this.scene.fog.far : 400) + 8;
    for (const t of this.tiles) t.m.visible = Math.hypot(t.x - cam.position.x, t.z - cam.position.z) - t.r < far;
  }

  buildZone() {
    const u = { uTime: { value: 0 }, uCirc: { value: 600 } };
    this.zu = u;
    const mat = new THREE.ShaderMaterial({
      uniforms: u, transparent: true, depthWrite: false, side: THREE.DoubleSide, fog: false,
      vertexShader: 'varying vec2 vUv; varying float vY; void main(){ vUv = uv; vY = position.y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: `uniform float uTime, uCirc; varying vec2 vUv; varying float vY;
        void main(){
          vec2 g = vec2(vUv.x * uCirc / 1.1, (vY - uTime * 3.0) / 1.1);
          vec2 q = vec2(g.x + g.y, g.x - g.y) * 0.7071;
          float d = length(fract(q) - 0.5);
          float dots = 1.0 - smoothstep(0.26, 0.4, d);
          float hh = clamp((vY + 30.0) / 60.0, 0.0, 1.0);
          float edge = pow(1.0 - hh, 1.6);
          float a = (0.12 + 0.5 * dots) * (0.2 + 0.8 * edge);
          gl_FragColor = vec4(mix(vec3(0.38, 0.48, 0.81), vec3(0.84, 0.88, 1.0), dots), a);
          #include <colorspace_fragment>
        }`,
    });
    this.zoneMesh = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 60, 96, 1, true), mat);
    this.zoneMesh.position.y = 30;
    this.zoneMesh.frustumCulled = false;
    this.zoneMesh.renderOrder = 5;
    this.group.add(this.zoneMesh);
    const fu = { uC: { value: new THREE.Vector2() }, uR: { value: 300 } };
    this.fu = fu;
    const fm = new THREE.ShaderMaterial({
      uniforms: fu, transparent: true, depthWrite: false, fog: false,
      vertexShader: 'varying vec2 vW; void main(){ vec4 w = modelMatrix * vec4(position, 1.0); vW = w.xz; gl_Position = projectionMatrix * viewMatrix * w; }',
      fragmentShader: `uniform vec2 uC; uniform float uR; varying vec2 vW;
        void main(){
          float d = length(vW - uC);
          float o = smoothstep(uR, uR + 1.2, d);
          vec2 g = vW * 0.9;
          vec2 q = vec2(g.x + g.y, g.x - g.y) * 0.7071;
          float dots = 1.0 - smoothstep(0.28, 0.42, length(fract(q) - 0.5));
          float a = o * (0.2 + 0.2 * dots);
          if (a < 0.01) discard;
          gl_FragColor = vec4(vec3(0.38, 0.48, 0.81), a);
          #include <colorspace_fragment>
        }`,
    });
    this.zoneFloor = new THREE.Mesh(new THREE.PlaneGeometry(2400, 2400), fm);
    this.zoneFloor.rotation.x = -Math.PI / 2;
    this.zoneFloor.position.y = 0.08;
    this.zoneFloor.frustumCulled = false;
    this.zoneFloor.renderOrder = 4;
    this.group.add(this.zoneFloor);
    const zoneOn = this.mode === 'br';
    this.zoneMesh.visible = this.zoneFloor.visible = zoneOn;
  }

  buildItems() {
    const N = (this.MAXI = this.mode === 'br' ? 1100 : 260);
    const mb = new THREE.MeshToonMaterial({ gradientMap: this.toon.gradientMap });
    rimify(mb, this.rim);
    this.iBox = new THREE.InstancedMesh(new THREE.BoxGeometry(0.5, 0.5, 0.5), mb, N);
    this.iGem = new THREE.InstancedMesh(new THREE.OctahedronGeometry(0.22, 0), new THREE.MeshBasicMaterial({ color: 0xffffff }), N);
    const zero = new THREE.Matrix4().makeScale(0, 0, 0), c = new THREE.Color(1, 1, 1);
    for (const m of [this.iBox, this.iGem]) {
      m.frustumCulled = false;
      m.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      for (let i = 0; i < N; i++) { m.setMatrixAt(i, zero); m.setColorAt(i, c); }
      this.group.add(m);
    }
  }

  buildBots() {
    const N = this.NB;
    const grad = this.toon.gradientMap;
    const g = new THREE.BoxGeometry(1, 1, 1);
    const mk = (count) => {
      const mat = new THREE.MeshToonMaterial({ gradientMap: grad });
      rimify(mat, this.rim);
      const m = new THREE.InstancedMesh(g, mat, count);
      m.frustumCulled = false;
      m.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      const z = new THREE.Matrix4().makeScale(0, 0, 0);
      for (let i = 0; i < count; i++) { m.setMatrixAt(i, z); m.setColorAt(i, new THREE.Color(1, 1, 1)); }
      m.instanceColor.setUsage(THREE.DynamicDrawUsage);
      this.group.add(m);
      return m;
    };
    this.bv = { torso: mk(N), vest: mk(N), head: mk(N), helmet: mk(N), pack: mk(N), gun: mk(N), legs: mk(N * 2), arms: mk(N * 2), canopy: mk(N) };
    this._m = new THREE.Matrix4(); this._r = new THREE.Matrix4(); this._l = new THREE.Matrix4();
    this._q = new THREE.Quaternion(); this._q2 = new THREE.Quaternion(); this._e = new THREE.Euler(); this._v = new THREE.Vector3(); this._s = new THREE.Vector3(); this._p = new THREE.Vector3();
    this._c = new THREE.Color();
  }

  // paket suplai: peti + parasut + asap penanda yang terlihat dari jauh
  buildDrops() {
    const crateMat = new THREE.MeshToonMaterial({ color: 0x8c55c1, gradientMap: this.toon.gradientMap });
    rimify(crateMat, this.rim);
    const bandMat = new THREE.MeshToonMaterial({ color: 0xf4f7ff, gradientMap: this.toon.gradientMap });
    const chuteMat = new THREE.MeshToonMaterial({ color: 0xf4f7ff, gradientMap: this.toon.gradientMap, side: THREE.DoubleSide });
    const smokeMat = new THREE.MeshBasicMaterial({ color: 0xb3364a, transparent: true, opacity: 0.32, depthWrite: false, fog: false });
    this.dropObjs = [];
    for (let i = 0; i < DROP_AT.length; i++) {
      const g = new THREE.Group();
      const crate = new THREE.Mesh(new THREE.BoxGeometry(1.4, 1.1, 1.4), crateMat); crate.position.y = 0.55;
      const band = new THREE.Mesh(new THREE.BoxGeometry(1.46, 0.22, 1.46), bandMat); band.position.y = 0.55;
      const chute = new THREE.Mesh(new THREE.SphereGeometry(3.2, 12, 6, 0, TAU, 0, Math.PI / 2), chuteMat); chute.position.y = 6; chute.scale.y = 0.55;
      const smoke = new THREE.Mesh(new THREE.CylinderGeometry(0.7, 2.6, 90, 10, 1, true), smokeMat); smoke.position.y = 45;
      g.add(crate, band, chute, smoke);
      g.visible = false;
      this.group.add(g);
      this.dropObjs.push({ g, chute, smoke });
    }
  }

  buildPlane() {
    const B = new Batch();
    B.box(2.6, 2.6, 18, 0, 0, 0, 0xf4f7ff);
    B.box(24, 0.35, 3.6, 0, -0.3, 0.5, 0x627acf);
    B.box(8, 0.3, 2.2, 0, 0.6, 7.6, 0x627acf);
    B.box(0.3, 3.2, 2.4, 0, 2.2, 7.8, 0x8c55c1);
    B.box(2.0, 1.2, 2.4, 0, 0.2, -9.4, 0x1e212b);
    [-7, -3.5, 3.5, 7].forEach((x) => B.box(1.1, 1.1, 2.2, x, -0.9, -0.4, 0x1e212b));
    this.planeMesh = B.build(this.toon);
    this.planeMesh.visible = false;
    this.group.add(this.planeMesh);
  }

  buildMini() {
    const S = this.mini.width, sc = S / (2 * (this.R + 6));
    this.msc = sc;
    const RS = this.mode === 'br' ? 1536 : 560, f = RS / S, sf = sc * f;
    const c = document.createElement('canvas');
    c.width = c.height = RS;
    const g = c.getContext('2d');
    g.fillStyle = '#d6e1ff'; g.fillRect(0, 0, RS, RS);
    const P = (x, z) => [RS / 2 + x * sf, RS / 2 + z * sf];
    g.strokeStyle = '#e0c69a'; g.lineWidth = 4 * sf; g.lineCap = 'round';
    for (const r of this.arena.roads) { const a = P(r.x0, r.z0), b = P(r.x1, r.z1); g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); }
    g.fillStyle = '#16a596';
    for (const t of this.arena.trees) { const p = P(t.x, t.z); g.beginPath(); g.arc(p[0], p[1], Math.max(1.2, 1.4 * sf), 0, TAU); g.fill(); }
    for (const b of this.arena.buildings) {
      const p = P(b.cx, b.cz), w = b.w * sf, d = b.d * sf;
      g.fillStyle = '#' + b.roofCol.toString(16).padStart(6, '0');
      g.fillRect(p[0] - w / 2, p[1] - d / 2, w, d);
      g.strokeStyle = '#1e212b'; g.lineWidth = Math.max(1, 0.25 * sf); g.strokeRect(p[0] - w / 2, p[1] - d / 2, w, d);
    }
    g.strokeStyle = '#1e212b'; g.lineWidth = Math.max(2, sf); g.beginPath(); g.arc(RS / 2, RS / 2, this.R * sf, 0, TAU); g.stroke();
    this.mstatic = c;
    this.mctx = this.mini.getContext('2d');
    this.mT = 0; this.mzoom = true;
  }

  show(on) {
    this.ensure();
    this.group.visible = on;
    if (!on) { A.windOff(); }
  }

  // ---------------------------------------------------------------- mulai
  start(P) {
    this.ensure();
    const R = this.arena.rand;
    this.time = 0; this.chute = false; this.endT = 0; this.deathT = 0; this.ended = false; this.respawnT = 0;
    this.pl = this.freshPl();
    this.feedQ = []; this.shotMarks.length = 0; this.hb = 0; this.zoneAcc = 0; this.lootT = 0;
    this.items.length = 0;
    this.drops.length = 0; this.dropI = 0;
    this.dropObjs.forEach((o) => { o.g.visible = false; });
    this.sim.time = 0;
    if (this.mode === 'dm') {
      this.phase = 'play';
      this.zone = { cx: 0, cz: 0, r: this.R + 60 }; this.next = null; this.zst = 'none'; this.zp = 0; this.zt = 0;
      this.sim.pl.alive = false;
      this.sim.spawn(this.NB, { air: false });
      this.placePlayer(P);
      this.pl.vest = newGear(1, VEST);
      this.sim.pl.alive = true;
      A.windOn(); A.windLevel(0.1);
    } else {
      // pesawat melintas peta; pemain memilih kapan melompat
      const a = R() * TAU, side = (R() - 0.5) * this.R * 0.6;
      const dx = Math.cos(a), dz = Math.sin(a);
      this.plane = { x: -dx * this.R * 1.08 - dz * side, z: -dz * this.R * 1.08 + dx * side, dx, dz, t: 0, len: this.R * 2.16, gone: false };
      this.phase = 'plane';
      this.setPlanePos(P);
      P.yaw = Math.atan2(-dx, -dz); P.pitch = -0.35;
      this.sim.spawn(this.NB);
      this.sim.pl.alive = false;
      this.zone = { cx: 0, cz: 0, r: this.R + 2 }; // seluruh pulau aman di awal
      this.zp = 0; this.zst = 'wait'; this.zt = PHASES[0].wait; this.zfrom = null;
      this.next = null; this.pickNext();
      A.windOn(); A.plane();
    }
    this.zoneMesh.visible = this.zoneFloor.visible = this.mode === 'br';
    if (this.planeMesh) this.planeMesh.visible = this.mode === 'br';
    this.paintBots();
    this.vx = 0; this.vz = 0; this.px = P.x; this.pz = P.z;
    this.spawnLoot(1);
    this.refreshItems();
    this.updateBots(0, P);
    this.zoneVis();
    this.cullTiles(this.camera);
  }

  placePlayer(P) {
    const p = this.sim.spawnPoint(24);
    P.x = p.x; P.z = p.z; P.h = 0; P.vx = P.vz = 0;
    // menghadap ke pusat arena
    P.yaw = Math.atan2(p.x, p.z); P.pitch = 0;
    this.sim.pl.x = P.x; this.sim.pl.z = P.z;
  }

  setPlanePos(P) {
    const pl = this.plane;
    const x = pl.x + pl.dx * pl.t, z = pl.z + pl.dz * pl.t;
    if (this.planeMesh) { this.planeMesh.position.set(x, PLANE_H, z); this.planeMesh.rotation.y = Math.atan2(-pl.dx, -pl.dz) + Math.PI; }
    if (this.phase === 'plane') { P.x = x - pl.dx * 18; P.z = z - pl.dz * 18; P.h = PLANE_H + 5; }
  }
  overIsland() { const pl = this.plane; return Math.hypot(pl.x + pl.dx * pl.t, pl.z + pl.dz * pl.t) < this.R * 0.92; }
  jump(P) {
    if (this.phase !== 'plane') return;
    // pesawat masuk dari luar pulau: lompat baru bisa setelah berada di atas daratan
    if (!this.overIsland()) { this.H.toast('TUNGGU SAMPAI DI ATAS PULAU'); return; }
    this.phase = 'drop'; this.dropT = 0; this.chute = false;
    P.h = PLANE_H - 3; P.vx = this.plane.dx * 6; P.vz = this.plane.dz * 6;
    const pl = this.plane;
    P.x = pl.x + pl.dx * pl.t; P.z = pl.z + pl.dz * pl.t;
    A.chute(); this.H.toast('MELOMPAT! ARAHKAN KE TEMPAT MENDARAT');
  }

  pickNext() {
    const ph = PHASES[this.zp], R = this.arena.rand;
    const a = R() * TAU, d = R() * Math.max(0, this.zone.r - ph.r) * 0.8;
    this.next = { cx: this.zone.cx + Math.cos(a) * d, cz: this.zone.cz + Math.sin(a) * d, r: ph.r };
  }

  spawnLoot(share) {
    const R = this.arena.rand, W = WEIGHT[this.mode];
    const total = W.reduce((s, w) => s + w[1], 0);
    for (const p of this.arena.loot) {
      if (R() > (p.b >= 0 ? 0.85 : 0.5) * share) continue;
      let r = R() * total, t = 'ammo';
      for (const [k, w] of W) { r -= w; if (r <= 0) { t = k; break; } }
      this.addItem(t, p.x, p.z);
    }
  }
  addItem(type, x, z, ttl = 0) {
    let it = null;
    for (let i = 0; i < this.items.length; i++) if (!this.items[i].alive) { it = this.items[i]; break; }
    if (!it) { if (this.items.length >= this.MAXI) return; it = { i: this.items.length }; this.items.push(it); }
    Object.assign(it, { type, x, z, alive: true, ph: Math.random() * TAU, ttl });
    this.iDirty = true;
    this._c.setHex(ITEM[type].col);
    this.iBox.setColorAt(it.i, this._c); this.iGem.setColorAt(it.i, this._c);
    this.iBox.instanceColor.needsUpdate = true; this.iGem.instanceColor.needsUpdate = true;
  }
  hideItem(it) {
    it.alive = false;
    const zero = this._l.makeScale(0, 0, 0);
    this.iBox.setMatrixAt(it.i, zero); this.iGem.setMatrixAt(it.i, zero);
    this.iDirty = true;
  }
  refreshItems() {
    const zero = this._l.makeScale(0, 0, 0);
    for (let i = 0; i < this.MAXI; i++) { const it = this.items[i]; if (!it || !it.alive) { this.iBox.setMatrixAt(i, zero); this.iGem.setMatrixAt(i, zero); } }
    this.iBox.instanceMatrix.needsUpdate = this.iGem.instanceMatrix.needsUpdate = true;
  }

  // ---------------------------------------------------------------- per-frame
  update(dt, P, cam) {
    if (!this.ready || this.phase === 'idle') return;
    this.time += dt;
    const pl = this.pl, sim = this.sim;
    if (dt > 0) { const k = Math.min(1, dt * 10); this.vx += ((P.x - this.px) / dt - this.vx) * k; this.vz += ((P.z - this.pz) / dt - this.vz) * k; }
    this.px = P.x; this.pz = P.z;
    const sp = sim.pl;
    sp.x = P.x; sp.z = P.z; sp.vx = this.vx; sp.vz = this.vz; sp.crouch = P.crouch || 0;
    sp.alive = pl.alive && (this.phase === 'play' || this.phase === 'won');

    if (this.mode === 'br') {
      if (this.phase === 'plane') this.updatePlane(dt, P);
      else if (this.plane && !this.plane.gone) this.updatePlane(dt, null);
      if (this.phase === 'drop') this.updateDrop(dt, P);
      if (this.zst !== 'final' || this.phase === 'play') this.zoneTick(dt);
      this.updateDrops(dt, P);
    }

    sim.update(dt, { zone: this.zone, next: this.next, zoneSoon: this.zst === 'shrink' || this.zt < 10, drops: this.drops });
    if (this.mode === 'br') {
      const dps = PHASES[Math.min(this.zp, PHASES.length - 1)].dps;
      for (const b of sim.bots) if (b.alive && b.air <= 0 && Math.hypot(b.x - this.zone.cx, b.z - this.zone.cz) > this.zone.r) sim.damage(b, dps * dt, false, null, 'zone');
      this.outsideNow = this.phase === 'play' && pl.alive && this.outside(P);
      if (this.outsideNow) {
        pl.hp -= dps * dt; pl.taken += dps * dt; this.zoneAcc += dt;
        if (this.zoneAcc >= 1) { this.zoneAcc -= 1; A.hurt(false); this.H.zoneHit(); }
        if (pl.hp <= 0) { pl.hp = 0; this.dieOut(null); }
      } else this.zoneAcc = 0;
    } else {
      this.outsideNow = false;
      this.dmTick(dt, P);
    }

    this.updateItems(dt, P);
    this.updateBots(dt, P);
    this.zu.uTime.value = this.time;
    this.tileT -= dt;
    if (this.tileT <= 0) { this.tileT = 0.25; this.cullTiles(cam || this.camera); }

    if (pl.alive && pl.hp < 30 && this.phase === 'play') { this.hb -= dt; if (this.hb <= 0) { this.hb = 0.85; A.heart(); } }

    if (this.mode === 'br' && this.phase === 'dead') { this.deathT += dt; this.endT += dt; if (this.endT > 2.6 && !this.ended) { this.ended = true; this.H.end(false, this.summary(false)); } }
    if (this.phase === 'won' || this.phase === 'lost') { this.endT += dt; if (this.endT > 3.2 && !this.ended) { this.ended = true; this.H.end(this.phase === 'won', this.summary(this.phase === 'won')); } }

    this.mT -= dt;
    if (this.mT <= 0) { this.mT = 0.08; this.drawMini(P); }
    if (this.phase === 'drop') A.windLevel(P.h > 45 ? 1 : 0.45);
    else if (this.phase === 'plane') A.windLevel(0.6);
    else A.windLevel(0.12);
  }

  updatePlane(dt, P) {
    const pl = this.plane;
    pl.t += PLANE_V * dt;
    if (P) {
      this.setPlanePos(P);
      if (pl.t > pl.len * 0.5 && !this.overIsland()) this.jump(P); // hampir keluar pulau: otomatis melompat
    } else if (this.planeMesh) {
      this.setPlanePos({});
      if (pl.t > pl.len * 1.6) { pl.gone = true; this.planeMesh.visible = false; }
    }
  }

  updateDrop(dt, P) {
    this.dropT += dt;
    const vy = P.h > 42 ? 24 : 9;
    if (P.h <= 42 && !this.chute) { this.chute = true; A.chute(); this.H.toast('PARASUT TERBUKA'); }
    P.h -= vy * dt;
    P.pitch = Math.max(P.pitch, -1.2);
    if (P.h <= 0) {
      P.h = 0; this.phase = 'play'; this.sim.pl.alive = true;
      A.land(); this.H.landed();
    }
  }

  // ---------------------------------------------------------------- paket suplai (BR)
  updateDrops(dt, P) {
    if (this.dropI < DROP_AT.length && this.time >= DROP_AT[this.dropI] && this.zst !== 'final') {
      const z = this.next || this.zone, R = this.arena.rand;
      let p = null;
      for (let k = 0; k < 12 && !p; k++) {
        const a = R() * TAU, r = Math.sqrt(R()) * z.r * 0.6;
        const x = z.cx + Math.cos(a) * r, zz = z.cz + Math.sin(a) * r;
        if (!this.arena.blockedAt(x, zz, 1.4, 0, 6)) p = { x, z: zz };
      }
      if (p) {
        const d = { id: this.dropI, x: p.x, z: p.z, y: 120, landed: false, taken: false };
        this.drops.push(d);
        const o = this.dropObjs[this.dropI];
        o.g.visible = true; o.chute.visible = true; o.smoke.visible = true;
        A.plane();
        this.H.toast('PAKET SUPLAI DIJATUHKAN · LIHAT PETA', true);
      }
      this.dropI++;
    }
    for (const d of this.drops) {
      const o = this.dropObjs[d.id];
      if (d.taken) { o.g.visible = false; continue; }
      if (!d.landed) {
        d.y = Math.max(0, d.y - 6.5 * dt);
        if (d.y <= 0) { d.landed = true; o.chute.visible = false; A.land(); }
      }
      o.g.position.set(d.x, d.y, d.z);
      o.g.rotation.y = this.time * (d.landed ? 0 : 0.4);
      o.smoke.scale.x = o.smoke.scale.z = 1 + Math.sin(this.time * 2 + d.id) * 0.08;
      if (d.landed && this.phase === 'play' && this.pl.alive && Math.hypot(d.x - P.x, d.z - P.z) < 2.3) this.claimDrop(this.sim.pl, d);
    }
  }
  claimDrop(who, d) {
    if (d.taken || !d.landed) return;
    d.taken = true;
    if (who === this.sim.pl || who.isPlayer) {
      this.pl.dropsTaken++;
      this.H.pickup({ type: 'drop' });
      A.pickup();
      this.H.toast('PAKET SUPLAI: ROMPI LV3 · HELM LV3 · AMR', true);
    } else {
      who.vest = newGear(3, VEST); who.helm = newGear(3, HELM); who.wid = 'amr'; who.mag = WSTAT.amr.mag; who.meds += 2;
      if (Math.hypot(d.x - this.px, d.z - this.pz) < 160) this.H.toast(who.name + ' MEREBUT PAKET SUPLAI');
    }
  }

  // ---------------------------------------------------------------- tarung kill (DM)
  dmTick(dt, P) {
    if (this.phase === 'dead') {
      this.respawnT -= dt; this.deathT += dt;
      if (this.respawnT <= 0) {
        this.phase = 'play';
        const pl = this.pl;
        Object.assign(pl, { hp: 100, alive: true, meds: 1, streak: 0, vest: newGear(1, VEST), helm: newGear(0, HELM) });
        this.placePlayer(P);
        this.sim.pl.alive = true;
        this.H.respawned();
      }
    }
    if (this.phase === 'won' || this.phase === 'lost') return;
    for (const b of this.sim.bots) if (!b.alive && b.deathT > 4) this.sim.respawn(b);
    // loot baru muncul berkala supaya arena tidak kering
    this.lootT += dt;
    if (this.lootT > 25) { this.lootT = 0; let n = 0; for (const it of this.items) if (it.alive) n++; if (n < 70) this.spawnLoot(0.35); }
  }
  // peringkat: pemain + semua bot, kill terbanyak di atas, kematian sedikit sebagai pemecah seri
  board() {
    const rows = [{ name: 'KAMU', kills: this.pl.kills, deaths: this.pl.deaths, you: true, alive: this.pl.alive }];
    for (const b of this.sim.bots) rows.push({ name: b.name, kills: b.kills, deaths: b.deaths, you: false, alive: b.alive });
    rows.sort((a, b) => b.kills - a.kills || a.deaths - b.deaths || (a.you ? -1 : b.you ? 1 : 0));
    return rows;
  }
  checkTarget(killer) {
    if (this.mode !== 'dm' || this.phase === 'won' || this.phase === 'lost') return;
    if (killer && killer.kills >= this.target) {
      const you = killer === this.sim.pl || killer.isPlayer;
      this.phase = you ? 'won' : 'lost'; this.endT = 0; this.ended = false; this.winner = you ? 'KAMU' : killer.name;
      if (you) { A.win(); this.H.won(); } else { A.end(); this.H.lostTo(killer.name, killer.kills); }
    }
  }

  // ---------------------------------------------------------------- zona
  zoneTick(dt) {
    this.zt -= dt;
    const ph = PHASES[Math.min(this.zp, PHASES.length - 1)];
    if (this.zst === 'wait') {
      if (this.zt <= 0) { this.zst = 'shrink'; this.zt = ph.shrink; this.zfrom = { ...this.zone }; A.siren(); this.H.toast('ZONA MENYUSUT!'); }
      else if (this.zt < 10 && Math.ceil(this.zt) !== this.lastWarn) { this.lastWarn = Math.ceil(this.zt); if (this.lastWarn <= 5) A.tick(); }
    } else if (this.zst === 'shrink') {
      const k = 1 - Math.max(0, this.zt) / ph.shrink, e = k * k * (3 - 2 * k);
      const f = this.zfrom, n = this.next;
      this.zone.cx = f.cx + (n.cx - f.cx) * e; this.zone.cz = f.cz + (n.cz - f.cz) * e; this.zone.r = f.r + (n.r - f.r) * e;
      if (this.zt <= 0) {
        this.zone.cx = n.cx; this.zone.cz = n.cz; this.zone.r = n.r;
        if (this.zp < PHASES.length - 1) { this.zp++; this.zst = 'wait'; this.zt = PHASES[this.zp].wait; this.pickNext(); this.H.toast('LINGKARAN BARU DITANDAI'); }
        else { this.zst = 'final'; this.zt = 0; }
      }
    }
    this.zoneVis();
  }
  zoneVis() {
    const z = this.zone;
    this.zoneMesh.scale.set(z.r, 1, z.r);
    this.zoneMesh.position.set(z.cx, 30, z.cz);
    this.zu.uCirc.value = TAU * z.r;
    this.fu.uC.value.set(z.cx, z.cz); this.fu.uR.value = z.r;
  }
  zoneInfo() {
    if (this.mode === 'dm') return { text: `TARGET ${this.target} KILL`, kind: 'wait' };
    if (this.phase === 'plane') return { text: 'DI PESAWAT · LOMPAT KAPAN SAJA', kind: 'wait' };
    const t = Math.max(0, Math.ceil(this.zt));
    const mm = Math.floor(t / 60), ss = String(t % 60).padStart(2, '0');
    if (this.zst === 'wait') return { text: `ZONA MENYUSUT ${mm}:${ss}`, kind: 'wait' };
    if (this.zst === 'shrink') return { text: `ZONA MENUTUP ${mm}:${ss}`, kind: 'shrink' };
    return { text: 'ZONA FINAL', kind: 'shrink' };
  }
  outside(P) { return Math.hypot(P.x - this.zone.cx, P.z - this.zone.cz) > this.zone.r; }

  // ---------------------------------------------------------------- pemain terluka / mati
  hurtPlayer(dm, src, head) {
    const pl = this.pl;
    if (!pl.alive || this.phase !== 'play') return;
    if (src) dm = head ? absorb(pl.helm, dm, HELM) : absorb(pl.vest, dm, VEST);
    pl.hp -= dm; pl.taken += dm;
    this.H.hurt(src ? src.x : null, src ? src.z : null, dm, head);
    if (pl.hp <= 0) { pl.hp = 0; this.dieOut(src); }
  }
  dieOut(src) {
    const pl = this.pl;
    pl.alive = false; pl.deaths++; pl.streak = 0;
    this.phase = 'dead'; this.deathT = 0; this.endT = 0; this.ended = false;
    this.killedBy = src ? src.name : null;
    if (src && src.kills !== undefined) { src.kills++; src.streak = (src.streak || 0) + 1; } // bot yang menumbangkan pemain dapat kill
    this.sim.pl.alive = false;
    A.eliminated();
    if (this.mode === 'br') pl.place = this.sim.alive() + 1;
    else this.respawnT = 4;
    this.H.died(src ? src.name : 'ZONA BIRU', src ? WNAME[src.wid] : '', this.mode === 'dm');
    this.feed(src ? src.name : null, 'KAMU', src ? src.wid : '', false, true);
    if (src) this.checkTarget(src);
  }
  useMed() {
    const pl = this.pl;
    if (!pl.alive || this.phase !== 'play' || pl.meds <= 0 || pl.hp >= 100) return false;
    pl.meds--; pl.hp = Math.min(100, pl.hp + 45);
    A.heal(); this.H.toast('+45 HP');
    return true;
  }

  // ---------------------------------------------------------------- bot
  onBotDeath(v, k, wid, head) {
    const pl = this.pl;
    const byPlayer = k === this.sim.pl || k === 'player';
    if (byPlayer) {
      pl.kills++; pl.streak++; pl.bestStreak = Math.max(pl.bestStreak, pl.streak); if (head) pl.head++;
      pl.longest = Math.max(pl.longest, Math.hypot(v.x - this.px, v.z - this.pz));
      A.kill(head); this.H.kill(head, v.name, pl.streak);
    }
    this.feed(k ? (k.isPlayer ? 'KAMU' : k.name) : null, v.name, wid, head, byPlayer);
    // jatuhkan loot (di mode kill hilang sendiri setelah semenit)
    const ttl = this.mode === 'dm' ? 60 : 0;
    if (v.wid !== 'pistol') this.addItem(v.wid, v.x + 0.5, v.z + 0.3, ttl);
    this.addItem('ammo', v.x - 0.4, v.z - 0.3, ttl);
    if (v.meds > 0 && this.arena.rand() < 0.6) this.addItem('med', v.x, v.z + 0.7, ttl);
    if (v.vest.lv) this.addItem('vest' + v.vest.lv, v.x - 0.6, v.z + 0.5, ttl);
    if (v.helm.lv) this.addItem('helm' + v.helm.lv, v.x + 0.6, v.z - 0.6, ttl);
    this.iDirty = true;
    // kill pemain dihitung di this.pl, kill bot di objek bot itu sendiri
    if (this.mode === 'dm') { this.checkTarget(byPlayer ? this.pl : k && k.kills !== undefined ? k : null); return; }
    if (this.sim.alive() === 0 && pl.alive && this.phase === 'play') { this.phase = 'won'; this.endT = 0; this.ended = false; pl.place = 1; A.win(); this.H.won(); }
  }
  feed(killer, victim, wid, head, involved) { this.H.feed(killer, victim, wid ? WNAME[wid] || '' : '', head, involved); }

  hitBot(b, dmg, head, wid) {
    this.sim.damage(b, dmg, head, this.sim.pl, wid);
    const real = this.sim.lastDealt || 0;
    this.pl.dmg += real; this.pl.hits++;
    return real;
  }
  playerShot(x, z, wid) { this.sim.noise(x, z, wid === 'amr' ? 70 : wid === 'shotgun' ? 55 : 48, null); }

  // sinar pemain vs bot & lingkungan
  trace(ox, oy, oz, dx, dy, dz, pen, hits) {
    const A_ = this.arena;
    hits.length = 0;
    let tObs = A_.ray(ox, oy, oz, dx, dy, dz, 400), type = tObs < Infinity ? 2 : 0;
    if (dy < -1e-6) { const tg = -oy / dy; if (tg > 0 && tg < tObs) { tObs = tg; type = 1; } }
    const found = this._found || (this._found = []);
    found.length = 0;
    for (const b of this.sim.bots) {
      if (!b.alive || b.air > 0) continue;
      const h = hitBody(b, ox, oy, oz, dx, dy, dz, this.tol || 0);
      if (h && h.t < tObs) found.push({ kind: 'bot', bot: b, t: h.t, head: h.head, x: ox + dx * h.t, y: oy + dy * h.t, z: oz + dz * h.t });
    }
    found.sort((a, c) => a.t - c.t);
    for (let i = 0; i < found.length && i < pen; i++) hits.push(found[i]);
    this._env = this._env || { envT: 0, envType: 0 };
    this._env.envT = tObs === Infinity ? 400 : tObs; this._env.envType = type;
    return this._env;
  }

  onBotShot(b, x0, y0, z0, x1, y1, z1, kind, p) {
    const cam = this.camera, dx = b.x - cam.position.x, dz = b.z - cam.position.z, d = Math.hypot(dx, dz);
    if (p === 0) {
      if (d > 260) return; // terlalu jauh untuk terdengar atau terlihat
      const yaw = this._yaw || 0, rx = Math.cos(yaw), rz = -Math.sin(yaw);
      const pan = d > 0.5 ? clamp((dx * rx + dz * rz) / d, -1, 1) : 0;
      const front = d > 0.5 ? (dx * -Math.sin(yaw) + dz * -Math.cos(yaw)) / d : 1;
      A.shotAt(b.wid, d, pan, front);
      if (d < 130) {
        const fx = this.fx, fwx = x1 - x0, fwz = z1 - z0, fl = Math.hypot(fwx, fwz) || 1;
        const mx = x0 + (fwx / fl) * 0.9, mz = z0 + (fwz / fl) * 0.9;
        fx.emit(mx, y0, mz, 2, { colors: [HEX.yellow, HEX.paper], speed: 0.4, up: 0.2, life: 0.07, size: 0.2, grav: 0, jit: 0.05 });
        fx.tracer(mx, y0, mz, x1, y1, z1, 0.03, 0.07);
        if (kind === 0 && y1 < 0.3) fx.dust(x1, 0.1, z1);
        else if (kind === 0 && d < 70) fx.emit(x1, y1, z1, 3, { colors: [HEX.paper, HEX.orange], speed: 1.2, up: 1.1, life: 0.4, size: 0.05, grav: 7 });
        else if (kind === 1 && d < 80) fx.emit(x1, y1, z1, 4, { colors: [HEX.pink, HEX.orange, HEX.paper], speed: 1.4, up: 1.4, life: 0.5, size: 0.06, grav: 8 });
      }
      if (d < 95) this.shotMarks.push({ x: b.x, z: b.z, t: 2.2 });
    }
  }
  onWhiz(x, z) {
    const cam = this.camera, dx = x - cam.position.x, dz = z - cam.position.z, dd = Math.hypot(dx, dz) || 1;
    const yaw = this._yaw || 0, pan = clamp((dx * Math.cos(yaw) + dz * -Math.sin(yaw)) / dd, -1, 1);
    A.whiz(pan);
    this.H.whiz();
  }

  // ---------------------------------------------------------------- loot
  updateItems(dt, P) {
    const pl = this.pl;
    const t = this.time, gl = this.iGem.instanceMatrix;
    const m = this._m, q = this._q, v = this._v, s = this._s;
    let any = false;
    for (let k = 0; k < this.items.length; k++) {
      const it = this.items[k];
      if (!it.alive) continue;
      if (it.ttl > 0 && (it.ttl -= dt) <= 0) { this.hideItem(it); continue; }
      const dx = it.x - P.x, dz = it.z - P.z, d2 = dx * dx + dz * dz;
      if (d2 > 80 * 80) {
        // jauh: diam di tempat (tetap terlihat dari kejauhan), tanpa animasi tiap frame
        if (!it.placed) { it.placed = true; m.compose(v.set(it.x, 0.32, it.z), q.identity(), s.set(1, 1, 1)); this.iBox.setMatrixAt(it.i, m); m.compose(v.set(it.x, 1.25, it.z), q, s.set(1, 1.4, 1)); this.iGem.setMatrixAt(it.i, m); any = true; }
        continue;
      }
      it.placed = false;
      any = true;
      const bob = Math.sin(t * 2.2 + it.ph) * 0.08;
      q.setFromEuler(this._e.set(0, t * 1.1 + it.ph, 0));
      m.compose(v.set(it.x, 0.32 + bob * 0.5, it.z), q, s.set(1, 1, 1));
      this.iBox.setMatrixAt(it.i, m);
      m.compose(v.set(it.x, 1.25 + bob, it.z), q, s.set(1, 1.4, 1));
      this.iGem.setMatrixAt(it.i, m);
      if (this.phase === 'play' && d2 < 1.9 * 1.9 && pl.alive) {
        const txt = this.H.pickup(it);
        if (txt) { this.hideItem(it); A.pickup(); this.H.toast('+ ' + txt); }
      }
    }
    if (any || this.iDirty) { this.iBox.instanceMatrix.needsUpdate = true; gl.needsUpdate = true; this.iDirty = false; }
  }

  // ---------------------------------------------------------------- tampilan bot
  setPart(mesh, i, root, px, py, pz, rx, ry, rz, sx, sy, sz, pivot) {
    const q = this._q2, v = this._p;
    q.setFromEuler(this._e.set(rx, ry, rz, 'YXZ'));
    if (pivot) { v.set(0, -sy / 2, 0).applyQuaternion(q); v.x += px; v.y += py; v.z += pz; }
    else v.set(px, py, pz);
    this._l.compose(v, q, this._s.set(sx, sy, sz));
    this._m.multiplyMatrices(root, this._l);
    mesh.setMatrixAt(i, this._m);
  }
  hideBot(i) {
    const bv = this.bv, zero = this._r.makeScale(0, 0, 0);
    for (const k of ['torso', 'vest', 'head', 'helmet', 'pack', 'gun', 'canopy']) bv[k].setMatrixAt(i, zero);
    bv.legs.setMatrixAt(i * 2, zero); bv.legs.setMatrixAt(i * 2 + 1, zero); bv.arms.setMatrixAt(i * 2, zero); bv.arms.setMatrixAt(i * 2 + 1, zero);
  }

  updateBots(dt, P) {
    const bv = this.bv, bots = this.sim.bots;
    const root = this._r2 || (this._r2 = new THREE.Matrix4());
    const cx = P && P.x !== undefined ? P.x : 0, cz = P && P.z !== undefined ? P.z : 0;
    const far = (this.scene.fog ? this.scene.fog.far : 300) + 10;
    let steps = 0, gearDirty = false;
    for (let i = 0; i < bots.length; i++) {
      const b = bots[i];
      if (Math.hypot(b.x - cx, b.z - cz) > far) { this.hideBot(i); continue; }
      let sc = 1, tilt = 0, sink = 0;
      if (!b.alive) { const k = Math.min(1, b.deathT / 0.55); tilt = (k * k * (3 - 2 * k)) * 1.52; if (b.deathT > (this.mode === 'dm' ? 3 : 7)) sc = Math.max(0, 1 - (b.deathT - (this.mode === 'dm' ? 3 : 7)) / 1.0); sink = Math.min(0.12, b.deathT * 0.2); if (sc <= 0) { this.hideBot(i); continue; } }
      const mv = b.alive ? b.moveMag : 0;
      const bob = Math.abs(Math.sin(b.phase)) * 0.05 * mv;
      const squat = (b.crouch || 0) * 0.34;
      this._q.setFromEuler(this._e.set(tilt, b.yaw, 0, 'YXZ'));
      const ss = sc * BODY_S;
      root.compose(this._v.set(b.x, b.y + bob - squat - sink, b.z), this._q, this._s.set(ss, ss, ss));
      const sw = Math.sin(b.phase) * 0.8 * mv;
      const aim = b.alive && (b.state === 'engage' || b.fireAnim > 0) ? 1 : 0;
      b.aimW = (b.aimW || 0) + (aim - (b.aimW || 0)) * Math.min(1, dt * 10 + 0.001);
      const aw = b.aimW;
      const pitch = b.aimPitch || 0;
      const kick = b.fireAnim * 0.12;
      const sh = b.shirt, shw = b.flash > 0 ? 0xffffff : sh;
      const hv = b.helm.lv ? 1 : 0, vv = b.vest.lv ? 1 : 0;
      this.setPart(bv.torso, i, root, 0, 1.13, 0, 0.1 * mv, 0, 0, 0.52, 0.62, 0.3);
      this.setPart(bv.vest, i, root, 0, 1.16, 0, 0.1 * mv, 0, 0, 0.58 * vv, 0.46 * vv, 0.36 * vv);
      this.setPart(bv.head, i, root, 0, 1.58, -0.01, -pitch * 0.6, 0, 0, 0.26, 0.26, 0.26);
      this.setPart(bv.helmet, i, root, 0, 1.7, -0.01, -pitch * 0.6, 0, 0, 0.31 * hv, 0.14 * hv, 0.33 * hv);
      this.setPart(bv.pack, i, root, 0, 1.18, 0.23, 0.1 * mv, 0, 0, 0.4, 0.5, 0.2);
      this.setPart(bv.legs, i * 2, root, -0.12, 0.82, 0, sw, 0, 0, 0.2, 0.8, 0.22, true);
      this.setPart(bv.legs, i * 2 + 1, root, 0.12, 0.82, 0, -sw, 0, 0, 0.2, 0.8, 0.22, true);
      const aR = (1 - aw) * (-sw * 0.8 + 0.25) + aw * (Math.PI / 2 - 0.05 + pitch + kick);
      const aL = (1 - aw) * (sw * 0.8 + 0.1) + aw * (Math.PI / 2 - 0.2 + pitch);
      this.setPart(bv.arms, i * 2, root, 0.34, 1.4, 0, aR, 0, 0, 0.14, 0.58, 0.14, true);
      this.setPart(bv.arms, i * 2 + 1, root, -0.34, 1.4, 0, aL, -0.45 * aw, 0, 0.14, 0.58, 0.14, true);
      const gl = b.wid === 'amr' ? 1.15 : b.wid === 'pistol' ? 0.32 : b.wid === 'shotgun' ? 0.85 : 0.8;
      const gh = b.wid === 'amr' ? 0.1 : 0.12;
      this.setPart(bv.gun, i, root, 0.2 + (1 - aw) * 0.12, 1.28 - (1 - aw) * 0.34, -0.2 - gl * 0.34 * aw - (1 - aw) * 0.02 + kick * 0.15, (1 - aw) * -0.35 + aw * pitch, 0, 0, 0.08, gh, gl);
      if (b.alive && b.air > 0) this.setPart(bv.canopy, i, root, 0, 2.5, 0, 0, 0, 0, 2.2, 0.14, 2.2); else bv.canopy.setMatrixAt(i, this._r.makeScale(0, 0, 0));
      if (b.cflash !== (b.flash > 0)) {
        b.cflash = b.flash > 0;
        bv.torso.setColorAt(i, this._c.setHex(shw)); bv.arms.setColorAt(i * 2, this._c.setHex(shw)); bv.arms.setColorAt(i * 2 + 1, this._c.setHex(shw));
        bv.torso.instanceColor.needsUpdate = bv.arms.instanceColor.needsUpdate = true;
      }
      // warna rompi/helm mengikuti level (berubah saat hancur, direbut, atau hidup kembali)
      if (b.cgear !== b.vest.lv * 4 + b.helm.lv) {
        b.cgear = b.vest.lv * 4 + b.helm.lv;
        bv.vest.setColorAt(i, this._c.setHex(GEAR_COL.vest[b.vest.lv] || 0xffffff));
        bv.helmet.setColorAt(i, this._c.setHex(GEAR_COL.helm[b.helm.lv] || 0xffffff));
        gearDirty = true;
      }
      if (b.alive && b.speed > 1.2 && b.air <= 0) {
        const k = Math.floor(b.phase / Math.PI);
        if (k !== b.stepK) {
          b.stepK = k;
          const dx = b.x - cx, dz = b.z - cz, d = Math.hypot(dx, dz);
          if (d < 32 && steps < 2) {
            steps++;
            const yaw = this._yaw || 0, pan = d > 0.5 ? clamp((dx * Math.cos(yaw) + dz * -Math.sin(yaw)) / d, -1, 1) : 0;
            A.step(d, pan, b.speed > 3.6);
          }
        }
      }
    }
    if (gearDirty) bv.vest.instanceColor.needsUpdate = bv.helmet.instanceColor.needsUpdate = true;
    for (const k of Object.keys(bv)) bv[k].instanceMatrix.needsUpdate = true;
  }

  paintBots() {
    const bv = this.bv, bots = this.sim.bots, c = this._c;
    bots.forEach((b, i) => {
      bv.torso.setColorAt(i, c.setHex(b.shirt)); bv.arms.setColorAt(i * 2, c.setHex(b.shirt)); bv.arms.setColorAt(i * 2 + 1, c.setHex(b.shirt));
      bv.legs.setColorAt(i * 2, c.setHex(b.pants)); bv.legs.setColorAt(i * 2 + 1, c.setHex(b.pants));
      bv.head.setColorAt(i, c.setHex(0xf0b49b)); bv.pack.setColorAt(i, c.setHex(0x1e212b));
      bv.gun.setColorAt(i, c.setHex(0x1e212b)); bv.canopy.setColorAt(i, c.setHex(b.shirt));
      b.cflash = false; b.aimW = 0; b.stepK = 0; b.cgear = -1;
    });
    for (const k of Object.keys(bv)) bv[k].instanceColor.needsUpdate = true;
  }

  // ---------------------------------------------------------------- minimap
  drawMini(P) {
    const g = this.mctx, S = this.mini.width, sc = this.msc;
    const k = this.mzoom ? (this.mode === 'br' ? 4.2 : 1.7) : 1;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, S, S);
    g.save();
    g.beginPath(); g.arc(S / 2, S / 2, S / 2 - 1, 0, TAU); g.clip();
    const X = (x) => S / 2 + x * sc, Z = (z) => S / 2 + z * sc;
    const cx = k > 1 ? P.x : 0, cz = k > 1 ? P.z : 0;
    g.translate(S / 2, S / 2); g.scale(k, k); g.translate(-X(cx), -Z(cz));
    g.fillStyle = '#d6e1ff'; g.fillRect(-S * 3, -S * 3, S * 6, S * 6);
    g.drawImage(this.mstatic, 0, 0, S, S);
    if (this.mode === 'br') {
      g.fillStyle = 'rgba(98,122,207,.45)';
      g.beginPath(); g.rect(-S * 3, -S * 3, S * 6, S * 6); g.arc(X(this.zone.cx), Z(this.zone.cz), this.zone.r * sc, 0, TAU, true); g.fill('evenodd');
      g.strokeStyle = '#627acf'; g.lineWidth = 2 / k;
      g.beginPath(); g.arc(X(this.zone.cx), Z(this.zone.cz), this.zone.r * sc, 0, TAU); g.stroke();
      if (this.next && this.zst === 'wait') { g.strokeStyle = '#ffffff'; g.lineWidth = 2.4 / k; g.beginPath(); g.arc(X(this.next.cx), Z(this.next.cz), this.next.r * sc, 0, TAU); g.stroke(); }
      // jalur pesawat
      if (this.plane && !this.plane.gone) {
        const pl = this.plane;
        g.strokeStyle = 'rgba(30,33,43,.7)'; g.lineWidth = 1.6 / k; g.setLineDash([5 / k, 4 / k]);
        g.beginPath(); g.moveTo(X(pl.x), Z(pl.z)); g.lineTo(X(pl.x + pl.dx * pl.len), Z(pl.z + pl.dz * pl.len)); g.stroke(); g.setLineDash([]);
      }
      // paket suplai
      for (const d of this.drops) {
        if (d.taken) continue;
        g.fillStyle = '#b3364a'; g.strokeStyle = '#ffffff'; g.lineWidth = 1.6 / k;
        const s = 5 / k;
        g.beginPath(); g.rect(X(d.x) - s, Z(d.z) - s, s * 2, s * 2); g.fill(); g.stroke();
      }
    }
    for (let i = this.shotMarks.length - 1; i >= 0; i--) {
      const m = this.shotMarks[i]; m.t -= 0.08;
      if (m.t <= 0) { this.shotMarks.splice(i, 1); continue; }
      g.fillStyle = `rgba(179,54,74,${Math.min(1, m.t)})`; g.beginPath(); g.arc(X(m.x), Z(m.z), (3.2 + (2.2 - m.t) * 4) / k, 0, TAU); g.fill();
    }
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.translate(S / 2 + (X(P.x) - X(cx)) * k, S / 2 + (Z(P.z) - Z(cz)) * k); g.rotate(-P.yaw);
    g.fillStyle = '#8c55c1'; g.strokeStyle = '#1e212b'; g.lineWidth = 2.4;
    g.beginPath(); g.moveTo(0, -11); g.lineTo(8, 8); g.lineTo(0, 4); g.lineTo(-8, 8); g.closePath(); g.fill(); g.stroke();
    g.restore();
  }

  alive() { return this.sim.alive() + (this.pl.alive ? 1 : 0); }
  rankOfPlayer() { const b = this.board(); return b.findIndex((r) => r.you) + 1; }
  summary(win) {
    const pl = this.pl;
    const out = { mode: this.mode, win, place: win ? 1 : pl.place, kills: pl.kills, head: pl.head, time: this.time, dmg: Math.round(pl.dmg), total: this.NB + 1,
      deaths: pl.deaths, bestStreak: pl.bestStreak, longest: Math.round(pl.longest), taken: Math.round(pl.taken), drops: pl.dropsTaken,
      accuracy: pl.shots ? Math.round((100 * pl.hits) / pl.shots) : 0, killedBy: this.killedBy || '', target: this.target };
    if (this.mode === 'dm') { out.board = this.board(); out.place = out.board.findIndex((r) => r.you) + 1; out.winner = this.winner || ''; }
    return out;
  }
  setYaw(y) { this._yaw = y; }
}
