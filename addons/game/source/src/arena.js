// Peta battle: data murni (tanpa THREE) supaya bisa diuji di Node.
// Semua padat adalah kotak AABB (dinding, atap, peti, batang pohon, batu).

// Ukuran peta per mode: battle royale luas, tarung kill padat. Bawaan (150) dipakai simulasi lama di tests/.
export const ARENA_R = 150;
export const MAP = { br: 420, dm: 82 };
const CELL = 8, GC = 16;
const H = 3.2, T = 0.35;

export function mkRng(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Server online (Go) membangun peta yang sama dari seed yang sama. Math.sin/cos/hypot boleh berbeda di digit terakhir
// antar mesin, jadi penempatan memakai deret dan akar sendiri: hanya + - * / dan sqrt yang dijamin sama persis (IEEE 754).
export function dsin(x) {
  x -= Math.floor(x / 6.283185307179586 + 0.5) * 6.283185307179586;
  if (x > 1.5707963267948966) x = 3.141592653589793 - x; else if (x < -1.5707963267948966) x = -3.141592653589793 - x;
  const q = x * x;
  let r = -1 / 39916800;
  r = r * q + 1 / 362880; r = r * q - 1 / 5040; r = r * q + 1 / 120; r = r * q - 1 / 6; r = r * q + 1;
  return r * x;
}
export const dcos = (x) => dsin(x + 1.5707963267948966);
export const dlen = (x, z) => Math.sqrt(x * x + z * z);

const C = { paper: 0xd6e1ff, cream: 0xf4f7ff, ink: 0x1e212b, blue: 0x2d3fe0, orange: 0xff5a2a, pink: 0xff8fb8, yellow: 0xffd23f, teal: 0x16a596 };
const WALLS = [0xf4f7ff, 0xd6e1ff, 0xf7c9bf, 0xc9d1ff, 0xf4f7ff];
const ROOFS = [C.orange, C.ink, C.blue, C.teal, 0xe8481f];

export function createArena(seed = 7, opt = {}) {
  const ARENA_R = opt.R || 150, kind = opt.kind || 'br';
  const HALF = ARENA_R + 18, GN = Math.ceil((HALF * 2) / CELL), GGN = Math.ceil((HALF * 2) / GC);
  const area = ARENA_R > 200 ? (ARENA_R / 150) ** 2 * 0.6 : 1; // isi peta besar mengikuti luas; peta 150 m tetap seperti semula
  const R = mkRng(seed);
  const solids = [], groups = [], vis = [], buildings = [], trees = [], rects = [], loot = [];
  const cells = Array.from({ length: GN * GN }, () => []);
  const gcells = Array.from({ length: GGN * GGN }, () => []); // grid kasar berisi indeks grup, untuk sinar

  const rr = (a, b) => a + (b - a) * R();
  const pick = (arr) => arr[(R() * arr.length) | 0];

  function addSolid(x0, x1, y0, y1, z0, z1, col, g, kind) {
    const i = solids.length;
    solids.push({ x0, x1, y0, y1, z0, z1, col, g, kind });
    const gr = groups[g];
    gr.idx.push(i);
    if (x0 < gr.x0) gr.x0 = x0; if (x1 > gr.x1) gr.x1 = x1;
    if (z0 < gr.z0) gr.z0 = z0; if (z1 > gr.z1) gr.z1 = z1;
    if (y1 > gr.y1) gr.y1 = y1;
    // daftarkan ke sel grid (dengan margin untuk radius pemain)
    const m = 0.7;
    const gx0 = Math.floor((x0 - m + HALF) / CELL), gx1 = Math.floor((x1 + m + HALF) / CELL);
    const gz0 = Math.floor((z0 - m + HALF) / CELL), gz1 = Math.floor((z1 + m + HALF) / CELL);
    for (let gz = Math.max(0, gz0); gz <= Math.min(GN - 1, gz1); gz++) for (let gx = Math.max(0, gx0); gx <= Math.min(GN - 1, gx1); gx++) cells[gz * GN + gx].push(i);
    return i;
  }
  const newGroup = () => { groups.push({ x0: 1e9, x1: -1e9, z0: 1e9, z1: -1e9, y1: 0, idx: [] }); return groups.length - 1; };
  const box = (g, cx, cz, w, d, h, col, y0 = 0, kind = 'box') => addSolid(cx - w / 2, cx + w / 2, y0, y0 + h, cz - d / 2, cz + d / 2, col, g, kind);

  function free(cx, cz, w, d, margin) {
    for (const r of rects) if (cx + w / 2 + margin > r.x0 && cx - w / 2 - margin < r.x1 && cz + d / 2 + margin > r.z0 && cz - d / 2 - margin < r.z1) return false;
    return true;
  }

  // ---------------------------------------------------------------- bangunan
  function building(cx, cz, w, d) {
    const g = newGroup();
    const wallCol = pick(WALLS), roofCol = pick(ROOFS), trim = pick([C.orange, C.blue, C.ink, C.pink]);
    const doorSide = (R() * 4) | 0; // 0 N(-z) 1 S(+z) 2 W(-x) 3 E(+x)
    const b = { cx, cz, w, d, g, doorSide, door: null, roofCol, wallCol, ops: [] };
    const sides = [
      { ax: 'x', f: cz - d / 2, n: -1, L: w + T }, { ax: 'x', f: cz + d / 2, n: 1, L: w + T },
      { ax: 'z', f: cx - w / 2, n: -1, L: d - T }, { ax: 'z', f: cx + w / 2, n: 1, L: d - T },
    ];
    sides.forEach((s, si) => {
      const ops = [];
      if (si === doorSide) ops.push({ k: 'door', p: (R() - 0.5) * (s.L - 5.2), wd: 1.9, y0: 0, y1: 2.45 });
      else if (s.L >= 6) {
        const nW = s.L >= 8.5 && R() < 0.75 ? 2 : 1;
        for (let k = 0; k < nW; k++) ops.push({ k: 'win', p: nW === 1 ? (R() - 0.5) * (s.L - 4.5) : (k ? 1 : -1) * s.L * 0.24 + (R() - 0.5), wd: 1.5, y0: 1.0, y1: 2.1 });
      }
      ops.sort((a, c) => a.p - c.p);
      const piece = (a0, a1, y0, y1) => {
        if (a1 - a0 < 0.05 || y1 - y0 < 0.05) return;
        if (s.ax === 'x') addSolid(cx + a0, cx + a1, y0, y1, s.f - T / 2, s.f + T / 2, wallCol, g, 'wall');
        else addSolid(s.f - T / 2, s.f + T / 2, y0, y1, cz + a0, cz + a1, wallCol, g, 'wall');
      };
      let cur = -s.L / 2;
      ops.forEach((o) => {
        b.ops.push({ k: o.k, p: o.p, wd: o.wd, y0: o.y0, y1: o.y1, ax: s.ax, f: s.f }); // bukaan dinding, untuk kusen
        piece(cur, o.p - o.wd / 2, 0, H);
        if (o.y0 > 0) piece(o.p - o.wd / 2, o.p + o.wd / 2, 0, o.y0);
        piece(o.p - o.wd / 2, o.p + o.wd / 2, o.y1, H);
        cur = o.p + o.wd / 2;
        if (o.k === 'door') {
          const along = s.ax === 'x' ? { x: cx + o.p, z: s.f } : { x: s.f, z: cz + o.p };
          const nx = s.ax === 'x' ? 0 : s.n, nz = s.ax === 'x' ? s.n : 0;
          b.door = { x: along.x, z: along.z, ox: along.x + nx * 3.2, oz: along.z + nz * 3.2, ix: along.x - nx * 2.2, iz: along.z - nz * 2.2, nx, nz };
        }
      });
      piece(cur, s.L / 2, 0, H);
    });
    // atap + lis
    box(g, cx, cz, w + 0.7, d + 0.7, 0.3, roofCol, H, 'roof');
    vis.push({ t: 'box', x: cx, z: cz, y: H + 0.38, w: w + 0.9, d: d + 0.9, h: 0.14, col: trim });
    if (R() < 0.6) vis.push({ t: 'box', x: cx + rr(-w / 4, w / 4), z: cz + rr(-d / 4, d / 4), y: H + 0.3 + 0.55, w: 0.7, d: 0.7, h: 1.1, col: C.ink });
    // perabot di dalam (jauh dari pintu)
    const nxd = b.door.nx, nzd = b.door.nz;
    const cr = (px, pz) => { box(g, px, pz, 1.0, 1.0, 1.0, C.orange, 0, 'crate'); vis.push({ t: 'box', x: px, z: pz, y: 1.04, w: 1.06, d: 1.06, h: 0.08, col: C.ink }); };
    const far = { x: cx - nxd * (w / 2 - 1.2), z: cz - nzd * (d / 2 - 1.2) };
    cr(far.x + (nzd ? (R() < 0.5 ? -1 : 1) * (w / 2 - 1.3) : 0), far.z + (nxd ? (R() < 0.5 ? -1 : 1) * (d / 2 - 1.3) : 0));
    if (R() < 0.5) cr(cx + (R() < 0.5 ? -1 : 1) * (w / 2 - 1.2), cz + (R() < 0.5 ? -1 : 1) * (d / 2 - 1.2));
    // titik loot di dalam
    const lx = cx - nxd * (w / 2 - 2.0) * 0.55 + (nzd ? rr(-1.5, 1.5) : 0), lz = cz - nzd * (d / 2 - 2.0) * 0.55 + (nxd ? rr(-1.5, 1.5) : 0);
    b.loot = [{ x: lx, z: lz }, { x: cx + rr(-w / 3, w / 3), z: cz + rr(-d / 3, d / 3) }];
    b.in = { x: cx, z: cz };
    rects.push({ x0: cx - w / 2 - 0.5, x1: cx + w / 2 + 0.5, z0: cz - d / 2 - 0.5, z1: cz + d / 2 + 0.5 });
    // depan pintu dikosongkan: peti dan pohon yang ditaruh belakangan tidak boleh menutup jalan masuk
    rects.push({ x0: b.door.ox - 1.8, x1: b.door.ox + 1.8, z0: b.door.oz - 1.8, z1: b.door.oz + 1.8 });
    buildings.push(b);
    return b;
  }

  // ---------------------------------------------------------------- penempatan
  function town(cx, cz, n, spread) {
    let placed = 0;
    for (let tries = 0; tries < 80 && placed < n; tries++) {
      const w = rr(6.5, 11), d = rr(6, 9);
      const [ww, dd] = R() < 0.5 ? [w, d] : [d, w];
      const x = cx + rr(-spread, spread), z = cz + rr(-spread, spread);
      if (dlen(x, z) > ARENA_R - 14) continue;
      if (!free(x, z, ww, dd, 6.5)) continue;
      building(x, z, ww, dd);
      placed++;
    }
  }
  const ring = (n, r0, r1, size, spread) => {
    const a0 = R() * 6.28;
    for (let i = 0; i < n; i++) {
      const a = a0 + (i / n) * Math.PI * 2 + rr(-0.25, 0.25), rad = rr(r0, r1) * ARENA_R;
      town(dcos(a) * rad, dsin(a) * rad, size + ((R() * 3) | 0), spread);
    }
  };
  if (kind === 'dm') {
    // arena tarung: kota padat di tengah, empat kampung kecil di tepi
    town(0, 0, 14, ARENA_R * 0.42);
    ring(4, 0.62, 0.74, 3, 12);
  } else if (ARENA_R > 200) {
    // peta besar: kota utama, cincin dalam, cincin luar
    town(0, 0, 12, 36);
    ring(6, 0.3, 0.42, 6, 26);
    ring(9, 0.58, 0.78, 5, 24);
  } else {
    town(0, 0, 8, 28);
    ring(6, 0.52, 0.72, 4, 20);
  }
  const singles = kind === 'dm' ? 4 : Math.round(9 * area);
  for (let i = 0; i < singles; i++) {
    for (let t = 0; t < 30; t++) {
      const a = R() * 6.28, rad = rr(0.23, 0.87) * ARENA_R;
      const x = dcos(a) * rad, z = dsin(a) * rad;
      if (free(x, z, 6, 6, 12)) { building(x, z, rr(5, 6.5), rr(5, 6.5)); break; }
    }
  }

  // jalan: dari pusat ke tiap kota. Pohon, batu, dan tong tidak boleh tumbuh di atasnya (server memakai aturan yang sama).
  const roadDefs = [];
  buildings.forEach((b) => { if (dlen(b.cx, b.cz) > 60 && !roadDefs.some((r) => dlen(r.x - b.cx, r.z - b.cz) < 40)) roadDefs.push({ x: b.cx, z: b.cz }); });
  const roads = roadDefs.map((r) => ({ x0: 0, z0: 0, x1: r.x, z1: r.z }));
  const onRoad = (x, z) => roadDefs.some((r) => { const l2 = r.x * r.x + r.z * r.z, t = x * r.x + z * r.z, c = x * r.z - z * r.x; return t > 0 && t < l2 && c * c < 10.5 * l2; });

  // peti, batu, tong, barikade
  const propGroup = () => newGroup();
  const nProps = kind === 'dm' ? 60 : Math.round(70 * area);
  for (let i = 0; i < nProps; i++) {
    const a = R() * 6.28, rad = Math.sqrt(R()) * (ARENA_R - 10);
    const x = dcos(a) * rad, z = dsin(a) * rad;
    if (!free(x, z, 2, 2, 1.5)) continue;
    let kind = R();
    if (onRoad(x, z) && ((kind >= 0.3 && kind < 0.55) || kind >= 0.8)) kind = 0.6;
    const g = propGroup();
    if (kind < 0.3) { box(g, x, z, 1.3, 1.3, 1.3, C.orange, 0, 'crate'); if (R() < 0.5) box(g, x + 0.1, z, 1.0, 1.0, 1.0, C.yellow, 1.3, 'crate'); }
    else if (kind < 0.55) box(g, x, z, rr(1.6, 2.6), rr(1.2, 2.2), rr(1.0, 1.7), 0x9aa0c9, 0, 'rock');
    else if (kind < 0.8) { const ry = R() < 0.5; box(g, x, z, ry ? 3.4 : 0.5, ry ? 0.5 : 3.4, 1.1, C.paper, 0, 'barrier'); vis.push({ t: 'box', x, z, y: 1.16, w: ry ? 3.4 : 0.56, d: ry ? 0.56 : 3.4, h: 0.1, col: C.orange }); }
    else { box(g, x, z, 1.8, 1.8, 2.6, C.blue, 0, 'tank'); vis.push({ t: 'box', x, z, y: 2.7, w: 2.0, d: 2.0, h: 0.2, col: C.ink }); }
    rects.push({ x0: x - 1.5, x1: x + 1.5, z0: z - 1.5, z1: z + 1.5 });
  }

  // pohon: batang jadi padat, tajuk hanya visual
  const centers = [];
  const nGroves = kind === 'dm' ? 5 : Math.round(10 * area), nTrees = kind === 'dm' ? 120 : Math.round(200 * area);
  for (let i = 0; i < nGroves; i++) { const a = R() * 6.28, rad = rr(0.1, 0.9) * ARENA_R; centers.push({ x: dcos(a) * rad, z: dsin(a) * rad }); }
  for (let i = 0; i < nTrees; i++) {
    const c = pick(centers);
    const x = c.x + (R() + R() + R() - 1.5) * 26, z = c.z + (R() + R() + R() - 1.5) * 26;
    if (dlen(x, z) > ARENA_R - 4) continue;
    if (!free(x, z, 1, 1, 3.2) || onRoad(x, z)) continue;
    if (trees.some((t) => dlen(t.x - x, t.z - z) < 3.4)) continue;
    const h = rr(3.4, 6.2);
    const g = newGroup();
    box(g, x, z, 0.5, 0.5, h * 0.4, C.ink, 0, 'trunk');
    trees.push({ x, z, h, col: pick([C.teal, 0x0f7f75, C.blue, 0x2a3aa8, 0x1f9a8c]) });
  }

  // ---------------------------------------------------------------- tabrakan
  function push(p, r, y0 = 0.25, y1 = 1.7) {
    for (let it = 0; it < 2; it++) {
      const gx = Math.floor((p.x + HALF) / CELL), gz = Math.floor((p.z + HALF) / CELL);
      if (gx < 0 || gz < 0 || gx >= GN || gz >= GN) return;
      const list = cells[gz * GN + gx];
      for (let k = 0; k < list.length; k++) {
        const s = solids[list[k]];
        if (s.y0 > y1 || s.y1 < y0) continue;
        const nx = p.x < s.x0 ? s.x0 : p.x > s.x1 ? s.x1 : p.x;
        const nz = p.z < s.z0 ? s.z0 : p.z > s.z1 ? s.z1 : p.z;
        const dx = p.x - nx, dz = p.z - nz, d2 = dx * dx + dz * dz;
        if (d2 >= r * r) continue;
        if (d2 > 1e-8) { const d = Math.sqrt(d2); p.x = nx + (dx / d) * r; p.z = nz + (dz / d) * r; }
        else {
          const l = p.x - s.x0, rg = s.x1 - p.x, t = p.z - s.z0, b = s.z1 - p.z, m = Math.min(l, rg, t, b);
          if (m === l) p.x = s.x0 - r; else if (m === rg) p.x = s.x1 + r; else if (m === t) p.z = s.z0 - r; else p.z = s.z1 + r;
        }
      }
    }
  }
  const tmp = { x: 0, z: 0 };
  // apakah lingkaran di (x,z) bertabrakan dengan sesuatu?
  function blockedAt(x, z, r, y0 = 0.25, y1 = 1.7) {
    tmp.x = x; tmp.z = z;
    const gx = Math.floor((x + HALF) / CELL), gz = Math.floor((z + HALF) / CELL);
    if (gx < 0 || gz < 0 || gx >= GN || gz >= GN) return true;
    const list = cells[gz * GN + gx];
    for (let k = 0; k < list.length; k++) {
      const s = solids[list[k]];
      if (s.y0 > y1 || s.y1 < y0) continue;
      const nx = x < s.x0 ? s.x0 : x > s.x1 ? s.x1 : x, nz = z < s.z0 ? s.z0 : z > s.z1 ? s.z1 : z;
      const dx = x - nx, dz = z - nz;
      if (dx * dx + dz * dz < r * r) return true;
    }
    return false;
  }

  // tinggi pijakan di bawah lingkaran: puncak benda tertinggi yang tidak lebih dari y (kaki + tinggi langkah)
  function floorAt(x, z, r, y) {
    const gx = Math.floor((x + HALF) / CELL), gz = Math.floor((z + HALF) / CELL);
    if (gx < 0 || gz < 0 || gx >= GN || gz >= GN) return 0;
    let f = 0;
    for (const i of cells[gz * GN + gx]) {
      const s = solids[i];
      if (s.y1 <= y && s.y1 > f && s.kind !== 'trunk' && x > s.x0 - r && x < s.x1 + r && z > s.z0 - r && z < s.z1 + r) f = s.y1;
    }
    return f;
  }
  // sisi bawah benda terendah di atas ketinggian y (atap, kusen pintu)
  function ceilAt(x, z, r, y) {
    const gx = Math.floor((x + HALF) / CELL), gz = Math.floor((z + HALF) / CELL);
    if (gx < 0 || gz < 0 || gx >= GN || gz >= GN) return 1e9;
    let c = 1e9;
    for (const i of cells[gz * GN + gx]) {
      const s = solids[i];
      if (s.y0 >= y && s.y0 < c && x > s.x0 - r && x < s.x1 + r && z > s.z0 - r && z < s.z1 + r) c = s.y0;
    }
    return c;
  }

  // grid kasar grup: setiap grup terdaftar di semua sel yang disentuh kotak batasnya
  let maxY = 0;
  groups.forEach((g, gi) => {
    if (g.y1 > maxY) maxY = g.y1;
    const x0 = Math.max(0, Math.floor((g.x0 + HALF) / GC)), x1 = Math.min(GGN - 1, Math.floor((g.x1 + HALF) / GC));
    const z0 = Math.max(0, Math.floor((g.z0 + HALF) / GC)), z1 = Math.min(GGN - 1, Math.floor((g.z1 + HALF) / GC));
    for (let z = z0; z <= z1; z++) for (let x = x0; x <= x1; x++) gcells[z * GGN + x].push(gi);
  });
  const gstamp = new Uint32Array(groups.length);
  let stamp = 0;

  // sinar vs AABB (slab), hanya grup di sel yang dilewati sinar (DDA). Mengembalikan jarak terdekat atau Infinity.
  let lastHit = null;
  function ray(ox, oy, oz, dx, dy, dz, maxT = 400) {
    let t0 = 0, t1 = maxT;
    const ix = dx !== 0 ? 1 / dx : 1e30, iy = dy !== 0 ? 1 / dy : 1e30, iz = dz !== 0 ? 1 / dz : 1e30;
    // potong ke kotak grid dan rentang tinggi isi peta
    if (dx !== 0) { const a = (-HALF - ox) * ix, c = (HALF - ox) * ix; t0 = Math.max(t0, Math.min(a, c)); t1 = Math.min(t1, Math.max(a, c)); } else if (ox < -HALF || ox > HALF) return Infinity;
    if (dz !== 0) { const a = (-HALF - oz) * iz, c = (HALF - oz) * iz; t0 = Math.max(t0, Math.min(a, c)); t1 = Math.min(t1, Math.max(a, c)); } else if (oz < -HALF || oz > HALF) return Infinity;
    if (dy !== 0) { const a = (0 - oy) * iy, c = (maxY - oy) * iy; t0 = Math.max(t0, Math.min(a, c)); t1 = Math.min(t1, Math.max(a, c)); } else if (oy < 0 || oy > maxY) return Infinity;
    if (t0 > t1) return Infinity;
    if (++stamp === 0xffffffff) { gstamp.fill(0); stamp = 1; }
    let cx = Math.floor((ox + dx * t0 + HALF) / GC), cz = Math.floor((oz + dz * t0 + HALF) / GC);
    cx = cx < 0 ? 0 : cx >= GGN ? GGN - 1 : cx; cz = cz < 0 ? 0 : cz >= GGN ? GGN - 1 : cz;
    const sx = dx > 0 ? 1 : -1, sz = dz > 0 ? 1 : -1;
    let tmx = dx !== 0 ? ((cx + (dx > 0 ? 1 : 0)) * GC - HALF - ox) * ix : Infinity;
    let tmz = dz !== 0 ? ((cz + (dz > 0 ? 1 : 0)) * GC - HALF - oz) * iz : Infinity;
    const tdx = dx !== 0 ? GC * Math.abs(ix) : Infinity, tdz = dz !== 0 ? GC * Math.abs(iz) : Infinity;
    let best = Infinity;
    for (;;) {
      const list = gcells[cz * GGN + cx];
      for (let li = 0; li < list.length; li++) {
        const gi = list[li];
        if (gstamp[gi] === stamp) continue;
        gstamp[gi] = stamp;
        const g = groups[gi];
        let a = (g.x0 - ox) * ix, c = (g.x1 - ox) * ix;
        let tmin = Math.min(a, c), tmax = Math.max(a, c);
        a = (0 - oy) * iy; c = (g.y1 - oy) * iy;
        tmin = Math.max(tmin, Math.min(a, c)); tmax = Math.min(tmax, Math.max(a, c));
        a = (g.z0 - oz) * iz; c = (g.z1 - oz) * iz;
        tmin = Math.max(tmin, Math.min(a, c)); tmax = Math.min(tmax, Math.max(a, c));
        if (tmax < Math.max(tmin, 0) || tmin > best || tmin > maxT) continue;
        for (let k = 0; k < g.idx.length; k++) {
          const s = solids[g.idx[k]];
          let lo = (s.x0 - ox) * ix, hi = (s.x1 - ox) * ix;
          if (lo > hi) { const q = lo; lo = hi; hi = q; }
          a = (s.y0 - oy) * iy; c = (s.y1 - oy) * iy;
          lo = Math.max(lo, Math.min(a, c)); hi = Math.min(hi, Math.max(a, c));
          a = (s.z0 - oz) * iz; c = (s.z1 - oz) * iz;
          lo = Math.max(lo, Math.min(a, c)); hi = Math.min(hi, Math.max(a, c));
          if (hi >= Math.max(lo, 0) && lo < best && lo <= maxT) { best = Math.max(lo, 0); lastHit = s; }
        }
      }
      const tNext = Math.min(tmx, tmz);
      if (best <= tNext || tNext > t1) break;
      if (tmx < tmz) { cx += sx; tmx += tdx; if (cx < 0 || cx >= GGN) break; } else { cz += sz; tmz += tdz; if (cz < 0 || cz >= GGN) break; }
    }
    return best;
  }
  // grup yang kotaknya berada dalam radius r dari (x,z): untuk mencari perlindungan tanpa memeriksa seluruh peta
  function groupsNear(x, z, r, out) {
    out.length = 0;
    if (++stamp === 0xffffffff) { gstamp.fill(0); stamp = 1; }
    const x0 = Math.max(0, Math.floor((x - r + HALF) / GC)), x1 = Math.min(GGN - 1, Math.floor((x + r + HALF) / GC));
    const z0 = Math.max(0, Math.floor((z - r + HALF) / GC)), z1 = Math.min(GGN - 1, Math.floor((z + r + HALF) / GC));
    for (let gz = z0; gz <= z1; gz++) for (let gx = x0; gx <= x1; gx++) {
      for (const gi of gcells[gz * GGN + gx]) { if (gstamp[gi] !== stamp) { gstamp[gi] = stamp; out.push(groups[gi]); } }
    }
    return out;
  }
  function los(ax, ay, az, bx, by, bz) {
    const dx = bx - ax, dy = by - ay, dz = bz - az, len = Math.hypot(dx, dy, dz);
    if (len < 0.01) return true;
    return ray(ax, ay, az, dx / len, dy / len, dz / len, len) >= len - 0.08;
  }

  // titik acak yang bebas (untuk spawn bot, tujuan jelajah)
  function openPoint(rad = ARENA_R * 0.9, margin = 1.2) {
    for (let i = 0; i < 60; i++) {
      const a = R() * 6.28, r = Math.sqrt(R()) * rad;
      const x = dcos(a) * r, z = dsin(a) * r;
      if (!blockedAt(x, z, margin, 0, 3.4)) return { x, z };
    }
    return { x: 0, z: 0 };
  }

  // titik loot di seluruh peta
  buildings.forEach((b, bi) => { b.loot.forEach((p) => loot.push({ x: p.x, z: p.z, b: bi })); });
  const nOpen = kind === 'dm' ? 30 : Math.round(40 * area);
  for (let i = 0; i < nOpen; i++) { const p = openPoint(ARENA_R * 0.92, 1.0); loot.push({ x: p.x, z: p.z, b: -1 }); }

  return {
    R: ARENA_R, kind, solids, groups, vis, buildings, trees, roads, loot, cells, push, blockedAt, floorAt, ceilAt, ray, los, openPoint, groupsNear,
    get lastHit() { return lastHit; }, rand: R,
  };
}
