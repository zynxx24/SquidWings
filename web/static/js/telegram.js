/* Inside Telegram (opened from the bot's menu button or a "Buka di Telegram" button, a Mini App).
   Tells Telegram the page is ready, takes the whole height, keeps a downward swipe in the chat from closing
   it, asks before closing, and sends Telegram's signed data (initData) to the server once: when it is the
   owner's, the Terminal opens here too (the server checks the signature with the bot's token).
   Telegram's own events are posted directly (core.telegram.org/api/web-events), so no outside script loads. */
(() => {
  const fromHash = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData') || '';
  let raw = fromHash;
  try {
    if (fromHash) sessionStorage.setItem('tgWebAppData', fromHash);
    else raw = sessionStorage.getItem('tgWebAppData') || '';
  } catch { /* storage off: this page load still has the hash */ }
  const proxy = window.TelegramWebviewProxy;
  if (!raw && !proxy) return;
  // The signed data stays out of the address bar (and out of screenshots and shared links).
  if (fromHash) history.replaceState(history.state, '', location.pathname + location.search);

  const post = (eventType, eventData) => {
    try {
      if (proxy && typeof proxy.postEvent === 'function') proxy.postEvent(eventType, JSON.stringify(eventData ?? {}));
      else if (window.parent !== window) window.parent.postMessage(JSON.stringify({ eventType, eventData }), 'https://web.telegram.org');
    } catch { /* an older Telegram ignores what it does not know */ }
  };
  post('web_app_ready');
  post('web_app_expand');
  post('web_app_setup_swipe_behavior', { allow_vertical_swipe: false });
  post('web_app_setup_closing_behavior', { need_confirmation: true });
  document.documentElement.classList.add('in-telegram');

  const owner = !raw ? Promise.resolve(false) : fetch('/api/telegram/webapp', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    body: JSON.stringify({ init_data: raw }),
  }).then(r => r.ok).catch(() => false);
  window.SQ = window.SQ || {};
  window.SQ.telegram = { inside: true, owner };
})();
