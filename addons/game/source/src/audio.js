// Audio sintetis (tanpa file). Tiap suara dibuat SEKALI dari noise + osilator lewat OfflineAudioContext, lalu tinggal diputar:
// satu suara = satu sumber + beberapa node ringan. Node yang selesai selalu dilepas (release) dan jumlahnya dibatasi, karena
// node yang dibiarkan tersambung terus dihitung oleh thread audio sampai suaranya putus-putus lalu hilang.
const RATE = 48000, MAX_VOICES = 28, STALL_MS = 2500;
let ctx = null, master = null, enabled = true, wanted = false;
const bank = {}; // nama -> [AudioBuffer]

// ---------------------------------------------------------------- resep suara (dipakai saat membuat, bukan saat main)
let cx = null, noiseBuf = null;
function noise(t, dur, o = {}) {
  const { type = 'bandpass', f = 1500, f2 = null, q = 0.8, gain = 0.5, attack = 0.002 } = o;
  const src = cx.createBufferSource();
  src.buffer = noiseBuf; src.loop = true;
  const bi = cx.createBiquadFilter();
  bi.type = type; bi.Q.value = q;
  bi.frequency.setValueAtTime(f, t);
  if (f2) bi.frequency.exponentialRampToValueAtTime(f2, t + dur);
  const g = cx.createGain();
  g.gain.setValueAtTime(0.0001, t);
  g.gain.linearRampToValueAtTime(gain, t + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  src.connect(bi); bi.connect(g); g.connect(cx.destination);
  src.start(t, Math.random() * 0.5); src.stop(t + dur + 0.03);
}

function tone(t, f1, f2, dur, o = {}) {
  const { type = 'sine', gain = 0.5, attack = 0.002 } = o;
  const osc = cx.createOscillator();
  osc.type = type;
  osc.frequency.setValueAtTime(f1, t);
  if (f2 !== f1) osc.frequency.exponentialRampToValueAtTime(Math.max(20, f2), t + dur);
  const g = cx.createGain();
  g.gain.setValueAtTime(0.0001, t);
  g.gain.linearRampToValueAtTime(gain, t + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  osc.connect(g); g.connect(cx.destination);
  osc.start(t); osc.stop(t + dur + 0.03);
}

function click(t, f = 3200, gain = 0.25) {
  noise(t, 0.025, { type: 'highpass', f, gain, q: 0.7 });
  tone(t, f * 0.4, f * 0.25, 0.03, { type: 'square', gain: gain * 0.35 });
}

const tri = (gain) => ({ gain, type: 'triangle' });
const clicks = (...l) => () => l.forEach(([t, f, g]) => click(t, f, g));
// nama: [panjang detik, pembuat, jumlah variasi]
const RECIPES = {
  ui: [0.11, () => tone(0, 520, 780, 0.07, tri(0.22))],
  tick: [0.1, () => tone(0, 880, 880, 0.06, { gain: 0.2, type: 'square' })],
  pistol: [0.16, () => { noise(0, 0.10, { f: 2800, f2: 900, q: 0.7, gain: 0.55 }); tone(0, 200, 62, 0.11, { gain: 0.55 }); noise(0, 0.03, { type: 'highpass', f: 4200, gain: 0.25 }); }, 3],
  ar: [0.15, () => { noise(0, 0.085, { f: 2000, f2: 700, q: 0.6, gain: 0.5 }); tone(0, 155, 52, 0.10, { gain: 0.5 }); noise(0, 0.025, { type: 'highpass', f: 4500, gain: 0.12 }); }, 3],
  shotgun: [0.4, () => { noise(0, 0.34, { type: 'lowpass', f: 4200, f2: 300, q: 0.5, gain: 0.9 }); tone(0, 115, 34, 0.30, { gain: 0.85 }); noise(0, 0.05, { type: 'highpass', f: 3000, gain: 0.3 }); }, 2],
  amr: [0.85, () => { noise(0, 0.65, { type: 'lowpass', f: 5200, f2: 200, q: 0.4, gain: 1.0 }); tone(0, 92, 24, 0.55, { gain: 1.0 }); noise(0, 0.06, { type: 'highpass', f: 2500, gain: 0.45 }); noise(0.24, 0.55, { type: 'lowpass', f: 900, f2: 180, gain: 0.32 }); }, 2],
  smg: [0.12, () => { noise(0, 0.065, { f: 2700, f2: 1000, q: 0.7, gain: 0.46 }); tone(0, 190, 70, 0.075, { gain: 0.42 }); noise(0, 0.02, { type: 'highpass', f: 5000, gain: 0.14 }); }, 3],
  revolver: [0.34, () => { noise(0, 0.24, { type: 'lowpass', f: 5000, f2: 420, q: 0.6, gain: 0.75 }); tone(0, 150, 44, 0.2, { gain: 0.7 }); noise(0, 0.04, { type: 'highpass', f: 3600, gain: 0.32 }); }, 2],
  dmr: [0.36, () => { noise(0, 0.2, { type: 'lowpass', f: 4600, f2: 380, q: 0.5, gain: 0.8 }); tone(0, 128, 40, 0.17, { gain: 0.72 }); noise(0, 0.035, { type: 'highpass', f: 3400, gain: 0.3 }); noise(0.1, 0.22, { type: 'lowpass', f: 1000, f2: 240, gain: 0.2 }); }, 2],
  fist: [0.2, () => noise(0, 0.17, { f: 420, f2: 1500, q: 1.1, gain: 0.36, attack: 0.05 }), 2],
  doorOpen: [0.42, () => { click(0, 1500, 0.22); noise(0.04, 0.3, { f: 260, f2: 620, q: 3, gain: 0.34, attack: 0.06 }); tone(0.06, 190, 250, 0.26, { gain: 0.07, type: 'sawtooth', attack: 0.05 }); }, 2],
  doorClose: [0.36, () => { noise(0, 0.16, { f: 560, f2: 260, q: 2.5, gain: 0.24, attack: 0.04 }); tone(0.14, 120, 52, 0.14, { gain: 0.6 }); noise(0.14, 0.12, { type: 'lowpass', f: 1500, f2: 300, gain: 0.5 }); click(0.16, 1900, 0.2); }, 2],
  echo: [0.6, () => noise(0, 0.55, { type: 'lowpass', f: 1100, f2: 160, gain: 0.3 })], // gema lapangan terbuka
  clickLow: [0.07, () => click(0, 1800, 0.3)],
  clickMid: [0.07, () => click(0, 2300, 0.28)],
  clickHigh: [0.07, () => click(0, 3400, 0.34)],
  cycleShotgun: [0.5, clicks([0.18, 1500, 0.3], [0.42, 1900, 0.32])],
  cycleAmr: [0.83, clicks([0.35, 1400, 0.34], [0.75, 1800, 0.36])],
  paper: [0.09, () => { noise(0, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.4 }); tone(0, 240, 120, 0.05, { gain: 0.25 }); }],
  bull: [0.13, () => { noise(0, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.35 }); tone(0, 880, 1320, 0.09, tri(0.22)); }],
  steel: [0.55, () => { tone(0, 1650, 1620, 0.42, { gain: 0.3 }); tone(0, 2740, 2700, 0.30, { gain: 0.17 }); tone(0, 980, 960, 0.5, { gain: 0.14 }); click(0, 4500, 0.2); }],
  head: [0.25, () => { noise(0, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.3 }); tone(0, 660, 990, 0.08, tri(0.26)); tone(0.07, 990, 1480, 0.14, tri(0.26)); }],
  clay: [0.2, () => { noise(0, 0.16, { type: 'highpass', f: 1800, f2: 5000, gain: 0.5 }); tone(0, 420, 190, 0.1, { gain: 0.3 }); tone(0.02, 1320, 1760, 0.12, tri(0.15)); }],
  launch: [0.26, () => { noise(0, 0.22, { f: 500, f2: 1800, q: 1.2, gain: 0.22, attack: 0.04 }); click(0, 2000, 0.25); }],
  go: [0.52, () => { tone(0, 523, 523, 0.25, tri(0.25)); tone(0, 784, 784, 0.25, tri(0.22)); tone(0.12, 1047, 1047, 0.35, tri(0.22)); }],
  end: [0.9, () => { tone(0, 784, 784, 0.18, tri(0.25)); tone(0.18, 659, 659, 0.18, tri(0.25)); tone(0.36, 523, 523, 0.5, tri(0.28)); }],
  record: [0.52, () => [523, 659, 784, 1047].forEach((f, i) => tone(i * 0.09, f, f, 0.2, tri(0.22)))],
  // peluru lewat dekat telinga: desing + retakan
  whiz: [0.2, () => { noise(0, 0.16, { f: 3800, f2: 1400, q: 2.2, gain: 0.55, attack: 0.02 }); noise(0, 0.02, { type: 'highpass', f: 5000, gain: 0.3 }); }, 2],
  stepRun: [0.11, () => { noise(0, 0.07, { type: 'lowpass', f: 900, f2: 240, q: 0.6, gain: 0.8 }); tone(0, 95, 55, 0.06, { gain: 0.35 }); }, 2],
  stepWalk: [0.11, () => { noise(0, 0.07, { type: 'lowpass', f: 650, f2: 240, q: 0.6, gain: 0.8 }); tone(0, 95, 55, 0.06, { gain: 0.35 }); }, 2],
  ownRun: [0.11, () => noise(0, 0.07, { type: 'lowpass', f: 850, f2: 230, q: 0.6, gain: 0.2 }), 3],
  ownWalk: [0.11, () => noise(0, 0.07, { type: 'lowpass', f: 600, f2: 230, q: 0.6, gain: 0.13 }), 3],
  fleshHead: [0.22, () => { noise(0, 0.04, { type: 'lowpass', f: 1500, f2: 500, gain: 0.35 }); tone(0, 1480, 1980, 0.07, tri(0.3)); tone(0.05, 2200, 2640, 0.13, tri(0.22)); }],
  flesh: [0.11, () => { noise(0, 0.05, { type: 'lowpass', f: 1200, f2: 380, gain: 0.35 }); tone(0, 360, 210, 0.07, tri(0.3)); }],
  kill: [0.52, () => { tone(0, 196, 98, 0.22, { gain: 0.42 }); tone(0.1, 262, 131, 0.24, { gain: 0.34 }); tone(0.18, 988, 988, 0.3, tri(0.18)); }],
  killHead: [0.56, () => tone(0.18, 1480, 1480, 0.34, tri(0.14))],
  hurt: [0.26, () => {
    tone(0, 150, 62, 0.16, { gain: 0.55 }); noise(0, 0.12, { type: 'lowpass', f: 1400, f2: 300, gain: 0.55 });
    const o = cx.createOscillator(), g = cx.createGain(), lp = cx.createBiquadFilter();
    o.type = 'sawtooth'; o.frequency.setValueAtTime(210, 0); o.frequency.exponentialRampToValueAtTime(110, 0.2);
    lp.type = 'lowpass'; lp.frequency.value = 700;
    g.gain.setValueAtTime(0.0001, 0); g.gain.linearRampToValueAtTime(0.18, 0.01); g.gain.exponentialRampToValueAtTime(0.0001, 0.22);
    o.connect(lp); lp.connect(g); g.connect(cx.destination); o.start(0); o.stop(0.25);
  }],
  heart: [0.42, () => { tone(0, 62, 44, 0.16, { gain: 0.6 }); tone(0.2, 56, 40, 0.18, { gain: 0.45 }); }],
  eliminated: [1.55, () => { [392, 330, 262].forEach((f, i) => tone(i * 0.2, f, f, 0.2, tri(0.26))); tone(0.6, 196, 98, 0.9, tri(0.34)); noise(0, 0.9, { type: 'lowpass', f: 900, f2: 90, gain: 0.35 }); }],
  win: [1.95, () => { [523, 659, 784, 1047, 1319].forEach((f, i) => { tone(i * 0.12, f, f, 0.5, tri(0.22)); tone(i * 0.12, f / 2, f / 2, 0.5, { gain: 0.16 }); }); tone(0.7, 1047, 1047, 1.2, tri(0.2)); tone(0.7, 1319, 1319, 1.2, tri(0.16)); }],
  pickup: [0.21, () => { tone(0, 660, 880, 0.07, tri(0.22)); tone(0.07, 990, 1320, 0.1, tri(0.22)); noise(0, 0.04, { type: 'highpass', f: 3000, gain: 0.12 }); }],
  heal: [0.47, () => [440, 554, 659, 880].forEach((f, i) => tone(i * 0.07, f, f * 1.02, 0.22, { gain: 0.2 }))],
  healStart: [0.34, () => { noise(0, 0.3, { f: 900, f2: 1900, q: 1.1, gain: 0.18, attack: 0.08 }); click(0.05, 1800, 0.22); }],
  siren: [1.7, () => { for (let i = 0; i < 4; i++) tone(i * 0.42, 560, 760, 0.38, { gain: 0.16, type: 'square' }); }],
  chute: [0.55, () => { noise(0, 0.5, { f: 400, f2: 2200, q: 0.9, gain: 0.5, attack: 0.05 }); tone(0.05, 70, 40, 0.4, { gain: 0.5 }); noise(0.18, 0.3, { type: 'lowpass', f: 700, f2: 200, gain: 0.35 }); }],
  land: [0.26, () => { tone(0, 100, 40, 0.22, { gain: 0.55 }); noise(0, 0.2, { type: 'lowpass', f: 1200, f2: 250, gain: 0.5 }); }],
  plane: [3.5, () => {
    const g = cx.createGain(), lp = cx.createBiquadFilter();
    lp.type = 'lowpass'; lp.frequency.setValueAtTime(380, 0); lp.frequency.linearRampToValueAtTime(160, 3.2);
    g.gain.setValueAtTime(0.0001, 0); g.gain.linearRampToValueAtTime(0.22, 0.3); g.gain.linearRampToValueAtTime(0.0001, 3.4);
    for (const [a, b] of [[58, 48], [61.5, 50.5]]) { const o = cx.createOscillator(); o.type = 'sawtooth'; o.frequency.setValueAtTime(a, 0); o.frequency.linearRampToValueAtTime(b, 3.2); o.connect(lp); o.start(0); o.stop(3.45); }
    lp.connect(g); g.connect(cx.destination);
    noise(0, 3.2, { type: 'lowpass', f: 500, f2: 200, gain: 0.25, attack: 0.4 });
  }],
};

