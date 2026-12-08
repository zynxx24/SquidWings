import * as THREE from 'three';
import { LIGHT } from './models.js';
import { mkRng, EAVE, GABLE_N, GABLE_RISE } from './arena.js';

// Tanah pulau: rumput, setapak, jalan aspal, halaman rumah, pantai, dan laut dalam satu bidang dan satu tekstur peta.
// Peta dihitung langsung ke larik, hanya di kotak yang disentuh tiap benda. Kanvas 2D dengan shadowBlur + multiply
// menyalin seluruh kanvas tiap benda dan menahan halaman belasan detik.
// R = kena matahari, G = celah gelap, B = aspal, A = rumput (0), tanah (0,5), lantai (1)

const smooth = (a, b, x) => { const t = Math.max(0, Math.min(1, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

export function groundMap(arena, sun, mobile) {
  const half = arena.R + 14, N = mobile || arena.R <= 200 ? 2048 : 4096, k = N / (half * 2), px = new Uint8Array(N * N * 4);
  new Uint32Array(px.buffer).fill(0x0000ffff); // terang, tanpa celah, tanpa jalan, rumput
  const ix = (v) => (v + half) * k, wx = (i) => (i + 0.5) / k - half, lim = (i) => Math.max(0, Math.min(N - 1, i | 0));
  // isi segi banyak cembung baris demi baris; tiap piksel dapat cakupan 0..1 di tepinya
  const fill = (P, put) => {
    let y0 = Infinity, y1 = -Infinity;
    for (const p of P) { y0 = Math.min(y0, p[1]); y1 = Math.max(y1, p[1]); }
    for (let j = lim(ix(y0)), e = lim(ix(y1)); j <= e; j++) {
      const y = Math.max(y0, Math.min(y1, wx(j))); let a = Infinity, b = -Infinity;
      for (let i = 0; i < P.length; i++) {
        const p = P[i], q = P[(i + 1) % P.length];
        if ((p[1] > y && q[1] > y) || (p[1] < y && q[1] < y)) continue;
        const t = q[1] === p[1] ? 0 : (y - p[1]) / (q[1] - p[1]), x = p[0] + (q[0] - p[0]) * t;
        a = Math.min(a, x); b = Math.max(b, x);
        if (q[1] === p[1]) { a = Math.min(a, q[0]); b = Math.max(b, q[0]); }
      }
      if (b < a) continue;
      const A = ix(a), B = ix(b);
      for (let i = lim(A), z = lim(B); i <= z; i++) { const c = Math.min(i + 1, B) - Math.max(i, A); if (c > 0) put((j * N + i) * 4, Math.min(1, c), wx(i), y); }
    }
  };
  const rect = (x, z, w, d) => [[x - w / 2, z - d / 2], [x + w / 2, z - d / 2], [x + w / 2, z + d / 2], [x - w / 2, z + d / 2]];
  // pita dari p ke q; put(o, jarak ke sumbu)
  const strip = (x0, z0, x1, z1, w, put) => {
    const l = Math.hypot(x1 - x0, z1 - z0) || 1, ux = (x1 - x0) / l, uz = (z1 - z0) / l, e = w;
    fill([[x0 - ux * e - uz * w, z0 - uz * e + ux * w], [x1 + ux * e - uz * w, z1 + uz * e + ux * w], [x1 + ux * e + uz * w, z1 + uz * e - ux * w], [x0 - ux * e + uz * w, z0 - uz * e - ux * w]], (o, c, x, z) => {
      const t = (x - x0) * ux + (z - z0) * uz, s = Math.max(0, Math.min(l, t));
      put(o, Math.hypot(x - x0 - ux * s, z - z0 - uz * s));
    });
  };
  const up = (o, v) => { if (px[o] < v) px[o] = v; };
  const soft = (x, z, w, d, blur, a, ch, down) => fill(rect(x, z, w + blur * 2, d + blur * 2), (o, c, X, Z) => {
    const m = a * (1 - smooth(0, blur, Math.hypot(Math.max(0, Math.abs(X - x) - w / 2), Math.max(0, Math.abs(Z - z) - d / 2))));
    if (down) px[o + ch] *= 1 - m; else up(o + ch, m * 255);
  });

  // jalan: tepi tanah lalu aspal (garisnya geometri di scenery.js, supaya tetap tajam)
  for (const r of arena.roads) strip(r.x0, r.z0, r.x1, r.z1, 4.2, (o, d) => {
    up(o + 3, 128 * (1 - smooth(2.2, 4.1, d)));
    up(o + 2, 255 * Math.max(0, Math.min(1, (3.3 - d) / 2))); // landai 2 m, dipotong tajam di shader: tepinya tetap lurus di peta kasar
  });
  // titik terdekat di jalan, untuk setapak
  const near = (x, z) => { let best = null, bd = 60; for (const r of arena.roads) { const dx = r.x1 - r.x0, dz = r.z1 - r.z0, u = Math.max(0, Math.min(1, ((x - r.x0) * dx + (z - r.z0) * dz) / (dx * dx + dz * dz || 1))), X = r.x0 + dx * u, Z = r.z0 + dz * u, D = Math.hypot(x - X, z - Z); if (D < bd) { bd = D; best = [X, Z]; } } return best; };
  for (const b of arena.buildings) {
    soft(b.cx, b.cz, b.w + 1.5, b.d + 1.5, 0.35, 1, 3);
    const d = b.door, q = near(d.ox, d.oz);
    strip(d.x, d.z, d.ox, d.oz, 1.5, (o, D) => up(o + 3, 128 * (1 - smooth(0.7, 1.5, D))));
    // setapak dari pintu ke jalan terdekat, sedikit melengkung
    if (q) { const mx = (d.ox + q[0]) / 2 + d.nx * 3, mz = (d.oz + q[1]) / 2 + d.nz * 3; for (const [a, c, e, f] of [[d.ox, d.oz, mx, mz], [mx, mz, q[0], q[1]]]) strip(a, c, e, f, 1.4, (o, D) => up(o + 3, 120 * (1 - smooth(0.55, 1.4, D)))); }
    soft(b.cx, b.cz, b.w, b.d, 2.2, 0.42, 1, true);
  }
  const open = arena.solids.filter((s) => s.kind === 'floor' || s.kind === 'gable' || s.kind === 'toren' || s.kind === 'wall' || arena.buildingAt((s.x0 + s.x1) / 2, (s.z0 + s.z1) / 2) < 0); // perabot dan tangga ada di bawah atap
  for (const s of open) {
    if (s.y0 >= 0.1 || s.kind === 'wall') continue;
    const x = (s.x0 + s.x1) / 2, z = (s.z0 + s.z1) / 2, w = s.x1 - s.x0, d = s.z1 - s.z0;
    if (s.kind !== 'barrier') soft(x, z, w, d, s.kind === 'trunk' ? 1.1 : 0.9, 0.5, 3);
    soft(x, z, w, d, s.kind === 'trunk' ? 0.8 : 1.1, 0.5, 1, true);
  }
  // bayangan: alas dan puncak benda diproyeksikan searah matahari
  const sx = -sun.x / sun.y, sz = -sun.z / sun.y, dark = (o, c) => { const v = 255 * (1 - c); if (px[o] > v) px[o] = v; };
  const hull = (pts) => {
    pts.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const side = (P) => { const h = []; for (const p of P) { while (h.length > 1) { const a = h[h.length - 2], b = h[h.length - 1]; if ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) <= 0) h.pop(); else break; } h.push(p); } h.pop(); return h; };
    fill([...side(pts), ...side(pts.slice().reverse())], dark);
  };
  for (const s of open) {
    if (s.kind === 'trunk' || s.kind === 'gable') continue;
    const pts = [];
    for (const y of [s.y0, s.y1]) for (const x of [s.x0, s.x1]) for (const z of [s.z0, s.z1]) pts.push([x + sx * y, z + sz * y]);
    hull(pts);
  }
  // atap pelana sebagai prisma, bukan undakan kotaknya
  for (const b of arena.buildings) if (!b.flat) {
    const hu = (b.ux ? b.w : b.d) / 2 + EAVE, hv = (b.ux ? b.d : b.w) / 2 + EAVE, pts = [];
    for (const [v, y] of [[-hv, b.top], [hv, b.top], [0, b.top + 0.17 + GABLE_N * GABLE_RISE]]) for (const u of [-hu, hu]) { const p = b.at(u, v); pts.push([p.x + sx * y, p.z + sz * y]); }
    hull(pts);
  }
  for (const t of arena.trees) {
    const ring = (r, y, ox = 0, oz = 0) => Array.from({ length: 10 }, (_, i) => [t.x + ox + sx * y + Math.cos(i * 0.628) * r, t.z + oz + sz * y + Math.sin(i * 0.628) * r]);
    for (const c of t.shade) hull(c.length === 3 ? ring(c[0], c[1]).concat(ring(c[0] * 0.8, c[2])) : [...ring(0.16, c[1]), ...ring(c[0], c[2]).slice(0, 2), [t.x + c[3] + sx * c[2], t.z + c[4] + sz * c[2]]]);
  }
  const tex = new THREE.DataTexture(px, N, N, THREE.RGBAFormat);
  Object.assign(tex, { magFilter: THREE.LinearFilter, minFilter: THREE.LinearMipmapLinearFilter, generateMipmaps: true, anisotropy: mobile ? 2 : 4, needsUpdate: true });
  tex.onUpdate = () => { tex.image = { data: null, width: N, height: N }; tex.onUpdate = null; }; // sudah di GPU, salinan besar dilepas
  return { tex, half };
}

// bintik halus (r), helai rumput (g), bercak lebar (b); bisa diulang tanpa sambungan
let detail = null; // dipakai semua peta, dibuat sekali
function detailTex() {
  if (detail) return detail;
  const N = 256, c = document.createElement('canvas'), R = mkRng(7); c.width = c.height = N;
  const g = c.getContext('2d', { willReadFrequently: true }), out = new Uint8Array(N * N * 4);
  const wrap = (x, y, r, f) => { for (const ox of [-N, 0, N]) for (const oy of [-N, 0, N]) if (x + ox > -r && x + ox < N + r && y + oy > -r && y + oy < N + r) f(x + ox, y + oy); };
  const take = (ch) => { const d = g.getImageData(0, 0, N, N).data; for (let i = 0; i < d.length; i += 4) out[i + ch] = d[i]; };
  const base = () => { g.fillStyle = '#808080'; g.fillRect(0, 0, N, N); };
  base();
  for (let i = 0; i < 900; i++) { const v = R() < 0.5 ? 255 : 20; g.fillStyle = `rgba(${v},${v},${v},${0.12 + R() * 0.3})`; const r = 0.5 + R() * 1.6; wrap(R() * N, R() * N, r, (x, y) => { g.beginPath(); g.ellipse(x, y, r, r * 0.7, i, 0, 7); g.fill(); }); }
  take(0); base(); g.lineCap = 'round';
  for (let i = 0; i < 1500; i++) { const v = R() < 0.55 ? 235 : 40, a = -1.57 + (R() - 0.5) * 1.1, l = 5 + R() * 9; g.strokeStyle = `rgba(${v},${v},${v},${0.16 + R() * 0.3})`; g.lineWidth = 0.8 + R() * 1.3; wrap(R() * N, R() * N, l, (x, y) => { g.beginPath(); g.moveTo(x, y); g.lineTo(x + Math.cos(a) * l, y + Math.sin(a) * l); g.stroke(); }); }
  take(1); base();
  for (let i = 0; i < 60; i++) { const r = 18 + R() * 46, v = R() < 0.5 ? 255 : 0; wrap(R() * N, R() * N, r, (x, y) => { const q = g.createRadialGradient(x, y, 0, x, y, r); q.addColorStop(0, `rgba(${v},${v},${v},.2)`); q.addColorStop(1, `rgba(${v},${v},${v},0)`); g.fillStyle = q; g.fillRect(x - r, y - r, r * 2, r * 2); }); }
  take(2);
  const t = new THREE.DataTexture(out, N, N, THREE.RGBAFormat);
  Object.assign(t, { wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping, magFilter: THREE.LinearFilter, minFilter: THREE.LinearMipmapLinearFilter, generateMipmaps: true, anisotropy: 4, needsUpdate: true });
  t.userData.shared = true;
  return (detail = t);
}

export function buildGround(arena, sun, mobile) {
  const { tex, half } = groundMap(arena, sun, mobile), col = (h) => ({ value: new THREE.Color(h) });
  const mat = new THREE.ShaderMaterial({
    fog: true, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 4, // garis jalan dan karpet menang di atasnya
    uniforms: { ...THREE.UniformsUtils.clone(THREE.UniformsLib.fog), ...LIGHT, uMap: { value: tex }, uDet: { value: detailTex() }, uHalf: { value: half }, uR: { value: arena.R }, uTime: { value: 0 },
      uG1: col(0x9ed9b4), uG2: col(0x68b79e), uDirt: col(0xe8c99c), uPad: col(0xdfe3f2), uTar: col(0x747ba3), uSand: col(0xf6e3ba), uSea: col(0x2f8fc4), uShal: col(0x7fe0d6) },
    vertexShader: `varying vec2 vW;
      #include <fog_pars_vertex>
      void main(){ vW = position.xz; vec4 mvPosition = viewMatrix * vec4(position, 1.0); gl_Position = projectionMatrix * mvPosition;
      #include <fog_vertex>
      }`,
    fragmentShader: `uniform sampler2D uMap, uDet; uniform float uHalf, uR, uTime; uniform vec3 uG1, uG2, uDirt, uPad, uTar, uSand, uSea, uShal, uSun, uSunCol, uSky; varying vec2 vW;
      #include <common>
      #include <fog_pars_fragment>
      void main(){
        vec4 m = texture2D(uMap, vW / (uHalf * 2.0) + 0.5);
        vec3 f = texture2D(uDet, vW * 0.23).rgb; float w = texture2D(uDet, vW * 0.011).b, n = f.r - 0.5;
        float shore = length(vW) - uR + (w - 0.5) * 22.0;
        // rumput dua warna, bercak lebar, helai halus
        vec3 base = mix(uG2, uG1, smoothstep(0.34, 0.66, w + (f.b - 0.5) * 0.5)) * (0.76 + f.g * 0.48);
        float k = m.a + n * 0.16 * step(0.02, m.a);
        base = mix(base, uDirt * (0.84 + f.r * 0.32), max(smoothstep(0.2, 0.36, k), 0.0));
        vec2 t = abs(fract(vW * 0.8) - 0.5);
        base = mix(base, uPad * (0.93 + n * 0.16) * (1.0 - 0.13 * smoothstep(0.465, 0.49, max(t.x, t.y))), smoothstep(0.72, 0.84, m.a));
        base = mix(base, uTar * (0.84 + f.r * 0.32), smoothstep(0.44, 0.56, m.b));
        base = mix(base, uSand * (0.9 + f.r * 0.2), smoothstep(5.0, 8.0, shore + n * 4.0));
        vec3 col = base * (uSky * (0.25 + 0.75 * m.g) + uSunCol * uSun.y * m.r * (0.55 + 0.45 * m.g) * 1.12);
        if (shore > 11.0) {
          // laut: dangkal ke dalam, kilau, buih yang maju mundur di bibir pantai
          float q = texture2D(uDet, vW * 0.035 + vec2(uTime * 0.012, uTime * 0.008)).b, e = shore - 14.0 - sin(uTime * 0.7 + w * 24.0) * 1.1;
          vec3 sea = mix(uShal, uSea, smoothstep(0.0, 34.0, e)) * (uSky + uSunCol * 0.55) * (0.86 + q * 0.28);
          sea += uSunCol * smoothstep(0.66, 0.72, q + n * 0.12) * 0.16;
          float foam = smoothstep(1.5, 0.5, abs(e - 0.9) + n * 0.8) + 0.6 * smoothstep(0.7, 0.3, abs(e - 6.0) + q * 1.2 - 0.3);
          col = mix(col, mix(sea, uSky + uSunCol * 0.6, clamp(foam, 0.0, 1.0) * 0.85), smoothstep(-0.2, 0.5, e));
        }
        gl_FragColor = vec4(col, 1.0);
        #include <colorspace_fragment>
        #include <fog_fragment>
      }`,
  });
  const g = new THREE.PlaneGeometry(2400, 2400); g.rotateX(-Math.PI / 2);
  const m = new THREE.Mesh(g, mat);
  m.frustumCulled = false; m.matrixAutoUpdate = false; m.renderOrder = 1;
  m.onBeforeRender = () => { mat.uniforms.uTime.value = performance.now() / 1000 % 3600; mat.uniformsNeedUpdate = true; };
  return m;
}
