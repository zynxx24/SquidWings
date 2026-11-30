// Audio sintetis (tanpa file): semua suara dibuat dari noise + osilator lewat WebAudio.
let ctx = null, master = null, noiseBuf = null;
let enabled = true;

export function setEnabled(v) {
  enabled = v;
  if (master) master.gain.value = v ? 0.9 : 0;
}

export function unlock() {
  try {
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      ctx = new AC({ latencyHint: 'interactive' });
      const comp = ctx.createDynamicsCompressor();
      comp.threshold.value = -16; comp.ratio.value = 6; comp.attack.value = 0.002; comp.release.value = 0.12;
      master = ctx.createGain();
      master.gain.value = enabled ? 0.9 : 0;
      master.connect(comp); comp.connect(ctx.destination);
      noiseBuf = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
      const d = noiseBuf.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    }
    if (ctx.state === 'suspended') ctx.resume();
  } catch (e) { /* audio tidak tersedia */ }
}

function ok() { return ctx && enabled && ctx.state === 'running'; }

function noise(t, dur, o = {}) {
  const { type = 'bandpass', f = 1500, f2 = null, q = 0.8, gain = 0.5, attack = 0.002 } = o;
  const src = ctx.createBufferSource();
  src.buffer = noiseBuf;
  const bi = ctx.createBiquadFilter();
  bi.type = type; bi.Q.value = q;
  bi.frequency.setValueAtTime(f, t);
  if (f2) bi.frequency.exponentialRampToValueAtTime(f2, t + dur);
  const g = ctx.createGain();
  g.gain.setValueAtTime(0.0001, t);
  g.gain.linearRampToValueAtTime(gain, t + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  src.connect(bi); bi.connect(g); g.connect(o.dest || master);
  src.start(t, Math.random() * 0.5, dur + 0.03);
}

function tone(t, f1, f2, dur, o = {}) {
  const { type = 'sine', gain = 0.5, attack = 0.002 } = o;
  const osc = ctx.createOscillator();
  osc.type = type;
  osc.frequency.setValueAtTime(f1, t);
  if (f2 !== f1) osc.frequency.exponentialRampToValueAtTime(Math.max(20, f2), t + dur);
  const g = ctx.createGain();
  g.gain.setValueAtTime(0.0001, t);
  g.gain.linearRampToValueAtTime(gain, t + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
  osc.connect(g); g.connect(o.dest || master);
  osc.start(t); osc.stop(t + dur + 0.03);
}

function click(t, f = 3200, gain = 0.25) {
  noise(t, 0.025, { type: 'highpass', f, gain, q: 0.7 });
  tone(t, f * 0.4, f * 0.25, 0.03, { type: 'square', gain: gain * 0.35 });
}

export function shot(kind) {
  if (!ok()) return;
  const t = ctx.currentTime;
  switch (kind) {
    case 'pistol':
      noise(t, 0.10, { f: 2800, f2: 900, q: 0.7, gain: 0.55 });
      tone(t, 200, 62, 0.11, { gain: 0.55 });
      noise(t, 0.03, { type: 'highpass', f: 4200, gain: 0.25 });
      break;
    case 'ar':
      noise(t, 0.085, { f: 2000, f2: 700, q: 0.6, gain: 0.5 });
      tone(t, 155, 52, 0.10, { gain: 0.5 });
      break;
    case 'shotgun':
      noise(t, 0.34, { type: 'lowpass', f: 4200, f2: 300, q: 0.5, gain: 0.9 });
      tone(t, 115, 34, 0.30, { gain: 0.85 });
      noise(t, 0.05, { type: 'highpass', f: 3000, gain: 0.3 });
      break;
    case 'amr':
      noise(t, 0.65, { type: 'lowpass', f: 5200, f2: 200, q: 0.4, gain: 1.0 });
      tone(t, 92, 24, 0.55, { gain: 1.0 });
      noise(t, 0.06, { type: 'highpass', f: 2500, gain: 0.45 });
      noise(t + 0.24, 0.55, { type: 'lowpass', f: 900, f2: 180, gain: 0.32 }); // gema lapangan
      break;
  }
}

export function reload(kind, dur) {
  if (!ok()) return;
  const t = ctx.currentTime;
  if (kind === 'shotgun') { click(t + 0.05, 1800, 0.3); return; }
  click(t + 0.12, 2200, 0.28);
  click(t + Math.max(0.4, dur - 0.55), 2600, 0.3);
  click(t + Math.max(0.5, dur - 0.18), 3400, 0.34);
}

export function dry() { if (ok()) click(ctx.currentTime, 2400, 0.22); }
export function cycle(kind) {
  if (!ok()) return;
  const t = ctx.currentTime;
  if (kind === 'shotgun') { click(t + 0.18, 1500, 0.3); click(t + 0.42, 1900, 0.32); }
  if (kind === 'amr') { click(t + 0.35, 1400, 0.34); click(t + 0.75, 1800, 0.36); }
}

export function hit(kind) {
  if (!ok()) return;
  const t = ctx.currentTime;
  switch (kind) {
    case 'paper':
      noise(t, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.4 });
      tone(t, 240, 120, 0.05, { gain: 0.25 });
      break;
    case 'bull':
      noise(t, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.35 });
      tone(t, 880, 1320, 0.09, { gain: 0.22, type: 'triangle' });
      break;
    case 'steel':
      tone(t, 1650, 1620, 0.42, { gain: 0.3 });
      tone(t, 2740, 2700, 0.30, { gain: 0.17 });
      tone(t, 980, 960, 0.5, { gain: 0.14 });
      click(t, 4500, 0.2);
      break;
    case 'head':
      noise(t, 0.05, { type: 'lowpass', f: 900, f2: 300, gain: 0.3 });
      tone(t, 660, 990, 0.08, { gain: 0.26, type: 'triangle' });
      tone(t + 0.07, 990, 1480, 0.14, { gain: 0.26, type: 'triangle' });
      break;
    case 'clay':
      noise(t, 0.16, { type: 'highpass', f: 1800, f2: 5000, gain: 0.5 });
      tone(t, 420, 190, 0.1, { gain: 0.3 });
      tone(t + 0.02, 1320, 1760, 0.12, { gain: 0.15, type: 'triangle' });
      break;
  }
}

