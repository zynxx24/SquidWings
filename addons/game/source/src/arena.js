// Peta battle: data murni (tanpa THREE) supaya bisa diuji di Node.
// Semua padat adalah kotak AABB (dinding, atap, peti, batang pohon, batu).

// Ukuran peta per mode: battle royale luas, tarung kill padat. Bawaan (150) dipakai simulasi lama di tests/.
export const ARENA_R = 150;
export const MAP = { br: 420, dm: 82 };
const CELL = 8, GC = 16;
export const T = 0.35; // tebal dinding
// Bangunan berlantai: tinggi lantai, tebal pelat, tangga (lebar, pijakan, tanjakan, jumlah undakan). Tanjakan di bawah STEP
// pemain, jadi naik tangga cukup berjalan.
export const FH = 3.2;
export const SLAB = 0.2, SW = 1.3, RUN = 0.42, RISE = 0.32, NS = 9, SL = NS * RUN, RAIL = 0.95, DOOR_H = 2.45;
const LANE = 1; // celah tersempit di antara perabot
export const GABLE_N = 5, GABLE_RISE = 0.35, EAVE = 0.45;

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

const DOOR_IDLE = 3, DOOR_WAIT = 0.5; // pintu menutup setelah kosong 3 detik; jeda antar perubahan supaya tidak bolak-balik
const C = { paper: 0xd6e1ff, cream: 0xf4f7ff, ink: 0x1e212b, blue: 0x2d3fe0, orange: 0xff5a2a, pink: 0xff8fb8, yellow: 0xffd23f, teal: 0x16a596 };
export const N_STYLES = 7; // gaya dinding, dipakai scenery.js
const ROOFS = [0xb5573c, 0x8f4236, 0x4a5670, 0x7a5a48, 0x4f7f78], FLAT_ROOF = 0x9aa1b3;
// perabot: panjang di sepanjang dinding, dalam, tinggi
const FURN = [['crate', 1, 1, 1], ['table', 1.5, 0.85, 0.78], ['shelf', 1.3, 0.45, 1.9], ['sofa', 1.9, 0.85, 0.75], ['bed', 2, 1.2, 0.55]];

