// Uji barang di tanah: tabelnya sama dengan server, jumlahnya sedikit, dan aturan mengambilnya benar.
// Pakai: node tests/loot_test.mjs
import fs from 'node:fs';
import { createArena, mkRng, MAP } from '../src/arena.js';
import { WIDS, VEST, HELM, newGear } from '../src/ai.js';
import { WEAPONS, Gun } from '../src/gun.js';
import { KINDS, GUN_TABLE, SUPPLY, CHANCE, GIVE, CAP, LOUD, better, scatter, deathDrop, take, takeDrop, loadout } from '../src/loot.js';
let fail = 0;
const check = (name, ok, info) => { process.stdout.write((ok ? 'PASS ' : 'FAIL ') + name + (info !== undefined ? '  ' + JSON.stringify(info) : '') + '\n'); if (!ok) fail++; };
const go = (f) => fs.readFileSync(new URL('../../../../go/internal/mabar/' + f, import.meta.url), 'utf8');

// ---------- sama dengan server
const items = go('items.go'), rules = go('rules.go'), same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const weights = (txt) => [...txt.matchAll(/\{it(\w+), (\d+)\}/g)].map((m) => [m[1].toLowerCase(), +m[2]]);
const line = (txt, re) => re.exec(txt)[1];
const order = line(items, /const \(\s*\n([\s\S]*?)\n\)/).split('\n').map((l) => (/^\s*it(\w+)/.exec(l) || [])[1]).filter(Boolean).map((k) => k.toLowerCase());
check('urutan jenis barang di jaringan', same(order, KINDS), same(order, KINDS) ? KINDS.length : { order, KINDS });
for (const m of ['br', 'dm']) check('tabel senjata ' + m, same(weights(line(items, new RegExp(`"${m}": \\{(.*)\\},`))), GUN_TABLE[m]));
check('tabel perlengkapan', same(weights(line(items, /supplyTable = \[\]weight\{(.*)\}/)), SUPPLY));
check('peluang muncul', same(line(items, /outdoorChance = ([\d., ]+)/).split(',').map(Number), [CHANCE.gun, CHANCE.indoor, CHANCE.outdoor]));
const rows = WIDS.map((w) => line(rules, new RegExp(`\\n\\t${w}:\\s+\\{(.*)\\},`)).split(',').map((v) => v.trim()));
check('amunisi per temuan dan batasnya', same(rows.map((r) => +r.at(-2)), GIVE) && same(rows.map((r) => +r.at(-1)), CAP));
const loud = line(rules, /loud = \[nWeapons\]float64\{(.*)\}/);
check('jarak suara tembakan', WIDS.every((w, i) => +new RegExp(`${w}: (\\d+)`).exec(loud)[1] === LOUD[i]));

// ---------- isi peta
for (const seed of [3, 77, 901]) {
  const a = createArena(seed, { R: MAP.br, kind: 'br' }), n = {}; let all = 0, stuck = 0, up = 0;
  scatter(a, 'br', 1, mkRng(seed), (k, x, y, z) => { n[k] = (n[k] || 0) + 1; all++; if (y > 1) up++; if (a.blockedAt(x, z, 0.15, y + 0.3, y + 0.9) || Math.abs(a.floorAt(x, z, 0.1, y + 0.2) - y) > 0.05) stuck++; });
  const guns = WIDS.reduce((s, w) => s + (n[w] || 0), 0), strong = (n.ar || 0) + (n.dmr || 0);
  check(`peta ${seed}: barang sedikit, AMR tidak ada, cukup senjata untuk 50 orang`, all / a.buildings.length < 2 && !n.amr && guns > 80 && guns < 160 && strong / guns < 0.4, { rumah: a.buildings.length, barang: all, senjata: guns, kuat: strong, diLantaiAtas: up });
  check(`peta ${seed}: semua barang di atas lantai, tidak di dalam benda`, stuck === 0, stuck);
}

// ---------- mengambil
const fresh = (mode = 'br') => { const gun = new Gun({}), pl = { meds: 0, vest: newGear(0, VEST), helm: newGear(0, HELM) }; return { gun, pl, cur: loadout(mode, gun) }; };
let s = fresh();
check('battle royale mulai dengan tangan kosong', WEAPONS[s.cur].id === 'fist' && s.gun.own.filter(Boolean).length === 1 && s.gun.res.every((v) => !v));
check('amunisi tanpa senjata dibiarkan di tanah', take('ammo', s.gun, s.pl) === null);
check('senjata pertama terisi penuh dan dapat cadangan', take('smg', s.gun, s.pl) === 'SMG' && s.gun.ammo[4] === WEAPONS[4].mag && s.gun.res[4] === GIVE[4]);
check('amunisi hanya untuk senjata yang dibawa', take('ammo', s.gun, s.pl) && s.gun.res[4] === GIVE[4] * 2 && s.gun.res.every((v, i) => i === 4 || v === 0));
for (let i = 0; i < 9; i++) take('ammo', s.gun, s.pl);
check('cadangan ada batasnya, sisanya dibiarkan', s.gun.res[4] === CAP[4] && take('ammo', s.gun, s.pl) === null && take('smg', s.gun, s.pl) === null);
check('rompi lebih jelek ditolak, lebih bagus dipakai', take('vest2', s.gun, s.pl) && take('vest1', s.gun, s.pl) === null && take('vest3', s.gun, s.pl) && s.pl.vest.lv === 3);
for (let i = 0; i < 5; i++) take('med', s.gun, s.pl);
check('medkit paling banyak 5', s.pl.meds === 5 && take('med', s.gun, s.pl) === null);
s = fresh(); takeDrop(s.gun, s.pl);
check('paket suplai: AMR, rompi dan helm LV3', s.gun.own[3] && s.pl.vest.lv === 3 && s.pl.helm.lv === 3);
s = fresh('dm');
check('tarung kill mulai dengan pistol dan AR', s.cur === 1 && s.gun.own[0] && s.gun.own[1]);
check('senjata yang lebih berguna langsung dipegang', better('pistol', 'fist') && better('ar', 'smg') && !better('pistol', 'ar') && !better('ar', 'ar'));
const A = createArena(77, { R: MAP.br, kind: 'br' }), b = A.buildings.find((q) => q.nf > 2), got = [];
deathDrop(A, { x: b.cx, y: 3.2, z: b.cz, wid: 'dmr', meds: 1, vest: { lv: 2 }, helm: { lv: 0 } }, () => 0, (k, x, y, z) => got.push([k, y, x, z]));
check('bot tumbang di lantai 2: barangnya di lantai 2', got.length === 4 && got.every((g) => Math.abs(g[1] - 3.2) < 0.05), got.map((g) => g[0]));
got.length = 0; deathDrop(A, { x: b.cx, y: 0, z: b.cz, wid: 'fist', meds: 0, vest: { lv: 0 }, helm: { lv: 0 } }, () => 0, (k) => got.push(k));
check('bot tangan kosong tidak menjatuhkan apa pun', got.length === 0);
process.exit(fail ? 1 : 0);
