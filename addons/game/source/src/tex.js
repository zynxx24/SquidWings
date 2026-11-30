import * as THREE from 'three';

// Palet riso: kertas krem, tinta indigo-hitam, ultramarine, jingga, pink.
// Arah g04-6b3d54: kertas lavender, tinta arang, ungu dan biru. Pink, kuning, hijau tetap sebagai warna sinyal target.
export const PAL = {
  paper: '#d6e1ff', cream: '#f4f7ff', ink: '#1e212b', blue: '#627acf', orange: '#8c55c1',
  pink: '#ff8fb8', yellow: '#ffd23f', teal: '#16a596', horizon: '#f6e0c2',
};
export const HEX = {
  paper: 0xd6e1ff, cream: 0xf4f7ff, ink: 0x1e212b, blue: 0x627acf, orange: 0x8c55c1,
  pink: 0xff8fb8, yellow: 0xffd23f, teal: 0x16a596, horizon: 0xf6e0c2,
};
export const FONT_D = '"Fraunces", Georgia, serif';
export const FONT_M = '"Plus Jakarta Sans", system-ui, sans-serif';
const TAU = Math.PI * 2;

export function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function cv(w, h) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  return [c, c.getContext('2d')];
}

function toTex(c, { repeat = null, aniso = 1 } = {}) {
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = aniso;
  if (repeat) {
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.repeat.set(repeat[0], repeat[1]);
  }
  return t;
}

export function toonGradient() {
  const d = new Uint8Array([85, 165, 255]);
  const t = new THREE.DataTexture(d, 3, 1, THREE.RedFormat);
  t.minFilter = t.magFilter = THREE.NearestFilter;
  t.generateMipmaps = false;
  t.needsUpdate = true;
  return t;
}

export function halftoneTex(bg, dot, { size = 128, step = 16, repeat = [1, 1], r = 0.22, aniso = 4 } = {}) {
  const [c, g] = cv(size, size);
  g.fillStyle = bg; g.fillRect(0, 0, size, size);
  g.fillStyle = dot;
  const n = size / step;
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      const cx = x * step + step / 2 + (y % 2) * step / 2;
      const cy = y * step + step / 2;
      for (const ox of [0, -size]) {
        g.beginPath(); g.arc(cx + ox, cy, step * r, 0, TAU); g.fill();
      }
    }
  }
  return toTex(c, { repeat, aniso });
}

export function groundTex() {
  const size = 128;
  const [c, g] = cv(size, size);
  g.fillStyle = PAL.paper; g.fillRect(0, 0, size, size);
  const R = rng(7);
  for (let i = 0; i < 22; i++) {
    g.fillStyle = i % 3 ? 'rgba(255,90,42,0.20)' : 'rgba(45,63,224,0.13)';
    g.beginPath(); g.arc(R() * size, R() * size, 1 + R() * 2.2, 0, TAU); g.fill();
  }
  return toTex(c, { repeat: [528, 528], aniso: 4 }); // kepadatan sama dengan tanah 1000 m lama
}

export function skyTex() {
  const [c, g] = cv(4, 256);
  const gr = g.createLinearGradient(0, 0, 0, 256);
  gr.addColorStop(0, '#ff6f55');
  gr.addColorStop(0.22, '#ff9a79');
  gr.addColorStop(0.40, '#ffc9a6');
  gr.addColorStop(0.5, PAL.horizon);
  gr.addColorStop(1, PAL.horizon);
  g.fillStyle = gr; g.fillRect(0, 0, 4, 256);
  const t = toTex(c);
  t.magFilter = THREE.LinearFilter;
  return t;
}

export function labelTex(text, w, h, bg, fg, font) {
  const [c, g] = cv(w, h);
  g.fillStyle = bg; g.fillRect(0, 0, w, h);
  g.fillStyle = PAL.orange; g.fillRect(0, h - h * 0.12, w, h * 0.12);
  g.fillStyle = fg;
  g.font = font;
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(text, w / 2, h * 0.46);
  return toTex(c, { aniso: 4 });
}

export function wordmarkTex() {
  const W = 2048, H = 512;
  const [c, g] = cv(W, H);
  g.fillStyle = PAL.ink; g.fillRect(0, 0, W, H);
  g.fillStyle = 'rgba(45,63,224,0.85)';
  const step = 28;
  for (let y = 0; y < H / step + 1; y++) {
    for (let x = 0; x < W / step + 1; x++) {
      const rr = 3 + 6 * (y / (H / step));
      g.beginPath(); g.arc(x * step + (y % 2) * step / 2, y * step, rr, 0, TAU); g.fill();
    }
  }
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.font = `700 300px ${FONT_D}`;
  g.fillStyle = PAL.blue; g.fillText('RISO RANGE', W / 2 + 22, H * 0.46 + 20);
  g.fillStyle = PAL.orange; g.fillText('RISO RANGE', W / 2 + 11, H * 0.46 + 10);
  g.fillStyle = PAL.cream; g.fillText('RISO RANGE', W / 2, H * 0.46);
  g.font = `700 44px ${FONT_M}`;
  g.fillStyle = PAL.pink;
  g.fillText('LAPANGAN TEMBAK  ·  JARAK 120 M  ·  56', W / 2, H * 0.9);
  return toTex(c, { aniso: 4 });
}

