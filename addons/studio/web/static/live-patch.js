/* Video Editor live patch, added to the preview copy only: a text or a colour changes in place the moment it is
   typed, before the copy is rebuilt. Texts go in as text (never markup); colours only as CSS custom properties.
   Pages that build their picture from the DOM once (WebGL titles) can listen for the "sq-live" event. */
(() => {
  'use strict';
  const NAME = /^--[A-Za-z0-9_-]{1,80}$/;
  const ID = /^[A-Za-z][A-Za-z0-9_:.-]{0,120}$/;
  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || e.data.type !== 'sq-live' || !Array.isArray(e.data.patches)) return;
    const done = [];
    for (const patch of e.data.patches.slice(0, 200)) {
      const value = String(patch.value ?? '');
      if (patch.kind === 'var' && NAME.test(patch.name || '')) {
        document.documentElement.style.setProperty(patch.name, value);
        done.push(patch);
      } else if (patch.kind === 'text' && ID.test(patch.id || '')) {
        const node = document.getElementById(patch.id);
        if (node && node.children.length === 0) { node.textContent = value; done.push(patch); }
      }
    }
    if (done.length) window.dispatchEvent(new CustomEvent('sq-live', { detail: done }));
  });
})();