export function createArena(seed = 7, opt = {}) {
  const ARENA_R = opt.R || 150, kind = opt.kind || 'br';
  const HALF = ARENA_R + 18, GN = Math.ceil((HALF * 2) / CELL), GGN = Math.ceil((HALF * 2) / GC);
  const area = ARENA_R > 200 ? (ARENA_R / 150) ** 2 * 0.6 : 1; // isi peta besar mengikuti luas; peta 150 m tetap seperti semula
  const R = mkRng(seed);
  const solids = [], groups = [], buildings = [], trees = [], rects = [], loot = [], doors = [];
  const cells = Array.from({ length: GN * GN }, () => []);
  const gcells = Array.from({ length: GGN * GGN }, () => []); // grid kasar berisi indeks grup, untuk sinar
  const bcells = Array.from({ length: GN * GN }, () => []), dcells = Array.from({ length: GN * GN }, () => []); // bangunan dan pintu per sel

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
    if (y0 < gr.y0) gr.y0 = y0;
    register(cells, x0, x1, z0, z1, 0.7, i); // margin untuk radius pemain
    return i;
  }
  function register(grid, x0, x1, z0, z1, m, i) {
    const gx0 = Math.floor((x0 - m + HALF) / CELL), gx1 = Math.floor((x1 + m + HALF) / CELL);
    const gz0 = Math.floor((z0 - m + HALF) / CELL), gz1 = Math.floor((z1 + m + HALF) / CELL);
    for (let gz = Math.max(0, gz0); gz <= Math.min(GN - 1, gz1); gz++) for (let gx = Math.max(0, gx0); gx <= Math.min(GN - 1, gx1); gx++) grid[gz * GN + gx].push(i);
  }
  const newGroup = () => { groups.push({ x0: 1e9, x1: -1e9, z0: 1e9, z1: -1e9, y0: 1e9, y1: 0, idx: [], doors: [] }); return groups.length - 1; };
  const box = (g, cx, cz, w, d, h, col, y0 = 0, kind = 'box') => addSolid(cx - w / 2, cx + w / 2, y0, y0 + h, cz - d / 2, cz + d / 2, col, g, kind);

  function free(cx, cz, w, d, margin) {
    for (const r of rects) if (cx + w / 2 + margin > r.x0 && cx - w / 2 - margin < r.x1 && cz + d / 2 + margin > r.z0 && cz - d / 2 - margin < r.z1) return false;
    return true;
  }

  // ---------------------------------------------------------------- bangunan
  // Sumbu u = sisi panjang, v = sisi pendek, dari pusat bangunan. Tangga menempel di dinding sisi panjang dan berganti sisi
  // serta arah tiap lantai; lajur tengah (v = 0) selalu kosong, dan itu jalur bot (b.at, stairPath).
  // nf: jumlah lantai; flat: atap datar berpagar yang bisa dinaiki (gedung), selain itu atap pelana.
  // arena.go mengambil angka acak dalam urutan yang sama persis.
  function building(cx, cz, w, d, nf, flat) {
    const g = newGroup(), ux = w >= d, L = ux ? w : d, D = ux ? d : w, IU = L / 2 - T / 2, IV = D / 2 - T / 2, top = nf * FH, nS = flat ? nf : nf - 1;
    const style = (R() * N_STYLES) | 0, roofCol = flat ? FLAT_ROOF : ROOFS[(R() * ROOFS.length) | 0], trim = (R() * 4) | 0;
    // 0 N(-z) 1 S(+z) 2 W(-x) 3 E(+x); gedung selalu berpintu di kedua sisi pendek
    const doorSide = flat ? (ux ? 2 : 0) + ((R() * 2) | 0) : (R() * 4) | 0;
    const onLong = (doorSide < 2) === ux, dn = doorSide % 2 ? 1 : -1;
    const rv = R() < 0.5 ? -1 : 1, su0 = R() < 0.5 ? -1 : 1, sv0 = onLong ? -dn : rv; // tangga tidak pernah di balik pintu
    const at = (u, v) => (ux ? { x: cx + u, z: cz + v } : { x: cx + v, z: cz + u });
    const uv = (gi, u0, u1, v0, v1, y0, y1, kind, col = 0) => {
      const a = at(Math.min(u0, u1), Math.min(v0, v1)), b2 = at(Math.max(u0, u1), Math.max(v0, v1));
      return addSolid(a.x, b2.x, y0, y1, a.z, b2.z, col, gi, kind);
    };
    const b = { cx, cz, w, d, g, nf, flat, ux, IU, IV, nS, su0, sv0, style, trim, roofCol, top, doors: [], door: null, ops: [], loot: [], at };
    const wallTop = flat ? top + RAIL : top;
    const sides = [
      { ax: 'x', f: cz - d / 2, n: -1, L: w + T }, { ax: 'x', f: cz + d / 2, n: 1, L: w + T },
      { ax: 'z', f: cx - w / 2, n: -1, L: d - T }, { ax: 'z', f: cx + w / 2, n: 1, L: d - T },
    ];
    sides.forEach((s, si) => {
      const ops = [], long = (si < 2) === ux, isDoor = si === doorSide || (flat && (si ^ 1) === doorSide);
      if (isDoor) ops.push({ door: true, p: long ? (R() - 0.5) * (s.L - 5.2) : (R() - 0.5) * 2 * Math.max(0, IV - SW - 0.95), wd: flat ? 1.9 : 1.5 });
      else if (s.L >= 6) {
        const nW = s.L >= 11.5 ? 3 : s.L >= 8.5 && R() < 0.75 ? 2 : 1;
        for (let k = 0; k < nW; k++) ops.push({ door: false, p: nW === 1 ? (R() - 0.5) * (s.L - 4.5) : nW === 2 ? (k ? 1 : -1) * s.L * 0.24 + (R() - 0.5) : (k - 1) * s.L * 0.3 + (R() - 0.5) * 0.8, wd: 1.5 });
      }
      const piece = (a0, a1, y0, y1) => {
        if (a1 - a0 < 0.05 || y1 - y0 < 0.05) return;
        if (s.ax === 'x') addSolid(cx + a0, cx + a1, y0, y1, s.f - T / 2, s.f + T / 2, 0, g, 'wall');
        else addSolid(s.f - T / 2, s.f + T / 2, y0, y1, cz + a0, cz + a1, 0, g, 'wall');
      };
      // bukaan tiap lantai segaris, jadi dinding di antaranya satu kolom setinggi bangunan
      let cur = -s.L / 2;
      for (const o of ops) {
        const a0 = o.p - o.wd / 2, a1 = o.p + o.wd / 2;
        piece(cur, a0, 0, wallTop);
        let y = 0;
        for (let f = 0; f < nf; f++) {
          const dr = o.door && f === 0, y0 = f * FH + (dr ? 0 : 1), y1 = f * FH + (dr ? DOOR_H : 2.1);
          piece(a0, a1, y, y0);
          b.ops.push({ k: dr ? 'door' : 'win', p: o.p, wd: o.wd, y0, y1, ax: s.ax, f: s.f, n: s.n }); // untuk kusen
          y = y1;
        }
        piece(a0, a1, y, wallTop);
        cur = a1;
        if (o.door) addDoor(b, s, o);
      }
      piece(cur, s.L / 2, 0, wallTop);
    });
    b.door = b.doors[0];
    // tangga, pelat lantai berlubang di atas tangga, dan pagarnya
    const stair = (k) => ({ sv: k % 2 ? -sv0 : sv0, su: k % 2 ? -su0 : su0 });
    for (let k = 0; k < nf; k++) {
      const gi = newGroup(), y = (k + 1) * FH;
      if (k >= nS) { uv(gi, -IU, IU, -IV, IV, y - SLAB, y, 'floor'); continue; }
      const { sv, su } = stair(k), e = sv * (IV - SW), h = SL / 2;
      for (let i = 0; i < NS; i++) uv(gi, su * (i * RUN - h), su * ((i + 1) * RUN - h), e, sv * IV, k * FH, k * FH + (i + 1) * RISE, 'stair');
      uv(gi, -IU, IU, e, -sv * IV, y - SLAB, y, 'floor');
      uv(gi, -IU, -h, e, sv * IV, y - SLAB, y, 'floor');
      uv(gi, h, IU, e, sv * IV, y - SLAB, y, 'floor');
      uv(gi, -h, h, e - sv * 0.08, e, y, y + RAIL, 'rail');
      uv(gi, su * (-h - 0.08), su * -h, e, sv * IV, y, y + RAIL, 'rail');
    }
    // atap
    if (flat) {
      const { sv, su } = stair(nS - 1); // toren air di pojok yang jauh dari tangga
      uv(newGroup(), -su * (IU - 0.35), -su * (IU - 1.35), -sv * (IV - 0.35), -sv * (IV - 1.35), top, top + 1.5, 'toren');
    } else {
      const gi = newGroup(), hv = D / 2 + EAVE;
      for (let i = 0; i < GABLE_N; i++) uv(gi, -L / 2 - EAVE, L / 2 + EAVE, -hv * (1 - i / GABLE_N), hv * (1 - i / GABLE_N), top + i * GABLE_RISE, top + (i + 1) * GABLE_RISE, 'gable', roofCol);
    }
    // perabot di sepanjang dinding panjang, tidak di lajur tengah, tangga, lubang, atau depan pintu
    for (let f = 0; f < nf; f++) {
      const gi = newGroup(), y = f * FH, put = [];
      for (let k = 0; k < (L > 9.5 ? 4 : 3); k++) {
        const [kind, du, dv, h] = FURN[(R() * FURN.length) | 0], sg = R() < 0.5 ? -1 : 1, side = IU - du / 2 - 0.05;
        // celah ke dinding samping dan ke perabot lain: nol atau cukup untuk badan, supaya tidak ada yang terjepit
        let u = (R() - 0.5) * 2 * side;
        if (side - Math.abs(u) < LANE) u = u < 0 ? -side : side;
        if (IV - dv - 0.05 < 0.85) continue;
        const near = (q, half, m) => Math.abs(u - q) < half + du / 2 + m;
        if (f === 0 && onLong && sg === dn && near(b.doors[0].p, 0, 1.4)) continue;
        if (f < nS && stair(f).sv === sg && near(0, SL / 2, 0.9)) continue;
        if (f > 0 && stair(f - 1).sv === sg && near(0, SL / 2, 0.9)) continue;
        if (put.some((q) => q.sg === sg && near(q.u, q.du / 2, LANE))) continue;
        put.push({ sg, u, du });
        uv(gi, u - du / 2, u + du / 2, sg * (IV - 0.05), sg * (IV - 0.05 - dv), y, y + h, kind, 0xc98a4b);
      }
    }
    // titik barang di lajur tengah: satu per lantai, ditambah satu titik senjata per bangunan
    const spot = (f, gun) => { const u = (R() - 0.5) * 2 * (IU - 1), v = (R() - 0.5) * 0.8, q = at(u, v); b.loot.push({ x: q.x, y: f * FH, z: q.z, f, gun }); };
    spot((R() * nf) | 0, true);
    for (let f = 0; f < (flat ? nf + 1 : nf); f++) spot(f, false);
    rects.push({ x0: cx - w / 2 - 0.5, x1: cx + w / 2 + 0.5, z0: cz - d / 2 - 0.5, z1: cz + d / 2 + 0.5 });
    // depan pintu dikosongkan: peti dan pohon yang ditaruh belakangan tidak boleh menutup jalan masuk
    for (const q of b.doors) rects.push({ x0: q.ox - 1.8, x1: q.ox + 1.8, z0: q.oz - 1.8, z1: q.oz + 1.8 });
    register(bcells, cx - w / 2, cx + w / 2, cz - d / 2, cz + d / 2, 0, buildings.length);
    buildings.push(b);
    return b;
  }
  // Pintu ada di luar daftar benda padat karena bisa terbuka. open: 0 tertutup, 1 / -1 daun mengayun ke luar / ke dalam.
  function addDoor(b, s, o) {
    const x = s.ax === 'x' ? b.cx + o.p : s.f, z = s.ax === 'x' ? s.f : b.cz + o.p, nx = s.ax === 'x' ? 0 : s.n, nz = s.ax === 'x' ? s.n : 0;
    const hx = nx ? 0.05 : o.wd / 2, hz = nx ? o.wd / 2 : 0.05;
    const q = { id: doors.length, b: buildings.length, x, z, nx, nz, p: o.p, wd: o.wd, ox: x + nx * 3.2, oz: z + nz * 3.2, ix: x - nx * 2.2, iz: z - nz * 2.2,
      open: 0, idle: 0, at: -9, s: { x0: x - hx, x1: x + hx, y0: 0, y1: DOOR_H, z0: z - hz, z1: z + hz, kind: 'door' } };
    register(dcells, q.s.x0, q.s.x1, q.s.z0, q.s.z1, 2.2, q.id);
    groups[b.g].doors.push(q.id); doors.push(q); b.doors.push(q);
  }

  // ---------------------------------------------------------------- penempatan
  // tall: peluang gedung; sisanya rumah 1 sampai 3 lantai
  function town(cx, cz, n, spread, tall) {
    let placed = 0;
    for (let tries = 0; tries < 140 && placed < n; tries++) {
      const t = R(), flat = t < tall, k = R(), nf = flat ? 3 + ((k * 3) | 0) : k < 0.36 ? 1 : k < 0.76 ? 2 : 3;
      const w = flat ? rr(10.5, 14) : rr(7, 11), d = flat ? rr(8.5, 11) : rr(6.4, 9);
      const [ww, dd] = R() < 0.5 ? [w, d] : [d, w];
      const x = cx + rr(-spread, spread), z = cz + rr(-spread, spread);
      if (dlen(x, z) > ARENA_R - 14) continue;
      if (!free(x, z, ww, dd, 5.5)) continue;
      building(x, z, ww, dd, nf, flat);
      placed++;
    }
  }
  const ring = (n, r0, r1, size, spread, tall) => {
    const a0 = R() * 6.28;
    for (let i = 0; i < n; i++) {
      const a = a0 + (i / n) * Math.PI * 2 + rr(-0.25, 0.25), rad = rr(r0, r1) * ARENA_R;
      town(dcos(a) * rad, dsin(a) * rad, size + ((R() * 3) | 0), spread, tall);
    }
  };
  if (kind === 'dm') {
    // arena tarung: kota padat di tengah, empat kampung kecil di tepi
    town(0, 0, 17, ARENA_R * 0.46, 0.25);
    ring(4, 0.62, 0.74, 4, 15, 0.1);
  } else if (ARENA_R > 200) {
    // peta besar: kota utama, cincin dalam, cincin luar
    town(0, 0, 22, 56, 0.4);
    ring(6, 0.3, 0.42, 9, 34, 0.16);
    ring(9, 0.58, 0.78, 7, 30, 0.08);
  } else {
    town(0, 0, 8, 28, 0.3);
    ring(6, 0.52, 0.72, 4, 20, 0.1);
  }
  const singles = kind === 'dm' ? 4 : Math.round(9 * area);
  for (let i = 0; i < singles; i++) {
    for (let t = 0; t < 30; t++) {
      const a = R() * 6.28, rad = rr(0.23, 0.87) * ARENA_R;
      const x = dcos(a) * rad, z = dsin(a) * rad;
      if (free(x, z, 6, 6, 12)) { building(x, z, rr(5, 6.5), rr(5, 6.5), 1, false); break; }
    }
  }

  // jalan: simpul di depan pintu, disambung ke simpul terdekat yang garisnya tidak melewati rumah.
  // Pohon, batu, dan tong tidak boleh tumbuh di atasnya (server memakai aturan yang sama).
  const nodes = [], links = [], roads = [], part = [], gap = kind === 'dm' ? 10 : 12;
  const clear = (a, c) => {
    const ex = (c.x - a.x) / 2, ez = (c.z - a.z) / 2, mx = a.x + ex, mz = a.z + ez, ax = Math.abs(ex), az = Math.abs(ez);
    return !buildings.some((b) => {
      const hx = b.w / 2 + 2.7, hz = b.d / 2 + 2.7, dx = mx - b.cx, dz = mz - b.cz;
      return Math.abs(dx) < hx + ax && Math.abs(dz) < hz + az && Math.abs(ex * dz - ez * dx) < hx * az + hz * ax;
    });
  };
  for (const b of buildings) {
    const n = { x: b.door.x + b.door.nx * 4.6, z: b.door.z + b.door.nz * 4.6 };
    if (dlen(n.x, n.z) < ARENA_R - 6 && clear(n, n) && !nodes.some((o) => dlen(o.x - n.x, o.z - n.z) < gap)) nodes.push(n);
  }
  nodes.forEach((a, i) => { part.push(i); for (let j = 0; j < i; j++) { const c = nodes[j], l = dlen(a.x - c.x, a.z - c.z); if (l < 140 && clear(a, c)) links.push({ i, j, l }); } });
  links.sort((p, q) => p.l - q.l); // yang terpendek dulu; dua simpul yang sudah tersambung tidak disambung lagi
  for (const { i, j } of links) {
    const a = nodes[i], c = nodes[j], from = part[i], to = part[j];
    if (from === to) continue;
    part.forEach((p, k) => { if (p === from) part[k] = to; });
    roads.push({ x0: a.x, z0: a.z, x1: c.x, z1: c.z });
  }
  const onRoad = (x, z) => roads.some((r) => {
    const dx = r.x1 - r.x0, dz = r.z1 - r.z0, px = x - r.x0, pz = z - r.z0, l2 = dx * dx + dz * dz, t = px * dx + pz * dz, c = px * dz - pz * dx;
    return t > 0 && t < l2 ? c * c < 10.5 * l2 : dlen(px, pz) < 3.2 || dlen(x - r.x1, z - r.z1) < 3.2;
  });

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
    else if (kind < 0.8) { const ry = R() < 0.5; box(g, x, z, ry ? 3.4 : 0.5, ry ? 0.5 : 3.4, 1.1, C.paper, 0, 'barrier'); }
    else box(g, x, z, 1.8, 1.8, 2.6, C.blue, 0, 'tank');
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
    pushOut(p, r, y0, y1);
    const gx = Math.floor((p.x + HALF) / CELL), gz = Math.floor((p.z + HALF) / CELL);
    if (gx < 0 || gz < 0 || gx >= GN || gz >= GN || y0 > DOOR_H) return;
    for (const i of dcells[gz * GN + gx]) {
      const q = doors[i];
      if (q.open) continue;
      // keluar ke sisi tempat badan itu berada, jadi pintu yang menutup tidak pernah melempar orang menembus dinding
      const a = (p.x - q.x) * q.nz + (p.z - q.z) * q.nx, n = (p.x - q.x) * q.nx + (p.z - q.z) * q.nz, m = r + 0.05;
      if (Math.abs(a) < q.wd / 2 && Math.abs(n) < m) { const k = (n < 0 ? -m : m) - n; p.x += q.nx * k; p.z += q.nz * k; }
    }
  }
  function pushOut(p, r, y0, y1) {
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
  // ---------------------------------------------------------------- pintu (server online memakai aturan yang sama: doors.go)
  const openDoors = [];
  let clock = 0;
  function setDoor(id, dir) {
    const q = doors[id];
    if (!q || q.open === dir) return false;
    if (!q.open) openDoors.push(q); else if (!dir) openDoors.splice(openDoors.indexOf(q), 1);
    q.open = dir; q.idle = 0; q.at = clock;
    return true;
  }
  // Apa yang dilakukan badan yang bergerak (vx, vz) terhadap pintu di dekatnya: null atau { id, dir }.
  // Daun tertutup terbuka menjauhi pendorongnya; daun terbuka yang didorong dari belakang menutup.
  function doorPush(x, z, vx, vz, y, r) {
    if (y > 1.6) return null;
    for (const i of doorsNear(x, z)) {
      const q = doors[i];
      if (clock - q.at < DOOR_WAIT) continue;
      const n = (x - q.x) * q.nx + (z - q.z) * q.nz, vn = vx * q.nx + vz * q.nz;
      const a = q.nx ? z - q.z : x - q.x, va = q.nx ? vz : vx;
      if (!q.open) { if (Math.abs(a) < q.wd / 2 && Math.abs(n) < r + 0.2 && n * vn < 0 && Math.abs(vn) > 0.4) return { id: i, dir: n < 0 ? 1 : -1 }; continue; }
      const back = -q.wd / 2 - a, along = n * q.open; // engsel di sisi a = -wd/2
      if (back > 0 && back < r + 0.15 && along > 0.2 && along < q.wd && va > 0.4) return { id: i, dir: 0 };
    }
    return null;
  }
  const inDoorway = (q, x, z) => Math.abs(q.nx ? z - q.z : x - q.x) < q.wd / 2 + 0.4 && Math.abs(q.nx ? x - q.x : z - q.z) < 1.5;
  // bodies: { x, y, z } yang hidup; null = online, server yang menutup. onClose(id) dipanggil untuk pintu yang menutup sendiri.
  function tickDoors(dt, bodies, onClose) {
    clock += dt;
    if (!bodies) return;
    for (let k = openDoors.length - 1; k >= 0; k--) {
      const q = openDoors[k];
      q.idle = bodies.some((p) => p.y < 2 && inDoorway(q, p.x, p.z)) ? 0 : q.idle + dt;
      if (q.idle >= DOOR_IDLE) { setDoor(q.id, 0); onClose(q.id); }
    }
  }
  function resetDoors() { for (const q of doors) { q.open = 0; q.idle = 0; q.at = -9; } openDoors.length = 0; clock = 0; }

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
        a = (g.y0 - oy) * iy; c = (g.y1 - oy) * iy;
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
        for (let k = 0; k < g.doors.length; k++) {
          const q = doors[g.doors[k]], s = q.s;
          if (q.open) continue;
          let lo = Math.min((s.x0 - ox) * ix, (s.x1 - ox) * ix), hi = Math.max((s.x0 - ox) * ix, (s.x1 - ox) * ix);
          lo = Math.max(lo, Math.min((s.y0 - oy) * iy, (s.y1 - oy) * iy)); hi = Math.min(hi, Math.max((s.y0 - oy) * iy, (s.y1 - oy) * iy));
          lo = Math.max(lo, Math.min((s.z0 - oz) * iz, (s.z1 - oz) * iz)); hi = Math.min(hi, Math.max((s.z0 - oz) * iz, (s.z1 - oz) * iz));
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
  buildings.forEach((b, bi) => { b.loot.forEach((p) => loot.push({ x: p.x, y: p.y, z: p.z, b: bi, gun: p.gun })); });
  const nOpen = kind === 'dm' ? 16 : Math.round(16 * area);
  for (let i = 0; i < nOpen; i++) { const p = openPoint(ARENA_R * 0.92, 1.0); loot.push({ x: p.x, y: 0, z: p.z, b: -1, gun: false }); }

  // ---------------------------------------------------------------- bangunan untuk bot
  function cellList(grid, x, z) { const gx = Math.floor((x + HALF) / CELL), gz = Math.floor((z + HALF) / CELL); return gx < 0 || gz < 0 || gx >= GN || gz >= GN ? [] : grid[gz * GN + gx]; }
  // indeks bangunan di titik ini, -1 = di luar
  function buildingAt(x, z) {
    for (const i of cellList(bcells, x, z)) { const b = buildings[i]; if (Math.abs(x - b.cx) < b.w / 2 && Math.abs(z - b.cz) < b.d / 2) return i; }
    return -1;
  }
  const doorsNear = (x, z) => cellList(dcells, x, z);
  // titik-titik untuk naik dari lantai k ke k + 1 (dibalik = turun)
  function stairPath(b, k) {
    const sv = k % 2 ? -b.sv0 : b.sv0, su = k % 2 ? -b.su0 : b.su0, e = SL / 2 + 0.5, v = sv * (b.IV - SW / 2);
    return [b.at(-su * e, 0), b.at(-su * e, v), b.at(su * e, v), b.at(su * e, 0)];
  }
  // nomor tangga tempat badan setinggi y berada, atau -1 kalau berdiri di lantai
  function onStairs(i, x, y, z) {
    if (i < 0) return -1;
    const b = buildings[i], k = Math.floor(y / FH), o = y - k * FH;
    if (o > 0.2 && o < FH - 0.1) return k < b.nS ? k : -1;
    // tingginya sudah lantai atas, tetapi badannya masih di bibir lubang: pagar menghalangi jalan pintas ke tengah ruangan
    const f = Math.round(y / FH) - 1, sv = f % 2 ? -b.sv0 : b.sv0, u = b.ux ? x - b.cx : z - b.cz, v = b.ux ? z - b.cz : x - b.cx;
    return f >= 0 && f < b.nS && Math.abs(u) < SL / 2 + 0.1 && sv * v > b.IV - SW - 0.1 ? f : -1;
  }
  const levelAt = (i, y) => (i < 0 ? 0 : Math.max(0, Math.min(buildings[i].flat ? buildings[i].nf : buildings[i].nf - 1, Math.round(y / FH))));
  // jalan dari titik (x, z) setinggi y di bangunan i0 ke lantai f1 bangunan i1 (-1 = di luar)
  function route(i0, y, x, z, i1, f1) {
    const out = [], lane = (b, q) => { const u = b.ux ? q.x - b.cx : q.z - b.cz, m = b.IU - 0.7; out.push(b.at(u < -m ? -m : u > m ? m : u, 0)); };
    let f = levelAt(i0, y);
    if (i0 >= 0) {
      const b = buildings[i0], to = i0 === i1 ? f1 : 0, s = onStairs(i0, x, y, z);
      if (s >= 0) { const p = stairPath(b, s); if (to > s) { out.push(p[2], p[3]); f = s + 1; } else { out.push(p[1], p[0]); f = s; } } // tangganya diselesaikan dulu
      else if (f !== to || i0 !== i1) lane(b, { x, z });
      while (f > to) { f--; out.push(...stairPath(b, f).reverse()); }
      while (f < to) { out.push(...stairPath(b, f)); f++; }
      if (i0 === i1) return out;
      let q = b.doors[0];
      for (const o of b.doors) if (dlen(o.ox - x, o.oz - z) < dlen(q.ox - x, q.oz - z)) q = o;
      lane(b, { x: q.ix, z: q.iz }); out.push({ x: q.ix, z: q.iz }, { x: q.x, z: q.z }, { x: q.ox, z: q.oz });
    }
    if (i1 >= 0) {
      const b = buildings[i1];
      let q = b.doors[0];
      for (const o of b.doors) if (dlen(o.ox - x, o.oz - z) < dlen(q.ox - x, q.oz - z)) q = o;
      out.push({ x: q.ox, z: q.oz }, { x: q.x, z: q.z }, { x: q.ix, z: q.iz }); lane(b, { x: q.ix, z: q.iz });
      for (f = 0; f < f1; f++) out.push(...stairPath(b, f));
    }
    return out;
  }

  return {
    R: ARENA_R, kind, solids, groups, buildings, trees, roads, loot, cells, doors, openDoors, setDoor, doorPush, tickDoors, resetDoors, buildingAt, levelAt, onStairs, route, push, blockedAt, floorAt, ceilAt, ray, los, openPoint, groupsNear,
    get lastHit() { return lastHit; }, rand: R,
  };
}
