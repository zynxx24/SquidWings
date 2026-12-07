import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { HEX, PAL, FONT_D, rng, halftoneTex, groundTex, labelTex, wordmarkTex } from './tex.js';
import { LIGHT } from './models.js';
import { SUN } from './scenery.js';
import { makeSky, makeMotes, FlagBuilder, groundify } from './shaders.js';

// Kumpulan geometri statis digabung jadi satu mesh (vertex color) supaya draw call sedikit.
export class Batch {
  constructor() { this.geos = []; }
  add(geo, color) {
    let g = geo.index ? geo.toNonIndexed() : geo;
    if (g !== geo) geo.dispose();
    const n = g.attributes.position.count;
    const c = new THREE.Color(color);
    const col = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) { col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b; }
    g.setAttribute('color', new THREE.BufferAttribute(col, 3));
    for (const k of Object.keys(g.attributes)) if (k !== 'position' && k !== 'normal' && k !== 'uv' && k !== 'color') g.deleteAttribute(k);
    this.geos.push(g);
  }
  box(w, h, d, x, y, z, color, ry = 0) {
    const g = new THREE.BoxGeometry(w, h, d);
    if (ry) g.rotateY(ry);
    g.translate(x, y, z);
    this.add(g, color);
  }
  prism(width, height, length, x, z0, color) {
    const s = new THREE.Shape();
    s.moveTo(-width / 2, 0); s.lineTo(width / 2, 0); s.lineTo(width * 0.08, height); s.lineTo(-width * 0.08, height); s.closePath();
    const g = new THREE.ExtrudeGeometry(s, { depth: length, bevelEnabled: false });
    g.translate(x, 0, z0);
    this.add(g, color);
  }
  cone(r, h, x, y, z, color, seg = 6) {
    const g = new THREE.ConeGeometry(r, h, seg);
    g.translate(x, y + h / 2, z);
    this.add(g, color);
  }
  build(material) {
    const g = mergeGeometries(this.geos, false);
    this.geos.forEach((d) => d.dispose());
    this.geos.length = 0;
    const m = new THREE.Mesh(g, material);
    return m;
  }
}