async function bake() {
  const OAC = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  if (!OAC) return;
  for (const [name, [dur, make, n = 1]] of Object.entries(RECIPES)) {
    for (let i = 0; i < n; i++) {
      const c = new OAC(1, Math.ceil(dur * RATE), RATE);
      if (!noiseBuf) {
        noiseBuf = c.createBuffer(1, RATE, RATE);
        const d = noiseBuf.getChannelData(0);
        for (let k = 0; k < d.length; k++) d[k] = Math.random() * 2 - 1;
      }
      cx = c; make();
      const buf = await c.startRendering();
      (bank[name] = bank[name] || []).push(buf);
    }
  }
}
// dibuat sejak halaman dibuka (tidak perlu sentuhan pengguna), jadi sudah siap saat MULAI ditekan
export const ready = typeof window === 'undefined' ? Promise.resolve() : bake().catch((e) => console.warn('Suara gagal dibuat:', e));

// ---------------------------------------------------------------- keluaran
const voices = new Set(); // { src, nodes, end, level, far }
const clampN = (v, a, b) => Math.max(a, Math.min(b, v));

function open() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  ctx = new AC({ latencyHint: 'interactive' });
  const comp = ctx.createDynamicsCompressor();
  comp.threshold.value = -16; comp.ratio.value = 6; comp.attack.value = 0.002; comp.release.value = 0.12;
  // pembatas lembut: lurus sampai 0,7, lalu melengkung ke 1 supaya ledakan bertumpuk tidak pecah
  const soft = ctx.createWaveShaper(), N = 2049, curve = new Float32Array(N), pre = ctx.createGain();
  for (let i = 0; i < N; i++) { const x = ((i / (N - 1)) * 2 - 1) * 3, a = Math.abs(x); curve[i] = Math.sign(x) * (a < 0.7 ? a : 0.7 + 0.29 * Math.tanh((a - 0.7) / 0.29)); }
  soft.curve = curve; pre.gain.value = 1 / 3;
  master = ctx.createGain();
  master.gain.value = enabled ? 0.9 : 0;
  master.connect(comp); comp.connect(pre); pre.connect(soft); soft.connect(ctx.destination);
  const mine = ctx;
  ctx.onstatechange = () => { if (mine === ctx) keepAlive(); };
  clockAt = performance.now(); clock = -1;
}

