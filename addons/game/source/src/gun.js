// Keadaan senjata pemain: satu tempat untuk lari, bidik, isi ulang, ganti senjata, tembak, sebaran, dan recoil.
// Tanpa DOM dan tanpa Three.js, jadi semua kombinasi tombol bisa diuji di Node (tests/gun_test.mjs).
//
// Aturan yang tidak boleh dilanggar:
//  - peluru hanya keluar saat laras sudah lurus: tidak sedang lari, isi ulang, ganti senjata, melihat-lihat senjata, atau memakai medkit
//  - membidik dan isi ulang tidak pernah bersamaan; bidikan yang masih diminta kembali sendiri setelah selesai
//  - menembak, membidik, dan isi ulang menghentikan lari
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const lerp = (a, b, t) => a + (b - a) * t;
const ease = (t) => t * t * (3 - 2 * t);

// kickP/kickY: naik dan geser bidikan per tembakan (rad); climb: jumlah tembakan sebelum naiknya melandai; kickMax: batas naik
// moveSp/airSp: sebaran tambahan saat bergerak dan di udara; slow: kecepatan jalan selama menembak
// cycle: pompa atau baut digerakkan sesudah tiap tembakan (bagian dari interval), eject: detik selongsongnya keluar
// melee: tangan kosong, tanpa peluru, bidikan, dan isi ulang. Urutannya sama dengan WIDS di ai.js dan server.
export const WEAPONS = [
  {
    id: 'pistol', name: 'PISTOL', mag: 12, auto: false, interval: 0.17, pellets: 1,
    base: 0.010, adsMul: 0.35, bloomShot: 0.008, bloomMax: 0.04, bloomRec: 0.08, moveSp: 0.012, airSp: 0.045,
    kickP: 0.021, kickY: 0.004, climb: 4, kickMax: 0.1, kickRec: 9, slow: 0.85, zooms: [1.5], reload: 1.15,
    pen: 1, ptsMul: 1, boardMul: 1, hole: 0.011, vib: 12, tracerW: 0.014, flash: 0.55,
  },
  {
    id: 'ar', name: 'AR', mag: 30, auto: true, interval: 0.095, pellets: 1,
    base: 0.013, adsMul: 0.4, bloomShot: 0.0035, bloomMax: 0.05, bloomRec: 0.09, moveSp: 0.02, airSp: 0.06,
    kickP: 0.0115, kickY: 0.009, climb: 9, kickMax: 0.15, kickRec: 7, slow: 0.72, zooms: [2, 3, 4], reload: 1.9,
    pen: 1, ptsMul: 1, boardMul: 1, hole: 0.010, vib: 8, tracerW: 0.014, flash: 0.7,
  },
  {
    id: 'shotgun', name: 'SHOTGUN', mag: 6, auto: false, interval: 0.85, pellets: 8,
    base: 0.034, adsMul: 0.7, bloomShot: 0, bloomMax: 0, bloomRec: 0.1, moveSp: 0.01, airSp: 0.03,
    kickP: 0.065, kickY: 0.012, climb: 2, kickMax: 0.12, kickRec: 6, slow: 0.75, zooms: [1.4], reload: 0.46, perShell: true,
    pen: 1, ptsMul: 1, boardMul: 0.4, hole: 0.008, vib: 40, tracerW: 0.012, flash: 1.15, shell: 'red', cycle: 0.75, eject: 0.3,
  },
  {
    id: 'amr', name: 'AMR', mag: 5, auto: false, interval: 1.35, pellets: 1,
    base: 0.04, adsMul: 0.035, bloomShot: 0, bloomMax: 0, bloomRec: 0.1, moveSp: 0.05, airSp: 0.1,
    kickP: 0.085, kickY: 0.014, climb: 1, kickMax: 0.13, kickRec: 5, slow: 0.6, zooms: [4, 8], reload: 2.6,
    pen: 3, ptsMul: 1.25, boardMul: 1.25, hole: 0.02, vib: 60, tracerW: 0.035, flash: 1.5, shell: 'brass', cycle: 0.8, eject: 0.35,
  },
  {
    id: 'smg', name: 'SMG', mag: 32, auto: true, interval: 0.075, pellets: 1,
    base: 0.018, adsMul: 0.5, bloomShot: 0.003, bloomMax: 0.05, bloomRec: 0.1, moveSp: 0.012, airSp: 0.05,
    kickP: 0.0085, kickY: 0.01, climb: 8, kickMax: 0.12, kickRec: 8, slow: 0.85, zooms: [1.5, 2], reload: 1.6,
    pen: 1, ptsMul: 1, boardMul: 1, hole: 0.009, vib: 7, tracerW: 0.012, flash: 0.6,
  },
  {
    id: 'revolver', name: 'REVOLVER', mag: 6, auto: false, interval: 0.4, pellets: 1,
    base: 0.011, adsMul: 0.3, bloomShot: 0.012, bloomMax: 0.03, bloomRec: 0.08, moveSp: 0.016, airSp: 0.055,
    kickP: 0.05, kickY: 0.008, climb: 2, kickMax: 0.12, kickRec: 7, slow: 0.8, zooms: [1.5], reload: 2.0,
    pen: 1, ptsMul: 1.1, boardMul: 1.1, hole: 0.014, vib: 24, tracerW: 0.018, flash: 0.95, shell: 'none',
  },
  {
    id: 'dmr', name: 'DMR', mag: 12, auto: false, interval: 0.27, pellets: 1,
    base: 0.022, adsMul: 0.06, bloomShot: 0.004, bloomMax: 0.016, bloomRec: 0.05, moveSp: 0.035, airSp: 0.05,
    kickP: 0.034, kickY: 0.006, climb: 3, kickMax: 0.12, kickRec: 6, slow: 0.65, zooms: [4, 6], reload: 2.2,
    pen: 1, ptsMul: 1.1, boardMul: 1.1, hole: 0.013, vib: 22, tracerW: 0.02, flash: 0.9,
  },
  {
    id: 'fist', name: 'TINJU', mag: 1, auto: true, interval: 0.5, pellets: 1, melee: true,
    base: 0.01, adsMul: 1, bloomShot: 0, bloomMax: 0, bloomRec: 0.1, moveSp: 0, airSp: 0,
    kickP: 0.006, kickY: 0.006, climb: 1, kickMax: 0.02, kickRec: 10, slow: 0.9, zooms: [1], reload: 1,
    pen: 1, ptsMul: 0, boardMul: 0, hole: 0, vib: 14, tracerW: 0, flash: 0, shell: 'none',
  },
];
export const FIST = WEAPONS.length - 1;

