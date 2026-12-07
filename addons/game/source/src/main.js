import * as THREE from 'three';
import { HEX, toonGradient, loadFonts } from './tex.js';
import { buildWorld, WORLD, THEMES } from './world.js';
import { Post, rimify } from './shaders.js';
import { TargetField } from './targets.js';
import { FX } from './fx.js';
import { WEAPONS, Viewmodels } from './weapons.js';
import { createInput } from './input.js';
import * as A from './audio.js';
import { Battle } from './battle.js';
import { WSTAT, dmgAt, angDiff, DIFFS, VEST, HELM, newGear, BODY_S } from './ai.js';
import { cadence } from './characters.js';
import { createGyro } from './gyro.js';
import { renderFinale } from './finale.js';
import { createBoard } from './board.js';
import { connectShell } from './embed.js';
import { Link, mapSum } from './net.js';

const $ = (id) => document.getElementById(id);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const lerp = (a, b, t) => a + (b - a) * t;
const ease = (t) => t * t * (3 - 2 * t);
const TAU = Math.PI * 2;

const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* tidak tersimpan */ } },
};
const settings = Object.assign({ sens: 1, vib: true, snd: true, q: 'auto', fps: 'max', fx: true, theme: 'lila', v: 0,
  gyro: 'on', gsens: 1, assist: 1, auto: 2, marks: true, fov: 70, view: 'fps', diff: 1, dmTarget: 100, name: '', online: true, room: { mode: 'dm', dm: 8, br: 20, sq: false } }, store.get('riso.settings', {}));
if (settings.v < 2) { settings.v = 2; settings.fps = 'max'; } // v2: layar 120 Hz jadi bawaan
if (settings.v < 3) { settings.v = 3; settings.theme = 'lila'; } // v3: tampilan baru, tema LILA jadi bawaan
const saveSettings = () => store.set('riso.settings', settings);
// HP dan tablet: layar padat piksel, GPU kecil, cepat panas. Dipakai untuk batas resolusi dan antialias.
const MOBILE = (window.matchMedia && matchMedia('(pointer: coarse)').matches) || /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent);
if (settings.v < 4) {
  // v4: sudut pandang selebar game tembak kompetitif (70 tegak = 102 mendatar di layar 16:9); laptop membidik sendiri
  settings.v = 4; settings.fov = MOBILE ? 60 : 70;
  if (!MOBILE) { settings.auto = 0; settings.assist = 0; }
}