export const THEMES = {
  lila: {
    sky: { top: '#627acf', mid: '#9db2f2', low: '#d6e1ff', hor: '#f4f7ff', ray: '#ffffff', rayA: 0.22, rays: 1, stars: 0 },
    sun: { pos: [-100, 120, -335], col: '#8c55c1', ring: '#f4f7ff', s: 0.95 },
    cloud: '#f4f7ff', ghost: '#b7a1e3', hills: ['#b9c8f7', '#8c55c1', '#4f5fa8'],
    ground: [1, 1, 1], prop: [1, 1, 1],
    hemi: ['#ffffff', '#b8c2e6', 1.55], dir: ['#fff8f0', 2.1], fog: [58, 310], rim: ['#ffffff', 0.5],
    post: { tl: [0.96, 0.97, 1.05], th: [1.03, 1.0, 0.98], sat: 1.08, vig: 0.45, glow: 0.3, thr: 0.88, half: 0.34, grain: 0.04, flash: 0.24 },
    motes: { c: ['#f4f7ff', '#8c55c1', '#627acf'], tw: 0 },
  },
  senja: {
    sky: { top: '#ff6f55', mid: '#ff9a79', low: '#ffc9a6', hor: '#f6e0c2', ray: '#ffe6cf', rayA: 0.2, rays: 1, stars: 0 },
    sun: { pos: [-110, 108, -340], col: '#ff6a3d', ring: '#2d3fe0', s: 1 },
    cloud: '#fbf5e6', ghost: '#ff8fb8', hills: ['#f3a8a0', '#8f99f4', '#3b4ddc'],
    ground: [1, 1, 1], prop: [1, 1, 1],
    hemi: ['#fff1e0', '#d7b3a8', 1.55], dir: ['#ffffff', 2.1], fog: [55, 300], rim: ['#fff3d6', 0.5],
    post: { tl: [0.95, 0.97, 1.06], th: [1.05, 1.0, 0.94], sat: 1.1, vig: 0.55, glow: 0.35, thr: 0.86, half: 0.4, grain: 0.045, flash: 0.28 },
    motes: { c: ['#fbf5e6', '#ff8fb8', '#ffd23f'], tw: 0 },
  },
  siang: {
    sky: { top: '#3558ff', mid: '#6f93ff', low: '#a8c3ff', hor: '#e9eefb', ray: '#ffffff', rayA: 0.16, rays: 1, stars: 0 },
    sun: { pos: [-70, 175, -320], col: '#ffd23f', ring: '#ff5a2a', s: 0.85 },
    cloud: '#ffffff', ghost: '#8fb4ff', hills: ['#c4e6d6', '#4cc0a8', '#16a596'],
    ground: [0.97, 1, 1.03], prop: [1, 1, 1],
    hemi: ['#ffffff', '#c5d3f0', 1.5], dir: ['#fff6e0', 2.2], fog: [60, 320], rim: ['#ffffff', 0.45],
    post: { tl: [0.96, 0.98, 1.05], th: [1.04, 1.02, 0.96], sat: 1.12, vig: 0.42, glow: 0.3, thr: 0.88, half: 0.32, grain: 0.04, flash: 0.22 },
    motes: { c: ['#ffffff', '#ffd23f', '#ff8fb8'], tw: 0 },
  },
  malam: {
    sky: { top: '#080a2c', mid: '#1b1a5e', low: '#4b2a88', hor: '#7a2f93', ray: '#c04a9a', rayA: 0.0, rays: 0, stars: 1 },
    sun: { pos: [-95, 132, -330], col: '#fbf5e6', ring: '#ff8fb8', s: 0.62 },
    cloud: '#3a2a78', ghost: '#2b1d66', hills: ['#4a2a86', '#2c1c6e', '#1a1450'],
    ground: [0.46, 0.5, 0.88], prop: [0.5, 0.55, 0.9],
    hemi: ['#9a9dff', '#4a3490', 1.9], dir: ['#b4bfff', 1.7], fog: [42, 270], rim: ['#7df9ff', 0.42],
    post: { tl: [0.9, 0.92, 1.16], th: [1.08, 1.0, 0.98], sat: 1.15, vig: 0.75, glow: 0.7, thr: 0.62, half: 0.36, grain: 0.06, flash: 0.9 },
    motes: { c: ['#ffd23f', '#ff8fb8', '#7df9ff'], tw: 1 },
  },
};

const BACKSTOP_Z = -122.9;
export const WORLD = { backstopZ: BACKSTOP_Z, bounds: { x0: -6.5, x1: 6.5, z0: -4.5, z1: 4.0 } };

const ENV = { t: 1e9, type: 0 };
// Perpotongan sinar dengan lingkungan: tanah (type 1) atau dinding belakang (type 2).
export function envHit(ox, oy, oz, dx, dy, dz) {
  let t = 1e9, type = 0;
  if (dy < -1e-6) { const tg = -oy / dy; if (tg > 0) { t = tg; type = 1; } }
  if (dz < -1e-6) {
    const tb = (BACKSTOP_Z - oz) / dz;
    if (tb > 0 && tb < t) {
      const y = oy + dy * tb, x = ox + dx * tb;
      if (y > 0 && y < 15 && Math.abs(x) < 34) { t = tb; type = 2; }
    }
  }
  ENV.t = t; ENV.type = type;
  return ENV;
}

