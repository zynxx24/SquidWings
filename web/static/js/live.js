/* SQLive: an EventSource that travels over a WebSocket (web/live_socket.py).

   Cloudflare's quick tunnel holds back streamed HTTP answers until they end, so on the phone link an EventSource
   hears nothing while an AI is writing. A WebSocket passes at once. SQLive has the EventSource surface the pages
   already use (onopen, onmessage, onerror, addEventListener, close, readyState) and reconnects by itself, calling
   onopen again each time so a page can read what it missed. A server that refuses the stream (closed with 4403 or
   4404) is not asked again. Without WebSocket it falls back to a plain EventSource. */
(() => {
  'use strict';

  const CONNECTING = 0, OPEN = 1, CLOSED = 2;
  const REFUSED = new Set([4403, 4404]);

  class SQLive {
    constructor(url) {
      this.url = url;
      this.readyState = CONNECTING;
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this._listeners = new Map();
      this._tries = 0;
      this._timer = 0;
      this._socket = null;
      this._connect();
    }

    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, new Set());
      this._listeners.get(type).add(fn);
    }

    removeEventListener(type, fn) { this._listeners.get(type)?.delete(fn); }

    close() {
      this.readyState = CLOSED;
      clearTimeout(this._timer);
      document.removeEventListener('visibilitychange', this._wake);
      if (this._socket) { this._socket.onclose = null; this._socket.close(); this._socket = null; }
    }

    _emit(type, event) {
      const handler = this[`on${type}`];
      if (typeof handler === 'function') handler.call(this, event);
      this._listeners.get(type)?.forEach(fn => fn.call(this, event));
    }

    _connect() {
      if (this.readyState === CLOSED) return;
      this.readyState = CONNECTING;
      const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
      const socket = new WebSocket(`${scheme}${location.host}/ws/live?path=${encodeURIComponent(this.url)}`);
      this._socket = socket;
      socket.onopen = () => {
        this._tries = 0;
        this.readyState = OPEN;
        this._emit('open', new Event('open'));
      };
      socket.onmessage = raw => {
        let frame;
        try { frame = JSON.parse(raw.data); } catch { return; }
        this._emit(frame.event || 'message', new MessageEvent(frame.event || 'message', { data: frame.data }));
      };
      socket.onclose = event => {
        if (this._socket !== socket || this.readyState === CLOSED) return;
        this._socket = null;
        if (REFUSED.has(event.code)) {
          this.readyState = CLOSED;
          this.reason = event.reason;
          this._emit('error', new Event('error'));
          return;
        }
        this.readyState = CONNECTING;
        this._emit('error', new Event('error'));
        this._tries += 1;
        // 1, 2, 4, 8 then 15 seconds; at once when the page comes back to the front.
        const wait = Math.min(15000, 1000 * 2 ** Math.min(this._tries - 1, 4));
        this._timer = setTimeout(() => this._connect(), document.hidden ? Math.max(wait, 5000) : wait);
      };
      if (!this._wake) {
        this._wake = () => {
          if (!document.hidden && this.readyState === CONNECTING && !this._socket) { clearTimeout(this._timer); this._connect(); }
        };
        document.addEventListener('visibilitychange', this._wake);
      }
    }
  }

  SQLive.CONNECTING = CONNECTING;
  SQLive.OPEN = OPEN;
  SQLive.CLOSED = CLOSED;
  window.SQLive = 'WebSocket' in window ? SQLive : window.EventSource;
})();