async function boot() {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas: $('gl'), antialias: false, alpha: false, stencil: false, powerPreference: 'high-performance' });
  } catch (e) {
    $('loading').innerHTML = '<div style="font-size:22px">WebGL tidak tersedia<br>di perangkat ini</div>';
    return;
  }
  await loadFonts();

  // scene
  renderer.info.autoReset = false;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(54, 2, 0.05, 420);
  camera.rotation.order = 'YXZ';
  scene.add(camera);

  const grad = toonGradient();
  const tm = (c) => new THREE.MeshToonMaterial({ color: c, gradientMap: grad });
  const M = { ink: tm(HEX.ink), blue: tm(HEX.blue), orange: tm(HEX.orange), paper: tm(HEX.paper), pink: tm(HEX.pink), teal: tm(HEX.teal), yellow: tm(HEX.yellow) };
  const world = buildWorld(scene, grad);
  M.toonVC = world.toon;
  ['ink', 'blue', 'orange', 'paper', 'pink', 'teal', 'yellow'].forEach((k) => rimify(M[k], world.rim));
  // antialias dipegang render target (2x di HP, 4x di laptop), bukan canvas: MSAA dua kali hanya membuang fill-rate
  const post = new Post(renderer, MOBILE ? 2 : 4);

  const fx = new FX(scene);
  const field = new TargetField(scene, M);
  field.onLaunch = (x, y, z) => {
    fx.emit(x, y, z, 8, { colors: [HEX.paper, HEX.pink], speed: 1.5, up: 2.2, life: 0.5, size: 0.08, grav: 2 });
    if (!field.silent) A.launch();
  };
  const vm = new Viewmodels(camera);
  A.setEnabled(settings.snd);

  // elemen HUD
  const el = {
    hud: $('hud'), score: $('score'), combo: $('combo'), cmult: $('cmult'), cstreak: $('cstreak'), time: $('time'), tlabel: $('tlabel'),
    am: $('am'), ar: $('ar'), wn: $('wn'), cross: $('cross'), hitm: $('hitm'), pops: $('pops'), banner: $('banner'), scope: $('scope'),
    tip: $('tip'), fire: $('fire'), fire2: $('fire2'), aim: $('aim'), rld: $('rld'), pauseBtn: $('pauseBtn'), zoomb: $('zoomb'), gyrob: $('gyrob'), autob: $('autob'),
  };
  const wBtns = [...document.querySelectorAll('.wb')];

  // state
  const G = {
    state: 'menu', prev: '', mode: 'timed', score: 0, shots: 0, hitShots: 0, streak: 0, bestStreak: 0, heads: 0, clays: 0,
    timeLeft: 90, cdT: 0, cdStep: -1, best: store.get('riso.best.timed', 0),
  };
  const P = { x: 0, z: 2.4, yaw: 0, pitch: 0, rp: 0, ry: 0, bob: 0, h: 0, roll: 0, crouch: 0, vx: 0, vz: 0, vy: 0, air: false, ey: 0, jumpT: 0 };
  const inB = () => G.mode === 'battle';
  let battle = null;
  const battles = {};
  const isDM = () => inB() && battle && battle.mode === 'dm';
  const own = [true, false, false, false], res = [0, 0, 0, 0];
  let crouchOn = false, crouchK = 0, healing = null, deadK = 0, sprinting = false, landK = 0, spec = null;
  const ammo = WEAPONS.map((w) => w.mag);
  let cur = 0, ads = false, adsT = 0, cd = 0, queued = false, bloom = 0, burst = 0;
  let reloading = false, reloadT = 0, cycleT = -1, cycleDur = 1, autoReload = false, moveMag = 0, lastLX = 0, lastLY = 0;
  let time = 0, shownScore = -1, shownStreak = -1, shownSec = -1, scoped = false, lastGap = -1, resultTimer = 0;
  let baseFov = 54, rangeFov = 54, runK = 0, tpsK = 0;
  const zi = [0, 0, 0, 0];                       // indeks zoom terpilih per senjata
  const zoomOf = (i = cur) => WEAPONS[i].zooms[Math.min(zi[i], WEAPONS[i].zooms.length - 1)];
  const scopeOn = (i = cur) => zoomOf(i) >= 3.2;  // zoom besar = lensa teropong

  // resolusi adaptif
  const DPR = window.devicePixelRatio || 1;
  // HP: layar 2.5-3x tidak perlu digambar penuh; 1.25x sudah tajam di jarak genggam
  const caps = MOBILE ? { eco: 0.85, auto: 1.25, high: 1.6 } : { eco: 1.0, auto: 1.5, high: 2.0 };
  const capNow = () => Math.min(DPR, caps[settings.q] || caps.auto);
  let pr = capNow();
  // resolusi internal: adegan digambar paling banyak sekian juta piksel, lalu dibesarkan tajam ke resolusi layar
  const BUDGET = MOBILE ? { eco: 0.5e6, auto: 1.1e6, high: 2.1e6 } : { eco: 1.0e6, auto: 2.1e6, high: 3.7e6 };
  const SCALE_MIN = 0.5;
  const scaleCap = () => clamp(Math.sqrt((BUDGET[settings.q] || BUDGET.auto) / (window.innerWidth * window.innerHeight * pr * pr)), SCALE_MIN, 1);
  let rs = 1;
  let portrait = false, drawOnce = false, shellHidden = false;
  function resize() {
    drawOnce = true;
    const w = window.innerWidth, h = window.innerHeight;
    renderer.setPixelRatio(pr);
    renderer.setSize(w, h, false);
    rs = Math.min(rs, scaleCap());
    post.resize(rs);
    camera.aspect = w / h;
    vm.setAspect(camera.aspect);
    rangeFov = clamp((2 * Math.atan(1 / camera.aspect) * 180) / Math.PI, 54, 76);
    setBase();
    applyFov(true);
    portrait = h > w;
    buildScopeTicks();
  }
  // sudut pandang tegak: battle memakai pilihan pemain, lapangan tembak menyesuaikan bentuk layar
  function setBase() { baseFov = inB() ? clamp(settings.fov, 50, 85) : rangeFov; }
  function setQuality(q) {
    settings.q = q; saveSettings();
    pr = capNow(); rs = 1;
    applyFx();
    resize();
    gov.reset();
  }
  // shader pasca-proses: bisa dimatikan manual, otomatis mati di grafik HEMAT
  const fxWanted = () => settings.fx && settings.q !== 'eco';
  function applyFx() { post.setEnabled(fxWanted()); }
  function applyTheme(name) {
    settings.theme = THEMES[name] ? name : 'lila';
    const T = world.setTheme(settings.theme), P = T.post, u = post.u;
    u.uTintLo.value.set(...P.tl); u.uTintHi.value.set(...P.th); u.uSat.value = P.sat; u.uVig.value = P.vig;
    u.uGlow.value = P.glow; u.uThr.value = P.thr; u.uHalf.value = P.half; u.uGrain.value = P.grain; post.flashK = P.flash;
    drawOnce = true;
  }
  applyTheme(settings.theme);
  applyFx();

  let lastFov = -1;
  function applyFov(force) {
    const zoom = lerp(1, zoomOf(), ease(adsT));
    const fov = (2 * Math.atan((Math.tan((baseFov * Math.PI) / 360) * (1 + 0.07 * runK)) / zoom) * 180) / Math.PI; // lari: pandangan melebar sedikit
    if (force || Math.abs(fov - lastFov) > 0.004) { camera.fov = fov; camera.updateProjectionMatrix(); lastFov = fov; }
    return zoom;
  }

  function buildScopeTicks() {
    el.scope.querySelectorAll('.k').forEach((n) => n.remove());
    const R = Math.min(window.innerHeight, window.innerWidth) * 0.46;
    for (const k of [-4, -3, -2, -1, 1, 2, 3, 4]) {
      const off = (k * R) / 5.2;
      const a = document.createElement('i'); a.className = 'k'; a.style.left = `calc(50% + ${off}px)`; a.style.top = '50%';
      const b = document.createElement('i'); b.className = 'k'; b.style.left = '50%'; b.style.top = `calc(50% + ${off}px)`;
      el.scope.append(a, b);
    }
  }

  // HUD helpers
  const v3 = new THREE.Vector3();
  // teks utama + label kecil (<small>) dibangun lewat DOM, bukan innerHTML
  function fillText(node, main, small, smallFirst) {
    node.textContent = '';
    const s = small ? document.createElement('small') : null;
    if (s) s.textContent = small;
    if (s && smallFirst) node.append(s);
    node.append(main);
    if (s && !smallFirst) node.append(s);
  }
  const popEls = [];
  for (let i = 0; i < 8; i++) { const d = document.createElement('div'); d.className = 'pop'; el.pops.appendChild(d); popEls.push(d); }
  let popI = 0;
  function showPop(x, y, z, text, label, head) {
    v3.set(x, y, z).project(camera);
    if (v3.z > 1 || v3.z < -1) return;
    const sx = (v3.x * 0.5 + 0.5) * window.innerWidth, sy = (-v3.y * 0.5 + 0.5) * window.innerHeight;
    const d = popEls[popI]; popI = (popI + 1) % popEls.length;
    d.className = 'pop' + (head ? ' head' : '');
    fillText(d, text, label, true);
    d.style.left = clamp(sx, 70, window.innerWidth - 70) + 'px';
    d.style.top = clamp(sy, 50, window.innerHeight - 80) + 'px';
    d.getAnimations().forEach((a) => a.cancel());
    d.animate([
      { transform: 'translate(-50%,-30%) scale(.6)', opacity: 0 },
      { transform: 'translate(-50%,-90%) scale(1.15)', opacity: 1, offset: 0.18 },
      { transform: 'translate(-50%,-200%) scale(1)', opacity: 0 },
    ], { duration: 820, easing: 'cubic-bezier(.2,.7,.3,1)', fill: 'forwards' });
  }
  function hitMarker(head) {
    el.hitm.classList.toggle('head', !!head);
    el.hitm.getAnimations().forEach((a) => a.cancel());
    el.hitm.animate([{ opacity: 1, transform: 'scale(1.3)' }, { opacity: 0, transform: 'scale(.9)' }], { duration: 190 });
  }
  function banner(text, sub, dur = 900) {
    fillText(el.banner, text, sub, false);
    el.banner.getAnimations().forEach((a) => a.cancel());
    el.banner.animate([
      { opacity: 0, transform: 'scale(.55)' }, { opacity: 1, transform: 'scale(1.06)', offset: 0.18 },
      { opacity: 1, transform: 'scale(1)', offset: 0.75 }, { opacity: 0, transform: 'scale(1.2)' },
    ], { duration: dur, easing: 'ease-out' });
  }
  function popEl(e) { e.getAnimations().forEach((a) => a.cancel()); e.animate([{ transform: 'scale(1.2)' }, { transform: 'scale(1)' }], { duration: 170 }); }

  const comboMult = (s) => 1 + Math.min(Math.floor(s / 4), 6) * 0.5;
  function updateScoreHud() {
    if (G.score !== shownScore) {
      shownScore = G.score;
      el.score.textContent = G.score.toLocaleString('id-ID');
      popEl(el.score);
    }
    shownStreak = G.streak;
    if (G.streak >= 2) {
      el.combo.classList.add('on');
      el.cmult.textContent = 'x' + comboMult(G.streak).toFixed(1);
      el.cstreak.textContent = G.streak;
    } else el.combo.classList.remove('on');
  }
  function updateAmmoHud() {
    const w = WEAPONS[cur];
    el.am.textContent = ammo[cur];
    el.am.classList.toggle('empty', ammo[cur] === 0);
    el.ar.textContent = '/ ' + (inB() ? res[cur] : w.mag);
    el.wn.textContent = w.name;
    wBtns.forEach((b, i) => { b.classList.toggle('on', i === cur); b.classList.toggle('lock', inB() && !own[i]); });
    el.aim.classList.toggle('on', ads);
    const nz = w.zooms.length;
    el.zoomb.classList.toggle('none', nz < 2);
    el.zoomb.textContent = zoomOf().toString().replace('.', ',') + '×';
  }
  function updateTimeHud() {
    if (G.mode !== 'timed') { el.time.textContent = '∞'; return; }
    const s = Math.max(0, Math.ceil(G.timeLeft));
    if (s !== shownSec) {
      shownSec = s;
      el.time.textContent = s;
      el.time.classList.toggle('low', s <= 10);
      if (s <= 5 && s > 0 && G.state === 'playing') A.tick();
    }
  }
  function spreadNow() {
    const w = WEAPONS[cur];
    return (w.base + bloom) * lerp(1, w.adsMul, ease(adsT)) * (1 + 0.9 * moveMag * (sprinting ? 1.6 : 1)) * (1 - 0.3 * crouchK);
  }
  function updateCross() {
    const sp = spreadNow();
    const gap = Math.max(5, (Math.tan(sp) / Math.tan((camera.fov * Math.PI) / 360)) * (window.innerHeight / 2));
    if (Math.abs(gap - lastGap) > 0.6) { lastGap = gap; el.cross.style.setProperty('--g', gap.toFixed(1) + 'px'); }
  }

  // tembak
  const hits = [];
  const tD = new THREE.Vector3(), tM = new THREE.Vector3(), tE = new THREE.Vector3(), tQ = new THREE.Vector3(), tR = new THREE.Vector3();
  // kamera belakang bahu: dipakai saat dipilih (tombol V) dan tidak sedang membidik, atau saat menonton teman
  const camO = new THREE.Vector3(), eyeV = new THREE.Vector3();
  const tpsWanted = () => inB() && settings.view === 'tps' && battle && battle.phase === 'play' && !ads;
  function poseCamera(t) {
    const sway = scoped ? 1 : 0;
    const bobY = P.air ? 0 : Math.abs(Math.sin(P.bob)) * (sprinting ? 0.034 : 0.02) * moveMag;
    const eye = 1.62 - crouchK * 0.5;
    const dk = spec ? 0 : ease(deadK), strafe = (P.vx * Math.cos(P.yaw) - P.vz * Math.sin(P.yaw)) / 6;
    camera.position.set(P.x, P.ey + lerp(eye + bobY - landK * 0.16, 0.28, dk), P.z);
    camera.rotation.set(
      P.pitch + P.rp + Math.sin(t * 1.3) * 0.0011 * sway - dk * 0.35 - landK * 0.03,
      P.yaw + P.ry + Math.cos(t * 1.7) * 0.0009 * sway,
      Math.sin(P.bob * 0.5) * 0.003 * moveMag + dk * 0.6 - (inB() ? strafe * 0.012 * (1 - adsT) : 0)
    );
    eyeV.copy(camera.position);
    const sp = spec && spec.b, k = sp ? 1 : ease(tpsK);
    if (sp) eyeV.set(sp.x, sp.y + 1.7, sp.z);
    if (k > 0.001) {
      camO.set(sp ? 0.35 : 0.55 * k, 0.16 * k, (sp ? 3.4 : 2.7) * k).applyQuaternion(camera.quaternion);
      // tarik kamera ke depan kalau ada dinding di belakang
      const l = camO.length(); camO.multiplyScalar(1 / l);
      const d = Math.min(l, battle.arena.ray(eyeV.x, eyeV.y, eyeV.z, camO.x, camO.y, camO.z, l + 0.3) - 0.22);
      camera.position.copy(eyeV).addScaledVector(camO, Math.max(0.05, d));
      if (camera.position.y < 0.25) camera.position.y = 0.25;
    }
    camera.updateMatrixWorld();
  }

  function shoot() {
    const w = WEAPONS[cur];
    if (inB()) shootBattle(w); else shootRange(w);
    afterShot(w);
  }

  function shootRange(w) {
    ammo[cur]--; G.shots++;
    A.shot(w.id);
    if (settings.vib && navigator.vibrate) { try { navigator.vibrate(w.vib); } catch (e) { /* abaikan */ } }
    const sp = spreadNow();
    const ox = camera.position.x, oy = camera.position.y, oz = camera.position.z;
    vm.muzzleWorld(tM);
    const ctx = { hole: w.hole };
    let total = 0, scored = false, neutral = false, first = null, bestPrio = 0, bestLabel = '', head = false;
    const played = {};
    for (let p = 0; p < w.pellets; p++) {
      const a = Math.random() * TAU, r = sp * Math.sqrt(Math.random()), sr = Math.sin(r);
      tD.set(sr * Math.cos(a), sr * Math.sin(a), -Math.cos(r)).applyQuaternion(camera.quaternion);
      const env = field.trace(ox, oy, oz, tD.x, tD.y, tD.z, w.pen, ctx, hits);
      let endT = hits.length >= w.pen ? hits[hits.length - 1].t : env.envT;
      for (const h of hits) {
        if (h.noScore) {
          neutral = true;
          if (h.kind === 'plate' && !played.steel) { played.steel = 1; A.hit('steel'); fx.sparks(h.x, h.y, h.z); }
          continue;
        }
        const mul = h.kind === 'board' ? w.boardMul : w.ptsMul;
        total += h.base * (1 + h.t / 35) * mul;
        scored = true;
        if (!first) first = h;
        let prio = 1;
        if (h.kind === 'board') { fx.chips(h.x, h.y, h.z); fx.ring(h.x, h.y, h.z + 0.05, 0.42 + h.t * 0.012, h.bull ? HEX.orange : HEX.ink); if (!played.paper) { played.paper = 1; A.hit(h.bull ? 'bull' : 'paper'); } if (h.label) prio = 3; }
        else if (h.kind === 'popup') { fx.chips(h.x, h.y, h.z); fx.ring(h.x, h.y, h.z + 0.05, h.head ? 0.8 : 0.55, h.head ? HEX.pink : HEX.ink); if (!played.pop) { played.pop = 1; A.hit(h.head ? 'head' : 'paper'); } if (h.head) { head = true; G.heads++; prio = 5; } }
        else if (h.kind === 'plate') { fx.sparks(h.x, h.y, h.z); fx.ring(h.x, h.y, h.z + 0.06, 0.9 + h.t * 0.01, HEX.yellow, false, 0.34); if (!played.steel) { played.steel = 1; A.hit('steel'); } prio = 2; }
        else if (h.kind === 'clay') { fx.clay(h.fx[0], h.fx[1], h.fx[2]); fx.ring(h.fx[0], h.fx[1], h.fx[2] + 0.1, 1.5, HEX.orange, false, 0.45); A.hit('clay'); G.clays++; prio = 4; }
        if (prio > bestPrio) { bestPrio = prio; bestLabel = h.label || ''; }
      }
      if (hits.length < w.pen && env.envType && env.envT < 400 && p < 4) {
        const ix = ox + tD.x * env.envT, iy = oy + tD.y * env.envT, iz = oz + tD.z * env.envT;
        fx.dust(ix, Math.max(0.05, iy), iz);
        if (env.envType === 1 && p < 2) fx.ring(ix, 0.04, iz, 0.7 + env.envT * 0.012, HEX.paper, true, 0.38);
      }
      if (endT > 150) endT = 150;
      if (p < 3 && !scoped) fx.tracer(tM.x, tM.y, tM.z, ox + tD.x * endT, oy + tD.y * endT, oz + tD.z * endT, w.tracerW, w.id === 'amr' ? 0.14 : 0.06);
    }
    if (scored) {
      G.streak++; G.bestStreak = Math.max(G.bestStreak, G.streak); G.hitShots++;
      const gain = Math.round(total * comboMult(G.streak));
      G.score += gain;
      showPop(first.x, first.y, first.z, '+' + gain, bestLabel, head);
      hitMarker(head);
      post.kick(head ? 0.75 : 0.35);
    } else if (!neutral) G.streak = 0;
  }

  // pukulan balik + mekanisme
  function afterShot(w) {
    const k = 0.85 + Math.random() * 0.3;
    const aimK = 1 - 0.35 * ease(adsT);
    P.rp += w.kickP * k * (1 + 0.05 * Math.min(burst, 8)) * aimK;
    P.ry += (Math.random() - 0.5) * 2 * w.kickY * aimK + Math.sin(burst * 0.7) * w.kickY * 0.35;
    burst++;
    bloom = Math.min(w.bloomMax, bloom + w.bloomShot);
    cd += w.interval;
    vm.fire(adsT);
    post.kick(0.2 + w.kickP * 6); post.flash(w.flash * 0.7);
    if (!w.shell) {
      vm.ejectWorld(tE);
      tQ.set(1, 0, 0).applyQuaternion(camera.quaternion);
      tR.set(0, 1, 0).applyQuaternion(camera.quaternion);
      fx.shell(tE, tQ.multiplyScalar(1.6 + Math.random()).add(tR.multiplyScalar(1.8)), 'brass');
    }
    if (w.id === 'shotgun' || w.id === 'amr') {
      cycleT = 0; cycleDur = w.interval * (w.id === 'amr' ? 0.8 : 0.75);
      A.cycle(w.id);
    }
    if (ammo[cur] === 0) autoReload = true;
    updateAmmoHud();
  }

  function startReload() {
    const w = WEAPONS[cur];
    if (reloading || ammo[cur] >= w.mag || vm.switching || healing) return;
    if (inB() && res[cur] <= 0) return;
    reloading = true; reloadT = 0; ads = ads && scopeOn() ? false : ads;
    if (inB() && battle.net) battle.net.reload(cur);
    A.reload(w.id, w.reload);
    updateAmmoHud();
  }

  function tryFire() {
    const w = WEAPONS[cur];
    if (vm.switching) return false;
    if (reloading) {
      if (w.perShell && ammo[cur] > 0) reloading = false; else return false;
    }
    if (cd > 0) return false;
    if (ammo[cur] <= 0) { A.dry(); startReload(); return false; }
    shoot();
    return true;
  }

  function selectWeapon(i) {
    if (G.state !== 'playing' && G.state !== 'countdown') return;
    if (i === cur) return;
    if (inB()) {
      if (battle.phase !== 'play') return;
      if (!own[i]) { bToast('BELUM PUNYA SENJATA'); return; }
      if (healing) cancelHeal(false);
    }
    reloading = false; ads = false; cycleT = -1; queued = false; autoReload = false; bloom = 0; burst = 0;
    cur = i; cd = Math.max(cd, 0.3);
    vm.switchTo(i);
    A.ui();
    updateAmmoHud();
  }

  // masukan
  const I = createInput({
    touch: $('touch'), stickEl: $('stick'), knobEl: $('knob'),
    fireBtns: [el.fire, el.fire2], aimBtn: el.aim, rldBtn: el.rld, pauseBtn: el.pauseBtn, wBtns,
  });
  I.onTouch = () => A.unlock();
  function cycleZoom() {
    const w = WEAPONS[cur];
    if (w.zooms.length < 2 || (G.state !== 'playing' && G.state !== 'countdown')) return;
    zi[cur] = (zi[cur] + 1) % w.zooms.length; A.ui(); updateAmmoHud(); lastGap = -1;
  }
  el.zoomb.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); A.unlock(); cycleZoom(); });
  I.onAim = () => { if (G.state === 'playing' || G.state === 'countdown') { if (inB() && (battle.phase !== 'play' || healing)) return; ads = !ads; updateAmmoHud(); } };
  I.onReload = () => { if (G.state === 'playing' && (!inB() || battle.phase === 'play')) startReload(); };
  I.onWeapon = (i) => selectWeapon(i);
  I.onPause = () => { if (G.state === 'playing' || G.state === 'countdown') pauseGame(); else if (G.state === 'paused') resumeGame(); };
  const inPlay = () => G.state === 'playing' || G.state === 'countdown';
  // mouse ala FPS: klik kanan ditahan = bidik, roda = senjata berikutnya yang dimiliki
  I.onAimHold = (on) => {
    if (!inPlay() || (inB() && (battle.phase !== 'play' || healing))) return;
    if (ads !== on) { ads = on; updateAmmoHud(); }
  };
  I.onWheel = (d) => {
    if (!inPlay()) return;
    for (let k = 1; k < WEAPONS.length; k++) {
      const i = (cur + d * k + WEAPONS.length * 4) % WEAPONS.length;
      if (!inB() || own[i]) { selectWeapon(i); return; }
    }
  };
  I.onWantLock = () => { if (inPlay() && !MOBILE) I.lock(); };
  I.onUnlock = () => { if (inPlay() && !MOBILE) pauseGame(); };
  I.onKey = (code) => {
    if (!inPlay()) return;
    if (code === 'KeyH' || code === 'KeyE') { if (G.state === 'playing') startHeal(); }
    else if (code === 'KeyC' || code === 'ControlLeft') toggleCrouch();
    else if (code === 'KeyZ') cycleZoom();
    else if (code === 'KeyM') toggleMap();
    else if (code === 'Space') doJump();
    else if (code === 'KeyV') toggleView();
    else if (code === 'KeyY') vm.inspect();
  };
  function toggleView() {
    if (!inB()) return;
    settings.view = settings.view === 'tps' ? 'fps' : 'tps'; saveSettings(); A.ui(); refreshView();
    bToast(settings.view === 'tps' ? 'KAMERA BELAKANG' : 'KAMERA MATA');
  }
  let refreshView = () => {};
  function doJump() {
    if (!inB() || G.state !== 'playing') return;
    if (battle.phase === 'plane') { battle.jump(P); return; }
    if (battle.phase === 'play' && battle.pl.alive) P.jumpT = 0.12; // diingat sebentar: tekan sedikit sebelum mendarat tetap melompat
  }
  const lockMouse = () => { if (!MOBILE) I.lock(); };

  // gyro, bantuan bidik, penanda musuh
  let segGyroRefresh = () => {}; // diganti setelah panel pengaturan dibangun
  const gy = createGyro();
  const gOut = { yaw: 0, pitch: 0 };
  const GMODES = [['off', 'MATI'], ['ads', 'BIDIK+TEMBAK'], ['on', 'SELALU']];
  function gyroLabel() {
    const m = settings.gyro;
    if (m === 'off') return 'GYRO MATI';
    if (gy.status === 'none' || gy.status === 'denied') return 'GYRO ✗';
    return m === 'on' ? 'GYRO ✓' : 'GYRO ◎';
  }
  function refreshGyroUi() {
    el.gyrob.textContent = gyroLabel();
    el.gyrob.classList.toggle('off', settings.gyro === 'off');
    el.gyrob.classList.toggle('bad', settings.gyro !== 'off' && (gy.status === 'none' || gy.status === 'denied'));
    const st = $('gyroSt');
    if (st) st.textContent = gy.status === 'ok' ? 'SENSOR AKTIF' : gy.status === 'wait' ? 'MENCARI SENSOR…' : gy.status === 'denied' ? 'IZIN DITOLAK'
      : gy.status === 'none' ? (gy.why === 'frame' ? 'DIBLOKIR APLIKASI · BUKA FILE .HTML DI CHROME' : gy.why === 'insecure' ? 'BUTUH KONEKSI AMAN (HTTPS)' : 'TIDAK ADA DATA · CEK IZIN SENSOR GERAK DI CHROME') : 'BELUM DICEK';
    if (st) st.className = gy.status === 'ok' ? 'good' : (gy.status === 'none' || gy.status === 'denied') ? 'bad' : '';
  }
  gy.onStatus = (s) => {
    refreshGyroUi();
    if (s === 'ok' && settings.gyro !== 'off' && G.state === 'playing') toastAny('GYRO AKTIF · PUTAR HP UNTUK MEMBIDIK');
    if ((s === 'none' || s === 'denied') && settings.gyro !== 'off' && G.state === 'playing') toastAny(gy.why === 'frame' ? 'GYRO DIBLOKIR DI SINI · BUKA FILE .HTML DI CHROME' : 'GYRO TIDAK TERBACA · PAKAI GESER LAYAR');
  };
  function toastAny(t) { if (inB()) bToast(t); else banner(t, '', 1400); }
  function gyroOn() { if (settings.gyro !== 'off') gy.start(); refreshGyroUi(); }
  el.gyrob.addEventListener('pointerdown', (e) => {
    e.preventDefault(); e.stopPropagation(); A.unlock();
    const i = GMODES.findIndex((g) => g[0] === settings.gyro);
    settings.gyro = GMODES[(i + 1) % GMODES.length][0]; saveSettings();
    gy.clear(); gyroOn(); A.ui(); segGyroRefresh();
  });
  // putaran dari sensor (rad): nol jika tidak aktif pada kondisi sekarang
  function gyroDelta(active, zoomRatio) {
    gy.take(gOut);
    if (!active || settings.gyro === 'off' || gy.status !== 'ok') return false;
    if (settings.gyro === 'ads' && !(ads || I.fire)) return false;
    const k = gy.gain * settings.gsens * Math.pow(zoomRatio, 0.8);
    gOut.yaw *= k; gOut.pitch *= k;
    return true;
  }

  // bantuan bidik (hanya battle): friksi saat silang bidik dekat musuh + tarikan halus saat menembak/membidik
  const AS = [{ fr: 1, mag: 0, tol: 0 }, { fr: 0.72, mag: 1.6, tol: 0.05 }, { fr: 0.5, mag: 3.2, tol: 0.1 }];
  function aimAssist(dt, push) {
    const a = AS[settings.assist] || AS[0];
    battle.tol = battle.net ? 0 : a.tol; // online: yang dihitung kena harus sama dengan hitungan server
    if (!a.mag) return 1;
    const B = battle, bots = B.sim.bots;
    const cp = Math.cos(P.pitch), fx = -Math.sin(P.yaw) * cp, fy = Math.sin(P.pitch), fz = -Math.cos(P.yaw) * cp;
    const ex = eyeV.x, ey = eyeV.y, ez = eyeV.z;
    let best = null, bestE = 1e9;
    for (let i = 0; i < bots.length; i++) {
      const b = bots[i];
      if (!b.alive || b.air > 0) continue;
      const dx = b.x - ex, dz = b.z - ez, dy = b.y + 1.3 - ey, d = Math.hypot(dx, dy, dz);
      if (b.ally || d < 2 || d > 230) continue;
      const dot = (dx * fx + dy * fy + dz * fz) / d;
      if (dot < 0.9) continue;
      const ang = Math.acos(Math.min(1, dot)), rad = Math.atan(0.95 / d) + 0.01;
      if (ang > rad * 1.6) continue;
      if (time - (b.pvT || -9) > 0.12) { b.pvT = time; b.pv = B.arena.los(ex, ey, ez, b.x, b.y + 1.3, b.z); }
      if (!b.pv) continue;
      const e = ang / rad;
      if (e < bestE) { bestE = e; best = b; }
    }
    if (!best) return 1;
    const inside = clamp(bestE < 1 ? 1 : 1 - (bestE - 1) / 0.6, 0, 1);
    if (push && inside > 0) {
      const dx = best.x - ex, dz = best.z - ez, h = Math.hypot(dx, dz);
      const k = Math.min(0.5, a.mag * dt * inside);
      P.yaw += angDiff(Math.atan2(-dx, -dz), P.yaw) * k;
      P.pitch += (Math.atan2(best.y + 1.3 - ey, h) - P.pitch) * k;
    }
    return lerp(1, a.fr, inside);
  }

  // tembak otomatis (hanya battle): menembak sendiri saat silang bidik tepat di badan musuh yang terlihat
  const AMODES = [[0, 'MATI'], [1, 'BIDIK'], [2, 'SELALU']];
  let autoOn = 0, autoLast = 0;
  function autoLabel() { return settings.auto === 0 ? 'AUTO ✗' : settings.auto === 1 ? 'AUTO ◎' : 'AUTO ✓'; }
  function refreshAutoUi() {
    el.autob.textContent = autoLabel();
    el.autob.classList.toggle('off', settings.auto === 0);
  }
  el.autob.addEventListener('pointerdown', (e) => {
    e.preventDefault(); e.stopPropagation(); A.unlock();
    settings.auto = (settings.auto + 1) % AMODES.length; saveSettings(); autoOn = 0;
    refreshAutoUi(); A.ui(); if (segAutoRefresh) segAutoRefresh();
  });
  let segAutoRefresh = null;
  // true bila silang bidik sudah cukup lama (dwell) di musuh dalam jangkauan efektif senjata
  function autoAimed(w) {
    if (!settings.auto || !inB() || battle.phase !== 'play' || healing || reloading || vm.switching || ammo[cur] <= 0) { autoOn = 0; autoLast = time; return false; }
    if (settings.auto === 1 && !ads) { autoOn = 0; autoLast = time; return false; }
    const gap = time - autoLast;
    if (gap >= 0.022) {
      autoLast = time;
      aimDir(tD);
      battle.trace(eyeV.x, eyeV.y, eyeV.z, tD.x, tD.y, tD.z, 1, hits);
      const h = hits[0] && !hits[0].bot.ally ? hits[0] : null;
      autoOn = h && h.t >= 1.5 && h.t <= WSTAT[w.id].fall[1] * 0.85 ? autoOn + Math.min(gap, 0.1) : 0;
    }
    return autoOn >= (w.id === 'amr' ? 0.14 : 0.07);
  }

  // penanda musuh: segitiga + jarak di atas kepala musuh yang terlihat (tanpa tembus dinding)
  const mkEls = [], MK = 6;
  for (let i = 0; i < MK; i++) {
    const d = document.createElement('div'); d.className = 'mk'; d.innerHTML = '<i></i><b></b>';
    d.style.display = 'none'; $('bmarks').appendChild(d); mkEls.push({ d, t: d.lastChild, shown: false, txt: '' });
  }
  const mkList = [];
  function updateMarks() {
    const B = battle;
    let n = 0;
    if (settings.marks && B.phase === 'play') {
      const bots = B.sim.bots;
      const cp = Math.cos(P.pitch), fx = -Math.sin(P.yaw) * cp, fy = Math.sin(P.pitch), fz = -Math.cos(P.yaw) * cp;
      const ex = camera.position.x, ey = camera.position.y, ez = camera.position.z;
      mkList.length = 0;
      for (let i = 0; i < bots.length; i++) {
        const b = bots[i];
        if (!b.alive || b.air > 0) continue;
        const dx = b.x - ex, dz = b.z - ez, dy = b.y + 1.7 - ey, d = Math.hypot(dx, dy, dz);
        if (!b.ally && (d < 6 || d > 190)) continue;
        if ((dx * fx + dy * fy + dz * fz) / d < 0.2) continue;
        if (time - (b.mvT || -9) > 0.15) { b.mvT = time; b.mv = b.ally || B.arena.los(ex, ey, ez, b.x, b.y + 1.55, b.z) || B.arena.los(ex, ey, ez, b.x, b.y + 1.0, b.z); }
        if (!b.mv) continue;
        b.mD = d; mkList.push(b);
      }
      mkList.sort((a, c) => a.mD - c.mD);
      const W = window.innerWidth, H = window.innerHeight;
      for (let i = 0; i < mkList.length && n < MK; i++) {
        const b = mkList[i];
        v3.set(b.x, b.y + 2.2, b.z).project(camera);
        if (v3.z > 1) continue;
        const sx = (v3.x * 0.5 + 0.5) * W, sy = (-v3.y * 0.5 + 0.5) * H;
        if (sx < -20 || sx > W + 20 || sy < -20 || sy > H + 20) continue;
        const m = mkEls[n++];
        if (!m.shown) { m.d.style.display = ''; m.shown = true; }
        m.d.style.transform = `translate3d(${sx.toFixed(1)}px,${sy.toFixed(1)}px,0)`;
        if (m.ally !== !!b.ally) { m.ally = !!b.ally; m.d.classList.toggle('ally', m.ally); }
        const txt = b.human ? b.name + ' ' + Math.round(b.mD) + 'M' : Math.round(b.mD) + 'M';
        if (txt !== m.txt) { m.txt = txt; m.t.textContent = txt; }
      }
    }
    for (let i = n; i < MK; i++) { const m = mkEls[i]; if (m.shown) { m.d.style.display = 'none'; m.shown = false; } }
  }

  // alur layar
  const screens = ['menu', 'rooms', 'lobby', 'pause', 'settings', 'result', 'fin'];
  function showScreen(name) { screens.forEach((n) => $(n).classList.toggle('on', n === name)); }
  function setHud(on) { el.hud.classList.toggle('on', on); document.body.classList.toggle('ingame', on); }
  document.body.classList.toggle('desk', !MOBILE);
  function refreshBest() { $('bestTxt').textContent = G.best.toLocaleString('id-ID'); }
  refreshBest();

  // hanya HP: di laptop permintaan fullscreen memakai izin klik yang sama dengan kunci kursor, sehingga kunci ditolak
  function goFullscreen() {
    if (!MOBILE) return;
    const d = document.documentElement;
    try {
      const req = d.requestFullscreen || d.webkitRequestFullscreen;
      if (req && !document.fullscreenElement) { const p = req.call(d, { navigationUI: 'hide' }); if (p && p.catch) p.catch(() => {}); }
    } catch (e) { /* abaikan */ }
    try { if (screen.orientation && screen.orientation.lock) screen.orientation.lock('landscape').catch(() => {}); } catch (e) { /* abaikan */ }
    try { if (navigator.wakeLock) navigator.wakeLock.request('screen').catch(() => {}); } catch (e) { /* abaikan */ }
  }

  function startRound(mode) {
    if (mode === 'battle') { replay(); return; }
    leaveBattle();
    A.unlock(); A.setEnabled(settings.snd); A.ui();
    goFullscreen();
    clearTimeout(resultTimer);
    Object.assign(G, { mode, score: 0, shots: 0, hitShots: 0, streak: 0, bestStreak: 0, heads: 0, clays: 0, timeLeft: 90, cdT: 0, cdStep: -1 });
    setBase(); zi.fill(0); applyFov(true); gy.clear(); gyroOn();
    WEAPONS.forEach((w, i) => { ammo[i] = w.mag; });
    cur = 0; vm.use(0); vm.sw = 1; vm.phase = '';
    P.x = 0; P.z = 2.4; P.yaw = 0; P.pitch = 0; P.rp = P.ry = 0; P.bob = 0;
    ads = false; adsT = 0; cd = 0; bloom = 0; burst = 0; reloading = false; cycleT = -1; queued = false; autoReload = false;
    field.resetAll(); field.silent = false;
    if (mode === 'free') field.setDiff(0.3);
    I.reset();
    shownScore = -1; shownStreak = -1; shownSec = -1;
    el.tlabel.textContent = mode === 'timed' ? 'WAKTU' : 'LATIHAN';
    el.time.classList.remove('low');
    updateScoreHud(); updateAmmoHud(); updateTimeHud();
    showScreen(null); setHud(true); lockMouse();
    el.tip.textContent = MOBILE ? 'KIRI = JALAN · KANAN = BIDIK · UNGU = TEMBAK' : 'MOUSE = BIDIK · KLIK KIRI = TEMBAK · KLIK KANAN = ZOOM · WASD = JALAN';
    el.tip.classList.remove('on'); void el.tip.offsetWidth; el.tip.classList.add('on');
    G.state = mode === 'timed' ? 'countdown' : 'playing';
    gov.round();
    if (mode !== 'timed') banner('LATIHAN', 'TEMBAK SEMUA YANG BERGERAK', 1300);
  }

  function pauseGame() {
    if (inB()) A.windLevel(0.02);
    G.prev = G.state; G.state = 'paused';
    I.reset(); showScreen('pause'); I.unlock();
  }
  function resumeGame() {
    G.state = G.prev || 'playing';
    showScreen(null); I.reset(); gy.clear(); lockMouse();
  }
  function toMenu() {
    clearTimeout(resultTimer);
    leaveBattle();
    A.windOff();
    G.state = 'menu'; I.reset(); setHud(false); showScreen('menu'); I.unlock();
    field.resetAll(); field.silent = true;
    refreshBest();
    el.scope.classList.remove('on'); scoped = false;
  }

  function endRound() {
    G.state = 'result'; I.reset(); I.unlock();
    A.end();
    banner('WAKTU HABIS!', '', 1200);
    const acc = G.shots ? Math.round((100 * G.hitShots) / G.shots) : 0;
    const isNew = G.score > G.best;
    if (isNew) { G.best = G.score; store.set('riso.best.timed', G.best); }
    resultTimer = setTimeout(() => {
      if (G.state !== 'result') return;
      $('rScore').textContent = G.score.toLocaleString('id-ID');
      $('rAcc').textContent = acc + '%';
      $('rStreak').textContent = G.bestStreak;
      $('rHead').textContent = G.heads;
      $('rClay').textContent = G.clays;
      $('rNew').classList.toggle('on', isNew);
      if (isNew) A.record();
      setHud(false); showScreen('result');
      el.scope.classList.remove('on'); scoped = false;
    }, 1300);
  }

  $('btnBattle').onclick = () => startBattle('br');
  $('btnDm').onclick = () => startBattle('dm');
  $('brAgain').onclick = () => replay();
  $('brMenu').onclick = () => { A.ui(); toMenu(); };
  $('btnTimed').onclick = () => startRound('timed');
  $('btnFree').onclick = () => startRound('free');
  let settingsFrom = 'menu';
  $('btnSet').onclick = () => { A.unlock(); A.ui(); settingsFrom = 'menu'; showScreen('settings'); };
  $('pSet').onclick = () => { A.ui(); settingsFrom = 'pause'; showScreen('settings'); };
  $('sBack').onclick = () => { A.ui(); showScreen(settingsFrom); };
  $('pResume').onclick = () => { A.ui(); resumeGame(); };
  $('pRestart').onclick = () => startRound(G.mode);
  $('pMenu').onclick = () => { A.ui(); toMenu(); };
  $('rAgain').onclick = () => startRound('timed');
  $('rMenu').onclick = () => { A.ui(); toMenu(); };

  // pengaturan
  function seg(id, opts, get, set) {
    const root = $(id);
    root.innerHTML = '';
    const refresh = () => [...root.children].forEach((b, i) => b.classList.toggle('on', opts[i][0] === get()));
    opts.forEach(([val, label]) => {
      const b = document.createElement('button');
      b.textContent = label;
      b.onclick = () => { set(val); saveSettings(); refresh(); A.ui(); };
      root.appendChild(b);
    });
    refresh();
  }
  seg('segVib', [[true, 'NYALA'], [false, 'MATI']], () => settings.vib, (v) => { settings.vib = v; if (v && navigator.vibrate) { try { navigator.vibrate(20); } catch (e) { /* abaikan */ } } });
  seg('segSnd', [[true, 'NYALA'], [false, 'MATI']], () => settings.snd, (v) => { settings.snd = v; A.setEnabled(v); });
  seg('segQ', [['eco', 'HEMAT'], ['auto', 'AUTO'], ['high', 'TINGGI']], () => settings.q, (v) => setQuality(v));
  seg('segFps', [['cap', '60'], ['max', 'MAKS (120)']], () => settings.fps, (v) => { settings.fps = v; measured = false; rafDts.length = 0; gov.reset(); });
  seg('segFx', [[true, 'NYALA'], [false, 'MATI']], () => settings.fx, (v) => { settings.fx = v; applyFx(); gov.reset(); });
  const themeSeg = () => seg('segTheme', [['lila', 'LILA'], ['senja', 'SENJA'], ['siang', 'SIANG'], ['malam', 'MALAM']], () => settings.theme, (v) => { applyTheme(v); chipsRefresh(); });
  // pilihan tema cepat di menu utama
  const chipRow = $('themeRow'), chipDots = { lila: '#8c55c1', senja: '#ff6a3d', siang: '#ffd23f', malam: '#2b1d66' };
  const chips = [['lila', 'LILA'], ['senja', 'SENJA'], ['siang', 'SIANG'], ['malam', 'MALAM']].map(([id, label]) => {
    const b = document.createElement('button');
    const dot = document.createElement('i'); dot.style.background = chipDots[id];
    b.className = 'tchip'; b.append(dot, label);
    b.onclick = () => { applyTheme(id); saveSettings(); chipsRefresh(); themeSeg(); A.ui(); };
    chipRow.appendChild(b);
    return [id, b];
  });
  function chipsRefresh() { chips.forEach(([id, b]) => b.classList.toggle('on', id === settings.theme)); }
  chipsRefresh();
  themeSeg();
  const sens = $('sSens');
  sens.value = settings.sens;
  $('sensV').textContent = (+settings.sens).toFixed(1);
  sens.oninput = () => { settings.sens = +sens.value; $('sensV').textContent = settings.sens.toFixed(1); saveSettings(); };

  // gyro, bantuan bidik, penanda, kesulitan, FOV
  segGyroRefresh = () => seg('segGyro', GMODES, () => settings.gyro, (v) => { settings.gyro = v; gy.clear(); gyroOn(); });
  segGyroRefresh();
  const gsl = $('sGyro');
  gsl.value = settings.gsens; $('gyroV').textContent = (+settings.gsens).toFixed(1);
  gsl.oninput = () => { settings.gsens = +gsl.value; $('gyroV').textContent = settings.gsens.toFixed(1); saveSettings(); };
  seg('segAssist', [[0, 'MATI'], [1, 'SEDANG'], [2, 'TINGGI']], () => settings.assist, (v) => { settings.assist = v; if (battle) battle.tol = AS[v].tol; });
  segAutoRefresh = () => seg('segAuto', AMODES, () => settings.auto, (v) => { settings.auto = v; autoOn = 0; refreshAutoUi(); });
  segAutoRefresh(); refreshAutoUi();
  refreshView = () => seg('segView', [['fps', 'MATA'], ['tps', 'BELAKANG']], () => settings.view, (v) => { settings.view = v; });
  refreshView();
  seg('segMarks', [[true, 'NYALA'], [false, 'MATI']], () => settings.marks, (v) => { settings.marks = v; });
  const diffOpts = DIFFS.map((d, i) => [i, d.name]);
  seg('segDiff', diffOpts, () => settings.diff, (v) => { settings.diff = v; diffChipsRefresh(); });
  seg('segTarget', [[25, '25'], [50, '50'], [100, '100']], () => settings.dmTarget, (v) => { settings.dmTarget = v; refreshBattleBest(); });
  const fsl = $('sFov');
  fsl.value = settings.fov; $('fovV').textContent = settings.fov;
  fsl.oninput = () => { settings.fov = +fsl.value; $('fovV').textContent = settings.fov; saveSettings(); setBase(); applyFov(true); };
  // pilihan kesulitan cepat di menu utama
  const diffRow = $('diffRow');
  const diffChips = DIFFS.map((d, i) => {
    const b = document.createElement('button');
    b.className = 'tchip'; b.textContent = d.name;
    b.onclick = () => { settings.diff = i; saveSettings(); diffChipsRefresh(); seg('segDiff', diffOpts, () => settings.diff, (v) => { settings.diff = v; diffChipsRefresh(); }); A.ui(); };
    diffRow.appendChild(b);
    return b;
  });
  function diffChipsRefresh() { diffChips.forEach((b, i) => b.classList.toggle('on', i === settings.diff)); }
  diffChipsRefresh();
  refreshGyroUi();

  document.addEventListener('visibilitychange', () => { if (document.hidden && (G.state === 'playing' || G.state === 'countdown')) pauseGame(); });
  window.addEventListener('resize', resize);
  window.addEventListener('orientationchange', () => setTimeout(resize, 120));
  ['gesturestart', 'gesturechange', 'contextmenu', 'dblclick'].forEach((n) => document.addEventListener(n, (e) => e.preventDefault()));


  // update
  const baseSens = 0.0036;
  // siklus senjata bersama: pukulan balik, isi ulang, tembak (dipakai mode lapangan & battle)
  function gunTick(dt, w, live) {
    // pukulan balik / bloom
    const kr = Math.exp(-dt * w.kickRec);
    P.rp *= kr; P.ry *= kr;
    bloom = Math.max(0, bloom - w.bloomRec * dt);
    burst = Math.max(0, burst - dt * 5);
    adsT = clamp(adsT + (ads ? 1 : -1) * (dt / 0.17), 0, 1);

    poseCamera(time); // sinkronkan kamera sebelum menembak (tanpa jeda satu frame)

    // siklus senjata
    cd = Math.max(cd - dt, -0.03);
    if (cycleT >= 0) { cycleT += dt; if (cycleT >= cycleDur) cycleT = -1; }
    if (reloading) {
      reloadT += dt;
      if (w.perShell) {
        if (reloadT >= w.reload) {
          reloadT -= w.reload;
          if (inB()) { if (res[cur] <= 0) reloading = false; else { res[cur]--; ammo[cur]++; } } else ammo[cur]++;
          A.reload('shotgun', w.reload); updateAmmoHud();
          if (ammo[cur] >= w.mag || (inB() && res[cur] <= 0)) reloading = false;
        }
      } else if (reloadT >= w.reload) {
        if (inB()) { const n = Math.min(w.mag - ammo[cur], res[cur]); ammo[cur] += n; res[cur] -= n; } else ammo[cur] = w.mag;
        reloading = false; updateAmmoHud();
      }
    }
    if (autoReload && cd <= 0 && !reloading && live) { autoReload = false; startReload(); }

    if (live) {
      // tembak
      const edge = I.fireEdge; I.fireEdge = 0;
      const aut = autoAimed(w);
      if (w.auto) {
        if (I.fire || edge || aut) tryFire();
      } else {
        if (edge) { if (cd <= 0) { if (!tryFire()) queued = false; } else if (cd < 0.16) queued = true; }
        if (queued && cd <= 0) { queued = false; tryFire(); }
        else if (aut && cd <= 0) tryFire();
      }
    } else I.fireEdge = 0;
  }

  function play(dt) {
    const w = WEAPONS[cur];
    const live = G.state === 'playing';

    // arah bidik
    const zoomRatio = Math.tan((camera.fov * Math.PI) / 360) / Math.tan((baseFov * Math.PI) / 360);
    const scale = baseSens * settings.sens * Math.pow(zoomRatio, 0.85);
    let lx = I.lookDX, ly = I.lookDY;
    I.lookDX = I.lookDY = 0;
    const K = I.keys;
    if (K.size) {
      lx += ((K.has('ArrowRight') ? 1 : 0) - (K.has('ArrowLeft') ? 1 : 0)) * 420 * dt;
      ly += ((K.has('ArrowDown') ? 1 : 0) - (K.has('ArrowUp') ? 1 : 0)) * 420 * dt;
    }
    const gOn = gyroDelta(live, zoomRatio);
    lastLX = lx - (gOn ? gOut.yaw / Math.max(scale, 1e-4) : 0); lastLY = ly - (gOn ? gOut.pitch / Math.max(scale, 1e-4) : 0);
    P.yaw = clamp(P.yaw - lx * scale + (gOn ? gOut.yaw : 0), -1.75, 1.75);
    P.pitch = clamp(P.pitch - ly * scale + (gOn ? gOut.pitch : 0), -1.2, 1.25);

    // gerak
    let ix = I.mx, iy = I.my;
    if (K.size) {
      ix += (K.has('KeyD') ? 1 : 0) - (K.has('KeyA') ? 1 : 0);
      iy += (K.has('KeyW') ? 1 : 0) - (K.has('KeyS') ? 1 : 0);
    }
    const m = Math.hypot(ix, iy);
    if (m > 1) { ix /= m; iy /= m; }
    const spd = 3.9 * (1 - 0.5 * ease(adsT));
    const sy = Math.sin(P.yaw), cy = Math.cos(P.yaw);
    P.x = clamp(P.x + (cy * ix - sy * iy) * spd * dt, WORLD.bounds.x0, WORLD.bounds.x1);
    P.z = clamp(P.z + (-sy * ix - cy * iy) * spd * dt, WORLD.bounds.z0, WORLD.bounds.z1);
    moveMag += (Math.min(1, m) - moveMag) * (1 - Math.exp(-dt * 10));
    P.bob += dt * 8.5 * moveMag;

    gunTick(dt, w, live);
    if (live) {
      // waktu
      if (G.mode === 'timed') {
        G.timeLeft -= dt;
        field.setDiff(clamp(1 - G.timeLeft / 90, 0, 1));
        updateTimeHud();
        if (G.timeLeft <= 0) { G.timeLeft = 0; updateTimeHud(); endRound(); }
      }
    } else if (G.state === 'countdown') {
      I.fireEdge = 0;
      G.cdT += dt;
      const steps = [[0, 'SIAP', 'KIRI JALAN · KANAN BIDIK'], [0.9, '3', ''], [1.7, '2', ''], [2.5, '1', '']];
      const idx = G.cdT >= 3.3 ? 4 : G.cdT >= 2.5 ? 3 : G.cdT >= 1.7 ? 2 : G.cdT >= 0.9 ? 1 : 0;
      if (idx > G.cdStep) {
        G.cdStep = idx;
        if (idx < 4) { banner(steps[idx][1], idx === 0 && !MOBILE ? 'WASD JALAN · MOUSE BIDIK' : steps[idx][2], 780); if (idx > 0) A.tick(); }
        else { banner('TEMBAK!', '', 900); A.go(); G.state = 'playing'; }
      }
    }
    if (G.score !== shownScore || G.streak !== shownStreak) updateScoreHud();

    const zoom = applyFov(false);
    scoped = scopeOn() && adsT > 0.62;
    el.scope.classList.toggle('on', scoped);
    el.cross.classList.toggle('off', scoped);
    return zoom;
  }

  // =====================================================================  MODE BATTLE ROYALE
  const bel = {
    mini: $('mini'), cmp: $('cmp'), bz: $('bz'), bzt: $('bzt'), alive: $('bAlive'), kills: $('bKills'), kfeed: $('kfeed'), toast: $('btoast'),
    alt: $('bAlt'), hp: $('hp'), hpI: document.querySelector('#hp i'), hpT: $('hpT'),
    gHelm: $('gHelm'), gVest: $('gVest'), jump: $('jumpb'), mboard: $('mboard'), board: $('board'), rspN: $('rspN'), rspBy: $('rspBy'),
    stL0: document.querySelector('#bstat .bc:first-child span'), stL1: document.querySelector('#bstat .bc:last-child span'),
    heal: $('heal'), healN: $('healN'), healbar: $('healbar'), healI: document.querySelector('#healbar i'), crch: $('crch'),
    hurt: $('hurt'), dmg: $('dmg'), minib: $('minib'), minit: $('minit'),
  };
  const dmEls = [];
  for (let i = 0; i < 4; i++) { const d = document.createElement('div'); d.className = 'dm'; d.innerHTML = '<i></i>'; bel.dmg.appendChild(d); dmEls.push(d); }
  let dmI = 0, stepK = 0;
  const hudC = { alive: -1, kills: -1, zt: '', hp: -1, gear: '', alt: -1, hdg: -999, meds: -1, rsp: -1 };
  const lb = createBoard(bel.mboard, bel.board);
  let boardOpen = false, boardT = 0, leadMark = 0;
  function setBoard(on) {
    boardOpen = on && isDM();
    bel.board.classList.toggle('on', boardOpen);
    boardT = 0;
  }
  bel.mboard.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); setBoard(!boardOpen); A.ui(); });
  bel.board.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); setBoard(false); });
  window.addEventListener('keydown', (e) => { if (e.code === 'Tab' && isDM()) { e.preventDefault(); if (!e.repeat) setBoard(true); } });
  window.addEventListener('keyup', (e) => { if (e.code === 'Tab') setBoard(false); });
  bel.jump.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); A.unlock(); if (inB() && battle.phase === 'plane') battle.jump(P); });
  const STREAK = { 2: 'DUA BERUNTUN', 3: 'TIGA BERUNTUN', 5: 'TAK TERBENDUNG', 7: 'MENGAMUK', 10: 'LEGENDA ARENA', 15: 'TIDAK MASUK AKAL', 20: 'DEWA PERANG' };
  // muatan awal mode tarung kill: pistol + AR, amunisi cadangan cukup
  function dmLoadout() {
    own.fill(false); own[0] = own[1] = true;
    WEAPONS.forEach((w, i) => { ammo[i] = w.mag; res[i] = 0; });
    res[0] = 36; res[1] = 120;
    cur = 1; vm.use(1); vm.sw = 1; vm.phase = '';
    reloading = false; ads = false; cycleT = -1; queued = false; autoReload = false; bloom = 0; burst = 0;
  }
  function paintGear(node, g, T) {
    node.querySelector('b').textContent = g.lv ? 'LV' + g.lv : '-';
    node.classList.toggle('none', !g.lv);
    node.dataset.lv = g.lv;
    node.querySelector('s').style.transform = `scaleX(${g.lv ? Math.max(0, g.dur / T[g.lv].dur).toFixed(3) : 0})`;
  }
  const itemLabel = (t) => (/^vest/.test(t) ? 'ROMPI LV' + t[4] : /^helm/.test(t) ? 'HELM LV' + t[4] : t === 'ammo' ? 'AMUNISI' : t === 'med' ? 'MEDKIT' : t.toUpperCase());
  const AMMO_GIVE = [12, 30, 8, 5], AMMO_CAP = [48, 120, 32, 20];

  function bToast(text, big) {
    const t = bel.toast;
    t.textContent = text; t.classList.toggle('big', !!big);
    t.getAnimations().forEach((a) => a.cancel());
    t.animate([
      { opacity: 0, transform: 'translate(-50%,10px) scale(.9)' }, { opacity: 1, transform: 'translate(-50%,0) scale(1)', offset: 0.1 },
      { opacity: 1, transform: 'translate(-50%,0) scale(1)', offset: 0.78 }, { opacity: 0, transform: 'translate(-50%,-6px) scale(1)' },
    ], { duration: big ? 2000 : 1500, fill: 'forwards' });
  }
  function bFeed(killer, victim, wname, head, involved) {
    const d = document.createElement('div');
    d.className = 'kf' + (involved ? ' me' : '');
    const nm = (n, cls) => { const b = document.createElement('b'); b.textContent = n; if (cls) b.className = cls; return b; };
    d.append(nm(killer || 'ZONA', killer === 'KAMU' ? 'you' : killer ? '' : 'zn'));
    const w = document.createElement('i'); w.textContent = killer ? (wname || '') + (head ? ' ◎' : '') : '▸'; d.append(w);
    d.append(nm(victim, victim === 'KAMU' ? 'you' : ''));
    bel.kfeed.appendChild(d);
    while (bel.kfeed.children.length > 5) bel.kfeed.firstChild.remove();
    setTimeout(() => d.remove(), 6500);
  }
  function updateHealBtn() {
    if (!battle) return;
    const n = battle.pl.meds;
    bel.healN.textContent = n;
    bel.heal.classList.toggle('none', n <= 0);
  }
  function startHeal() {
    if (!inB() || battle.phase !== 'play' || healing) return;
    const pl = battle.pl;
    if (pl.meds <= 0) { bToast('MEDKIT HABIS'); return; }
    if (pl.hp >= 100) { bToast('HP SUDAH PENUH'); return; }
    ads = false; reloading = false; cycleT = -1; updateAmmoHud();
    healing = { t: 0, dur: 2.6 };
    if (battle.net) battle.net.heal(true);
    A.healStart();
    bel.healI.style.width = '0%';
    bel.healbar.classList.add('on');
  }
  function cancelHeal(msg) {
    if (!healing) return;
    healing = null;
    if (battle.net) battle.net.heal(false);
    bel.healbar.classList.remove('on');
    if (msg !== false) bToast('PENYEMBUHAN DIBATALKAN');
  }

  // petunjuk tembakan musuh: panah merah searah sumber
  function hurtArc(sx, sz) {
    const srcYaw = Math.atan2(-(sx - P.x), -(sz - P.z));
    const rel = angDiff(srcYaw, P.yaw);
    const d = dmEls[dmI]; dmI = (dmI + 1) % dmEls.length;
    d.style.transform = `rotate(${(-rel * 180) / Math.PI}deg)`;
    d.getAnimations().forEach((a) => a.cancel());
    d.animate([{ opacity: 1 }, { opacity: 1, offset: 0.55 }, { opacity: 0 }], { duration: 1500, fill: 'forwards' });
  }

  const BH = {
    toast: (t, big) => bToast(t, big),
    feed: bFeed,
    hurt(sx, sz, dm, head) {
      if (healing) cancelHeal(true);
      A.hurt(dm > 22);
      if (sx != null) hurtArc(sx, sz);
      bel.hurt.getAnimations().forEach((a) => a.cancel());
      bel.hurt.animate([{ opacity: clamp(0.45 + dm / 40, 0.5, 1) }, { opacity: 0 }], { duration: 650, easing: 'ease-out' });
      post.kick(clamp(0.35 + dm / 50, 0.4, 1)); post.flash(0.3);
      P.rp += 0.012 + Math.random() * 0.01; P.ry += (Math.random() - 0.5) * 0.03;
      if (settings.vib && navigator.vibrate) { try { navigator.vibrate(head ? [30, 20, 40] : 25); } catch (e) { /* abaikan */ } }
    },
    zoneHit() {
      bel.hurt.getAnimations().forEach((a) => a.cancel());
      bel.hurt.animate([{ opacity: 0.55 }, { opacity: 0 }], { duration: 500 });
      if (settings.vib && navigator.vibrate) { try { navigator.vibrate(20); } catch (e) { /* abaikan */ } }
    },
    whiz() { post.kick(0.12); },
    kill(head, name, streak) {
      bToast('ELIMINASI · ' + name, true);
      if (STREAK[streak]) banner(STREAK[streak], streak + ' KILL TANPA TUMBANG', 1200);
      if (settings.vib && navigator.vibrate) { try { navigator.vibrate([20, 30, 50]); } catch (e) { /* abaikan */ } }
    },
    respawned() {
      document.body.classList.remove('dead', 'lowhp');
      dmLoadout(); crouchOn = false; bel.crch.classList.remove('on');
      updateAmmoHud(); updateHealBtn();
      bToast('KAMU MUNCUL LAGI');
    },
    // jawaban server saat online
    hit: (x, y, z, dealt, head, killed) => hitFeedback(x, y, z, dealt, head, killed),
    ammo(o, mag, rs_) {
      o.forEach((v, i) => { own[i] = v; ammo[i] = mag[i]; res[i] = rs_[i]; });
      if (reloading && ammo[cur] >= WEAPONS[cur].mag) reloading = false;
      updateAmmoHud();
    },
    got(type) {
      A.pickup();
      const i = WEAPONS.findIndex((w) => w.id === type);
      if (i >= 0 && !own[i]) { own[i] = true; ammo[i] = WEAPONS[i].mag; if (i > cur) selectWeapon(i); }
      bToast('+ ' + itemLabel(type));
    },
    lostTo(name, kills) { banner(name + ' MENANG', kills + ' KILL', 2600); },
    died(name, wname, respawn, watch) {
      specT = watch ? 2.4 : 1e9;
      if (respawn) {
        cancelHeal(false); ads = false; I.fire = false; scoped = false; el.scope.classList.remove('on');
        document.body.classList.add('dead'); document.body.classList.remove('lowhp');
        bel.rspBy.textContent = name === 'ZONA BIRU' ? 'MUNCUL LAGI SEBENTAR LAGI' : 'DITEMBAK ' + name.toUpperCase() + (wname ? ' · ' + wname : '');
        post.kick(0.8); post.flash(0.4);
        if (settings.vib && navigator.vibrate) { try { navigator.vibrate([60, 40, 100]); } catch (e) { /* abaikan */ } }
        return;
      }
      cancelHeal(false); ads = false; crouchOn = false; bel.crch.classList.remove('on'); I.fire = false;
      document.body.classList.add('dead'); document.body.classList.remove('lowhp', 'outz');
      el.scope.classList.remove('on'); scoped = false;
      banner('ELIMINASI', name === 'ZONA BIRU' ? 'TEWAS DI LUAR ZONA' : 'DITEMBAK ' + name.toUpperCase() + (wname ? ' · ' + wname : ''), 2400);
      post.kick(1); post.flash(0.6);
      if (settings.vib && navigator.vibrate) { try { navigator.vibrate([60, 40, 140]); } catch (e) { /* abaikan */ } }
    },
    won(squad) {
      banner('JUARA!', isDM() ? `PERTAMA MENCAPAI ${battle.target} KILL` : squad ? 'TIMMU YANG TERAKHIR BERTAHAN' : 'KAMU PEMAIN TERAKHIR YANG BERTAHAN', 3000);
      for (let i = 0; i < 4; i++) fx.emit(P.x, 1.2 + i * 0.4, P.z, 10, { colors: [HEX.orange, HEX.pink, HEX.yellow, HEX.paper, HEX.blue], speed: 4.5, up: 7, life: 1.6, size: 0.12, grav: 5, jit: 0.5 });
      post.flash(0.7);
    },
    landed() {
      document.body.classList.remove('dropping');
      ads = false;
      fx.dust(P.x, 0.1, P.z); fx.ring(P.x, 0.05, P.z, 3, HEX.paper, true, 0.6);
      bToast('MENDARAT · CARI SENJATA & AMUNISI');
      post.kick(0.5);
    },
    pickup(it) {
      const pl = battle.pl;
      switch (it.type) {
        case 'ammo':
          if (res.every((r, i) => r >= AMMO_CAP[i])) return null;
          res.forEach((r, i) => { res[i] = Math.min(AMMO_CAP[i], r + AMMO_GIVE[i]); });
          updateAmmoHud(); return 'AMUNISI';
        case 'med': if (pl.meds >= 5) return null; pl.meds++; updateHealBtn(); return 'MEDKIT';
        case 'drop': {
          pl.vest = newGear(3, VEST); pl.helm = newGear(3, HELM); pl.meds = Math.min(5, pl.meds + 2);
          const ai = WEAPONS.findIndex((w) => w.id === 'amr');
          own[ai] = true; ammo[ai] = WEAPONS[ai].mag; res[ai] = AMMO_CAP[ai];
          updateAmmoHud(); updateHealBtn(); hudC.gear = '';
          return 'PAKET SUPLAI';
        }
        default: {
          const gm = /^(vest|helm)([1-3])$/.exec(it.type);
          if (gm) {
            const key = gm[1], lv = +gm[2], T = key === 'vest' ? VEST : HELM, curG = pl[key];
            // ambil kalau levelnya lebih tinggi, atau sama tapi yang dipakai sudah rusak
            if (lv < curG.lv || (lv === curG.lv && curG.dur > T[lv].dur * 0.6)) return null;
            pl[key] = newGear(lv, T); hudC.gear = '';
            return (key === 'vest' ? 'ROMPI LV' : 'HELM LV') + lv;
          }
          const idx = WEAPONS.findIndex((w) => w.id === it.type);
          if (idx < 0) return null;
          if (!own[idx]) {
            own[idx] = true; ammo[idx] = WEAPONS[idx].mag; res[idx] = Math.min(AMMO_CAP[idx], res[idx] + AMMO_GIVE[idx]);
            if (idx > cur) selectWeapon(idx); else updateAmmoHud();
            return WEAPONS[idx].name;
          }
          if (res[idx] >= AMMO_CAP[idx]) return null;
          res[idx] = Math.min(AMMO_CAP[idx], res[idx] + AMMO_GIVE[idx]); updateAmmoHud();
          return 'AMUNISI ' + WEAPONS[idx].name;
        }
      }
    },
    end: battleEnd,
  };

  function makeBattle(mode) {
    return new Battle({ scene, camera, fx, toon: world.toon, rim: world.rim, mini: bel.mini, H: BH, mobile: MOBILE, selfPose, ctl }, mode);
  }

  // keadaan yang dikirim ke server bersama posisi
  function ctl(o) { o.cur = cur; o.aim = ads || I.fire; o.crouch = crouchOn; o.ex = eyeV.x; o.ey = eyeV.y; o.ez = eyeV.z; }

  // badan sendiri, terlihat dari kamera belakang
  function selfPose(o) {
    if (tpsK < 0.35 || battle.phase === 'dead') return false;
    const sp = Math.hypot(P.vx, P.vz), pl = battle.pl;
    selfPh += cadence(sp) * lastDt;
    Object.assign(o, { x: P.x, y: P.ey, z: P.z, ground: B_floor(), yaw: P.yaw, pitch: P.pitch, vx: P.vx, vz: P.vz, phase: selfPh, mv: moveMag, crouch: crouchK, aim: sprinting ? 0 : 1, wid: cur,
      vest: pl.vest.lv, helm: pl.helm.lv, flash: 0, fire: clamp(cd * 6, 0, 1), reload: reloading ? clamp(reloadT / WEAPONS[cur].reload, 0.01, 1) : 0, sc: BODY_S, dead: 0, air: P.air });
    return true;
  }
  let selfPh = 0, lastDt = 0.016;
  const B_floor = () => battle.arena.floorAt(P.x, P.z, 0.26, P.h + STEP);

  function battleEnd(win, sum) {
    if (!inB() || (G.state !== 'playing' && G.state !== 'paused')) return;
    G.state = 'result'; I.reset(); I.unlock(); ads = false;
    link.leave();
    healing = null; bel.healbar.classList.remove('on'); setBoard(false);
    sum.accuracy = G.shots ? Math.round((100 * G.hitShots) / G.shots) : 0;
    if (sum.mode === 'dm') {
      const rec = store.get('riso.dm', { wins: 0, best: 0 });
      rec.wins += win ? 1 : 0; rec.best = Math.max(rec.best || 0, sum.kills);
      store.set('riso.dm', rec);
    } else {
      const rec = store.get('riso.battle', { best: 0, wins: 0, kills: 0 });
      rec.wins += win ? 1 : 0; rec.kills = (rec.kills || 0) + sum.kills;
      if (!rec.best || sum.place < rec.best) rec.best = sum.place;
      store.set('riso.battle', rec);
    }
    refreshBattleBest();
    renderFinale(sum);
    A.windOff();
    if (win) A.record(); else A.end();
    setHud(false); showScreen('fin');
    el.scope.classList.remove('on'); scoped = false;
  }
  function refreshBattleBest() {
    const rec = store.get('riso.battle', { best: 0, wins: 0, kills: 0 });
    $('brBest').textContent = rec.best ? `TERBAIK #${rec.best}${rec.wins ? ' · ' + rec.wins + ' MENANG' : ''}` : '50 PEMAIN';
    const dm = store.get('riso.dm', { wins: 0, best: 0 });
    $('dmBest').textContent = `TARGET ${settings.dmTarget}` + (dm.wins ? ` · ${dm.wins} MENANG` : '');
  }
  refreshBattleBest();

  // ---------------------------------------------------------------- mabar: cari ruang, ruang tunggu, kabar sambungan
  let joinMode = '', joinOpt = {}, joinTimer = 0, netNote = '', last = null;
  const netEl = { btn: $('netBtn'), txt: $('netTxt'), name: $('netName'), note: $('netNote'), list: $('lobList'), left: $('lobT'), go: $('lobGo'), info: $('lobNote') };
  const link = new Link({
    status: refreshNet,
    lobby(m) {
      clearTimeout(joinTimer);
      if (!$('lobby').classList.contains('on')) { exitArena(); G.state = 'menu'; setHud(false); showScreen('lobby'); I.unlock(); }
      netEl.left.textContent = m.left;
      netEl.list.textContent = '';
      m.names.forEach((n, i) => { const li = document.createElement('li'); li.textContent = n; if (i === m.you) li.className = 'you'; netEl.list.appendChild(li); });
      const n = m.names.length;
      $('lobH').textContent = m.owner ? `ROOM ${m.owner.toUpperCase()}` : 'MENUNGGU PEMAIN';
      netEl.info.textContent = (n > 1 ? `${n} orang dan ${m.total - n} bot. ` : `Orang yang membuka game ini bisa masuk. Sisanya ${m.total - 1} bot. `) + (m.sq ? 'Satu tim paling banyak 4 orang.' : 'Semua orang saling lawan.');
      netEl.go.disabled = m.go;
      netEl.go.textContent = m.go ? (n > 1 ? `SIAP ${m.ready}/${n}` : 'SIAP') : 'MULAI SEKARANG';
    },
    room(round) {
      clearTimeout(joinTimer);
      last = { size: round.slots.length, sq: round.info.sq, mode: round.mode };
      enterBattle(round.mode, round);
      if (mapSum(battle.arena) !== round.info.sum) { link.leave(); soloInstead('PETA SERVER BEDA VERSI · MAIN DENGAN BOT'); return; }
      const n = round.humans();
      bToast(n > 1 ? `MABAR · ${n} ORANG + ${round.slots.length - n} BOT` : round.mode === 'dm' ? `${round.slots.length - 1} BOT · ORANG LAIN BISA MASUK KAPAN SAJA` : `KAMU + ${round.slots.length - 1} BOT`, true);
    },
    refused(why) {
      const named = joinOpt.room || joinOpt.make;
      if ((why === 'started' || why === 'full') && !named) { joinRoom(joinMode, joinOpt); return; }
      if (named && why !== 'server') {
        clearTimeout(joinTimer); toMenu();
        netNote = why === 'taken' || why === 'full' ? 'Room itu sudah penuh. Pilih room lain atau buat sendiri.' : why === 'busy' ? 'Server sedang penuh room. Gabung ke room yang ada, atau coba lagi sebentar lagi.' : 'Room itu sudah mulai atau sudah ditutup. Pilih room lain atau buat sendiri.';
        refreshNet(); openRooms(); return;
      }
      if (inB() && battle.net) dropOut('Server mabar berhenti. Main lagi untuk masuk ruang baru.');
      else soloInstead('SERVER MABAR PENUH · MAIN DENGAN BOT');
    },
    lost() { clearTimeout(joinTimer); dropOut('Sambungan ke server putus. Game mencoba menyambung lagi.'); },
  });
  function refreshNet() {
    const s = link.state, n = link.online, on = settings.online;
    netEl.btn.classList.toggle('on', on && s === 'on');
    netEl.btn.setAttribute('aria-pressed', String(on));
    netEl.txt.textContent = !on ? 'MAIN SENDIRI' : s === 'on' ? (n > 1 ? `MABAR · ${n} ONLINE` : 'MABAR · BARU KAMU') : s === 'wait' ? 'MENYAMBUNG…' : s === 'old' ? 'MUAT ULANG HALAMAN' : 'OFFLINE · LAWAN BOT';
    netEl.note.textContent = $('rmErr').textContent = netNote;
    $('roomN').textContent = on && s === 'on' && link.rooms.length ? `${link.rooms.length} BUKA` : 'BUAT';
    if ($('rooms').classList.contains('on')) refreshRooms();
  }
  function setOnline(v) { settings.online = v; saveSettings(); netNote = ''; if (v) link.open(); else link.close(); refreshNet(); }
  netEl.btn.onclick = () => { A.unlock(); A.ui(); setOnline(!settings.online); };
  if (!settings.name) { settings.name = 'Pemain' + (100 + ((Math.random() * 900) | 0)); saveSettings(); }
  netEl.name.value = settings.name;
  netEl.name.onchange = () => { settings.name = netEl.name.value.trim() || settings.name; netEl.name.value = settings.name; saveSettings(); };
  netEl.name.onkeydown = (e) => { if (e.key === 'Enter') netEl.name.blur(); };
  netEl.go.onclick = () => { A.ui(); link.send({ t: 'go' }); };
  $('lobNo').onclick = () => { A.ui(); toMenu(); };
  function joinRoom(mode, opt = {}) {
    joinMode = mode; joinOpt = opt;
    clearTimeout(joinTimer);
    joinTimer = setTimeout(() => { if (link.waiting) { link.leave(); soloInstead('SERVER TIDAK MENJAWAB · MAIN DENGAN BOT'); } }, 5000);
    link.join(mode, { name: settings.name, diff: settings.diff, target: settings.dmTarget, ...opt });
  }

  // ---------------------------------------------------------------- room: buat sendiri dengan jumlah bebas, atau masuk ke room orang
  const RM = settings.room, rmMax = { dm: 16, br: 50 };
  function refreshRooms() {
    const m = RM.mode, size = $('rmSize'), ready = settings.online && link.ok;
    size.max = rmMax[m]; size.value = RM[m]; $('rmSizeV').textContent = RM[m];
    $('rmSqRow').style.display = m === 'br' ? '' : 'none';
    $('rmInfo').textContent = !ready ? 'Belum tersambung ke server. Nyalakan mabar di menu, lalu coba lagi.'
      : `Kamu dan ${RM[m] - 1} bot. Tiap orang yang masuk menggantikan satu bot` + (m === 'br' && RM.sq ? ' dan jadi teman setim.' : ' dan jadi musuhmu.') + (m === 'br' ? ' Room terkunci begitu pesawat berangkat.' : '');
    $('rmGo').disabled = !ready;
    const list = $('rmList'), had = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.room : '';
    list.textContent = '';
    if (!link.rooms.length) { const li = document.createElement('li'); li.className = 'none'; li.textContent = 'Belum ada. Buat satu, lalu minta temanmu membuka game ini.'; list.appendChild(li); }
    for (const r of link.rooms) {
      const li = document.createElement('li'), n = document.createElement('div'), sm = document.createElement('small'), b = document.createElement('button');
      n.className = 'rn'; n.textContent = r.owner ? `Room ${r.owner}` : 'Room umum';
      sm.textContent = `${r.mode === 'dm' ? 'Tarung kill' : 'Battle royale'} · ${r.n} orang + ${r.size - r.n} bot · ${r.sq ? 'satu tim' : 'saling lawan'}`;
      b.type = 'button'; b.dataset.room = r.id; b.disabled = !ready || r.n >= r.max; b.textContent = r.n >= r.max ? 'PENUH' : 'GABUNG';
      b.setAttribute('aria-label', `Gabung ${n.textContent}`);
      b.onclick = () => startBattle(r.mode, { room: r.id });
      n.appendChild(sm); li.append(n, b); list.appendChild(li);
      if (had === String(r.id)) b.focus();
    }
  }
  function openRooms() { showScreen('rooms'); refreshRooms(); }
  seg('segRm', [['dm', 'TARUNG KILL'], ['br', 'BATTLE ROYALE']], () => RM.mode, (v) => { RM.mode = v; refreshRooms(); });
  seg('segSq', [[false, 'JADI MUSUH'], [true, 'SATU TIM']], () => RM.sq, (v) => { RM.sq = v; refreshRooms(); });
  $('rmSize').oninput = () => { RM[RM.mode] = +$('rmSize').value; refreshRooms(); };
  $('rmSize').onchange = saveSettings;
  $('btnRoom').onclick = () => { A.unlock(); A.ui(); netNote = ''; refreshNet(); openRooms(); };
  $('rmNo').onclick = () => { A.ui(); netNote = ''; refreshNet(); showScreen('menu'); };
  $('rmGo').onclick = () => startBattle(RM.mode, { make: true, size: RM[RM.mode], sq: RM.sq });
  // main lagi: masuk ke jenis room yang sama, jadi satu rombongan bertemu lagi
  function replay() { const m = battle ? battle.mode : 'br'; startBattle(m, last && last.mode === m ? { size: last.size, sq: last.sq } : {}); }
  function soloInstead(why) { enterBattle(joinMode, null); bToast(why, true); }
  function dropOut(why) { netNote = why; toMenu(); refreshNet(); }
  if (settings.online) link.open();
  refreshNet();

  function startBattle(mode = 'br', opt = {}) {
    A.unlock(); A.setEnabled(settings.snd); A.ui();
    goFullscreen(); lockMouse();
    netNote = ''; refreshNet();
    if (settings.online && link.ok) joinRoom(mode, opt); else enterBattle(mode, null);
  }
  function enterBattle(mode, round) {
    clearTimeout(resultTimer);
    if (battle && battle.mode !== mode) battle.show(false);
    battle = battles[mode] || (battles[mode] = makeBattle(mode));
    battle.ensure(round ? round.info.seed : undefined); // mode tarung dibangun saat pertama dipilih, BR sudah dibangun saat memuat
    battle.target = round ? round.info.target : settings.dmTarget;
    Object.assign(G, { mode: 'battle', score: 0, shots: 0, hitShots: 0, streak: 0, bestStreak: 0, heads: 0, clays: 0 });
    setBase(); zi.fill(0); applyFov(true);
    battle.solo.setDiff(settings.diff); battle.tol = (AS[settings.assist] || AS[0]).tol;
    gy.clear(); gyroOn();
    mkEls.forEach((m) => { m.d.style.display = 'none'; m.shown = false; });
    const cl = document.body.classList;
    const dm = mode === 'dm';
    cl.add('battle'); cl.toggle('mode-dm', dm); cl.toggle('dropping', !dm); cl.remove('dead', 'outz', 'lowhp', 'plane');
    bel.stL0.textContent = dm ? 'POSISI' : 'HIDUP'; bel.stL1.textContent = dm ? 'KILL' : 'ELIM';
    $('boardT').textContent = 'TARGET ' + battle.target + ' KILL';
    lb.reset(); setBoard(false); leadMark = 0;
    world.setArena(true); field.root.visible = false; field.silent = true;
    own.fill(false); own[0] = true;
    WEAPONS.forEach((w, i) => { ammo[i] = w.mag; res[i] = 0; });
    res[0] = 24;
    cur = 0; vm.use(0); vm.sw = 1; vm.phase = '';
    P.rp = P.ry = 0; P.bob = 0; P.vx = P.vz = P.vy = 0; P.air = false; P.jumpT = 0; P.roll = 0; P.crouch = 0; I.spaceFire = false; spec = null; tpsK = 0;
    ads = false; adsT = 0; cd = 0; bloom = 0; burst = 0; reloading = false; cycleT = -1; queued = false; autoReload = false;
    healing = null; crouchOn = false; crouchK = 0; deadK = 0; sprinting = false; moveMag = 0; stepK = 0;
    bel.healbar.classList.remove('on'); bel.crch.classList.remove('on');
    bel.kfeed.innerHTML = '';
    Object.assign(hudC, { alive: -1, kills: -1, zt: '', hp: -1, gear: '', alt: -1, hdg: -999, meds: -1, rsp: -1 });
    I.reset();
    battle.show(true);
    battle.start(P, round);
    if (dm) dmLoadout();
    updateAmmoHud(); updateHealBtn();
    showScreen(null); setHud(true); lockMouse();
    G.state = 'playing';
    gov.round();
    if (dm) banner('TARUNG!', `PERTAMA KE ${battle.target} KILL MENANG`, 1700);
    else banner('NAIK PESAWAT', 'TEKAN LOMPAT SAAT DI ATAS TEMPAT TUJUAN', 2200);
  }
  function leaveBattle() { link.leave(); clearTimeout(joinTimer); exitArena(); }
  function exitArena() {
    if (!battle) { G.mode = G.mode === 'battle' ? 'timed' : G.mode; return; }
    document.body.classList.remove('battle', 'dropping', 'dead', 'outz', 'lowhp', 'mode-dm', 'plane');
    setBoard(false);
    world.setArena(false); battle.show(false); battle.phase = 'idle'; battle.net = null; battle.sim = battle.solo; field.root.visible = true;
    healing = null; crouchOn = false; crouchK = 0; deadK = 0; sprinting = false;
    P.h = P.ey = 0; P.roll = 0; P.crouch = 0; P.vx = P.vz = P.vy = 0; P.air = false; runK = tpsK = landK = 0; spec = null; I.spaceFire = true;
    bel.healbar.classList.remove('on'); bel.crch.classList.remove('on');
    if (G.mode === 'battle') G.mode = 'timed';
    setBase(); applyFov(true);
  }

  // arah dari mata ke titik yang ditunjuk silang bidik; kamera belakang melihat titik itu dari tempat lain
  const aimP = new THREE.Vector3(), aimHits = [];
  function aimDir(out) {
    out.set(0, 0, -1).applyQuaternion(camera.quaternion);
    if (tpsK < 0.01) return out;
    const c = camera.position, skip = Math.max(0, (eyeV.x - c.x) * out.x + (eyeV.y - c.y) * out.y + (eyeV.z - c.z) * out.z) + 0.3;
    const env = battle.trace(c.x + out.x * skip, c.y + out.y * skip, c.z + out.z * skip, out.x, out.y, out.z, 1, aimHits);
    const t = skip + Math.max(2, aimHits.length ? aimHits[0].t : env.envT);
    return out.set(c.x + out.x * t - eyeV.x, c.y + out.y * t - eyeV.y, c.z + out.z * t - eyeV.z).normalize();
  }
  const bx = new THREE.Vector3(), by = new THREE.Vector3(), UP = new THREE.Vector3(0, 1, 0);
  function shootBattle(w) {
    ammo[cur]--; G.shots++;
    A.shot(w.id);
    if (settings.vib && navigator.vibrate) { try { navigator.vibrate(w.vib); } catch (e) { /* abaikan */ } }
    battle.playerShot(P.x, P.z, w.id); battle.pl.shots++;
    const sp = spreadNow(), ox = eyeV.x, oy = eyeV.y, oz = eyeV.z;
    if (tpsK > 0.5) { const q = battle.selfMuzzle(); tM.set(q[0], q[1], q[2]); } else vm.muzzleWorld(tM);
    aimDir(aimP);
    bx.crossVectors(aimP, UP).normalize(); by.crossVectors(bx, aimP);
    const k0 = battle.pl.kills, dirs = [];
    let dealt = 0, head = false, first = null;
    for (let p = 0; p < w.pellets; p++) {
      const a = Math.random() * TAU, r = sp * Math.sqrt(Math.random()), sr = Math.sin(r);
      tD.copy(aimP).multiplyScalar(Math.cos(r)).addScaledVector(bx, sr * Math.cos(a)).addScaledVector(by, sr * Math.sin(a));
      dirs.push(tD.x, tD.y, tD.z);
      const env = battle.trace(ox, oy, oz, tD.x, tD.y, tD.z, w.pen, hits);
      let endT = hits.length >= w.pen ? hits[hits.length - 1].t : env.envT;
      for (let i = 0; i < hits.length; i++) {
        const h = hits[i];
        if (h.bot.ally) continue;
        if (!first) first = h; if (h.head) head = true;
        if (p < 3) fx.emit(h.x, h.y, h.z, 4, { colors: [HEX.pink, HEX.orange, HEX.paper], speed: 1.6, up: 1.8, life: 0.55, size: 0.07, grav: 8 });
        if (!battle.net) dealt += battle.hitBot(h.bot, dmgAt(w.id, h.t, h.head), h.head, w.id);
      }
      if (hits.length < w.pen && env.envType && env.envT < 400 && p < 4) {
        const ix = ox + tD.x * env.envT, iy = oy + tD.y * env.envT, iz = oz + tD.z * env.envT;
        if (env.envType === 1) { fx.dust(ix, Math.max(0.05, iy), iz); if (p < 2) fx.ring(ix, 0.04, iz, 0.7 + env.envT * 0.012, HEX.paper, true, 0.38); }
        else fx.emit(ix, iy, iz, 4, { colors: [HEX.paper, HEX.orange, HEX.ink], speed: 1.6, up: 1.6, life: 0.45, size: 0.05, grav: 8 });
      }
      if (endT > 160) endT = 160;
      if (p < 3 && !scoped) fx.tracer(tM.x, tM.y, tM.z, ox + tD.x * endT, oy + tD.y * endT, oz + tD.z * endT, w.tracerW, w.id === 'amr' ? 0.14 : 0.06);
    }
    // main online: server yang menentukan kena atau tidak, jawabannya datang lewat BH.hit
    if (battle.net) battle.net.shot(cur, dirs);
    else if (first) hitFeedback(first.x, first.y, first.z, dealt, head, battle.pl.kills > k0);
  }
  function hitFeedback(x, y, z, dealt, head, killed) {
    G.hitShots++;
    hitMarker(head || killed);
    A.hitFlesh(head);
    showPop(x, y, z, '' + Math.round(dealt), '', head);
    post.kick(head ? 0.6 : 0.3);
  }

  const bO = { x: 0, z: 0 };
  // lompat, jatuh, dan naik ke peti atau atap
  const STEP = 0.38, JUMP_V = 5.3, GRAV = 14.5;
  function vertical(dt, B) {
    P.jumpT -= dt;
    const fl = B.arena.floorAt(P.x, P.z, 0.26, P.h + (P.air && P.vy > 0 ? 0.05 : STEP));
    if (!P.air) {
      if (P.jumpT > 0 && !healing) { P.jumpT = 0; P.vy = JUMP_V; P.air = true; crouchOn = false; bel.crch.classList.remove('on'); A.stepSelf(true); }
      else if (P.h > fl + 0.06) { P.air = true; P.vy = 0; } else { P.h = fl; P.vy = 0; }
    }
    if (P.air) {
      P.vy -= GRAV * dt; P.h += P.vy * dt;
      const top = B.arena.ceilAt(P.x, P.z, 0.26, P.h + 1.2);
      if (P.vy > 0 && P.h + 1.78 > top) { P.h = Math.max(fl, top - 1.78); P.vy = 0; }
      const f2 = B.arena.floorAt(P.x, P.z, 0.26, P.h + (P.vy > 0 ? 0.05 : STEP));
      if (P.vy <= 0 && P.h <= f2) {
        const v = -P.vy; P.h = f2; P.vy = 0; P.air = false;
        if (v > 3) { landK = Math.min(1, v / 9); vm.land(v); A.stepSelf(true); if (v > 7) { A.land(); fx.dust(P.x, P.h + 0.05, P.z); } if (!crouchOn) B.sim.noise(P.x, P.z, 12, null); }
      }
    }
  }
  // teman setim masih hidup: tonton mereka sampai tim habis
  let specT = 1e9;
  function spectate(dt) {
    if (battle.phase !== 'dead' || !battle.net || battle.mode !== 'br') { spec = null; return; }
    if (spec && spec.b.alive) { P.x = spec.b.x; P.z = spec.b.z; P.h = P.ey = spec.b.y; specT = 1.5; return; }
    specT -= dt;
    if (specT > 0) return;
    const b = battle.net.allies()[0];
    spec = b ? { b } : null;
    if (b) { bToast('MENONTON ' + b.name.toUpperCase(), true); document.body.classList.remove('dead'); }
  }
  function playBattle(dt) {
    const B = battle, w = WEAPONS[cur], ph = B.phase;
    const alive = ph === 'drop' || ph === 'play' || ph === 'plane';
    spectate(dt);
    const active = G.state === 'playing';

    // arah bidik: putaran bebas 360°
    const zoomRatio = Math.tan((camera.fov * Math.PI) / 360) / Math.tan((baseFov * Math.PI) / 360);
    const scale = baseSens * settings.sens * Math.pow(zoomRatio, 0.85);
    let lx = I.lookDX, ly = I.lookDY;
    I.lookDX = I.lookDY = 0;
    const K = I.keys;
    if (K.size) {
      lx += ((K.has('ArrowRight') ? 1 : 0) - (K.has('ArrowLeft') ? 1 : 0)) * 420 * dt;
      ly += ((K.has('ArrowDown') ? 1 : 0) - (K.has('ArrowUp') ? 1 : 0)) * 420 * dt;
    }
    if (!active) lx = ly = 0;
    // pesawat: tembak / klik / spasi = lompat
    if (ph === 'plane' && active && I.fireEdge) { I.fireEdge = 0; B.jump(P); }
    // layar akhir: kamera berputar pelan
    if (G.state === 'result') P.yaw += dt * 0.12;
    const gOn = gyroDelta(active, zoomRatio);
    const fr = (ph === 'play' && active ? aimAssist(dt, ads || I.fire) : 1) * (I.fire && settings.assist > 0 && ph === 'play' ? 0.8 : 1);
    lastLX = lx - (gOn ? gOut.yaw / Math.max(scale, 1e-4) : 0); lastLY = ly - (gOn ? gOut.pitch / Math.max(scale, 1e-4) : 0);
    P.yaw += (-lx * scale + (gOn ? gOut.yaw : 0)) * fr;
    if (P.yaw > Math.PI) P.yaw -= TAU; else if (P.yaw < -Math.PI) P.yaw += TAU;
    P.pitch = clamp(P.pitch + (-ly * scale + (gOn ? gOut.pitch : 0)) * fr, ph === 'drop' ? -1.5 : -1.2, 1.25);

    // gerak
    let ix = I.mx, iy = I.my;
    if (K.size) {
      ix += (K.has('KeyD') ? 1 : 0) - (K.has('KeyA') ? 1 : 0);
      iy += (K.has('KeyW') ? 1 : 0) - (K.has('KeyS') ? 1 : 0);
    }
    let m = Math.hypot(ix, iy);
    if (m > 1) { ix /= m; iy /= m; m = 1; }
    if (!alive || !active) { ix = iy = m = 0; }
    const sy = Math.sin(P.yaw), cy = Math.cos(P.yaw);
    if (ph === 'plane') {
      sprinting = false; moveMag = 0; ads = false; P.vx = P.vz = 0;
    } else if (ph === 'drop') {
      const sp = B.chute ? 8.5 : 19;
      const k = 1 - Math.exp(-dt * 3.2);
      P.vx += ((cy * ix - sy * iy) * sp - P.vx) * k; P.vz += ((-sy * ix - cy * iy) * sp - P.vz) * k;
      P.x += P.vx * dt; P.z += P.vz * dt;
      const r = Math.hypot(P.x, P.z);
      if (r > B.R + 25) { P.x *= (B.R + 25) / r; P.z *= (B.R + 25) / r; }
      sprinting = false; moveMag = 0; ads = false;
    } else {
      const slow = K.has('ShiftLeft') || K.has('ShiftRight'); // jalan pelan: langkah tidak terdengar
      sprinting = alive && m > 0.93 && iy > -0.2 && !ads && !crouchOn && !healing && !slow;
      const base = crouchOn ? 2.2 : slow ? 2.6 : sprinting ? 6.4 : 4.3;
      const spd = base * (1 - 0.45 * ease(adsT)) * (healing ? 0.4 : 1);
      const k = 1 - Math.exp(-dt * (P.air ? 2.4 : m > 0.05 ? 13 : 17)); // di udara arah hanya bisa sedikit diubah
      P.vx += ((cy * ix - sy * iy) * spd - P.vx) * k; P.vz += ((-sy * ix - cy * iy) * spd - P.vz) * k;
      if (alive) {
        P.x += P.vx * dt; P.z += P.vz * dt;
        bO.x = P.x; bO.z = P.z;
        B.arena.push(bO, 0.36, P.h + STEP, P.h + 1.7);
        // tidak menembus pemain lain
        const bots = B.sim.bots;
        for (let i = 0; i < bots.length; i++) {
          const b = bots[i];
          if (!b.alive || b.air > 0 || Math.abs(b.y - P.h) > 1.6) continue;
          const dx = bO.x - b.x, dz = bO.z - b.z, d2 = dx * dx + dz * dz;
          if (d2 < 0.5625 && d2 > 1e-6) { const d = Math.sqrt(d2), pu = (0.75 - d); bO.x += (dx / d) * pu; bO.z += (dz / d) * pu; }
        }
        const r = Math.hypot(bO.x, bO.z);
        if (r > B.R - 1.2) { bO.x *= (B.R - 1.2) / r; bO.z *= (B.R - 1.2) / r; }
        P.x = bO.x; P.z = bO.z;
        vertical(dt, B);
      }
      const sp = Math.hypot(P.vx, P.vz);
      moveMag += (clamp(sp / 4.3, 0, 1) - moveMag) * (1 - Math.exp(-dt * 10));
      if (!P.air) P.bob += dt * (sprinting ? 11 : crouchOn || slow ? 5.5 : 8.5) * moveMag;
      const sk = Math.floor(P.bob / Math.PI);
      if (sk !== stepK) {
        stepK = sk;
        if (moveMag > 0.3 && alive && !P.air) { if (!slow) A.stepSelf(sprinting); if (!crouchOn && !slow) B.sim.noise(P.x, P.z, sprinting ? 16 : 7, null); }
      }
    }
    // mata mengikuti kaki dengan halus saat naik undakan; di udara dan saat terjun menempel langsung
    if (P.air || ph !== 'play' || Math.abs(P.ey - P.h) > 1.5) P.ey = P.h; else P.ey += (P.h - P.ey) * (1 - Math.exp(-dt * 18));
    landK *= Math.exp(-dt * 9);
    runK += ((sprinting && !P.air ? 1 : 0) - runK) * (1 - Math.exp(-dt * 7));
    tpsK = clamp(tpsK + (tpsWanted() ? 1 : -1) * (dt / 0.16), 0, 1);
    crouchK += ((crouchOn ? 1 : 0) - crouchK) * (1 - Math.exp(-dt * 12));
    P.crouch = crouchK;
    deadK += ((ph === 'dead' ? 1 : 0) - deadK) * (1 - Math.exp(-dt * 2.6));

    // medkit
    if (healing) {
      healing.t += dt;
      bel.healI.style.width = Math.min(100, (healing.t / healing.dur) * 100) + '%';
      if (healing.t >= healing.dur) { healing = null; bel.healbar.classList.remove('on'); B.useMed(); updateHealBtn(); }
    }

    gunTick(dt, w, active && ph === 'play' && !healing);

    const zoom = applyFov(false);
    scoped = scopeOn() && adsT > 0.62 && ph === 'play';
    el.scope.classList.toggle('on', scoped);
    el.cross.classList.toggle('off', scoped);
    updateBattleHud();
    return zoom;
  }

  const cmpG = bel.cmp.getContext('2d');
  const DIRS = { 0: 'U', 45: 'TL', 90: 'T', 135: 'TG', 180: 'S', 225: 'BD', 270: 'B', 315: 'BL' };
  function drawCompass(h) {
    const W = bel.cmp.width, Hh = bel.cmp.height, ppd = W / 112;
    cmpG.clearRect(0, 0, W, Hh);
    cmpG.textAlign = 'center'; cmpG.textBaseline = 'middle';
    const a0 = Math.floor((h - 58) / 5) * 5;
    for (let a = a0; a <= h + 58; a += 5) {
      const x = W / 2 + (a - h) * ppd, n = ((a % 360) + 360) % 360;
      const edge = Math.min(1, Math.max(0, (1 - Math.abs(x - W / 2) / (W / 2)) * 3));
      cmpG.globalAlpha = edge;
      cmpG.fillStyle = '#1e212b';
      if (n % 45 === 0) {
        cmpG.fillStyle = n === 0 ? '#7a43ad' : '#1e212b';
        cmpG.font = '700 30px "Fraunces", serif';
        cmpG.fillText(DIRS[n], x, Hh * 0.46);
      } else if (n % 15 === 0) {
        cmpG.font = '700 17px "Plus Jakarta Sans", sans-serif';
        cmpG.fillText(String(n), x, Hh * 0.4);
        cmpG.fillRect(x - 1.5, Hh * 0.7, 3, Hh * 0.16);
      } else cmpG.fillRect(x - 1, Hh * 0.76, 2, Hh * 0.1);
    }
    cmpG.globalAlpha = 1;
  }

  function updateBattleHud() {
    const B = battle, pl = B.pl, ph = B.phase, cl = document.body.classList;
    const dm = B.mode === 'dm';
    const al = dm ? B.rankOfPlayer() : B.alive();
    if (al !== hudC.alive) { hudC.alive = al; bel.alive.textContent = dm ? '#' + al : al; popEl(bel.alive.parentNode); }
    if (pl.kills !== hudC.kills) { hudC.kills = pl.kills; bel.kills.textContent = dm ? pl.kills + '/' + B.target : pl.kills; popEl(bel.kills.parentNode); }
    cl.toggle('plane', ph === 'plane');
    if (dm) {
      boardT -= 1 / 30;
      if (boardT <= 0) {
        boardT = 0.3;
        const rows = B.board();
        lb.update(rows, B.target, boardOpen);
        // kabar saat pemimpin mendekati target
        const top = rows[0], marks = [0.5, 0.75, 0.9].map((k) => Math.round(B.target * k));
        for (let i = marks.length - 1; i >= 0; i--) {
          if (top.kills >= marks[i] && leadMark <= i) { leadMark = i + 1; if (top.kills < B.target) bToast((top.you ? 'KAMU' : top.name) + ' SUDAH ' + top.kills + ' KILL', true); break; }
        }
      }
      if (ph === 'dead') { const n = Math.max(1, Math.ceil(B.respawnT)); if (n !== hudC.rsp) { hudC.rsp = n; bel.rspN.textContent = n; popEl(bel.rspN); } }
    }
    const zi = B.zoneInfo();
    if (zi.text !== hudC.zt) { hudC.zt = zi.text; bel.bzt.textContent = zi.text; bel.bz.className = zi.kind; }
    const hp = Math.ceil(pl.hp);
    if (hp !== hudC.hp) { hudC.hp = hp; bel.hpT.textContent = hp; bel.hpI.style.width = hp + '%'; bel.hp.classList.toggle('low', hp < 35); cl.toggle('lowhp', hp < 30 && pl.alive); }
    const gk = pl.vest.lv + ':' + Math.ceil(pl.vest.dur / 5) + ':' + pl.helm.lv + ':' + Math.ceil(pl.helm.dur / 5);
    if (gk !== hudC.gear) { hudC.gear = gk; paintGear(bel.gVest, pl.vest, VEST); paintGear(bel.gHelm, pl.helm, HELM); }
    if (pl.meds !== hudC.meds) { hudC.meds = pl.meds; updateHealBtn(); }
    cl.toggle('outz', !!B.outsideNow);
    if (ph === 'drop' || ph === 'plane') { const alt = Math.max(0, Math.round(P.h)); if (alt !== hudC.alt) { hudC.alt = alt; bel.alt.textContent = alt; } }
    const hdg = ((((-P.yaw * 180) / Math.PI) % 360) + 360) % 360;
    if (Math.abs(angDiff((hdg * Math.PI) / 180, (hudC.hdg * Math.PI) / 180)) > 0.004) { hudC.hdg = hdg; drawCompass(hdg); }
  }

  // tombol khusus battle
  const hold = (btn, fn) => {
    btn.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation(); btn.classList.add('down'); A.unlock(); fn(); });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach((n) => btn.addEventListener(n, () => btn.classList.remove('down')));
  };
  hold(bel.heal, () => { if (G.state === 'playing') startHeal(); });
  function toggleCrouch() {
    if (!inB() || G.state !== 'playing' || battle.phase !== 'play') return;
    crouchOn = !crouchOn; bel.crch.classList.toggle('on', crouchOn); A.ui();
  }
  function toggleMap() { if (!battle || !inB()) return; battle.mzoom = !battle.mzoom; bel.minit.textContent = battle.mzoom ? 'ZOOM' : 'PETA'; battle.mT = 0; A.ui(); }
  hold(bel.crch, toggleCrouch);
  hold($('jmp'), doJump);
  hold($('viewb'), toggleView);
  hold(bel.minib, toggleMap);

  // online tidak bisa dijeda: pertandingan jalan terus di belakang menu jeda
  const netPaused = () => G.state === 'paused' && inB() && !!battle.net;
  function demoCam() {
    P.x = 0; P.z = 2.4;
    P.yaw = Math.sin(time * 0.17) * 0.5; P.pitch = 0.03 + Math.sin(time * 0.11) * 0.03;
    P.rp = P.ry = 0; moveMag = 0; adsT = 0; scoped = false;
    applyFov(false);
  }

  function update(dt) {
    time += dt; lastDt = dt;
    let zoom = 1;
    const bat = inB();
    if (!MOBILE) document.body.classList.toggle('needlock', (G.state === 'playing' || G.state === 'countdown') && !I.locked);
    if (G.state === 'playing' || G.state === 'countdown') zoom = bat ? playBattle(dt) : play(dt);
    else if ((G.state === 'result' || netPaused()) && bat) zoom = playBattle(dt);
    else if (G.state === 'menu' || G.state === 'result') demoCam();
    else { gy.clear(); return; } // jeda: bekukan semuanya

    if (!bat) field.update(dt);
    fx.update(dt);
    poseCamera(time);
    if (bat && battle) { battle.setYaw(P.yaw); battle.update(dt, P, camera); updateMarks(); }
    const w = WEAPONS[cur];
    // arah gerak samping relatif pandangan: senjata ikut miring
    const strafe = bat ? clamp((P.vx * Math.cos(P.yaw) - P.vz * Math.sin(P.yaw)) / 5, -1, 1) : clamp(I.mx + (I.keys.has('KeyD') ? 1 : 0) - (I.keys.has('KeyA') ? 1 : 0), -1, 1);
    vm.update(dt, {
      ads: adsT, mv: P.air ? 0 : moveMag, lx: lastLX, ly: lastLY, time, bob: P.bob, strafe, sprint: sprinting, vy: P.vy || 0,
      reload: reloading ? clamp(reloadT / w.reload, 0, 1) : -1, shells: clamp(reloadT / w.reload, 0, 1),
      cycle: cycleT >= 0 ? clamp(cycleT / cycleDur, 0, 1) : -1,
      scoped, hide: G.state === 'menu' || (G.state === 'result' && !bat) || (bat && battle && (battle.phase === 'drop' || battle.phase === 'dead' || battle.phase === 'plane' || tpsK > 0.35 || spec)),
    });
    lastLX = lastLY = 0;
    world.tick(time, camera, renderer.domElement.height);
    post.update(dt, time);
    if (G.state === 'playing' || G.state === 'countdown') {
      // selongsong untuk shotgun/AMR dikeluarkan saat siklus pompa/baut berjalan
      if (cycleT >= 0 && cycleT - dt < (w.id === 'amr' ? 0.35 : 0.3) && cycleT >= (w.id === 'amr' ? 0.35 : 0.3) && (w.id === 'amr' || w.id === 'shotgun')) {
        vm.ejectWorld(tE);
        tQ.set(1, 0, 0).applyQuaternion(camera.quaternion);
        tR.set(0, 1, 0).applyQuaternion(camera.quaternion);
        fx.shell(tE, tQ.multiplyScalar(2 + Math.random()).add(tR.multiplyScalar(2)), w.shell);
      }
      updateCross();
    }
  }

  // loop & penjadwal frame
  const fpsEl = $('fps');
  const showFps = location.hash === '#fps';
  if (showFps) fpsEl.style.display = 'block';
  let lastRaf = 0, lastT = 0, skipC = 0, skip = 1, refresh = 60, measured = false, lastDraw = 0;
  const rafDts = [];
  let fpsT = 0, fpsN = 0;

  // Pengatur kualitas: menurunkan resolusi internal (lalu shader pasca-proses, lalu kanvas) saat frame telat, dan menaikkannya lagi
  // setelah lama stabil. Layar 120 Hz yang tidak sanggup 120 fps dikunci ke 60 fps yang rata dulu, baru resolusi turun:
  // 60 fps stabil terasa lebih mulus dan tidak membuat HP panas.
  const gov = {
    sum: 0, n: 0, settle: 60, good: 0, backoff: 6, lock60: false,
    reset() { this.sum = 0; this.n = 0; this.settle = 45; this.good = 0; this.backoff = 6; this.lock60 = false; },
    round() { this.reset(); pr = capNow(); rs = 1; post.setEnabled(fxWanted()); resize(); applyPacing(); },
    target() { return 1000 / (refresh / skip); },
    sample(ms) {
      if (ms > 100) return;                // tab baru kembali / jeda panjang: bukan ukuran beban
      if (this.settle > 0) { this.settle--; return; }
      this.sum += ms; this.n++;
      if (this.n < 40) return;
      const avg = this.sum / this.n; this.sum = 0; this.n = 0;
      const tgt = this.target();
      if (avg > tgt * 1.2) { this.good = 0; this.backoff = Math.min(this.backoff * 2, 48); this.down(); }
      else if (avg < tgt * 1.08 && ++this.good >= this.backoff) { this.good = 0; this.up(); }
    },
    down() {
      this.settle = 30;
      if (skip === 1 && refresh > 75 && !this.lock60) { this.lock60 = true; applyPacing(); return; }
      if (rs > SCALE_MIN + 0.01) { rs = Math.max(SCALE_MIN, rs * 0.86); post.resize(rs); }
      else if (post.on) post.setEnabled(false);
      else if (pr > 0.76) { pr = Math.max(0.75, pr - 0.2); resize(); }
    },
    up() {
      this.settle = 30;
      if (pr < capNow() - 0.01) { pr = Math.min(capNow(), pr + 0.2); resize(); }
      else if (!post.on && fxWanted()) post.setEnabled(true);
      else if (rs < scaleCap() - 0.01) { rs = Math.min(scaleCap(), rs / 0.86); post.resize(rs); }
    },
  };
  function applyPacing() {
    const hi = settings.fps === 'max' && !gov.lock60;
    skip = hi ? 1 : Math.max(1, Math.floor(refresh / 60 + 0.25));
    skipC = 0;
  }

  function frame(now) {
    requestAnimationFrame(frame);
    if (!measured) {
      if (lastRaf) {
        rafDts.push(now - lastRaf);
        if (rafDts.length >= 40) {
          // persentil 25: tick tanpa render (menu dibatasi 30 fps) menunjukkan refresh layar yang sebenarnya
          const s = rafDts.slice().sort((a, b) => a - b);
          refresh = clamp(1000 / s[s.length >> 2], 30, 240);
          measured = true; applyPacing();
        }
      }
      lastRaf = now;
    }
    if (measured && ++skipC < skip) return;
    skipC = 0;
    if (portrait || shellHidden) { lastT = now; return; }
    const live = G.state === 'playing' || G.state === 'countdown' || netPaused();
    // jeda: gambar terakhir tetap tampil, GPU istirahat. Menu: cukup 30 fps untuk kamera demo.
    if (G.state === 'paused' && !netPaused()) {
      lastT = now;
      if (drawOnce) { drawOnce = false; post.render(scene, camera); } // ganti ukuran/tema saat jeda menghapus canvas
      return;
    }
    if (!live && now - lastDraw < 32) return;
    lastDraw = now;
    const raw = (now - lastT) / 1000;
    lastT = now;
    const dt = Math.min(raw, 0.05);
    update(dt);
    renderer.info.reset();
    post.render(scene, camera);
    if (live && measured) gov.sample(raw * 1000);
    if (showFps) {
      fpsT += raw; fpsN++;
      if (fpsT > 0.5) { fpsEl.textContent = Math.round(fpsN / fpsT) + ' fps · ' + Math.round(refresh) + 'Hz/' + skip + ' · x' + pr.toFixed(2) + ' · ' + post.u.uRes.value.x + 'x' + post.u.uRes.value.y + ' · ' + renderer.info.render.calls + ' dc · fx ' + (post.on ? 'on' : 'off'); fpsT = 0; fpsN = 0; }
    }
  }

  // mulai
  resize();
  field.resetAll(); field.silent = true;
  // pemanasan: kompilasi shader + unggah tekstur sebelum game tampil
  field.popups.forEach((p) => renderer.initTexture(p.skin.tex));
  update(0.016);
  vm.root.visible = true; vm.showAll(true); vm.flash.visible = true; fx.warm(true);
  // mode battle: bangun peta + kompilasi sekali di awal agar saat mulai tidak tersendat
  battle = battles.br = makeBattle('br');
  battle.show(true);
  try { renderer.compile(scene, camera); } catch (e) { /* abaikan */ }
  // kompilasi semua varian (pewarnaan penuh, ringan, pembesar) supaya pergantiannya tidak tersendat
  { const on = post.on, sc = post.scale; for (const [a, b] of [[true, 1], [false, 1], [true, 0.7]]) { post.on = a && post.ok; post.resize(b); post.render(scene, camera); } post.on = on; post.resize(sc); }
  renderer.info.reset();
  post.render(scene, camera);
  battle.show(false);
  vm.showAll(false); vm.flash.visible = false; fx.warm(false);
  updateAmmoHud();
  requestAnimationFrame(() => {
    const ld = $('loading');
    ld.classList.add('gone');
    setTimeout(() => ld.remove(), 500);
    lastT = performance.now();
    requestAnimationFrame(frame);
    // di frame SquidWings: berhenti menggambar saat pengguna pindah halaman
    connectShell((visible) => {
      shellHidden = !visible;
      if (!visible && (G.state === 'playing' || G.state === 'countdown')) pauseGame();
      if (visible) drawOnce = true;
    });
  });

  window.__riso = { link, A, G, P, field, vm, fx, I, settings, camera, renderer, world, post, get battle() { return battle; }, own, res, gy, zi, aimAssist, autoAimed, updateMarks, get baseFov() { return baseFov; }, startBattle, startHeal, dbg: { setCrouch: (v) => { crouchOn = v; } }, applyTheme, applyFx, start: startRound, select: selectWeapon, shoot: () => { cd = 0; return tryFire(); }, ammo, pause: pauseGame, resume: resumeGame, setAds: (v) => { ads = v; }, gov, get pr() { return pr; }, get rs() { return rs; }, setScale: (v) => { rs = v; post.resize(v); }, MOBILE, ready: true };
}

boot();
