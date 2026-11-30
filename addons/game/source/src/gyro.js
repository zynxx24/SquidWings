// Kontrol gyro: membaca sensor putar HP (devicemotion) dan mengubahnya jadi gerak bidik.
// yaw  = putaran HP terhadap sumbu tegak dunia (dihitung dari arah gravitasi, jadi tetap benar saat HP dimiringkan)
// pitch = putaran HP terhadap sumbu mendatar layar (mendongak / menunduk)
const D2R = Math.PI / 180;

// pure: r = {alpha,beta,gamma} deg/s, g = gravitasi di kerangka perangkat (x,y,z) atau null, angle = sudut layar (0/90/180/270)
// kembalikan {yaw, pitch} dalam rad/s; yaw positif = belok kiri, pitch positif = mendongak (sama dengan P.yaw / P.pitch di game)
export function gyroProject(r, g, angle, flip = false) {
  const wx = (r.beta || 0) * D2R, wy = (r.gamma || 0) * D2R, wz = (r.alpha || 0) * D2R;
  // sumbu "atas layar" dan "kanan layar" di kerangka perangkat
  let ux, uy, rx, ry;
  switch (((angle % 360) + 360) % 360) {
    case 90: ux = 1; uy = 0; rx = 0; ry = -1; break;
    case 180: ux = 0; uy = -1; rx = -1; ry = 0; break;
    case 270: ux = -1; uy = 0; rx = 0; ry = 1; break;
    default: ux = 0; uy = 1; rx = 1; ry = 0;
  }
  // arah "atas dunia" di kerangka perangkat
  let ax = ux, ay = uy, az = 0;
  if (g && (g.x != null) && (g.y != null) && (g.z != null)) {
    const s = flip ? -1 : 1, l = Math.hypot(g.x, g.y, g.z);
    if (l > 4) { ax = (s * g.x) / l; ay = (s * g.y) / l; az = (s * g.z) / l; }
  }
  return { yaw: wx * ax + wy * ay + wz * az, pitch: wx * rx + wy * ry };
}

export function createGyro() {
  const G = {
    status: 'idle', // idle | wait | ok | none | denied
    mode: 'ads',    // off | ads | on  (diatur dari main)
    gain: 1.6,      // penguat dasar: 1 derajat putar HP = 1,6 derajat putar bidik (x sensitivitas)
    dyaw: 0, dpitch: 0, // akumulasi sejak konsumsi terakhir (rad)
    onStatus: null,
    why: '',
  };
  let started = false, last = 0, timer = 0, events = 0;
  const flip = /iPhone|iPad|iPod/i.test(navigator.userAgent || '');
  const angle = () => {
    const so = screen.orientation;
    if (so && typeof so.angle === 'number') return so.angle;
    return typeof window.orientation === 'number' ? (window.orientation + 360) % 360 : 90;
  };
  const setStatus = (s) => { if (G.status !== s) { G.status = s; if (G.onStatus) G.onStatus(s); } };

  function onMotion(e) {
    const r = e.rotationRate;
    if (!r || (r.alpha == null && r.beta == null && r.gamma == null)) return;
    const now = performance.now();
    let dt = last ? (now - last) / 1000 : 0.016;
    last = now;
    if (dt > 0.1) dt = 0.016;
    events++;
    if (G.status !== 'ok') { setStatus('ok'); clearTimeout(timer); }
    const o = gyroProject(r, e.accelerationIncludingGravity, angle(), flip);
    // zona mati kecil agar sensor diam tidak melayang
    const dz = 0.35 * D2R;
    const y = Math.abs(o.yaw) < dz ? 0 : o.yaw, p = Math.abs(o.pitch) < dz ? 0 : o.pitch;
    G.dyaw += y * dt; G.dpitch += p * dt;
  }

  // sebab sensor tidak terbaca: dibingkai aplikasi (frame diblokir), bukan HTTPS, atau memang tidak ada data
  function giveUp() {
    let why = 'nodata';
    try { if (window.self !== window.top) why = 'frame'; } catch (e) { why = 'frame'; }
    if (why === 'nodata' && window.isSecureContext === false) why = 'insecure';
    G.why = why;
    setStatus('none');
  }

  function listen() {
    if (started) return;
    started = true;
    window.addEventListener('devicemotion', onMotion);
    setStatus('wait');
    clearTimeout(timer);
    // tidak ada data dalam 1,8 dtk = sensor tidak tersedia / diblokir oleh aplikasi pembungkus
    timer = setTimeout(() => { if (!events) giveUp(); }, 1800);
  }

  // harus dipanggil dari sentuhan pengguna (iOS meminta izin)
  G.start = () => {
    if (started) { if (G.status === 'none' || G.status === 'denied') { events = 0; clearTimeout(timer); timer = setTimeout(() => { if (!events) giveUp(); }, 1800); } return; }
    try {
      const DME = window.DeviceMotionEvent;
      if (DME && typeof DME.requestPermission === 'function') {
        DME.requestPermission().then((r) => { if (r === 'granted') listen(); else setStatus('denied'); }).catch(() => setStatus('denied'));
      } else if (DME || 'ondevicemotion' in window) listen();
      else { G.why = 'nodata'; setStatus('none'); }
    } catch (e) { G.why = 'nodata'; setStatus('none'); }
  };

  // ambil dan nolkan akumulasi (rad)
  G.take = (out) => { out.yaw = G.dyaw; out.pitch = G.dpitch; G.dyaw = G.dpitch = 0; return out; };
  G.clear = () => { G.dyaw = G.dpitch = 0; };
  return G;
}