export const ADS_T = 0.17, SWITCH_T = 0.38, LOOK_T = 3.2;
const RAISE_T = 0.11, LOWER_T = 0.2;   // dari pose lari ke siap tembak, dan sebaliknya
const CLICK_T = 0.22;                  // klik yang datang sedikit terlalu cepat tetap dihitung
const FIRE_HOLD = 0.28;                // selama ini setelah tembakan terakhir pemain belum lari lagi
const RUN = 6.4, WALK = 4.3, CROUCH = 2.2, QUIET = 2.6;

// H: shoot(w) peluru keluar, dry() klik kosong, reload(i, mulai) mulai isi atau satu peluru masuk, changed() HUD perlu digambar ulang
export class Gun {
  constructor(H, rnd = Math.random) {
    this.H = H; this.rnd = rnd;
    this.ammo = WEAPONS.map((w) => w.mag); this.res = WEAPONS.map(() => 0); this.own = WEAPONS.map((w, i) => i === 0);
    this.endless = true;   // lapangan tembak: cadangan tidak habis
    this.kickMul = 1;      // HP: recoil sedikit lebih ringan
    this.hold = false;     // klik kanan ditahan
    this.cur = 0; this.clear();
  }
  get w() { return WEAPONS[this.cur]; }
  get switching() { return this.swT > 0; }
  get want() { return (this.hold || this.tog) && !this.w.melee; }
  get firing() { return this.shotT < FIRE_HOLD || this.wantT > 0; }
  // laras lurus ke depan dan tangan di gagang
  get ready() { return !this.reloading && !this.healing && this.swT <= 0 && this.runP <= 0 && this.relP <= 0 && this.lookP <= 0; }

  // keadaan awal: mulai ronde atau muncul lagi
  clear() {
    Object.assign(this, { ads: false, adsT: 0, tog: false, cd: 0, click: 0, wantT: 0, shotT: 9, bloom: 0, burst: 0, reloading: false, reloadT: 0, relP: 0, autoReload: false,
      cycleT: -1, cycleDur: 1, swT: 0, lookT: -1, lookP: 0, runP: 0, airP: 0, sprinting: false, healing: false, tp: 0, ty: 0, rp: 0, ry: 0 });
  }
  use(i) { this.cur = i; this.clear(); }
  full() { WEAPONS.forEach((w, i) => { this.ammo[i] = w.mag; }); }
  // tangan dipakai hal lain (medkit) atau pemain tumbang
  stop() { Object.assign(this, { reloading: false, autoReload: false, ads: false, tog: false, click: 0, wantT: 0, sprinting: false }); }
  inspect() { if (this.ready && !this.want && !this.sprinting && this.lookT < 0) this.lookT = 0; }
  toggleAim() { if (this.w.melee) return; this.tog = !this.want; if (!this.tog) this.hold = false; this.H.changed(); }
  holdAim(on) { if (this.hold === on && !(this.tog && !on)) return; this.hold = on; if (!on) this.tog = false; this.H.changed(); }