export function launch() {
  if (!ok()) return;
  const t = ctx.currentTime;
  noise(t, 0.22, { f: 500, f2: 1800, q: 1.2, gain: 0.22, attack: 0.04 });
  click(t, 2000, 0.25);
}

export function ui() { if (ok()) tone(ctx.currentTime, 520, 780, 0.07, { gain: 0.22, type: 'triangle' }); }
export function tick() { if (ok()) tone(ctx.currentTime, 880, 880, 0.06, { gain: 0.2, type: 'square' }); }
export function go() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 523, 523, 0.25, { gain: 0.25, type: 'triangle' });
  tone(t, 784, 784, 0.25, { gain: 0.22, type: 'triangle' });
  tone(t + 0.12, 1047, 1047, 0.35, { gain: 0.22, type: 'triangle' });
}
export function end() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 784, 784, 0.18, { gain: 0.25, type: 'triangle' });
  tone(t + 0.18, 659, 659, 0.18, { gain: 0.25, type: 'triangle' });
  tone(t + 0.36, 523, 523, 0.5, { gain: 0.28, type: 'triangle' });
}
export function record() {
  if (!ok()) return;
  const t = ctx.currentTime;
  [523, 659, 784, 1047].forEach((f, i) => tone(t + i * 0.09, f, f, 0.2, { gain: 0.22, type: 'triangle' }));
}

