// Kontrol sentuh: joystick melayang (kiri), geser untuk bidik (kanan), tombol tembak yang juga bisa dipakai membidik.
export function createInput(o) {
  const I = {
    mx: 0, my: 0, lookDX: 0, lookDY: 0, fire: false, fireEdge: 0, keys: new Set(),
    onTouch: null, onAim: null, onReload: null, onWeapon: null, onPause: null,
    locked: false, onAimHold: null, onWheel: null, onWantLock: null, onUnlock: null, onKey: null, spaceFire: true, // lapangan tembak: spasi = tembak; battle: spasi = lompat
  };
  const R = 54;
  const stick = { id: -1, cx: 0, cy: 0 };
  const looks = new Map();       // pointerId -> posisi terakhir
  const fireIds = new Map();     // pointerId -> tombol

  const place = () => { o.stickEl.style.transform = `translate(${stick.cx - 62}px, ${stick.cy - 62}px)`; };
  function setStick(dx, dy) {
    const len = Math.hypot(dx, dy);
    let nx = dx, ny = dy;
    if (len > R) {
      nx = (dx / len) * R; ny = (dy / len) * R;
      stick.cx += (dx / len) * (len - R); stick.cy += (dy / len) * (len - R);
      place();
    }
    o.knobEl.style.transform = `translate(-50%,-50%) translate(${nx}px,${ny}px)`;
    let ux = nx / R, uy = ny / R;
    const m = Math.hypot(ux, uy), dz = 0.14;
    if (m < dz) { ux = uy = 0; } else { const s = (m - dz) / (1 - dz) / m; ux *= s; uy *= s; }
    I.mx = ux; I.my = -uy;
  }

  const t = o.touch;

  // Mouse ala FPS (laptop/PC): kursor dikunci ke game, gerak mouse = bidik tanpa perlu menyeret,
  // klik kiri = tembak, klik kanan tahan = bidik/zoom, roda = ganti senjata.
  const MOUSE_K = 0.4; // hitungan mouse mentah jauh lebih rapat daripada piksel geseran jari
  let mb = 0, unlockT = -1e9, lockT = -1e9;
  I.lock = () => {
    if (!t.requestPointerLock || document.pointerLockElement === t) return;
    try {
      const p = t.requestPointerLock({ unadjustedMovement: true });
      if (p && p.catch) p.catch(() => { try { const q = t.requestPointerLock(); if (q && q.catch) q.catch(() => {}); } catch (_) { /* ditolak browser */ } });
    } catch (_) { /* browser tanpa pointer lock: tetap bisa seret untuk bidik */ }
  };
  I.unlock = () => { if (document.pointerLockElement && document.exitPointerLock) document.exitPointerLock(); };
  document.addEventListener('pointerlockchange', () => {
    const was = I.locked;
    I.locked = document.pointerLockElement === t;
    if (!was && I.locked) lockT = performance.now();
    if (was && !I.locked) {
      unlockT = performance.now();
      if (mb & 1 && fireIds.size === 0) I.fire = false;
      if (mb & 2 && I.onAimHold) I.onAimHold(false);
      mb = 0;
      if (I.onUnlock) I.onUnlock();
    }
  });
  function mouseButtons(e) {
    const b = e.buttons, was = mb;
    mb = b;
    if (b & 1 && !(was & 1)) { I.fire = true; I.fireEdge++; }
    if (!(b & 1) && was & 1 && fireIds.size === 0 && !(I.spaceFire && I.keys.has('Space'))) I.fire = false;
    if ((b & 2) !== (was & 2) && I.onAimHold) I.onAimHold(!!(b & 2));
  }
  t.addEventListener('wheel', (e) => {
    if (!I.locked) return;
    e.preventDefault();
    if (I.onWheel && e.deltaY) I.onWheel(Math.sign(e.deltaY));
  }, { passive: false });

  t.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    if (e.pointerType === 'mouse') {
      if (I.onTouch) I.onTouch();
      if (I.locked) mouseButtons(e);
      else if (I.onWantLock) I.onWantLock();
      return;
    }
    try { t.setPointerCapture(e.pointerId); } catch (_) { /* abaikan */ }
    if (I.onTouch) I.onTouch();
    if (e.pointerType !== 'mouse' && e.clientX < window.innerWidth * 0.42 && stick.id < 0) {
      stick.id = e.pointerId; stick.cx = e.clientX; stick.cy = e.clientY;
      o.stickEl.classList.add('on'); place(); setStick(0, 0);
    } else {
      looks.set(e.pointerId, { x: e.clientX, y: e.clientY });
    }
  });
  t.addEventListener('pointermove', (e) => {
    if (e.pointerType === 'mouse') {
      if (!I.locked) return;
      if (e.buttons !== mb) mouseButtons(e);
      // lonjakan sesaat yang dikirim sebagian browser tepat setelah kunci aktif
      if (performance.now() - lockT < 120 || Math.abs(e.movementX) > 600 || Math.abs(e.movementY) > 600) return;
      I.lookDX += e.movementX * MOUSE_K; I.lookDY += e.movementY * MOUSE_K;
      return;
    }
    if (e.pointerId === stick.id) { setStick(e.clientX - stick.cx, e.clientY - stick.cy); return; }
    const l = looks.get(e.pointerId);
    if (l) { I.lookDX += e.clientX - l.x; I.lookDY += e.clientY - l.y; l.x = e.clientX; l.y = e.clientY; }
  });
  const end = (e) => {
    if (e.pointerType === 'mouse' && I.locked && e.type === 'pointerup') { mouseButtons(e); return; }
    if (e.pointerId === stick.id) { stick.id = -1; I.mx = I.my = 0; o.stickEl.classList.remove('on'); }
    looks.delete(e.pointerId);
  };
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach((n) => t.addEventListener(n, end));

  // tombol tembak (juga memutar kamera saat digeser)
  o.fireBtns.forEach((b) => {
    const refresh = () => { let on = false; fireIds.forEach((bb) => { if (bb === b) on = true; }); b.classList.toggle('down', on); };
    b.addEventListener('pointerdown', (e) => {
      e.preventDefault(); e.stopPropagation();
      try { b.setPointerCapture(e.pointerId); } catch (_) { /* abaikan */ }
      fireIds.set(e.pointerId, b);
      I.fire = true; I.fireEdge++;
      if (b.dataset.look === '1') looks.set(e.pointerId, { x: e.clientX, y: e.clientY });
      refresh();
      if (I.onTouch) I.onTouch();
    });
    b.addEventListener('pointermove', (e) => {
      const l = looks.get(e.pointerId);
      if (l && fireIds.get(e.pointerId) === b) { I.lookDX += e.clientX - l.x; I.lookDY += e.clientY - l.y; l.x = e.clientX; l.y = e.clientY; }
    });
    const up = (e) => {
      fireIds.delete(e.pointerId); looks.delete(e.pointerId);
      if (fireIds.size === 0 && !(I.spaceFire && I.keys.has('Space'))) I.fire = false;
      refresh();
    };
    ['pointerup', 'pointercancel', 'lostpointercapture'].forEach((n) => b.addEventListener(n, up));
  });

  const tap = (btn, fn) => {
    btn.addEventListener('pointerdown', (e) => {
      e.preventDefault(); e.stopPropagation();
      btn.classList.add('down');
      if (I.onTouch) I.onTouch();
      fn(e);
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach((n) => btn.addEventListener(n, () => btn.classList.remove('down')));
  };
  tap(o.aimBtn, () => I.onAim && I.onAim());
  tap(o.rldBtn, () => I.onReload && I.onReload());
  tap(o.pauseBtn, () => I.onPause && I.onPause());
  o.wBtns.forEach((b, i) => tap(b, () => I.onWeapon && I.onWeapon(i)));

  // papan ketik (opsional, untuk komputer)
  window.addEventListener('keydown', (e) => {
    if (e.repeat) return;
    I.keys.add(e.code);
    if (e.target && /^(INPUT|TEXTAREA)$/.test(e.target.tagName)) { I.keys.delete(e.code); return; } // sedang mengetik nama
    if (e.code === 'Space') { e.preventDefault(); if (I.spaceFire) { I.fire = true; I.fireEdge++; } else if (I.onKey) I.onKey('Space'); }
    else if (e.code === 'KeyR') I.onReload && I.onReload();
    else if (e.code === 'KeyF') I.onAim && I.onAim();
    else if (e.code === 'Escape' || e.code === 'KeyP') {
      // Esc saat kursor terkunci sudah menjeda lewat pointerlockchange; jangan dihitung dua kali
      if (e.code === 'Escape' && (I.locked || performance.now() - unlockT < 400)) return;
      I.onPause && I.onPause();
    }
    else if (/^Digit[1-8]$/.test(e.code)) I.onWeapon && I.onWeapon(+e.code.slice(5) - 1);
    else if (I.onKey) I.onKey(e.code);
  });
  window.addEventListener('keyup', (e) => {
    I.keys.delete(e.code);
    if (e.code === 'Space' && I.spaceFire && fireIds.size === 0) I.fire = false;
  });

  // pindah jendela saat tombol ditahan: keyup tidak pernah datang, jadi jangan lari atau menembak sendiri
  window.addEventListener('blur', () => { I.keys.clear(); I.reset(); });

  // lepas semua masukan (dipakai saat jeda / ganti layar)
  I.reset = () => {
    if (mb & 2 && I.onAimHold) I.onAimHold(false); // kalau masih ditahan, gerak mouse berikutnya membidik lagi
    stick.id = -1; I.mx = I.my = 0; I.fire = false; I.fireEdge = 0; mb = 0;
    I.lookDX = I.lookDY = 0; looks.clear(); fireIds.clear();
    o.stickEl.classList.remove('on');
    o.fireBtns.forEach((b) => b.classList.remove('down'));
  };
  return I;
}