  select(i) {
    if (i === this.cur) return false;
    this.stop();
    Object.assign(this, { cur: i, cycleT: -1, bloom: 0, burst: 0, swT: SWITCH_T, cd: Math.max(this.cd, 0.3) });
    return true;
  }

  startReload() {
    const i = this.cur;
    if (this.w.melee || this.reloading || this.healing || this.swT > 0 || this.ammo[i] >= this.w.mag || (!this.endless && this.res[i] <= 0)) return false;
    if (this.cycleT >= 0) { this.autoReload = true; return false; } // selesaikan pompa atau baut dulu
    Object.assign(this, { reloading: true, reloadT: 0, ads: false, sprinting: false, autoReload: false, click: 0 });
    this.H.reload(i, true); this.H.changed();
    return true;
  }
  load(n) { const i = this.cur; n = Math.min(n, this.w.mag - this.ammo[i], this.endless ? 99 : this.res[i]); this.ammo[i] += n; if (!this.endless) this.res[i] -= n; }
  reloadTick(dt) {
    const w = this.w, i = this.cur;
    this.reloadT += dt;
    if (this.reloadT < w.reload) return;
    if (!w.perShell) { this.load(w.mag); this.reloading = false; this.relP = 0; this.H.changed(); return; }
    this.reloadT -= w.reload; this.load(1);
    if (this.ammo[i] >= w.mag || (!this.endless && this.res[i] <= 0)) this.reloading = false; else this.H.reload(i, false);
    this.H.changed();
  }

  // Dipanggil sebelum gerak. c: { run: arah dan tombol mengizinkan lari, fire, alive }
  plan(c) {
    if (c.fire && c.alive && !this.reloading) this.wantT = Math.max(this.wantT, 0.05);
    this.sprinting = !!(c.run && c.alive && !this.want && !this.reloading && !this.healing && !this.firing);
    return this.sprinting;
  }
  // kecepatan jalan saat ini (m/detik)
  pace(crouch, quiet) {
    const a = ease(this.adsT), base = crouch ? CROUCH : quiet ? QUIET : this.sprinting ? RUN : WALK;
    return base * (1 - 0.45 * a) * (this.healing ? 0.4 : 1) * (this.firing ? lerp(this.w.slow, 0.9, a) : 1);
  }

  // Dipanggil sesudah gerak, sebelum menembak. c: { live, healing, air, aim: boleh membidik }
  settle(dt, c) {
    this.healing = !!c.healing;
    this.shotT += dt; this.wantT = Math.max(0, this.wantT - dt); this.click = Math.max(0, this.click - dt); this.swT = Math.max(0, this.swT - dt);
    // magasin kosong selalu diisi sendiri, juga kalau isi ulang sebelumnya terpotong ganti senjata atau medkit
    if ((this.autoReload || this.ammo[this.cur] === 0) && !this.w.melee && c.live && this.cd <= 0 && this.cycleT < 0) { this.autoReload = false; this.startReload(); }
    const was = this.ads;
    this.ads = this.want && c.aim && !this.healing && !this.reloading && this.swT <= 0;
    if (this.ads !== was) this.H.changed();
    this.adsT = clamp(this.adsT + (this.ads ? dt : -dt) / ADS_T, 0, 1);
    this.runP = clamp(this.runP + (this.sprinting && this.swT <= 0 ? dt / LOWER_T : -dt / RAISE_T), 0, 1);
    this.relP = clamp(this.relP + (this.reloading ? dt / 0.1 : -dt / 0.1), 0, 1);
    if (this.lookT >= 0 && ((this.lookT += dt / LOOK_T) >= 1 || this.want || this.sprinting || this.reloading || this.healing || this.swT > 0 || this.wantT > 0)) this.lookT = -1;
    this.lookP = clamp(this.lookP + (this.lookT >= 0 ? dt : -dt) / 0.1, 0, 1);
    this.airP = clamp(this.airP + (c.air ? dt / 0.06 : -dt / 0.18), 0, 1);

    // recoil: bidikan mengejar titik yang didorong tembakan, dan baru turun setelah berhenti menembak
    const w = this.w;
    if (this.shotT > Math.min(0.16, w.interval * 1.3)) {
      const k = Math.exp(-dt * w.kickRec); this.tp *= k; this.ty *= k;
      this.burst = Math.max(0, this.burst - dt * 14);
    }
    const f = 1 - Math.exp(-dt * 38);
    this.rp += (this.tp - this.rp) * f; this.ry += (this.ty - this.ry) * f;
    this.bloom = Math.max(0, this.bloom - w.bloomRec * dt);
  }

