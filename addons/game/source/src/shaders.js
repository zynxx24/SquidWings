import * as THREE from 'three';

// Seluruh shader kustom ada di sini: post-process (satu pass), langit, bendera, debu, rim-light toon, tanah.
// Semuanya sengaja murah: tanpa blur multi-pass, uniform diubah hanya saat perlu.

const GLSL_HASH = `
float hash21(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p+45.32); return fract(p.x*p.y); }
float vnoise(vec2 p){
  vec2 i = floor(p), f = fract(p); f = f*f*(3.0-2.0*f);
  float a = hash21(i), b = hash21(i+vec2(1,0)), c = hash21(i+vec2(0,1)), d = hash21(i+vec2(1,1));
  return mix(mix(a,b,f.x), mix(c,d,f.x), f.y);
}`;

// ------------------------------------------------------------------ post-process
const POST_VERT = `
varying vec2 vUv;
void main(){ vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;

// keluaran selalu sRGB 8 bit yang dikodekan sendiri: pass berikutnya cukup menyalin
const ENCODE = `
vec3 enc(vec3 c){ c = clamp(c, 0.0, 1.0); return mix(1.055 * pow(c, vec3(0.41667)) - 0.055, c * 12.92, vec3(lessThanEqual(c, vec3(0.0031308)))); }`;

const POST_FRAG = `
uniform sampler2D tDiffuse;
uniform vec2 uRes;
uniform float uTime, uKick, uFlash, uVig, uGlow, uThr, uCell, uHalf, uGrain, uSat;
uniform vec3 uTintLo, uTintHi, uInk;
varying vec2 vUv;
${GLSL_HASH}
${ENCODE}
float luma(vec3 c){ return dot(c, vec3(0.2126, 0.7152, 0.0722)); }