// =====================================================================  MODE BATTLE: suara posisional
const clampN = (v, a, b) => Math.max(a, Math.min(b, v));
let voices = 0, vT = 0;
function voice(dist) {
  const now = ctx.currentTime;
  if (now - vT > 0.12) { vT = now; voices = 0; }
  const lim = dist < 40 ? 16 : 9;
  if (voices >= lim) return false;
  voices++;
  return true;
}

// rantai suara 3D sederhana: jarak (volume + peredam frekuensi tinggi + tunda rambat), kiri-kanan, depan-belakang
function spatial(dist, pan = 0, front = 1, ref = 20, gain = 1) {
  const g = ctx.createGain();
  g.gain.value = clampN((ref / (ref + dist)) * gain, 0, 1.2);
  const lp = ctx.createBiquadFilter();
  lp.type = 'lowpass';
  const behind = front < 0 ? 0.5 + 0.5 * (1 + front) : 1;
  lp.frequency.value = clampN(15000 / (1 + dist / 12), 420, 15000) * behind;
  g.connect(lp);
  if (ctx.createStereoPanner) { const st = ctx.createStereoPanner(); st.pan.value = clampN(pan, -1, 1) * (0.55 + 0.45 * Math.min(1, dist / 6)); lp.connect(st); st.connect(master); }
  else lp.connect(master);
  return { dest: g, t: ctx.currentTime + Math.min(0.75, dist / 340) };
}

const REF = { pistol: 14, ar: 22, shotgun: 24, amr: 46 };
export function shotAt(kind, dist, pan = 0, front = 1) {
  if (!ok() || dist > 280 || !voice(dist)) return;
  const s = spatial(dist, pan, front, REF[kind] || 20);
  const t = s.t, o = (x) => Object.assign({ dest: s.dest }, x);
  switch (kind) {
    case 'pistol':
      noise(t, 0.10, o({ f: 2800, f2: 900, q: 0.7, gain: 0.55 }));
      tone(t, 200, 62, 0.11, o({ gain: 0.5 }));
      noise(t, 0.03, o({ type: 'highpass', f: 4200, gain: 0.25 }));
      break;
    case 'ar':
      noise(t, 0.085, o({ f: 2000, f2: 700, q: 0.6, gain: 0.5 }));
      tone(t, 155, 52, 0.10, o({ gain: 0.5 }));
      noise(t, 0.025, o({ type: 'highpass', f: 4500, gain: 0.2 }));
      break;
    case 'shotgun':
      noise(t, 0.34, o({ type: 'lowpass', f: 4200, f2: 300, q: 0.5, gain: 0.9 }));
      tone(t, 115, 34, 0.30, o({ gain: 0.8 }));
      break;
    case 'amr':
      noise(t, 0.6, o({ type: 'lowpass', f: 5200, f2: 200, q: 0.4, gain: 1.0 }));
      tone(t, 92, 24, 0.5, o({ gain: 1.0 }));
      noise(t, 0.05, o({ type: 'highpass', f: 2500, gain: 0.4 }));
      break;
  }
  // gema lapangan terbuka: terdengar bila jauh
  if (dist > 35) noise(t + 0.16 + dist / 1100, 0.55, o({ type: 'lowpass', f: 1100, f2: 160, gain: 0.3 + (kind === 'amr' ? 0.2 : 0) }));
}

// peluru lewat dekat telinga: desing + retakan
export function whiz(pan = 0) {
  if (!ok() || !voice(5)) return;
  const s = spatial(2, pan, 1, 1e6, 0.85), t = ctx.currentTime;
  noise(t, 0.16, { dest: s.dest, f: 3800, f2: 1400, q: 2.2, gain: 0.55, attack: 0.02 });
  noise(t, 0.02, { dest: s.dest, type: 'highpass', f: 5000, gain: 0.3 });
}