// papan tembak
function mkSkin(px, drawFn) {
  const [canvas, ctx] = cv(px, px);
  const tex = toTex(canvas, { aniso: 4 });
  const skin = {
    px, canvas, ctx, tex,
    reprint() { ctx.clearRect(0, 0, px, px); drawFn(ctx, px); tex.needsUpdate = true; },
  };
  ctx.clearRect(0, 0, px, px); drawFn(ctx, px);
  return skin;
}

function drawBullseye(g, px) {
  const cx = px / 2, cy = px / 2, R = px * 0.46;
  const disc = (x, y, r, col) => { g.fillStyle = col; g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill(); };
  disc(cx + px * 0.02, cy + px * 0.016, R, PAL.blue);   // bayangan salah-registrasi
  disc(cx, cy, R, PAL.paper);
  disc(cx, cy, R * 0.7, PAL.orange);
  disc(cx, cy, R * 0.4, PAL.ink);
  g.lineWidth = Math.max(1.5, px * 0.0055);
  for (let k = 1; k <= 10; k++) {
    g.strokeStyle = k <= 4 ? PAL.paper : PAL.ink;
    g.beginPath(); g.arc(cx, cy, R * k / 10, 0, TAU); g.stroke();
  }
  disc(cx, cy, R * 0.05, PAL.paper);
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.font = `700 ${Math.round(px * 0.032)}px ${FONT_M}`;
  for (let k = 1; k <= 9; k++) {
    const rr = R * (10.5 - k) / 10;
    g.fillStyle = (10 - k) / 10 < 0.4 ? PAL.paper : PAL.ink;
    g.fillText(String(k), cx, cy - rr);
  }
}

export function makeBullseye(px = 512) {
  const skin = mkSkin(px, drawBullseye);
  skin.R = 0.46; // fraksi radius papan terhadap lebar kanvas
  return skin;
}

function drawSil(g, px) {
  const X = (lx) => (0.5 + lx) * px;
  const Y = (ly) => (0.5 - ly) * px;
  const bodyPath = (ox, oy) => {
    g.beginPath();
    g.moveTo(X(-0.24 + ox), Y(-0.5 + oy));
    g.lineTo(X(-0.24 + ox), Y(0.12 + oy));
    g.quadraticCurveTo(X(-0.24 + ox), Y(0.17 + oy), X(-0.19 + ox), Y(0.17 + oy));
    g.lineTo(X(0.19 + ox), Y(0.17 + oy));
    g.quadraticCurveTo(X(0.24 + ox), Y(0.17 + oy), X(0.24 + ox), Y(0.12 + oy));
    g.lineTo(X(0.24 + ox), Y(-0.5 + oy));
    g.closePath();
  };
  const head = (ox, oy) => { g.beginPath(); g.arc(X(ox), Y(0.30 + oy), 0.115 * px, 0, TAU); };
  // bayangan
  g.fillStyle = PAL.blue;
  bodyPath(0.02, -0.016); g.fill(); head(0.02, -0.016); g.fill();
  // badan
  g.lineWidth = px * 0.012; g.strokeStyle = PAL.ink; g.lineJoin = 'round';
  g.fillStyle = PAL.paper; bodyPath(0, 0); g.fill(); g.stroke();
  // zona dada
  g.fillStyle = PAL.orange; g.beginPath(); g.arc(X(0), Y(0), 0.12 * px, 0, TAU); g.fill(); g.stroke();
  g.fillStyle = PAL.ink; g.beginPath(); g.arc(X(0), Y(0), 0.06 * px, 0, TAU); g.fill();
  g.fillStyle = PAL.paper; g.beginPath(); g.arc(X(0), Y(0), 0.02 * px, 0, TAU); g.fill();
  // kepala
  g.fillStyle = PAL.pink; head(0, 0); g.fill(); g.stroke();
  g.fillStyle = PAL.ink; g.beginPath(); g.arc(X(0), Y(0.30), 0.045 * px, 0, TAU); g.fill();
}

export function makeSilhouette(px = 384) {
  return mkSkin(px, drawSil);
}

export function stampHole(skin, u, v, rFrac = 0.011) {
  const g = skin.ctx, px = skin.px;
  const x = u * px, y = (1 - v) * px, r = Math.max(2, px * rFrac);
  g.strokeStyle = PAL.paper; g.lineWidth = r * 0.7;
  g.beginPath(); g.arc(x, y, r * 1.15, 0, TAU); g.stroke();
  g.fillStyle = PAL.ink;
  g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill();
  skin.tex.needsUpdate = true;
}

export function loadFonts() {
  if (!document.fonts || !document.fonts.load) return Promise.resolve();
  const p = Promise.all([
    document.fonts.load(`700 40px "Fraunces"`),
    document.fonts.load(`600 40px "Fraunces"`),
    document.fonts.load(`500 20px "Plus Jakarta Sans"`),
    document.fonts.load(`700 20px "Plus Jakarta Sans"`),
  ]).catch(() => {});
  return Promise.race([p, new Promise((r) => setTimeout(r, 1800))]);
}