void main(){
  vec2 c = vUv - 0.5;
  float r2 = dot(c, c);
#ifdef LITE
  gl_FragColor = vec4(enc(texture2D(tDiffuse, vUv).rgb + uFlash * vec3(1.0, 0.82, 0.55) * (0.5 - r2 * 1.4)), 1.0);
#else
  // salah-registrasi warna ala cetak riso: nol di tengah (bidikan tetap tajam), hanya terasa di tepi
  vec2 dir = c * (0.0026 + 0.014 * uKick) * min(r2 * 4.0, 1.5);
  // tembakan menyentak sedikit ke arah tengah
  vec2 uv = vUv - c * uKick * 0.01;
  vec3 col = vec3(texture2D(tDiffuse, uv + dir).r, texture2D(tDiffuse, uv).g, texture2D(tDiffuse, uv - dir).b);

  // glow murah: 4 tap miring, hanya bagian yang sangat terang
  if (uGlow > 0.001) {
    vec2 px = 4.5 / uRes;
    vec3 g = max(texture2D(tDiffuse, uv + px * vec2( 1.0,  0.4)).rgb - uThr, 0.0);
    g += max(texture2D(tDiffuse, uv + px * vec2(-1.0, -0.4)).rgb - uThr, 0.0);
    g += max(texture2D(tDiffuse, uv + px * vec2(-0.4,  1.0)).rgb - uThr, 0.0);
    g += max(texture2D(tDiffuse, uv + px * vec2( 0.4, -1.0)).rgb - uThr, 0.0);
    col += g * uGlow * 0.5;
  }

  // kilatan moncong menerangi tengah layar
  col += uFlash * vec3(1.0, 0.82, 0.55) * (0.5 - r2 * 1.4);

  // split-tone + saturasi (bayangan dingin, sorotan hangat)
  float l = luma(col);
  col *= mix(uTintLo, uTintHi, smoothstep(0.05, 0.85, l));
  col = mix(vec3(l), col, uSat);

  // halftone: titik tinta halus di bayangan tengah dan di sudut layar
  float pl = sqrt(clamp(l, 0.0, 1.0));
  vec2 p = gl_FragCoord.xy / uCell;
  vec2 q = vec2(p.x + p.y, p.x - p.y) * 0.7071;
  float dist = length(fract(q) - 0.5);
  float aa = 0.14;
  float dark = smoothstep(0.12, 0.3, pl) * (1.0 - smoothstep(0.4, 0.62, pl)) * uHalf * 0.55;
  float rd = (1.0 - pl) * 0.55;
  float m1 = (1.0 - smoothstep(rd - aa, rd + aa, dist)) * dark;
  float v = smoothstep(0.95, 1.7, length(c * vec2(1.0, 1.35)) * 1.7);
  float rv = v * 0.85 - 0.08;
  float m2 = (1.0 - smoothstep(rv - aa, rv + aa, dist)) * uVig * 0.8 * step(0.001, v);
  col = mix(col, uInk * 0.55, clamp(m1 + m2, 0.0, 0.9));

  // butir kertas (kedip 24 Hz, murah)
  float n = hash21(floor(gl_FragCoord.xy / max(uCell * 0.45, 1.0)) + floor(uTime * 24.0) * 17.0);
  col *= 1.0 + (n - 0.5) * uGrain;
  gl_FragColor = vec4(enc(col), 1.0);
#endif
}`;

// Pembesar gambar: Catmull-Rom 5 tap lalu penajaman terbatas. Adegan digambar di resolusi internal yang lebih kecil,
// lalu dibesarkan ke resolusi layar; tepi tetap tajam dan tulisan HUD (DOM) selalu di resolusi asli.
const UP_FRAG = `
uniform sampler2D tDiffuse;
uniform vec2 uIn;
uniform float uSharp;
varying vec2 vUv;
void main(){
  vec2 p = vUv * uIn, c = floor(p - 0.5) + 0.5, f = p - c, i = 1.0 / uIn;
  vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f)), w1 = 1.0 + f * f * (-2.5 + 1.5 * f), w2 = f * (0.5 + f * (2.0 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
  vec2 w12 = w1 + w2, t0 = (c - 1.0) * i, t3 = (c + 2.0) * i, t12 = (c + w2 / w12) * i;
  vec3 m = texture2D(tDiffuse, t12).rgb;
  vec3 u = texture2D(tDiffuse, vec2(t12.x, t0.y)).rgb, d = texture2D(tDiffuse, vec2(t12.x, t3.y)).rgb;
  vec3 l = texture2D(tDiffuse, vec2(t0.x, t12.y)).rgb, r = texture2D(tDiffuse, vec2(t3.x, t12.y)).rgb;
  float wu = w12.x * w0.y, wd = w12.x * w3.y, wl = w0.x * w12.y, wr = w3.x * w12.y, wm = w12.x * w12.y;
  vec3 col = (m * wm + u * wu + d * wd + l * wl + r * wr) / (wm + wu + wd + wl + wr);
  col += (m - 0.25 * (u + d + l + r)) * uSharp;
  vec3 lo = min(m, min(min(u, d), min(l, r))), hi = max(m, max(max(u, d), max(l, r)));
  gl_FragColor = vec4(clamp(col, lo, hi), 1.0);
}`;

export class Post {
  constructor(renderer, samples = 4) {
    this.r = renderer;
    this.samples = samples;
    this.on = false;      // pewarnaan penuh; mati = versi ringan (LITE)
    this.ok = true;
    this.rt = null; this.mid = null;
    this.scale = 1;       // resolusi internal dibanding kanvas
    this.kickV = 0; this.flashV = 0;
    this.flashK = 0.3;
    const T = THREE;
    this.u = {
      tDiffuse: { value: null }, uRes: { value: new T.Vector2(1, 1) }, uTime: { value: 0 },
      uKick: { value: 0 }, uFlash: { value: 0 }, uVig: { value: 0.5 }, uGlow: { value: 0.35 }, uThr: { value: 0.86 },
      uCell: { value: 4 }, uHalf: { value: 0.4 }, uGrain: { value: 0.05 }, uSat: { value: 1.08 },
      uTintLo: { value: new T.Vector3(0.95, 0.97, 1.06) }, uTintHi: { value: new T.Vector3(1.04, 1.0, 0.95) },
      uInk: { value: new T.Vector3(0.09, 0.08, 0.12) },
    };
    const mk = (fragmentShader, uniforms, defines = {}) => new T.ShaderMaterial({ uniforms, defines, vertexShader: POST_VERT, fragmentShader, depthTest: false, depthWrite: false, toneMapped: false });
    this.mat = mk(POST_FRAG, this.u);
    this.lite = mk(POST_FRAG, this.u, { LITE: 1 });
    this.up = mk(UP_FRAG, { tDiffuse: { value: null }, uIn: { value: new T.Vector2(1, 1) }, uSharp: { value: 0.3 } });
    const g = new T.BufferGeometry();
    g.setAttribute('position', new T.BufferAttribute(new Float32Array([-1, -1, 0, 3, -1, 0, -1, 3, 0]), 3));
    g.setAttribute('uv', new T.BufferAttribute(new Float32Array([0, 0, 2, 0, 0, 2]), 2));
    this.quad = new T.Mesh(g, this.mat);
    this.quad.frustumCulled = false;
    this.scene = new T.Scene();
    this.scene.add(this.quad);
    this.cam = new T.Camera();
    this.size = new T.Vector2();
  }

  // dipanggil setelah renderer.setSize / setPixelRatio, atau saat skala internal berubah
  resize(scale = this.scale) {
    this.scale = scale;
    this.r.getDrawingBufferSize(this.size);
    const w = Math.max(2, Math.round(this.size.x * scale)), h = Math.max(2, Math.round(this.size.y * scale));
    this.u.uRes.value.set(w, h);
    this.u.uCell.value = Math.max(2.5, 3.4 * this.r.getPixelRatio() * scale);
    this.up.uniforms.uIn.value.set(w, h);
    this.up.uniforms.uSharp.value = 0.18 + (1 - scale) * 0.5;
    if (!this.rt) return;
    if (this.rt.width !== w || this.rt.height !== h) {
      // di atas 3 juta piksel, 2 sampel sudah halus dan jauh lebih ringan
      const ms = this.msaa(w * h);
      if (this.rt.samples !== ms) { this.rt.dispose(); this.rt.samples = ms; }
      this.rt.setSize(w, h); this.mid.setSize(w, h);
    }
  }
  msaa(px) { return Math.min(px > 3e6 ? 2 : this.samples, this.r.capabilities.maxSamples || 0); }

  ensure() {
    if (this.rt || !this.ok) return this.ok;
    try {
      const w = this.u.uRes.value.x, h = this.u.uRes.value.y;
      const o = { stencilBuffer: false, type: THREE.UnsignedByteType, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter, generateMipmaps: false };
      this.rt = new THREE.WebGLRenderTarget(w, h, { ...o, samples: this.msaa(w * h), depthBuffer: true });
      this.rt.texture.colorSpace = THREE.SRGBColorSpace; // simpan sebagai sRGB 8-bit: tanpa banding di area gelap
      this.mid = new THREE.WebGLRenderTarget(w, h, { ...o, depthBuffer: false });
      this.u.tDiffuse.value = this.rt.texture;
      this.up.uniforms.tDiffuse.value = this.mid.texture;
    } catch (e) { this.ok = false; this.rt = null; }
    return this.ok;
  }

  setEnabled(v) { this.ensure(); this.on = !!v && this.ok; }

  kick(v) { this.kickV = Math.min(1, Math.max(this.kickV, v)); }
  flash(v) { this.flashV = Math.min(1, Math.max(this.flashV, v)); }

  update(dt, time) {
    this.kickV = Math.max(0, this.kickV - dt * 5.5);
    this.flashV = Math.max(0, this.flashV - dt * 14);
    this.u.uKick.value = this.kickV * this.kickV;
    this.u.uFlash.value = this.flashV * this.flashK;
    this.u.uTime.value = time;
  }

  pass(mat, target) { this.quad.material = mat; this.r.setRenderTarget(target); this.r.render(this.scene, this.cam); }
  render(scene, camera) {
    if (!this.ensure()) { this.r.render(scene, camera); return; }
    this.r.setRenderTarget(this.rt);
    this.r.render(scene, camera);
    const grade = this.on ? this.mat : this.lite;
    if (this.scale > 0.99) { this.pass(grade, null); return; }
    this.pass(grade, this.mid);
    this.pass(this.up, null);
  }
}

// ------------------------------------------------------------------ langit
const SKY_VERT = `
varying vec3 vDir;
void main(){
  vDir = position;
  vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  gl_Position = p.xyww;
}`;

const SKY_FRAG = `
uniform vec3 uTop, uMid, uLow, uHor, uSunDir, uT1, uT2, uRayCol;
uniform float uTime, uStars, uRays, uRayA;
varying vec3 vDir;
${GLSL_HASH}
void main(){
  vec3 d = normalize(vDir);
  float h = d.y;
  float t = clamp(h / 0.5, 0.0, 1.0);
  float s = t * 3.0;
  vec3 A, B; float f;
  if (s < 1.0) { A = uHor; B = uLow; f = s; }
  else if (s < 2.0) { A = uLow; B = uMid; f = s - 1.0; }
  else { A = uMid; B = uTop; f = min(s - 2.0, 1.0); }

  // gradasi halftone: titik B tumbuh di atas warna A
  vec2 g = vec2(atan(d.x, -d.z) * 95.0, h * 95.0);
  vec2 q = vec2(g.x + g.y, g.x - g.y) * 0.7071;
  float dist = length(fract(q) - 0.5);
  float rad = mix(-0.1, 0.82, f);
  float m = 1.0 - smoothstep(rad - 0.07, rad + 0.07, dist);
  vec3 col = mix(A, B, m);

  // sinar matahari (sunburst) berputar pelan
  if (uRays > 0.5) {
    float cs = dot(d, uSunDir);
    float ang = atan(dot(d, uT2), dot(d, uT1));
    float ray = step(0.5, fract(ang * (14.0 / 6.2831853) + uTime * 0.01));
    float a = ray * smoothstep(0.35, 0.96, cs) * uRayA;
    col = mix(col, uRayCol, a * step(-0.02, h));
  }

  // bintang
  if (uStars > 0.5) {
    vec2 sg = vec2(atan(d.x, -d.z) * 150.0, h * 150.0);
    vec2 cell = floor(sg);
    float r = hash21(cell);
    vec2 off = vec2(hash21(cell + 7.3), hash21(cell + 3.1)) - 0.5;
    float sd = length(fract(sg) - 0.5 - off * 0.55);
    float tw = 0.65 + 0.35 * sin(uTime * 2.5 + r * 60.0);
    float st = step(0.965, r) * (1.0 - smoothstep(0.06, 0.2, sd)) * tw * smoothstep(0.04, 0.3, h);
    col = mix(col, vec3(1.0, 0.95, 0.85), st);
  }
  gl_FragColor = vec4(col, 1.0);
  #include <colorspace_fragment>
}`;

export function makeSky() {
  const u = {
    uTop: { value: new THREE.Color() }, uMid: { value: new THREE.Color() }, uLow: { value: new THREE.Color() }, uHor: { value: new THREE.Color() },
    uSunDir: { value: new THREE.Vector3(0, 1, 0) }, uT1: { value: new THREE.Vector3(1, 0, 0) }, uT2: { value: new THREE.Vector3(0, 0, 1) },
    uRayCol: { value: new THREE.Color() }, uTime: { value: 0 }, uStars: { value: 0 }, uRays: { value: 1 }, uRayA: { value: 0.2 },
  };
  const mat = new THREE.ShaderMaterial({ uniforms: u, vertexShader: SKY_VERT, fragmentShader: SKY_FRAG, side: THREE.BackSide, depthWrite: false, depthFunc: THREE.LessEqualDepth, fog: false });
  const mesh = new THREE.Mesh(new THREE.SphereGeometry(400, 24, 16), mat);
  mesh.renderOrder = 2; // paling akhir dari yang padat: hanya piksel langit yang benar-benar terlihat yang dihitung
  mesh.frustumCulled = false;
  return { mesh, u };
}

// ------------------------------------------------------------------ bendera & bunting berkibar
export class FlagBuilder {
  constructor() { this.pos = []; this.col = []; this.w = []; }
  tri(a, b, c, color, wa, wb, wc) {
    const C = new THREE.Color(color);
    for (const [p, w] of [[a, wa], [b, wb], [c, wc]]) {
      this.pos.push(p[0], p[1], p[2]); this.col.push(C.r, C.g, C.b); this.w.push(w);
    }
  }
  quad(a, b, c, d, color, wa, wb, wc, wd) { this.tri(a, b, c, color, wa, wb, wc); this.tri(a, c, d, color, wa, wc, wd); }
  // bendera persegi panjang bergaris: menempel di (x,y,z), lebar sepanjang sumbu (ax,az)
  flag(x, y, z, w, h, ax, az, colors, segs = 8) {
    const rows = colors.length, rh = h / rows;
    for (let r = 0; r < rows; r++) {
      for (let s = 0; s < segs; s++) {
        const t0 = s / segs, t1 = (s + 1) / segs;
        const p = (t, yy) => [x + ax * w * t, y + yy, z + az * w * t];
        this.quad(p(t0, -r * rh), p(t1, -r * rh), p(t1, -(r + 1) * rh), p(t0, -(r + 1) * rh), colors[r], t0, t1, t1, t0);
      }
    }
  }
  // tali dengan jumbai segitiga; kendur seperti kurva
  bunting(x0, y0, z0, x1, y1, z1, sag, colors, count, ink) {
    const P = (t) => [x0 + (x1 - x0) * t, y0 + (y1 - y0) * t - sag * 4 * t * (1 - t), z0 + (z1 - z0) * t];
    const len = Math.hypot(x1 - x0, z1 - z0);
    const lx = (x1 - x0) / len, lz = (z1 - z0) / len;
    const segs = 14;
    for (let i = 0; i < segs; i++) {
      const a = P(i / segs), b = P((i + 1) / segs);
      this.quad([a[0], a[1] + 0.025, a[2]], [b[0], b[1] + 0.025, b[2]], [b[0], b[1] - 0.025, b[2]], [a[0], a[1] - 0.025, a[2]], ink, 0, 0, 0, 0);
    }
    for (let k = 0; k < count; k++) {
      const t0 = (k + 0.15) / count, t1 = (k + 0.85) / count, tm = (t0 + t1) / 2;
      const a = P(t0), b = P(t1), m = P(tm);
      this.tri([a[0], a[1] - 0.02, a[2]], [b[0], b[1] - 0.02, b[2]], [m[0] + lz * 0.02, m[1] - 0.62, m[2] - lx * 0.02], colors[k % colors.length], 0, 0, 1);
    }
  }
  build(uTime) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(this.pos), 3));
    g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(this.col), 3));
    g.setAttribute('aW', new THREE.BufferAttribute(new Float32Array(this.w), 1));
    const mat = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide });
    mat.onBeforeCompile = (sh) => {
      sh.uniforms.uTime = uTime;
      sh.vertexShader = sh.vertexShader
        .replace('#include <common>', '#include <common>\nattribute float aW;\nuniform float uTime;')
        .replace('#include <begin_vertex>', `#include <begin_vertex>
          float ph = position.x * 2.3 + position.z * 1.9 + uTime * 4.2;
          float amp = aW * (0.07 + 0.09 * aW);
          transformed.z += sin(ph) * amp;
          transformed.x += cos(ph * 0.8 + 1.3) * amp * 0.6;
          transformed.y += sin(ph * 1.7) * amp * 0.25;`);
    };
    mat.customProgramCacheKey = () => 'flag';
    const m = new THREE.Mesh(g, mat);
    m.frustumCulled = false;
    return m;
  }
}

// ------------------------------------------------------------------ debu kertas / kunang-kunang
const MOTE_VERT = `
uniform float uTime, uProjY, uH, uSize;
uniform vec3 uCam;
attribute vec4 aR;
varying float vS, vA;
void main(){
  vec3 p = aR.xyz;
  float sd = aR.w;
  p.x += sin(uTime * 0.31 + sd * 6.28) * 0.9;
  p.z += cos(uTime * 0.23 + sd * 9.0) * 0.9;
  p.y = mod(p.y + uTime * (0.10 + 0.12 * fract(sd * 7.0)), 9.0) + 0.15;
  vec3 box = vec3(26.0, 9.0, 44.0);
  p.x = mod(p.x - uCam.x + box.x * 0.5, box.x) - box.x * 0.5 + uCam.x;
  p.z = mod(p.z - uCam.z + box.z * 0.5, box.z) - box.z * 0.5 + uCam.z;
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  float d = max(-mv.z, 0.3);
  gl_PointSize = clamp(uSize * uProjY * uH * 0.5 / d, 1.5, 12.0);
  vS = sd;
  vA = (1.0 - smoothstep(9.0, 26.0, d)) * smoothstep(0.3, 1.2, d);
}`;
const MOTE_FRAG = `
uniform float uTime, uTw;
uniform vec3 uC0, uC1, uC2;
varying float vS, vA;
void main(){
  vec2 c = gl_PointCoord - 0.5;
  float d = length(c);
  if (d > 0.5) discard;
  float k = fract(vS * 13.0);
  vec3 col = k < 0.34 ? uC0 : (k < 0.67 ? uC1 : uC2);
  float tw = mix(1.0, 0.45 + 0.55 * sin(uTime * 3.0 + vS * 50.0), uTw);
  gl_FragColor = vec4(col, vA * tw * 0.9);
  #include <colorspace_fragment>
}`;

export function makeMotes(n = 130) {
  const R = (() => { let a = 12345; return () => { a = (a * 1664525 + 1013904223) >>> 0; return a / 4294967296; }; })();
  const arr = new Float32Array(n * 4);
  for (let i = 0; i < n; i++) { arr[i * 4] = R() * 26; arr[i * 4 + 1] = R() * 9; arr[i * 4 + 2] = R() * 44; arr[i * 4 + 3] = R(); }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
  g.setAttribute('aR', new THREE.BufferAttribute(arr, 4));
  const u = {
    uTime: { value: 0 }, uProjY: { value: 1.9 }, uH: { value: 500 }, uSize: { value: 0.075 }, uTw: { value: 0 },
    uCam: { value: new THREE.Vector3() },
    uC0: { value: new THREE.Color() }, uC1: { value: new THREE.Color() }, uC2: { value: new THREE.Color() },
  };
  const mat = new THREE.ShaderMaterial({ uniforms: u, vertexShader: MOTE_VERT, fragmentShader: MOTE_FRAG, transparent: true, depthWrite: false });
  const pts = new THREE.Points(g, mat);
  pts.frustumCulled = false;
  return { pts, u };
}

// ------------------------------------------------------------------ rim-light toon (tepi terang bergaris tegas)
export function rimify(mat, rim) {
  mat.onBeforeCompile = (sh) => {
    sh.uniforms.uRimCol = rim.col;
    sh.uniforms.uRimK = rim.k;
    sh.fragmentShader = sh.fragmentShader
      .replace('void main() {', 'uniform vec3 uRimCol;\nuniform float uRimK;\nvoid main() {')
      .replace('#include <opaque_fragment>', `
        float rimF = 1.0 - clamp(dot(normal, normalize(vViewPosition)), 0.0, 1.0);
        outgoingLight += uRimCol * smoothstep(0.80, 0.9, rimF) * uRimK;
        #include <opaque_fragment>`);
  };
  mat.customProgramCacheKey = () => 'rim';
  return mat;
}

// ------------------------------------------------------------------ tanah: variasi warna dunia + lajur berpangkas
export function groundify(mat) {
  mat.onBeforeCompile = (sh) => {
    sh.vertexShader = sh.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec2 vWP;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvWP = (modelMatrix * vec4(transformed, 1.0)).xz;');
    sh.fragmentShader = sh.fragmentShader
      .replace('#include <common>', `#include <common>\nvarying vec2 vWP;\n${GLSL_HASH}`)
      .replace('#include <map_fragment>', `#include <map_fragment>
        float gn = vnoise(vWP * 0.05) * 0.6 + vnoise(vWP * 0.19) * 0.4;
        diffuseColor.rgb *= mix(vec3(1.03, 0.95, 0.93), vec3(0.92, 0.96, 1.04), gn);
        float lane = step(0.5, fract(vWP.x / 4.0));
        diffuseColor.rgb *= 1.0 - 0.045 * lane * (1.0 - smoothstep(40.0, 160.0, abs(vWP.y)));`);
  };
  mat.customProgramCacheKey = () => 'ground';
  return mat;
}
