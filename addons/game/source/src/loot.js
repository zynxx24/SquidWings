// Barang di tanah: apa yang muncul, di mana, dan siapa boleh mengambilnya. Tanpa DOM dan tanpa Three.js.
// Angkanya sama dengan server (go/internal/mabar/items.go dan rules.go); tests/loot_test.mjs membandingkan keduanya.
import { WIDS, WNAME, VEST, HELM, newGear } from './ai.js';
import { WEAPONS } from './gun.js';

export const KINDS = ['ammo', 'med', ...WIDS.filter((w) => w !== 'fist'), 'vest1', 'vest2', 'vest3', 'helm1', 'helm2', 'helm3']; // urutan = angka di jaringan
// Tiap bangunan punya satu titik senjata, sisanya titik perlengkapan. Di battle royale AMR hanya ada di paket suplai.
export const GUN_TABLE = {
  br: [['pistol', 22], ['smg', 24], ['shotgun', 16], ['revolver', 14], ['ar', 15], ['dmr', 9]],
  dm: [['smg', 24], ['shotgun', 24], ['revolver', 20], ['dmr', 24], ['amr', 3]],
};
export const SUPPLY = [['ammo', 40], ['med', 20], ['vest1', 11], ['vest2', 4], ['vest3', 1], ['helm1', 11], ['helm2', 4], ['helm3', 1]];
export const CHANCE = { gun: 0.62, indoor: 0.26, outdoor: 0.35 };
// amunisi per temuan, amunisi cadangan paling banyak, dan sejauh apa tembakan terdengar bot (m); urutannya WIDS
export const GIVE = [12, 30, 8, 5, 32, 6, 12, 0], CAP = [48, 120, 32, 20, 128, 30, 48, 0], LOUD = [48, 48, 55, 70, 44, 52, 60, 6];
export const REACH = 1.9, REACH_Y = 1.3;
// senjata yang lebih berguna langsung dipegang saat diambil
const WORTH = { fist: 0, pistol: 1, revolver: 2, shotgun: 3, smg: 3, ar: 4, dmr: 4, amr: 5 };
export const better = (a, b) => WORTH[a] > WORTH[b];

const pick = (table, R) => { let r = R() * table.reduce((s, w) => s + w[1], 0); for (const [k, n] of table) if ((r -= n) < 0) return k; return table[0][0]; };

// add(jenis, x, y, z) dipanggil untuk tiap barang yang muncul
export function scatter(arena, mode, share, R, add) {
  for (const p of arena.loot) {
    if (R() > (p.gun ? CHANCE.gun : p.b >= 0 ? CHANCE.indoor : CHANCE.outdoor) * share) continue;
    add(pick(p.gun ? GUN_TABLE[mode] : SUPPLY, R), p.x, p.y, p.z);
    if (!p.gun || R() >= 0.5) continue;
    const x = p.x + (arena.buildings[p.b].cx > p.x ? 0.7 : -0.7); // amunisi di samping senjata, ke arah tengah ruangan
    if (!arena.blockedAt(x, p.z, 0.2, p.y + 0.3, p.y + 1)) add('ammo', x, p.y, p.z);
  }
}

// barang yang dijatuhkan bot: di lantai tempat ia tumbang, tidak di dalam dinding
export function deathDrop(arena, v, R, add) {
  const y = arena.floorAt(v.x, v.z, 0.3, v.y + 0.3), p = { x: 0, z: 0 };
  const put = (kind, dx, dz) => { p.x = v.x + dx; p.z = v.z + dz; arena.push(p, 0.3, y + 0.4, y + 1); add(kind, p.x, y, p.z); };
  if (v.wid !== 'fist') { put(v.wid, 0.5, 0.3); if (R() < 0.6) put('ammo', -0.4, -0.3); }
  if (v.meds > 0 && R() < 0.35) put('med', 0, 0.7);
  if (v.vest.lv && R() < 0.5) put('vest' + v.vest.lv, -0.6, 0.5);
  if (v.helm.lv && R() < 0.5) put('helm' + v.helm.lv, 0.6, -0.6);
}

export const label = (k) => (/^vest/.test(k) ? 'ROMPI LV' + k[4] : /^helm/.test(k) ? 'HELM LV' + k[4] : k === 'ammo' ? 'AMUNISI' : k === 'med' ? 'MEDKIT' : WNAME[k]);

// Pemain mengambil barang: mengembalikan teksnya, atau null kalau barang itu tidak berguna untuknya (tetap tergeletak).
// gun: { own, ammo, res } dari gun.js, pl: { meds, vest, helm }
export function take(kind, gun, pl) {
  if (kind === 'ammo') {
    let used = false;
    gun.own.forEach((o, i) => { if (o && gun.res[i] < CAP[i]) { gun.res[i] = Math.min(CAP[i], gun.res[i] + GIVE[i]); used = true; } }); // hanya untuk senjata yang dibawa
    return used ? label(kind) : null;
  }
  if (kind === 'med') { if (pl.meds >= 5) return null; pl.meds++; return label(kind); }
  const m = /^(vest|helm)([1-3])$/.exec(kind);
  if (m) {
    const T = m[1] === 'vest' ? VEST : HELM, g = pl[m[1]], lv = +m[2];
    if (lv < g.lv || (lv === g.lv && g.dur > T[lv].dur * 0.6)) return null; // yang dipakai masih lebih bagus
    pl[m[1]] = newGear(lv, T);
    return label(kind);
  }
  const i = WIDS.indexOf(kind);
  if (i < 0 || (gun.own[i] && gun.res[i] >= CAP[i])) return null;
  const had = gun.own[i];
  if (!had) { gun.own[i] = true; gun.ammo[i] = WEAPONS[i].mag; }
  gun.res[i] = Math.min(CAP[i], gun.res[i] + GIVE[i]);
  return had ? 'AMUNISI ' + WNAME[kind] : WNAME[kind];
}
// isi paket suplai untuk pemain
export function takeDrop(gun, pl) {
  const i = WIDS.indexOf('amr');
  gun.own[i] = true; gun.ammo[i] = WEAPONS[i].mag; gun.res[i] = CAP[i];
  pl.vest = newGear(3, VEST); pl.helm = newGear(3, HELM); pl.meds = Math.min(5, pl.meds + 2);
}
// bawaan awal. Battle royale: terjun dengan tangan kosong. Tarung kill: pistol dan AR.
export function loadout(mode, gun) {
  gun.full(); gun.res.fill(0); gun.own.fill(false);
  gun.own[WIDS.indexOf('fist')] = true;
  if (mode !== 'dm') return WIDS.indexOf('fist');
  gun.own[0] = gun.own[1] = true; gun.res[0] = 36; gun.res[1] = 120;
  return 1;
}