function cloudShapes(x, y, s) {
  const a = new THREE.Shape();
  const w = 7 * s, h = 1.3 * s;
  a.moveTo(x - w, y);
  a.lineTo(x + w, y);
  a.absarc(x + w, y + h, h, -Math.PI / 2, Math.PI / 2, false);
  a.lineTo(x - w, y + 2 * h);
  a.absarc(x - w, y + h, h, Math.PI / 2, Math.PI * 1.5, false);
  const b = new THREE.Shape();
  b.absarc(x - 1.5 * s, y + 2 * h - 0.2 * s, 2.1 * s, 0, Math.PI * 2, false);
  const c = new THREE.Shape();
  c.absarc(x + 2.6 * s, y + 2 * h - 0.4 * s, 1.5 * s, 0, Math.PI * 2, false);
  return [a, b, c];
}

// punggung bukit melingkar penuh (360°) tanpa sambungan; dilihat dari dalam
function ringRidge(seed, y0, amp, step, r) {
  const R = rng(seed);
  const n = Math.max(48, Math.round((Math.PI * 2 * r) / step));
  const pos = [], idx = [], ys = [];
  for (let i = 0; i < n; i++) {
    const th = (i / n) * Math.PI * 2;
    ys.push(y0 + (R() - 0.35) * amp * (0.4 + 0.6 * Math.abs(Math.sin(th * 5.3 + seed))));
  }
  for (let i = 0; i < n; i++) {
    const th = (i / n) * Math.PI * 2, x = Math.sin(th) * r, z = -Math.cos(th) * r;
    pos.push(x, ys[i], z, x, -20, z);
  }
  for (let i = 0; i < n; i++) { const a = i * 2, b = ((i + 1) % n) * 2; idx.push(a, a + 1, b, b, a + 1, b + 1); }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setIndex(idx);
  return g;
}