export function step(dist, pan = 0, run = false) {
  if (!ok() || dist > 34 || !voice(dist)) return;
  const s = spatial(dist, pan, 1, 5, run ? 0.5 : 0.34), t = ctx.currentTime;
  noise(t, 0.07, { dest: s.dest, type: 'lowpass', f: run ? 900 : 650, f2: 240, q: 0.6, gain: 0.8 });
  tone(t, 95, 55, 0.06, { dest: s.dest, gain: 0.35 });
}
export function stepSelf(run) {
  if (!ok()) return;
  const t = ctx.currentTime;
  noise(t, 0.07, { type: 'lowpass', f: run ? 850 : 600, f2: 230, q: 0.6, gain: run ? 0.2 : 0.13 });
}

// penanda kena musuh / eliminasi / terluka
export function hitFlesh(head) {
  if (!ok()) return;
  const t = ctx.currentTime;
  if (head) {
    noise(t, 0.04, { type: 'lowpass', f: 1500, f2: 500, gain: 0.35 });
    tone(t, 1480, 1980, 0.07, { gain: 0.3, type: 'triangle' });
    tone(t + 0.05, 2200, 2640, 0.13, { gain: 0.22, type: 'triangle' });
  } else {
    noise(t, 0.05, { type: 'lowpass', f: 1200, f2: 380, gain: 0.35 });
    tone(t, 360, 210, 0.07, { gain: 0.3, type: 'triangle' });
  }
}
export function kill(head) {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 196, 98, 0.22, { gain: 0.42 });
  tone(t + 0.1, 262, 131, 0.24, { gain: 0.34 });
  tone(t + 0.18, 988, 988, 0.3, { gain: 0.18, type: 'triangle' });
  if (head) tone(t + 0.18, 1480, 1480, 0.34, { gain: 0.14, type: 'triangle' });
}
export function hurt(big) {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 150, 62, 0.16, { gain: big ? 0.55 : 0.4 });
  noise(t, 0.12, { type: 'lowpass', f: 1400, f2: 300, gain: big ? 0.55 : 0.4 });
  const osc = ctx.createOscillator(), g = ctx.createGain(), lp = ctx.createBiquadFilter();
  osc.type = 'sawtooth'; osc.frequency.setValueAtTime(210, t); osc.frequency.exponentialRampToValueAtTime(110, t + 0.2);
  lp.type = 'lowpass'; lp.frequency.value = 700;
  g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.18, t + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
  osc.connect(lp); lp.connect(g); g.connect(master); osc.start(t); osc.stop(t + 0.25);
}
export function heart() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 62, 44, 0.16, { gain: 0.6 });
  tone(t + 0.2, 56, 40, 0.18, { gain: 0.45 });
}
export function eliminated() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 392, 392, 0.2, { gain: 0.26, type: 'triangle' });
  tone(t + 0.2, 330, 330, 0.2, { gain: 0.26, type: 'triangle' });
  tone(t + 0.4, 262, 262, 0.2, { gain: 0.26, type: 'triangle' });
  tone(t + 0.6, 196, 98, 0.9, { gain: 0.34, type: 'triangle' });
  noise(t, 0.9, { type: 'lowpass', f: 900, f2: 90, gain: 0.35 });
}
export function win() {
  if (!ok()) return;
  const t = ctx.currentTime;
  [523, 659, 784, 1047, 1319].forEach((f, i) => { tone(t + i * 0.12, f, f, 0.5, { gain: 0.22, type: 'triangle' }); tone(t + i * 0.12, f / 2, f / 2, 0.5, { gain: 0.16 }); });
  tone(t + 0.7, 1047, 1047, 1.2, { gain: 0.2, type: 'triangle' });
  tone(t + 0.7, 1319, 1319, 1.2, { gain: 0.16, type: 'triangle' });
}
export function pickup() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 660, 880, 0.07, { gain: 0.22, type: 'triangle' });
  tone(t + 0.07, 990, 1320, 0.1, { gain: 0.22, type: 'triangle' });
  noise(t, 0.04, { type: 'highpass', f: 3000, gain: 0.12 });
}
export function heal() {
  if (!ok()) return;
  const t = ctx.currentTime;
  [440, 554, 659, 880].forEach((f, i) => tone(t + i * 0.07, f, f * 1.02, 0.22, { gain: 0.2, type: 'sine' }));
}
export function healStart() {
  if (!ok()) return;
  const t = ctx.currentTime;
  noise(t, 0.3, { f: 900, f2: 1900, q: 1.1, gain: 0.18, attack: 0.08 });
  click(t + 0.05, 1800, 0.22);
}
export function siren() {
  if (!ok()) return;
  const t = ctx.currentTime;
  for (let i = 0; i < 4; i++) tone(t + i * 0.42, 560, 760, 0.38, { gain: 0.16, type: 'square' });
}
export function chute() {
  if (!ok()) return;
  const t = ctx.currentTime;
  noise(t, 0.5, { f: 400, f2: 2200, q: 0.9, gain: 0.5, attack: 0.05 });
  tone(t + 0.05, 70, 40, 0.4, { gain: 0.5 });
  noise(t + 0.18, 0.3, { type: 'lowpass', f: 700, f2: 200, gain: 0.35 });
}
export function land() {
  if (!ok()) return;
  const t = ctx.currentTime;
  tone(t, 100, 40, 0.22, { gain: 0.55 });
  noise(t, 0.2, { type: 'lowpass', f: 1200, f2: 250, gain: 0.5 });
}
export function plane() {
  if (!ok()) return;
  const t = ctx.currentTime;
  const osc = ctx.createOscillator(), osc2 = ctx.createOscillator(), g = ctx.createGain(), lp = ctx.createBiquadFilter();
  osc.type = 'sawtooth'; osc2.type = 'sawtooth';
  osc.frequency.setValueAtTime(58, t); osc2.frequency.setValueAtTime(61.5, t);
  osc.frequency.linearRampToValueAtTime(48, t + 3.2); osc2.frequency.linearRampToValueAtTime(50.5, t + 3.2);
  lp.type = 'lowpass'; lp.frequency.setValueAtTime(380, t); lp.frequency.linearRampToValueAtTime(160, t + 3.2);
  g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.22, t + 0.3); g.gain.linearRampToValueAtTime(0.0001, t + 3.4);
  osc.connect(lp); osc2.connect(lp); lp.connect(g); g.connect(master);
  osc.start(t); osc2.start(t); osc.stop(t + 3.5); osc2.stop(t + 3.5);
  noise(t, 3.2, { type: 'lowpass', f: 500, f2: 200, gain: 0.25, attack: 0.4 });
}

