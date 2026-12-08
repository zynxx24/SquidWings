import * as THREE from 'three';
import { doorColor } from './houses.js';
import { Geo, LAY, surfaceMaterial } from './surface.js';

// Daun pintu: satu gambar untuk semua pintu. Keadaannya (terbuka, tertutup) milik arena.js; di sini hanya ayunannya.
const H = 2.42, TH = 0.055, SWING = 1.62, RATE = 9; // tinggi, tebal, bukaan penuh (rad), kecepatan ayun

// daun selebar 1 dari engsel (x = 0); lebarnya diatur lewat skala
function leaf() {
  const G = new Geo(), W = [255, 255, 255], D = [205, 205, 205], M = [70, 70, 84];
  const box = (x0, x1, y0, y1, z0, z1, c, lay) => {
    G.lay = lay;
    for (const [n, q] of [[[0, 0, 1], [[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]], [[0, 0, -1], [[x1, y0, z0], [x0, y0, z0], [x0, y1, z0], [x1, y1, z0]]], [[1, 0, 0], [[x1, y0, z1], [x1, y0, z0], [x1, y1, z0], [x1, y1, z1]]],
      [[-1, 0, 0], [[x0, y0, z0], [x0, y0, z1], [x0, y1, z1], [x0, y1, z0]]], [[0, 1, 0], [[x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [x0, y1, z0]]]]) G.quad(...q.map((p) => G.v(...p, ...n, c, p[1] < 0.2 ? 0.72 : 0.95, 0.8)));
  };
  const t = TH / 2;
  box(0.01, 0.99, 0.02, H, -t, t, W, LAY.wood);
  for (const s of [-1, 1]) {
    const z = (a, b) => [Math.min(s * a, s * b), Math.max(s * a, s * b)];
    for (const [y0, y1] of [[0.22, 0.98], [1.2, 2.2]]) for (const [x0, x1] of [[0.12, 0.46], [0.54, 0.88]]) box(x0, x1, y0, y1, ...z(t - 0.01, t + 0.018), D, LAY.wood);
    box(0.9, 0.96, 0.98, 1.16, ...z(t, t + 0.015), M, LAY.none); box(0.84, 0.95, 1.05, 1.085, ...z(t + 0.015, t + 0.055), M, LAY.none);
  }
  return G.geometry();
}

export class DoorView {
  constructor(arena, parent, mobile) {
    this.doors = arena.doors; this.moving = new Set(); this.ang = new Float32Array(arena.doors.length);
    this.mesh = new THREE.InstancedMesh(leaf(), surfaceMaterial(mobile), Math.max(1, arena.doors.length));
    this.mesh.count = arena.doors.length; this.mesh.frustumCulled = false;
    this.mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this._m = new THREE.Matrix4(); this._s = new THREE.Vector3(); this._p = new THREE.Vector3(); this._q = new THREE.Quaternion(); this._up = new THREE.Vector3(0, 1, 0);
    const c = new THREE.Color();
    arena.doors.forEach((q, i) => this.mesh.setColorAt(i, c.setHex(doorColor(arena.buildings[q.b]))));
    parent.add(this.mesh);
    this.reset();
  }
  // engsel di ujung kiri lubang (sumbu dinding -wd/2); tertutup = daun sejajar dinding
  place(q) {
    const a = this.ang[q.id], s = q.nz ? -q.nz : q.nx;
    this._p.set(q.nx ? q.x : q.x - q.wd / 2, 0.01, q.nx ? q.z - q.wd / 2 : q.z);
    this._q.setFromAxisAngle(this._up, (q.nx ? -Math.PI / 2 : 0) + a * s);
    this.mesh.setMatrixAt(q.id, this._m.compose(this._p, this._q, this._s.set(q.wd, 1, 1)));
    this.mesh.instanceMatrix.needsUpdate = true;
  }
  moved(q) { this.moving.add(q); }
  reset() { this.moving.clear(); for (const q of this.doors) { this.ang[q.id] = q.open * SWING; this.place(q); } }
  update(dt) {
    for (const q of this.moving) {
      const to = q.open * SWING, d = to - this.ang[q.id];
      if (Math.abs(d) < 0.004) { this.ang[q.id] = to; this.moving.delete(q); } else this.ang[q.id] += d * (1 - Math.exp(-dt * RATE));
      this.place(q);
    }
  }
}
