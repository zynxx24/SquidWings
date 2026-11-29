// Plays a HyperFrames composition inside the Video Editor preview. HyperFrames pages hold still until a
// player seeks them, so this stands in for that player: the editor's buttons send play, pause and seek
// (postMessage), and this script seeks the page's timelines, shows each clip only inside its own time,
// tells canvas and WebGL scenes the time (the 'hf-seek' event), keeps audio and video in step, and
// scales the composition to the frame. It is added to the frozen preview copy only, never to the project.
(() => {
  const root = document.querySelector('[data-composition-id]');
  if (!root) return;
  const width = Number(root.dataset.width) || root.offsetWidth || 1920;
  const height = Number(root.dataset.height) || root.offsetHeight || 1080;
  const total = () => Number(root.dataset.duration) || 0;
  const number = (value, fallback) => (Number.isFinite(Number(value)) && value !== '' && value != null ? Number(value) : fallback);
  let time = 0, playing = false, startedAt = 0, startedFrom = 0, soundBlocked = false;

  function fit() {
    const scale = Math.min(innerWidth / width, innerHeight / height);
    const html = document.documentElement.style, body = document.body.style;
    html.overflow = 'hidden';
    html.background = '#000';
    body.width = `${width}px`;
    body.height = `${height}px`;
    body.margin = '0';
    body.transformOrigin = '0 0';
    body.transform = `translate(${(innerWidth - width * scale) / 2}px, ${(innerHeight - height * scale) / 2}px) scale(${scale})`;
  }

  function inside(el, t) {
    const start = number(el.dataset.start, 0), length = number(el.dataset.duration, Infinity);
    return t >= start && t < start + length;
  }

  function show(t) {
    for (const el of root.querySelectorAll('.clip[data-start]')) {
      if (!el.matches('audio, video')) el.style.visibility = inside(el, t) ? '' : 'hidden';
    }
    for (const timeline of Object.values(window.__timelines || {})) {
      if (timeline && typeof timeline.seek === 'function') timeline.seek(t, false);
    }
    window.dispatchEvent(new CustomEvent('hf-seek', { detail: { time: t } }));
  }

  function syncMedia(t) {
    for (const media of root.querySelectorAll('audio[data-start], video[data-start]')) {
      const local = t - number(media.dataset.start, 0) + number(media.dataset.mediaStart, 0);
      if (!playing || !inside(media, t)) { media.pause(); continue; }
      media.volume = Math.min(1, Math.max(0, number(media.dataset.volume, 1)));
      if (Math.abs(media.currentTime - local) > 0.3) media.currentTime = Math.max(0, local);
      if (media.paused) media.play().catch(() => { soundBlocked = true; tell(); });
    }
  }

  function tell(extra = {}) {
    parent.postMessage({ type: 'sq-player', time, duration: total(), playing, soundBlocked, ...extra }, '*');
  }

  function go(t) {
    time = Math.min(total(), Math.max(0, t));
    startedFrom = time;
    startedAt = performance.now();
    show(time);
    syncMedia(time);
    tell();
  }

  function frame(now) {
    if (!playing) return;
    time = Math.min(total(), startedFrom + (now - startedAt) / 1000);
    if (time >= total()) playing = false;
    show(time);
    syncMedia(time);
    tell();
    if (playing) requestAnimationFrame(frame);
  }

  addEventListener('message', (event) => {
    const data = event.data;
    if (event.source !== parent || !data || data.type !== 'sq-player') return;
    if (data.action === 'seek') go(number(data.time, time));
    else if (data.action === 'play') {
      if (time >= total()) time = 0;
      playing = true;
      go(time);
      requestAnimationFrame(frame);
    } else if (data.action === 'pause') {
      playing = false;
      go(time);
    }
  });
  addEventListener('resize', fit);
  addEventListener('load', () => { fit(); go(0); tell({ ready: true }); });
  fit();
})();
