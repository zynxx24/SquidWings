import { FH, T, SLAB, SW, SL, RUN, RISE, NS, RAIL, EAVE, GABLE_N, GABLE_RISE } from './arena.js';
import { LAY, rgbOf, shade } from './surface.js';

// Rumah dan gedung digambar dari data bangunan (arena.js), bukan dari kotak tabrakannya: tiap bidang dinding satu kisi dengan
// lubang pintu dan jendela, jadi tidak ada sisi yang tersembunyi di dalam dinding. Ukurannya tetap pas dengan kotaknya.
// base = cangkang yang selalu digambar, fine = hiasan dan perabot yang hanya digambar dari dekat.
const RISE_T = GABLE_N * GABLE_RISE; // atap digambar sebagai bidang miring yang lewat di tengah undakan kotaknya
const LAMP = 0.8; // terang lampu di dalam ruangan
const PAPER = rgbOf(0xf4f1ea), INK = rgbOf(0x2a2d42), STONE = rgbOf(0xb5aea4), GLOW = rgbOf(0xffe9b0);

// gaya dinding luar: rumah, lalu gedung
const HOUSE = [['plaster', 0xf3e7d3], ['brick', 0xbd7357], ['plaster', 0xc3d3e6], ['siding', 0xe9ecec], ['brick', 0xd8c3a3], ['plaster', 0xe7b88a], ['siding', 0x9dbbae]];
const TOWER = [['concrete', 0xdcdcda], ['concrete', 0xd6c9b4], ['brick', 0xb97a60], ['concrete', 0xbccad6], ['plaster', 0xeee4d2], ['concrete', 0xc9d3c4], ['plaster', 0xd9c0b0]];
const TRIM = [0xffffff, 0x5c4636, 0x3f6f8c, 0x476b52], ROOM = [0xf6efdf, 0xdfe9f0, 0xe6eedb, 0xf4e0cf], CLOTH = [0xc4677c, 0x6d84bd, 0xd6ab62, 0x68a594];
const DOORS = [0x8a5a3c, 0x3f6f8c, 0xa8483c, 0x476b52];
export const doorColor = (b) => DOORS[(b.style + b.trim) % DOORS.length];

// kisi bidang: titik = O + U*u + V*v, sel di dalam lubang dilewati
function face(G, O, U, V, us, vs, n, rgb, ao, sun, hole) {
  const cx = U[1] * V[2] - U[2] * V[1], cy = U[2] * V[0] - U[0] * V[2], cz = U[0] * V[1] - U[1] * V[0], flip = cx * n[0] + cy * n[1] + cz * n[2] < 0, W = us.length, id = new Array(W * vs.length).fill(-1);
  const at = (i, j) => {
    const q = j * W + i;
    if (id[q] < 0) { const u = us[i], v = vs[j], x = O[0] + U[0] * u + V[0] * v, y = O[1] + U[1] * u + V[1] * v, z = O[2] + U[2] * u + V[2] * v; id[q] = G.v(x, y, z, n[0], n[1], n[2], rgb, ao(u, v), sun ? sun(x, y, z, n) : 0); }
    return id[q];
  };
  for (let j = 0; j + 1 < vs.length; j++) for (let i = 0; i + 1 < W; i++) {
    if (hole && hole((us[i] + us[i + 1]) / 2, (vs[j] + vs[j + 1]) / 2)) continue;
    const a = at(i, j), b = at(i + 1, j), c = at(i + 1, j + 1), d = at(i, j + 1);
    if (flip) G.quad(a, d, c, b); else G.quad(a, b, c, d);
  }
}
const cuts = (...l) => [...new Set(l.flat().map((v) => Math.round(v * 1e4) / 1e4))].sort((a, b) => a - b);
const one = () => 1;