// angin: loop derau yang bisa diatur besarnya
let wind = null;
export function windOn() {
  if (!ctx || !noiseBuf) return;
  if (wind) return;
  const src = ctx.createBufferSource(); src.buffer = noiseBuf; src.loop = true;
  const bp = ctx.createBiquadFilter(); bp.type = 'bandpass'; bp.frequency.value = 520; bp.Q.value = 0.5;
  const lfo = ctx.createOscillator(), lg = ctx.createGain(); lfo.frequency.value = 0.17; lg.gain.value = 140; lfo.connect(lg); lg.connect(bp.frequency);
  const g = ctx.createGain(); g.gain.value = 0.0001;
  src.connect(bp); bp.connect(g); g.connect(master);
  src.start(); lfo.start();
  wind = { src, lfo, g, bp };
}
export function windLevel(k) {
  if (!wind || !ctx) return;
  wind.g.gain.setTargetAtTime(enabled ? k * 0.2 : 0.0001, ctx.currentTime, 0.4);
  wind.bp.frequency.setTargetAtTime(k > 0.6 ? 900 : 480, ctx.currentTime, 0.6);
}
export function windOff() {
  if (!wind) return;
  const w = wind; wind = null;
  try { w.g.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.15); setTimeout(() => { try { w.src.stop(); w.lfo.stop(); } catch (e) { /* abaikan */ } }, 700); } catch (e) { /* abaikan */ }
}