function shut() {
  const old = ctx;
  voices.clear(); wind = null; ctx = null; master = null;
  if (old) { old.onstatechange = null; if (old.state !== 'closed') old.close().catch(() => { /* sudah mati */ }); }
}

// Browser bisa menghentikan suara di tengah main: perangkat audio diganti, laptop tidur, telepon masuk. Lanjutkan, dan kalau
// konteksnya mati atau jamnya macet, buat yang baru.
let clock = -1, clockAt = 0, patience = STALL_MS; // patience: makin lama tiap gagal, supaya tidak membuat konteks terus-menerus
function keepAlive() {
  if (!wanted || document.hidden) { clockAt = performance.now(); return; }
  const now = performance.now();
  if (ctx && ctx.state === 'running' && ctx.currentTime !== clock) { clock = ctx.currentTime; clockAt = now; patience = STALL_MS; return; }
  if (!ctx || ctx.state === 'closed' || now - clockAt > patience) {
    patience = Math.min(60000, patience * 2);
    const w = windK; shut(); open(); if (w !== null) { windOn(); windLevel(w); }
  }
  if (ctx && ctx.state !== 'running' && ctx.state !== 'closed') ctx.resume().catch(() => { /* dicoba lagi pada sentuhan berikutnya */ });
}

export function setEnabled(v) {
  enabled = v;
  if (master) master.gain.value = v ? 0.9 : 0;
}