export function drawHouses(arena, { base, fine, box, lathe, lit, mobile }) {
  const sun = (x, y, z, n) => lit(x, Math.max(y, 0.05), z, n[0], n[1], n[2]), roofSun = (x, y, z, n) => sun(x + n[0] * 0.4, y + n[1] * 0.4, z + n[2] * 0.4, n);
  arena.buildings.forEach((b, bi) => {
    const G = base(b.cx, b.cz), D = fine(b.cx, b.cz), top = b.top, wallTop = b.flat ? top + RAIL : top, small = b.nf === 1 && Math.max(b.w, b.d) < 6.6;
    const [skin, hex] = small ? ['metal', [0xa9b7bd, 0xb98f6a, 0x8fa8a0][b.style % 3]] : (b.flat ? TOWER : HOUSE)[b.style], wall = rgbOf(hex), trim = rgbOf(TRIM[b.trim]), room = rgbOf(ROOM[(b.trim + b.style) % 4]);
    const X = b.cx, Z = b.cz, hw = b.w / 2, hd = b.d / 2, L = b.ux ? b.w : b.d, DD = b.ux ? b.d : b.w, U = b.ux ? [1, 0, 0] : [0, 0, 1], V = b.ux ? [0, 0, 1] : [1, 0, 0], C = (y) => [X, y, Z];
    const stair = (k) => ({ sv: k % 2 ? -b.sv0 : b.sv0, su: k % 2 ? -b.su0 : b.su0 });
    const rnd = (k) => { const v = Math.sin(bi * 12.9 + k * 78.2) * 43758.5; return v - Math.floor(v); };
    // kotak di bidang (u, v) bangunan
    const uvBox = (g, u0, u1, v0, v1, y0, y1, c, o) => { const a = b.at(Math.min(u0, u1), Math.min(v0, v1)), e = b.at(Math.max(u0, u1), Math.max(v0, v1)); box(g, a.x, e.x, y0, y1, a.z, e.z, c, o); };

    // ---- dinding
    const SIDES = [['x', Z - hd, -1], ['x', Z + hd, 1], ['z', X - hw, -1], ['z', X + hw, 1]];
    for (const [ax, f, n] of SIDES) {
      const ops = b.ops.filter((o) => o.ax === ax && o.f === f), ex = (ax === 'x' ? hw : hd) + T / 2, inn = ex - T, c = ax === 'x' ? X : Z;
      const along = ax === 'x' ? [1, 0, 0] : [0, 0, 1], N = ax === 'x' ? [0, 0, n] : [n, 0, 0], I = [-N[0], 0, -N[2]], org = (d) => (ax === 'x' ? [c, 0, f + n * d] : [f + n * d, 0, c]);
      const edges = ops.flatMap((o) => [o.p - o.wd / 2, o.p + o.wd / 2]), inHole = (u, v) => ops.some((o) => Math.abs(u - o.p) < o.wd / 2 && v > o.y0 && v < o.y1);
      G.lay = LAY[skin];
      face(G, org(T / 2), along, [0, 1, 0], cuts(-ex, ex, edges), cuts(0, 0.8, top - 0.45, wallTop, ops.flatMap((o) => [o.y0, o.y1])), N, wall, (u, v) => (v < 0.8 ? 0.58 + 0.52 * v : !b.flat && v > top - 0.1 ? 0.7 : 1), sun, inHole);
      // sisi dalam, per lantai: gelap di sudut, terang di tengah
      G.lay = LAY.plaster; G.lamp = LAMP;
      for (let k = 0; k < b.nf; k++) {
        const y0 = k * FH, y1 = y0 + FH - SLAB, here = ops.filter((o) => o.y0 >= y0 && o.y0 < y1);
        face(G, org(-T / 2), along, [0, 1, 0], cuts(-inn, -inn + 0.5, inn - 0.5, inn, edges.filter((e) => Math.abs(e) < inn - 0.55)), cuts(y0, y0 + 0.4, y1 - 0.45, y1, here.flatMap((o) => [o.y0, o.y1])), I, room,
          (u, v) => (v < y0 + 0.1 ? 0.5 : v > y1 - 0.1 ? 0.62 : 0.86) * (Math.abs(u) > inn - 0.1 ? 0.74 : 1), null, inHole);
      }
      G.lamp = 0;
      if (b.flat) {
        G.lay = LAY.concrete;
        face(G, org(-T / 2), along, [0, 1, 0], [-inn, 0, inn], [top, wallTop], I, shade(wall, 0.9), (u, v) => (v < top + 0.1 ? 0.6 : 1), sun);
        face(G, [org(0)[0], wallTop, org(0)[2]], along, N.map(Math.abs), [-ex, ex], [-T / 2, T / 2], [0, 1, 0], shade(wall, 1.08), one, sun);
      }
      // kusen: tebal dinding di tiap lubang
      G.lay = LAY.plaster;
      const depth = ax === 'x' ? [0, 0, 1] : [1, 0, 0], jc = shade(PAPER, 0.96);
      for (const o of ops) {
        const a0 = o.p - o.wd / 2, a1 = o.p + o.wd / 2, P = (u, y) => (ax === 'x' ? [c + u, y, f] : [f, y, c + u]), h = [-T / 2, T / 2];
        face(G, P(a0, 0), depth, [0, 1, 0], h, [o.y0, o.y1], along, jc, () => 0.82, null); face(G, P(a1, 0), depth, [0, 1, 0], h, [o.y0, o.y1], along.map((q) => -q), jc, () => 0.82, null);
        face(G, P(o.p, o.y1), depth, along, h, [-o.wd / 2, o.wd / 2], [0, -1, 0], jc, () => 0.7, null); if (o.k === 'win') face(G, P(o.p, o.y0), depth, along, h, [-o.wd / 2, o.wd / 2], [0, 1, 0], jc, () => 0.95, sun);
      }
      // ---- hiasan luar: kaki batu, tiang sudut, lis tiap lantai
      const strip = (u0, u1, y0, y1, t, col, lay, o) => { if (u1 - u0 < 0.05) return; const lo = Math.min(f + n * (T / 2 - 0.01), f + n * (T / 2 + t)), hi = Math.max(f + n * (T / 2 - 0.01), f + n * (T / 2 + t)); if (ax === 'x') box(D, c + u0, c + u1, y0, y1, lo, hi, col, { bottom: y0 > 0.3, lay, ...o }); else box(D, lo, hi, y0, y1, c + u0, c + u1, col, { bottom: y0 > 0.3, lay, ...o }); };
      const door = ops.find((o) => o.k === 'door'), gaps = door ? [[-ex, door.p - door.wd / 2 - 0.12], [door.p + door.wd / 2 + 0.12, ex]] : [[-ex, ex]], post = skin === 'plaster' || skin === 'siding' ? (skin === 'siding' ? PAPER : shade(wall, 1.07)) : null;
      for (const [u0, u1] of gaps) strip(u0, u1, 0, 0.46, 0.05, STONE, LAY.stone);
      if (post) { strip(-ex - 0.03, -ex + 0.24, 0.46, top - (b.flat ? 0 : 0.04), 0.03, post, LAY.plaster); strip(ex - 0.24, ex + 0.03, 0.46, top - (b.flat ? 0 : 0.04), 0.03, post, LAY.plaster); }
      if (b.flat) { for (let k = 1; k <= b.nf; k++) strip(-ex - 0.06, ex + 0.06, k * FH - 0.16, k * FH + 0.02, 0.07, shade(wall, 1.1), LAY.plaster); strip(-ex - 0.08, ex + 0.08, wallTop - 0.1, wallTop + 0.06, 0.09, shade(wall, 1.12), LAY.plaster); }
      else for (let k = 1; k < b.nf; k++) strip(-ex - 0.02, ex + 0.02, k * FH - 0.1, k * FH + 0.02, 0.035, trim, LAY.none);
      ops.forEach((o, oi) => openingTrim(o, oi, ax, f, n, c));
    }
    function openingTrim(o, oi, ax, f, n, c) {
      const e = T / 2 + 0.035, a0 = o.p - o.wd / 2, a1 = o.p + o.wd / 2, w = 0.1, t = 0.015, r = rnd(oi * 7 + o.f);
      // lo, hi: jarak dari sumbu dinding ke arah luar
      const bar = (u0, u1, y0, y1, lo, hi, col, opt) => { const p = Math.min(f + n * lo, f + n * hi), q = Math.max(f + n * lo, f + n * hi); if (ax === 'x') box(D, c + u0, c + u1, y0, y1, p, q, col, { bottom: true, ...opt }); else box(D, p, q, y0, y1, c + u0, c + u1, col, { bottom: true, ...opt }); };
      bar(a0 - w, a0 + t, o.y0, o.y1 + w, -e, e, trim); bar(a1 - t, a1 + w, o.y0, o.y1 + w, -e, e, trim); bar(a0 + t, a1 - t, o.y1 - t, o.y1 + w, -e, e, trim);
      if (o.k === 'win') {
        bar(a0 - w * 1.7, a1 + w * 1.7, o.y0 - 0.09, o.y0 + t, -e - 0.05, e + 0.08, PAPER);
        // daun jendela terbuka menempel di dinding rumah, unit AC di sebagian jendela gedung
        if (!b.flat && !small) for (const s of [-1, 1]) {
          const u0 = s < 0 ? a0 - w - 0.5 : a1 + w, col = rgbOf(doorColor(b));
          bar(u0, u0 + 0.5, o.y0 - 0.04, o.y1 + 0.05, T / 2, T / 2 + 0.045, col, { lay: LAY.wood });
          if (!mobile) for (let i = 0; i < 4; i++) bar(u0 + 0.07, u0 + 0.43, o.y0 + 0.08 + i * 0.25, o.y0 + 0.24 + i * 0.25, T / 2 + 0.03, T / 2 + 0.065, shade(col, 0.86), { aoLo: 1 });
        }
        if (b.flat && o.y0 > FH && r < 0.35) { bar(a0 + 0.25, a0 + 1.15, o.y0 - 0.78, o.y0 - 0.14, T / 2, T / 2 + 0.34, rgbOf(0xe4e7ea), { b: 0.03 }); bar(a0 + 0.33, a0 + 0.83, o.y0 - 0.7, o.y0 - 0.22, T / 2 + 0.33, T / 2 + 0.36, INK, { lay: LAY.metal }); }
        if (b.flat) bar(a0 + t, a1 - t, o.y0 + 0.42, o.y0 + 0.46, -0.02, 0.02, INK, { aoLo: 1 });
        // tirai di dalam
        if (r > 0.3) { D.lamp = LAMP; const col = rgbOf(CLOTH[(b.g + oi) % 4]); for (const [u0, u1] of [[a0 - 0.28, a0 + 0.12], [a1 - 0.12, a1 + 0.28]]) bar(u0, u1, o.y0 - 0.3, o.y1 + 0.14, -T / 2 - 0.1, -T / 2 - 0.045, col, { lay: LAY.cloth, aoLo: 1, sun: false }); bar(a0 - 0.36, a1 + 0.36, o.y1 + 0.14, o.y1 + 0.18, -T / 2 - 0.1, -T / 2 - 0.05, INK, { aoLo: 1, sun: false }); D.lamp = 0; }
        return;
      }
      // pintu: kanopi, lampu, keset, pot; gedung memakai papan nama
      const cy = o.y1 + 0.17;
      if (b.flat) { bar(a0 - 0.9, a1 + 0.9, cy, cy + 0.16, T / 2, T / 2 + 1.25, shade(wall, 0.82), { b: 0.02, lay: LAY.concrete }); bar(a0 - 0.5, a1 + 0.5, cy + 0.16, cy + 0.62, T / 2 + 0.95, T / 2 + 1.03, rgbOf(CLOTH[b.style % 4])); bar(a0 - 0.3, a1 + 0.3, cy + 0.3, cy + 0.48, T / 2 + 1.03, T / 2 + 1.045, PAPER, { aoLo: 1 }); }
      else { bar(a0 - 0.4, a1 + 0.4, cy, cy + 0.1, T / 2, T / 2 + 0.95, rgbOf(b.roofCol), { lay: LAY.wood }); for (const u of [a0 - 0.3, a1 + 0.22]) bar(u, u + 0.08, cy - 0.42, cy, T / 2, T / 2 + 0.08, trim, { aoLo: 1 }); }
      bar(a1 + 0.28, a1 + 0.42, 1.9, 2.15, T / 2, T / 2 + 0.16, GLOW, { b: 0.02, aoLo: 1 }); bar(a1 + 0.26, a1 + 0.44, 2.15, 2.2, T / 2, T / 2 + 0.18, INK, { aoLo: 1 });
      bar(a0 + 0.15, a1 - 0.15, 0, 0.035, T / 2 + 0.2, T / 2 + 0.85, rgbOf(0x8f6f52), { lay: LAY.cloth, aoLo: 1 });
      if (!b.flat && r < 0.6) { const u = a0 - 0.62, px = ax === 'x' ? c + u : f + n * 0.5, pz = ax === 'x' ? f + n * 0.5 : c + u; lathe(D, px, pz, [[0.13, 0], [0.19, 0.3], [0.2, 0.34], [0.16, 0.34], [0.15, 0.3], [0.001, 0.3]], 9, rgbOf(0xb8694a), { flat: true }); lathe(D, px, pz, [[0.06, 0.3], [0.24, 0.48], [0.2, 0.68], [0.001, 0.8]], 8, rgbOf(0x4c9a63), { jit: 0.3, flat: true }); }
    }

    // ---- lantai, langit-langit, dan atap datar
    const IU = b.IU, IV = b.IV, grid = (h) => cuts(-h, -h + 0.55, h - 0.55, h), edge = (u, v) => (Math.abs(u) > IU - 0.1 || Math.abs(v) > IV - 0.1 ? 0.6 : 0.92), wood = [0xb98a5c, 0xa3714a, 0xc9a476, 0x8f6a4c][b.trim];
    const floorLook = (k) => { const tile = b.flat ? k === 0 || b.style % 2 : small; G.lay = tile ? LAY.ceramic : LAY.floor; return rgbOf(tile ? 0xdcdad2 : wood); };
    G.lamp = LAMP;
    { const c = floorLook(0); face(G, C(0.03), U, V, grid(IU), grid(IV), [0, 1, 0], c, edge, null); }
    for (let k = 0; k < b.nf; k++) {
      const y = (k + 1) * FH, open = k < b.nS, roof = k === b.nf - 1, { sv, su } = stair(k), e = IV - SW, h = SL / 2, hole = open ? (u, v) => Math.abs(u) < h && sv * v > e : null;
      const us = open ? cuts(grid(IU), -h, h) : grid(IU), vs = open ? cuts(grid(IV).filter((q) => Math.abs(q - sv * e) > 0.2), sv * e) : grid(IV);
      G.lamp = LAMP; G.lay = LAY.plaster; face(G, C(y - SLAB), U, V, us, vs, [0, -1, 0], PAPER, (u, v) => edge(u, v) * 0.92, null, hole);
      if (roof && !b.flat) continue;
      if (roof) { G.lamp = 0; G.lay = LAY.concrete; face(G, C(y), U, V, cuts(us, 0), cuts(vs, 0), [0, 1, 0], rgbOf(b.roofCol), (u, v) => (edge(u, v) < 0.7 ? 0.75 : 1), sun, hole); } else { const c = floorLook(k + 1); face(G, C(y), U, V, us, vs, [0, 1, 0], c, edge, null, hole); }
      if (!open) continue;
      D.lamp = LAMP;
      // tangga: pijakan kayu, tanjakan terang, sisi tertutup
      const v0 = sv * e, v1 = sv * IV, tread = rgbOf(b.flat ? 0xb9bcc2 : 0x9c6b46), side = shade(room, 0.94), dirU = (q) => U.map((c) => c * q), dirV = (q) => V.map((c) => c * q), y0 = k * FH, vv = [Math.min(v0, v1), Math.max(v0, v1)];
      for (let i = 0; i < NS; i++) {
        const u0 = su * (i * RUN - h), u1 = su * ((i + 1) * RUN - h), yt = y0 + (i + 1) * RISE, uu = [Math.min(u0, u1), Math.max(u0, u1)];
        D.lay = b.flat ? LAY.concrete : LAY.wood; face(D, C(yt), U, V, uu, vv, [0, 1, 0], tread, () => 0.95, null);
        D.lay = LAY.plaster; face(D, [X + U[0] * u0, 0, Z + U[2] * u0], V, [0, 1, 0], vv, [yt - RISE, yt], dirU(-su), PAPER, (q, v) => (v < yt - 0.1 ? 0.66 : 0.9), null);
        face(D, [X + V[0] * v0, 0, Z + V[2] * v0], U, [0, 1, 0], uu, [y0, yt], dirV(-sv), side, (q, v) => (v < y0 + 0.1 ? 0.55 : 0.82), null);
      }
      face(D, [X + U[0] * su * h, 0, Z + U[2] * su * h], V, [0, 1, 0], vv, [y0, y0 + NS * RISE], dirU(su), side, (q, v) => (v < y0 + 0.1 ? 0.55 : 0.82), null);
      // tepi lubang dan pagar berjeruji
      for (const [o, d, r, nn] of [[v0, U, [-h, h], dirV(sv)], [v1, U, [-h, h], dirV(-sv)], [-h, V, vv, dirU(1)], [h, V, vv, dirU(-1)]]) { const q = d === U ? V : U; face(D, [X + q[0] * o, 0, Z + q[2] * o], d, [0, 1, 0], r, [y - SLAB, y], nn, PAPER, () => 0.7, null); }
      if (roof) D.lamp = 0;
      const metal = b.flat ? INK : rgbOf(0x7a5238), O = { aoLo: 1, sun: roof, bottom: true }, rail = (u0, u1, w0, w1, n2, alongU) => {
        uvBox(D, u0, u1, w0, w1, y + RAIL - 0.07, y + RAIL, metal, O); uvBox(D, u0, u1, w0, w1, y + 0.08, y + 0.12, metal, O);
        for (let i = 0; i <= n2; i++) { const t = i / n2, p = alongU ? u0 + (u1 - u0) * t : (u0 + u1) / 2, q = alongU ? (w0 + w1) / 2 : w0 + (w1 - w0) * t, s = i === 0 || i === n2 ? 0.035 : 0.014; uvBox(D, p - s, p + s, q - s, q + s, y, y + RAIL - 0.05, metal, O); }
      };
      rail(-h, h, v0 - sv * 0.08, v0, mobile ? 8 : 14, true); rail(su * (-h - 0.08), su * -h, v0, v1, mobile ? 3 : 5, false);
    }
    G.lamp = 0;
    // ---- atap pelana
    if (!b.flat) {
      const hv = DD / 2 + EAVE, hu = L / 2 + EAVE, ye = top + 0.17, yr = ye + RISE_T, len = Math.hypot(hv, RISE_T), col = rgbOf(small ? 0xa3adb3 : b.roofCol), lay = small ? LAY.metal : LAY.tiles, gl = DD / 2 + T / 2, seg = cuts(-hu, -hu / 3, hu / 3, hu);
      const slope = (s) => [V[0] * s * hv, -RISE_T, V[2] * s * hv];
      for (const s of [-1, 1]) {
        const n = [(V[0] * s * RISE_T) / len, hv / len, (V[2] * s * RISE_T) / len];
        G.lay = lay; face(G, C(yr), U, slope(s), seg, [0, 0.5, 1], n, col, (u, v) => (v > 0.9 ? 0.92 : 1), roofSun);
        G.lay = LAY.wood; face(G, C(yr - 0.12), U, slope(s), [-hu, hu], [0, 1], n.map((q) => -q), rgbOf(0xb08a66), () => 0.62, null);
        G.lay = LAY.none; face(G, [X + V[0] * s * hv, 0, Z + V[2] * s * hv], U, [0, 1, 0], [-hu, 0, hu], [top, ye], V.map((q) => q * s), trim, one, sun);
        G.lay = LAY.plaster; face(G, C(top), U, V, [-hu, hu], cuts(s * gl, s * hv), [0, -1, 0], PAPER, () => 0.72, null);
        // segitiga dinding dan papan tepi di kedua ujung
        G.lay = LAY[skin];
        const E = L / 2 + T / 2, nU = U.map((q) => q * s), P = (v, y) => G.v(X + U[0] * s * E + V[0] * v, y, Z + U[2] * s * E + V[2] * v, ...nU, wall, y > top + 0.1 ? 0.8 : 0.9, sun(X + U[0] * s * (E + 0.5) + V[0] * v * 0.8, (top + y) / 2, Z + U[2] * s * (E + 0.5) + V[2] * v * 0.8, nU));
        const yg = yr - 0.12 - (gl / hv) * RISE_T, q = [P(-gl, top), P(gl, top), P(gl, yg), P(0, yr - 0.12), P(-gl, yg)], ccw = (b.ux ? -1 : 1) * s > 0; // arah putar mengikuti arah hadap
        for (const [i, j, k] of [[0, 1, 2], [0, 2, 3], [0, 3, 4]]) G.ix.push(q[i], q[ccw ? j : k], q[ccw ? k : j]);
        for (const r of [-1, 1]) { G.lay = LAY.none; face(G, [X + U[0] * s * hu, yr - 0.17, Z + U[2] * s * hu], slope(r), [0, 1, 0], [0, 1], [0, 0.17], nU, trim, one, sun); }
      }
      uvBox(D, -hu, hu, -0.11, 0.11, yr - 0.07, yr + 0.06, shade(col, 0.86), { b: 0.04, aoLo: 1, bottom: false });
      if (!small && rnd(3) < 0.5) uvBox(D, hu * 0.4, hu * 0.4 + 0.7, hv * 0.35, hv * 0.35 + 0.6, yr - RISE_T * 0.5, yr + 0.35, rgbOf(0xa9674f), { lay: LAY.brick, aoLo: 1 });
    }
    // lampu langit-langit tiap lantai, karpet di lantai tertentu
    for (let k = 0; k < b.nf; k++) {
      D.lamp = 1; uvBox(D, -0.35, 0.35, -0.35, 0.35, (k + 1) * FH - SLAB - 0.09, (k + 1) * FH - SLAB - 0.01, GLOW, { aoLo: 1, bottom: true, sun: false }); D.lamp = LAMP;
      if (rnd(k + 20) < 0.6 && !small) { const c = rgbOf(CLOTH[(b.g + k) % 4]), y = k * FH + (k ? 0 : 0.03), w = IU * 0.42, d = Math.min(0.8, IV * 0.3); D.lay = LAY.cloth; face(D, C(y + 0.014), U, V, [-w, w], [-d, d], [0, 1, 0], c, () => 0.9, null); face(D, C(y + 0.022), U, V, [-w + 0.14, w - 0.14], [-d + 0.14, d - 0.14], [0, 1, 0], shade(c, 1.3), () => 0.9, null); D.lay = 0; }
    }
    G.lay = 0; D.lay = 0; D.lamp = 0;
  });

  // ---- perabot, pas di kotak tabrakannya
  for (const s of arena.solids) {
    const cx = (s.x0 + s.x1) / 2, cz = (s.z0 + s.z1) / 2;
    if (s.kind === 'toren') { toren(fine(cx, cz), cx, s.y0, cz); continue; }
    if (!FURN[s.kind]) continue;
    const D = fine(cx, cz), b = arena.buildings[arena.buildingAt(cx, cz)], back = b.ux ? Math.sign(cz - b.cz) : Math.sign(cx - b.cx), lu = b.ux ? s.x1 - s.x0 : s.z1 - s.z0, lv = b.ux ? s.z1 - s.z0 : s.x1 - s.x0, seed = Math.abs(Math.floor(cx * 7 + cz * 13));
    // u sepanjang dinding dari tengah, v dari dinding (0) ke tengah ruangan
    const put = (u0, u1, v0, v1, y0, y1, c, o = {}) => {
      const a = back * (lv / 2 - v0), e = back * (lv / 2 - v1), p = Math.min(a, e), q = Math.max(a, e), opt = { sun: false, aoLo: 1, ...o, bottom: y0 > 0.05 };
      if (b.ux) box(D, cx + u0, cx + u1, s.y0 + y0, s.y0 + y1, cz + p, cz + q, c, opt); else box(D, cx + p, cx + q, s.y0 + y0, s.y0 + y1, cz + u0, cz + u1, c, opt);
    };
    D.lamp = LAMP; FURN[s.kind](put, lu / 2, lv, s.y1 - s.y0, seed); D.lamp = 0;
  }
  function toren(G, x, y, z) {
    const r = 0.5, c = rgbOf([0xe88a55, 0x5f86c4, 0xe6c060][Math.abs(Math.floor(x * 7)) % 3]), W = [[r * 0.9, y + 0.3], [r, y + 0.38]];
    for (let i = 0; i < 3; i++) W.push([r, y + 0.56 + i * 0.26], [r * 0.95, y + 0.59 + i * 0.26], [r, y + 0.62 + i * 0.26]);
    lathe(G, x, z, [[0.001, y + 0.3], ...W, [r * 0.8, y + 1.32], [r * 0.3, y + 1.42], [r * 0.28, y + 1.5], [0.001, y + 1.52]], mobile ? 12 : 18, c, { flat: true });
    for (const ox of [-0.36, 0.36]) for (const oz of [-0.36, 0.36]) box(G, x + ox - 0.035, x + ox + 0.035, y, y + 0.34, z + oz - 0.035, z + oz + 0.035, INK, { aoLo: 1 });
  }
}

