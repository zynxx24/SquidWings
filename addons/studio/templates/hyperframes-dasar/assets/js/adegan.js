// Motion of the basic video, built from the page itself, so an edit in the Video Editor (a text, a colour, a scene's
// length) shows on the next play. Each scene starts where the one before ends (a ripple), like the Toba project.
(() => {
  const root = document.querySelector('[data-composition-id]');
  const timeline = window.__timelines.main;
  const unit = parseFloat(getComputedStyle(root).getPropertyValue('--u')) || 10.8;
  const scenes = [...root.querySelectorAll('.adegan')];
  let at = 0;
  scenes.forEach((scene, index) => {
    const length = Math.max(1, Number(scene.dataset.duration) || 3);
    scene.dataset.start = String(Math.round(at * 1000) / 1000);
    const parts = [...scene.querySelectorAll('[data-masuk]')].filter((el) => el.textContent.trim());
    // The opening is already readable at 0 s (the preview, the thumbnail and a render's first frame); it only settles.
    const first = index === 0;
    timeline.fromTo(parts, { opacity: first ? 1 : 0, y: unit * (first ? 1.5 : 4) },
      { opacity: 1, y: 0, duration: first ? 1.2 : 0.7, ease: 'power3.out', stagger: first ? 0.08 : 0.15 }, first ? 0 : at + 0.15);
    if (index < scenes.length - 1) {          // the last scene stays on screen to the end
      timeline.to(parts, { opacity: 0, y: -unit * 2, duration: 0.35, ease: 'power2.in', stagger: 0.04 }, at + length - 0.45);
    }
    at += length;
  });
  const total = String(Math.round(at * 1000) / 1000);
  root.dataset.duration = total;
  for (const el of root.querySelectorAll('#latar, #garis')) el.dataset.duration = total;
  timeline.fromTo('#latar', { backgroundPosition: '0% 0%' }, { backgroundPosition: '100% 100%', duration: at, ease: 'none' }, 0);
  timeline.fromTo('#garis', { scaleX: 0, transformOrigin: '0% 50%' }, { scaleX: 1, duration: 0.8, ease: 'power3.out' }, 0.1);
})();