export function unlock() {
  try {
    wanted = true;
    if (!ctx) open();
    if (ctx && ctx.state !== 'running') keepAlive();
  } catch (e) { console.warn('Audio tidak tersedia:', e); }
}

if (typeof window !== 'undefined') {
  // semua sentuhan, klik, dan tombol boleh menyalakan lagi suara yang terhenti (di laptop dulu tidak ada yang melakukannya)
  for (const n of ['pointerdown', 'touchend', 'mousedown', 'keydown']) window.addEventListener(n, () => { if (wanted && (!ctx || ctx.state !== 'running')) unlock(); }, { capture: true, passive: true });
  document.addEventListener('visibilitychange', () => { if (wanted && !document.hidden) { clockAt = performance.now(); unlock(); } });
  setInterval(() => { try { keepAlive(); } catch (e) { console.warn('Audio tidak bisa dipulihkan:', e); } }, 1000);
}

function ok() { return ctx && enabled && ctx.state === 'running'; }

function release(v) {
  if (!voices.delete(v)) return;
  v.src.onended = null;
  try { v.src.stop(); } catch (e) { /* sudah berhenti */ }
  v.src.disconnect(); v.nodes.forEach((n) => n.disconnect());
}

// tempat untuk suara baru: suara sendiri menggeser suara jauh yang paling pelan, suara jauh hanya menggeser yang lebih pelan darinya
function room(level, far) {
  const now = ctx.currentTime;
  for (const v of voices) if (v.end < now) release(v); // tidak bergantung pada event onended
  if (voices.size < (far ? MAX_VOICES - 8 : MAX_VOICES)) return true;
  let low = null;
  for (const v of voices) if (v.far && (!low || v.level < low.level)) low = v;
  if (!low) { if (far) return false; low = voices.values().next().value; } else if (far && low.level >= level) return false;
  release(low);
  return true;
}