const WOODS = [0xa9744a, 0x8a5c3c, 0xc79c6b], wood = (k) => rgbOf(WOODS[k % 3]), W = { lay: LAY.wood }, F = { lay: LAY.cloth };
const FURN = {
  table(put, h, d, y, k) {
    const c = wood(k); put(-h, h, 0, d, y - 0.06, y, c, W);
    for (const u of [-h + 0.05, h - 0.12]) for (const v of [0.05, d - 0.12]) put(u, u + 0.07, v, v + 0.07, 0, y - 0.06, shade(c, 0.8));
    put(-0.16, 0.14, d * 0.3, d * 0.55, y, y + 0.03, rgbOf(0x4f6fc9)); put(0.3, 0.4, d * 0.4, d * 0.52, y, y + 0.12, PAPER);
  },
  shelf(put, h, d, y, k) {
    const c = wood(k + 1), n = 4; put(-h, -h + 0.05, 0, d, 0, y, c, W); put(h - 0.05, h, 0, d, 0, y, c, W); put(-h, h, 0, 0.03, 0, y, shade(c, 0.7), W);
    for (let i = 0; i <= n; i++) put(-h + 0.05, h - 0.05, 0.03, d, (i * (y - 0.05)) / n, (i * (y - 0.05)) / n + 0.05, c, W);
    for (let i = 0; i < n; i++) for (let j = 0, u = -h + 0.1; u < h - 0.35; j++) { const w = 0.12 + ((k + i * 5 + j * 3) % 4) * 0.06, t = 0.2 + ((k + i + j * 7) % 3) * 0.06; put(u, u + w, 0.06, d - 0.1, (i * (y - 0.05)) / n + 0.05, (i * (y - 0.05)) / n + 0.05 + t, rgbOf([0xb3364a, 0x3f6f8c, 0xd9b25c, 0x476b52, 0xe8e2d4][(k + i + j) % 5])); u += w + ((k + j + i) % 3 === 0 ? 0.16 : 0.015); }
  },
  sofa(put, h, d, y, k) {
    const c = rgbOf([0x4f6f8c, 0x9c5a4c, 0x5f7a5c, 0xa08a6a][k % 4]); put(-h, h, 0, d, 0.08, 0.36, shade(c, 0.85), F); put(-h, h, 0, 0.22, 0.36, y, c, { ...F, b: 0.04 });
    put(-h, -h + 0.18, 0.2, d, 0.36, 0.56, c, { ...F, b: 0.03 }); put(h - 0.18, h, 0.2, d, 0.36, 0.56, c, { ...F, b: 0.03 }); put(-h + 0.2, -0.01, 0.22, d - 0.02, 0.36, 0.46, shade(c, 1.12), { ...F, b: 0.03 }); put(0.01, h - 0.2, 0.22, d - 0.02, 0.36, 0.46, shade(c, 1.12), { ...F, b: 0.03 });
    put(-h, h, 0.05, d - 0.05, 0, 0.08, INK);
  },
  bed(put, h, d, y, k) {
    const c = wood(k), q = rgbOf([0xc94f6d, 0x4f6fc9, 0x4a9c86, 0xd99a3c][k % 4]); put(-h, h, 0, d, 0.06, 0.26, c, W); put(-h, -h + 0.07, 0, d, 0.26, y, c, W);
    put(-h + 0.08, h - 0.04, 0.04, d - 0.04, 0.26, y - 0.1, PAPER, F); put(-h * 0.3, h - 0.02, 0.02, d - 0.02, 0.3, y - 0.06, q, { ...F, b: 0.03 }); put(-h + 0.14, -h + 0.5, d * 0.14, d * 0.86, y - 0.1, y, PAPER, { ...F, b: 0.04 });
  },
};