  // Pemain menarik bidikan melawan recoil: tarikan itu menghapus recoil lebih dulu, jadi setelah berhenti menembak
  // bidikan tidak turun melewati sasaran. Mengembalikan sisa gerak untuk arah pandang.
  counter(d, axis) {
    const t = axis ? 'ty' : 'tp', r = axis ? 'ry' : 'rp', v = this[t], now = this[r];
    if (!v || !now || d * v >= 0 || v * now < 0) return d;
    const use = Math.sign(v) * Math.min(Math.abs(v), Math.abs(now), Math.abs(d));
    this[t] -= use; this[r] -= use;
    return d + use;
  }
  // dorongan dari luar (kena tembak)
  punch(p, y) { this.tp += p; this.ty += y; }

  // c: { live, fire: pelatuk ditahan, edge: baru ditekan, auto: tembak otomatis, crouch, move, zoom }
  trigger(dt, c) {
    this.cd = Math.max(this.cd - dt, -0.03);
    if (this.cycleT >= 0) { this.cycleT += dt; if (this.cycleT >= this.cycleDur) this.cycleT = -1; }
    if (this.reloading) this.reloadTick(dt);
    if (!c.live) { this.click = 0; return; }
    if (c.edge && (this.cd < 0.16 || !this.ready)) this.click = CLICK_T;
    if (!(this.click > 0 || c.auto || (this.w.auto && c.fire))) return;
    this.tryFire(c);
  }
  tryFire(c) {
    const w = this.w;
    if (this.reloading && w.perShell && this.ammo[this.cur] > 0) { this.reloading = false; this.click = CLICK_T; this.H.changed(); } // hentikan isi ulang untuk menembak
    if (!this.reloading) this.wantT = Math.max(this.wantT, 0.12); // laras diangkat dulu
    if (!this.ready || this.sprinting || this.cd > 0) return false;
    if (!w.melee && this.ammo[this.cur] <= 0) { if (this.click > 0) this.H.dry(); this.click = 0; this.cd = 0.2; return false; }
    if (!w.melee) this.ammo[this.cur]--;
    this.click = 0;
    this.H.shoot(w);
    this.recoil(c); this.cd += w.interval; this.shotT = 0;
    this.bloom = Math.min(w.bloomMax, this.bloom + w.bloomShot);
    if (w.cycle) { this.cycleT = 0; this.cycleDur = w.interval * w.cycle; }
    this.H.changed();
    return true;
  }
  // naik dulu, lalu mengayun ke samping dengan pola yang sama tiap kali, supaya bisa dipelajari
  recoil(c) {
    const w = this.w, n = Math.round(this.burst), r = () => this.rnd() * 2 - 1;
    const k = this.kickMul * lerp(1, 0.85 / (c.zoom || 1) ** 0.45, ease(this.adsT)) * (1 - 0.2 * (c.crouch || 0)) * (1 + 0.35 * this.airP + 0.1 * (c.move || 0));
    const up = w.kickP * k * (n < w.climb ? 1 : 0.3) * (1 + 0.12 * r());
    this.tp = Math.min(this.tp + up, Math.max(this.tp, w.kickMax * this.kickMul));
    this.ty = clamp(this.ty + w.kickY * k * (w.auto && n >= 3 ? Math.sin((n - 3) * 0.55) + 0.2 * r() : 0.6 * r()), -0.07, 0.07);
    this.burst = n + 1;
  }
  // sebaran peluru (rad). Lari dan lompat membuat tembakan meleset walaupun membidik.
  spread(move, crouch) {
    const w = this.w, a = ease(this.adsT);
    return (w.base + this.bloom) * lerp(1, w.adsMul, a) * (1 - 0.3 * crouch) + w.moveSp * move * lerp(1, 0.5, a) * (1 - 0.4 * crouch) + w.airSp * this.airP * lerp(1, 0.75, a);
  }
}