// o: gain, at (tunda detik), rate, pan + cut (suara berposisi)
function play(name, o = {}) {
  const set = bank[name];
  if (!ok() || !set) return;
  const { gain = 1, at = 0, rate = 1, pan = 0, cut = 0, far = false } = o;
  if (!Number.isFinite(gain + at + rate + pan + cut) || !room(gain, far)) return;
  const src = ctx.createBufferSource(), g = ctx.createGain(), nodes = [g], t = ctx.currentTime + at;
  src.buffer = set[(Math.random() * set.length) | 0];
  src.playbackRate.value = rate; g.gain.value = gain;
  src.connect(g);
  let tail = g;
  if (cut) { const lp = ctx.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = cut; tail.connect(lp); nodes.push(lp); tail = lp; }
  if (pan && ctx.createStereoPanner) { const st = ctx.createStereoPanner(); st.pan.value = pan; tail.connect(st); nodes.push(st); tail = st; }
  tail.connect(master);
  const v = { src, nodes, end: t + src.buffer.duration / rate + 0.05, level: gain, far };
  src.onended = () => release(v);
  voices.add(v);
  src.start(t);
}
const vary = (k) => 1 + (Math.random() - 0.5) * k;

export function shot(kind) { play(kind, { rate: vary(0.05) }); }
export function reload(kind, dur) {
  if (kind === 'shotgun') { play('clickLow', { at: 0.05 }); return; }
  play('clickMid', { at: 0.12 });
  play('clickMid', { at: Math.max(0.4, dur - 0.55), rate: 1.12 });
  play('clickHigh', { at: Math.max(0.5, dur - 0.18) });
}
export function dry() { play('clickMid', { gain: 0.8 }); }
export function cycle(kind) { play(kind === 'amr' ? 'cycleAmr' : 'cycleShotgun'); }
export function hit(kind) { play(kind); }
export function launch() { play('launch'); }
export function ui() { play('ui'); }
export function tick() { play('tick'); }
export function go() { play('go'); }
export function end() { play('end'); }
export function record() { play('record'); }