export function buildWorld(scene, grad) {
  scene.fog = new THREE.Fog(HEX.horizon, 55, 300);
  scene.background = new THREE.Color(HEX.horizon);
  const uTime = { value: 0 };
  const rim = { col: { value: new THREE.Color('#fff3d6') }, k: { value: 0.5 } };
  const tintProps = [];   // bahan tanpa cahaya yang ikut digelapkan saat malam
  const unlit = (m) => { tintProps.push(m); return m; };

  // lampu (hanya mempengaruhi bahan toon: senjata, struktur)
  const hemi = new THREE.HemisphereLight(0xfff1e0, 0xd7b3a8, 1.55);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight(0xffffff, 2.1);
  sun.position.set(-30, 55, 30);
  scene.add(sun);

  const toon = new THREE.MeshToonMaterial({ vertexColors: true, gradientMap: grad });

  // langit (shader: gradasi halftone + sunburst + bintang)
  const sky = makeSky();
  scene.add(sky.mesh);

  // matahari / bulan + cincin salah-registrasi
  const sunMat = new THREE.MeshBasicMaterial({ color: 0xff6a3d, fog: false });
  const ringMat = new THREE.MeshBasicMaterial({ color: HEX.blue, fog: false });
  const sunDisc = new THREE.Mesh(new THREE.CircleGeometry(36, 48), sunMat);
  const sunRing = new THREE.Mesh(new THREE.RingGeometry(36, 39.5, 56), ringMat);
  const skyG = new THREE.Group();
  scene.add(skyG);
  skyG.add(sunDisc, sunRing);

  // awan datar (melayang pelan)
  const cg = [], gg = [];
  [[-20, 70, 1.6], [90, 95, 2.2], [-150, 120, 2.6], [170, 62, 1.8], [30, 140, 2.4]].forEach(([x, y, s]) => {
    cg.push(new THREE.ShapeGeometry(cloudShapes(x, y, s)));
    gg.push(new THREE.ShapeGeometry(cloudShapes(x + 2.2 * s, y - 1.6 * s, s)));
  });
  const ghostMat = new THREE.MeshBasicMaterial({ color: HEX.pink, fog: false });
  const cloudMat = new THREE.MeshBasicMaterial({ color: HEX.cream, fog: false });
  const ghost = new THREE.Mesh(mergeGeometries(gg), ghostMat);
  ghost.position.z = -330;
  const clouds = new THREE.Mesh(mergeGeometries(cg), cloudMat);
  clouds.position.z = -329;
  skyG.add(ghost, clouds);

  // bukit berlapis
  const hillMats = [];
  const hillMeshes = [];
  [[11, 0xf3a8a0, 8, 26, -305, 14], [23, 0x8f99f4, 14, 22, -265, 17], [37, 0x3b4ddc, 8, 18, -225, 14]].forEach(([seed, col, y0, amp, z, step]) => {
    const mat = new THREE.MeshBasicMaterial({ color: col, fog: false, side: THREE.DoubleSide });
    hillMats.push(mat);
    const m = new THREE.Mesh(ringRidge(seed, y0, amp, step, -z), mat);
    skyG.add(m);
    hillMeshes.push(m);
  });

  // mode arena: awan disalin dan diputar 90° agar ada di segala arah
  const extraG = new THREE.Group();
  extraG.visible = false;
  skyG.add(extraG);
  const cloudCl = [];
  for (let k = 1; k < 4; k++) {
    const pv = new THREE.Group();
    pv.rotation.y = (k * Math.PI) / 2;
    const c1 = new THREE.Mesh(ghost.geometry, ghostMat); c1.position.copy(ghost.position);
    const c2 = new THREE.Mesh(clouds.geometry, cloudMat); c2.position.copy(clouds.position);
    pv.add(c1, c2); cloudCl.push([c1, c2]);
    extraG.add(pv);
  }

  // tanah (shader: variasi warna dunia + lajur pangkasan)
  const groundMat = groundify(new THREE.MeshBasicMaterial({ map: groundTex() }));
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(900, 900), groundMat); // lapangan tembak; peta battle punya tanah sendiri
  ground.rotation.x = -Math.PI / 2;
  scene.add(ground);

  // lapangan tembak (disembunyikan di mode arena)
  const range = new THREE.Group();
  scene.add(range);
  // dek tembak
  const deckTex = halftoneTex('#2a2c6a', '#3f45a8', { size: 128, step: 16, repeat: [10, 7], r: 0.2 });
  const deck = new THREE.Mesh(new THREE.BoxGeometry(18.6, 0.1, 11), unlit(new THREE.MeshBasicMaterial({ map: deckTex })));
  deck.position.set(0, 0.05, 3.9);
  range.add(deck);

  const B = new Batch();
  // garis tembak (belang)
  for (let i = 0; i < 31; i++) {
    B.box(0.6, 0.03, 0.42, -9 + i * 0.6, 0.11, -1.55, i % 2 ? HEX.paper : HEX.orange);
  }
  // sekat samping
  [-9, 9].forEach((x) => {
    B.box(0.25, 1.25, 9.6, x, 0.62, 4.0, HEX.blue);
    B.box(0.34, 0.1, 9.7, x, 1.28, 4.0, HEX.orange);
  });
  // garis jarak
  [10, 25, 50, 75, 100].forEach((d) => B.box(34, 0.06, 0.16, 0, 0.03, -d, HEX.orange));
  // rumah pelontar piring
  [-1, 1].forEach((s) => {
    B.box(2.4, 1.3, 2.4, s * 11.6, 0.65, -17, HEX.ink);
    B.box(2.7, 0.18, 2.7, s * 11.6, 1.38, -17, HEX.orange);
    B.box(0.2, 0.6, 1.6, s * 10.3, 0.9, -17, HEX.blue);
  });
  // gundukan tanah kiri-kanan
  [-1, 1].forEach((s) => {
    B.prism(11, 3.3, 130, s * 17.5, -124, 0xa9bbf3);
    B.prism(26, 9, 130, s * 33, -124, 0x8193dc);
  });
  // pepohonan di puncak gundukan (pinus datar: tiga kerucut)
  const TR = rng(91);
  const treeCols = [HEX.teal, 0x0f7f75, HEX.blue, 0x2a3aa8];
  [-1, 1].forEach((s) => {
    for (let z = -12; z > -118; z -= 6.5 + TR() * 4) {
      const h = 2.1 + TR() * 1.6, c = treeCols[(TR() * treeCols.length) | 0], x = s * (17.4 + (TR() - 0.5) * 0.7);
      B.box(0.16, 0.5, 0.16, x, 3.3 + 0.25, z, HEX.ink);
      B.cone(0.85 * h / 2.4, h * 0.55, x, 3.3 + 0.35, z, c);
      B.cone(0.62 * h / 2.4, h * 0.5, x, 3.3 + 0.35 + h * 0.34, z, c);
      B.cone(0.38 * h / 2.4, h * 0.42, x, 3.3 + 0.35 + h * 0.64, z, c);
    }
  });
  // dinding penahan peluru
  B.box(72, 16, 3, 0, 8, -124.5, HEX.ink);
  B.box(74, 1.4, 3.4, 0, 16.6, -124.5, HEX.orange);
  [25, 50, 75, 100].forEach((d) => B.box(0.14, 1.1, 0.14, -11.2, 0.55, -d - 0.1, HEX.ink));
  // tiang bendera & bunting di tepi lapangan
  const POLES = [-1.6, -14, -27, -40, -53, -66];
  [-1, 1].forEach((s) => POLES.forEach((z) => B.box(0.12, 4.6, 0.12, s * 9.4, 2.3, z, HEX.ink)));
  const stat = B.build(toon);
  range.add(stat);

  const F = new FlagBuilder();
  const pennants = [HEX.orange, HEX.paper, HEX.blue, HEX.pink, HEX.yellow];
  [-1, 1].forEach((s) => {
    const x = s * 9.4;
    const cols = s < 0 ? [HEX.blue, HEX.paper, HEX.blue] : [HEX.orange, HEX.paper, HEX.orange];
    F.flag(x, 4.55, POLES[0], 1.6, 0.95, -s, 0, cols);
    F.flag(x, 4.55, POLES[POLES.length - 1], 1.6, 0.95, -s, 0, cols);
    for (let i = 0; i < POLES.length - 1; i++) F.bunting(x, 4.4, POLES[i], x, 4.4, POLES[i + 1], 0.55, pennants.slice(i % 2), 18, HEX.ink);
  });
  range.add(F.build(uTime));

  // papan jarak (rambu tegak di kiri lapangan)
  [25, 50, 75, 100].forEach((d) => {
    const tx = labelTex(d + ' M', 256, 128, PAL.ink, PAL.cream, `700 78px ${FONT_D}`);
    const m = new THREE.Mesh(new THREE.PlaneGeometry(2.4, 1.2), unlit(new THREE.MeshBasicMaterial({ map: tx })));
    m.position.set(-11.2, 1.7, -d);
    range.add(m);
  });

  // tulisan di dinding belakang
  const wm = new THREE.Mesh(new THREE.PlaneGeometry(60, 15), unlit(new THREE.MeshBasicMaterial({ map: wordmarkTex() })));
  wm.position.set(0, 8.4, BACKSTOP_Z);
  range.add(wm);

  // debu kertas / kunang-kunang
  const motes = makeMotes(130);
  scene.add(motes.pts);

  // tema
  const tc = new THREE.Color();
  const sunDir = new THREE.Vector3(), t1 = new THREE.Vector3(), t2 = new THREE.Vector3();
  let curTheme = null, arenaOn = false;
  function applyFog() {
    if (!curTheme) return;
    const k = arenaOn ? 1.3 : 1;
    scene.fog.near = curTheme.fog[0] * k; scene.fog.far = curTheme.fog[1] * (arenaOn ? 1.15 : 1);
  }
  function setArena(on) {
    arenaOn = on;
    range.visible = !on; ground.visible = !on; extraG.visible = on;
    if (on) sun.position.copy(SUN).multiplyScalar(60); else sun.position.set(-30, 55, 30);
    LIGHT.uSun.value.copy(sun.position).normalize();
    if (!on) skyG.position.set(0, 0, 0);
    applyFog();
  }
  function setTheme(name) {
    const T = THEMES[name] || THEMES.lila;
    curTheme = T;
    const su = sky.u;
    su.uTop.value.set(T.sky.top); su.uMid.value.set(T.sky.mid); su.uLow.value.set(T.sky.low); su.uHor.value.set(T.sky.hor);
    su.uRayCol.value.set(T.sky.ray); su.uRayA.value = T.sky.rayA; su.uRays.value = T.sky.rays; su.uStars.value = T.sky.stars;
    sunDir.set(T.sun.pos[0], T.sun.pos[1], T.sun.pos[2]).normalize();
    t1.crossVectors(sunDir, new THREE.Vector3(0, 1, 0)).normalize();
    t2.crossVectors(sunDir, t1).normalize();
    su.uSunDir.value.copy(sunDir); su.uT1.value.copy(t1); su.uT2.value.copy(t2);

    scene.fog.color.set(T.sky.hor);
    scene.background.set(T.sky.hor);
    applyFog();

    sunMat.color.set(T.sun.col); ringMat.color.set(T.sun.ring);
    sunDisc.position.set(...T.sun.pos);
    sunRing.position.set(T.sun.pos[0] + 5 * T.sun.s, T.sun.pos[1] - 3 * T.sun.s, T.sun.pos[2] + 1);
    sunDisc.scale.setScalar(T.sun.s); sunRing.scale.setScalar(T.sun.s);

    cloudMat.color.set(T.cloud); ghostMat.color.set(T.ghost);
    hillMats.forEach((m, i) => m.color.set(T.hills[i]));
    groundMat.color.setRGB(T.ground[0], T.ground[1], T.ground[2]);
    tintProps.forEach((m) => m.color.setRGB(T.prop[0], T.prop[1], T.prop[2]));

    hemi.color.set(T.hemi[0]); hemi.groundColor.set(T.hemi[1]); hemi.intensity = T.hemi[2];
    sun.color.set(T.dir[0]); sun.intensity = T.dir[1];
    rim.col.value.set(T.rim[0]); rim.k.value = T.rim[1];
    LIGHT.uSun.value.copy(sun.position).normalize(); LIGHT.uSunCol.value.set(T.dir[0]).multiplyScalar(T.dir[1] * 0.3);
    LIGHT.uSky.value.set(T.hemi[0]).lerp(tc.set(T.sky.mid), 0.35).multiplyScalar(T.hemi[2] * 0.38); LIGHT.uGnd.value.set(T.hemi[1]).multiplyScalar(T.hemi[2] * 0.3);
    LIGHT.uHor.value.set(T.sky.hor).lerp(tc.set(T.hemi[1]), T.prop[0] < 1 ? 0.5 : 0); LIGHT.uRim.value.set(T.rim[0]);
    motes.u.uC0.value.set(T.motes.c[0]); motes.u.uC1.value.set(T.motes.c[1]); motes.u.uC2.value.set(T.motes.c[2]); motes.u.uTw.value = T.motes.tw;
    return T;
  }
  setTheme('lila');

  const cx0 = clouds.position.x, gx0 = ghost.position.x;
  function tick(time, camera, bufH) {
    uTime.value = time;
    sky.u.uTime.value = time;
    sky.mesh.position.copy(camera.position);
    if (arenaOn) skyG.position.set(camera.position.x, 0, camera.position.z);
    const cxx = cx0 + Math.sin(time * 0.024) * 26, gxx = gx0 + Math.sin(time * 0.024 - 0.25) * 26 + 2.2;
    clouds.position.x = cxx; ghost.position.x = gxx;
    if (arenaOn) for (const [a, b] of cloudCl) { a.position.x = gxx; b.position.x = cxx; }
    const mu = motes.u;
    mu.uTime.value = time;
    mu.uCam.value.copy(camera.position);
    mu.uProjY.value = camera.projectionMatrix.elements[5];
    mu.uH.value = bufH;
  }

  return { toon, rim, setTheme, setArena, tick, get theme() { return curTheme; } };
}