// =====================================================================  MODE BATTLE: suara posisional
// jarak (volume + peredam frekuensi tinggi), kiri-kanan, depan-belakang
function spot(dist, pan = 0, front = 1, ref = 20, gain = 1) {
  const behind = front < 0 ? 0.5 + 0.5 * (1 + front) : 1;
  return { far: true, gain: clampN((ref / (ref + dist)) * gain, 0, 1.2), cut: Math.max(200, clampN(15000 / (1 + dist / 12), 420, 15000) * behind), pan: clampN(pan, -1, 1) * (0.55 + 0.45 * Math.min(1, dist / 6)) };
}

const REF = { pistol: 14, ar: 22, shotgun: 24, amr: 46, smg: 16, revolver: 20, dmr: 34, fist: 1.5 };
export function shotAt(kind, dist, pan = 0, front = 1) {
  if (!(dist <= (kind === 'fist' ? 14 : 310))) return;
  const s = spot(dist, pan, front, REF[kind] || 20), at = Math.min(0.75, dist / 340); // tunda rambat
  play(kind, { ...s, at, rate: vary(0.06) });
  // gema lapangan terbuka: terdengar bila jauh
  if (dist > 35) play('echo', { ...s, gain: s.gain * (kind === 'amr' ? 1.6 : 1), at: at + 0.16 + dist / 1100 });
}
export function door(open, dist, pan = 0) {
  if (!(dist <= 40)) return;
  play(open ? 'doorOpen' : 'doorClose', { ...spot(dist, pan, 1, 7, 0.9), rate: vary(0.1) });
}
export function whiz(pan = 0) { play('whiz', { ...spot(2, pan, 1, 1e6, 0.85), rate: vary(0.1) }); }
export function step(dist, pan = 0, run = false) {
  if (!(dist <= 34)) return;
  play(run ? 'stepRun' : 'stepWalk', { ...spot(dist, pan, 1, 5, run ? 0.5 : 0.34), rate: vary(0.12) });
}
export function stepSelf(run) { play(run ? 'ownRun' : 'ownWalk', { rate: vary(0.12) }); }

// penanda kena musuh / eliminasi / terluka
export function hitFlesh(head) { play(head ? 'fleshHead' : 'flesh'); }
export function kill(head) { play('kill'); if (head) play('killHead'); }
export function hurt(big) { play('hurt', { gain: big ? 1 : 0.75 }); }
export function heart() { play('heart'); }
export function eliminated() { play('eliminated'); }
export function win() { play('win'); }
export function pickup() { play('pickup'); }
export function heal() { play('heal'); }
export function healStart() { play('healStart'); }
export function siren() { play('siren'); }
export function chute() { play('chute'); }
export function land() { play('land'); }
export function plane() { play('plane'); }

// angin: loop derau yang bisa diatur besarnya
let wind = null, windK = null; // windK: besar angin yang diminta, supaya bisa dinyalakan lagi setelah konteks dibuat ulang
export function windOn() {
  if (windK === null) windK = 0;
  if (!ctx || !noiseBuf || wind) return;
  const src = ctx.createBufferSource(); src.buffer = noiseBuf; src.loop = true;
  const bp = ctx.createBiquadFilter(); bp.type = 'bandpass'; bp.frequency.value = 520; bp.Q.value = 0.5;
  const lfo = ctx.createOscillator(), lg = ctx.createGain(); lfo.frequency.value = 0.17; lg.gain.value = 140; lfo.connect(lg); lg.connect(bp.frequency);
  const g = ctx.createGain(); g.gain.value = 0.0001;
  src.connect(bp); bp.connect(g); g.connect(master);
  src.start(); lfo.start();
  wind = { src, lfo, lg, g, bp, k: -1 };
}
export function windLevel(k) {
  if (windK !== null) windK = k;
  if (!wind || !ctx || wind.k === k) return; // dipanggil tiap frame: hanya perubahan yang dikirim ke audio
  wind.k = k;
  wind.g.gain.setTargetAtTime(k * 0.2, ctx.currentTime, 0.4);
  wind.bp.frequency.setTargetAtTime(k > 0.6 ? 900 : 480, ctx.currentTime, 0.6);
}
export function windOff() {
  windK = null;
  if (!wind) return;
  const w = wind; wind = null;
  w.g.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.15);
  setTimeout(() => { w.src.stop(); w.lfo.stop(); [w.src, w.lfo, w.lg, w.bp, w.g].forEach((n) => n.disconnect()); }, 700);
}

// untuk tes
export const debug = () => ({ ctx, master, voices: voices.size, state: ctx && ctx.state, bank: Object.keys(bank).length, wind: !!wind });
