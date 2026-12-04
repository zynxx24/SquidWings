"""One Chrome per chat and account, driven step by step by the assistant.

The model sees a page as a short list of numbered elements (``view``) and acts on a number: click, type, choose,
upload a file, or type a saved login. Elements inside cross-site iframes (a Google file picker, a payment form)
are numbered too; they run as their own DevTools targets.

Guards:

* Typing and uploading only happen on the sites the user asked for (the sites opened with ``open_url``) or,
  for a saved login, on that login's own site. A page cannot steer a file or a password somewhere else.
* A page that asks for a human (CAPTCHA, "unusual traffic", device check, 2-step verification, a blocked
  browser) stops the work: ``view`` reports it with the URL, and the window stays open for the user to finish.
  Nothing here tries to get past such a check or hides that the browser is automated.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.utils import shared_files
from brain.utils.logger import get_logger
from brain.utils.platform_compat import kill_tree, new_group_kwargs, process_alive
from brain.utils.workspace_context import get_active_session, session_workspace

from . import cdp, logins
from .profiles import Profile, agent_dir, chrome_binary

logger = get_logger(__name__)

MAX_BROWSERS = 3            # Chrome windows open at once; the least recently used one closes first
# The first start of a new profile (components, first-run work) on a busy laptop can take half a minute.
START_SECONDS = 45.0
LOAD_SECONDS = 25.0
SETTLE_SECONDS = 0.8
MAX_ELEMENTS = 160
TEXT_CHARS = 2500
CHOOSER_SECONDS = 6.0


class BrowserError(RuntimeError):
    """Something the assistant cannot do on this page, with the reason in words a person can act on."""


# ── what a page shows ────────────────────────────────────────────────────────────
SNAPSHOT_JS = r"""
((start) => {
  const visible = el => {
    if (el.type === 'file') return true;           // file inputs are usually hidden behind a button
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05;
  };
  const clean = t => String(t || '').replace(/\s+/g, ' ').trim().slice(0, 90);
  const labelOf = el => {
    if (el.labels && el.labels.length) return clean(el.labels[0].innerText);
    return clean(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title')
      || el.innerText || el.value || el.getAttribute('name') || el.getAttribute('alt'));
  };
  const picks = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], '
    + '[role=menuitem], [role=checkbox], [role=radio], [role=option], [contenteditable=""], [contenteditable=true], summary';
  document.querySelectorAll('[data-sq-i]').forEach(el => el.removeAttribute('data-sq-i'));
  const out = [];
  let i = start;
  for (const el of document.querySelectorAll(picks)) {
    if (out.length >= 160 || !visible(el)) continue;
    el.setAttribute('data-sq-i', String(i));
    const tag = el.tagName.toLowerCase();
    const row = { i, tag, type: (el.getAttribute('type') || el.getAttribute('role') || '').toLowerCase(), label: labelOf(el) };
    if (tag === 'a') row.href = (el.href || '').slice(0, 160);
    if (el.type === 'file') { row.accept = el.getAttribute('accept') || ''; row.multiple = el.multiple; }
    if (tag === 'select') row.options = [...el.options].slice(0, 12).map(o => clean(o.text));
    if (el.type === 'checkbox' || el.type === 'radio') row.checked = el.checked;
    if (el.disabled) row.disabled = true;
    if ((tag === 'input' || tag === 'textarea') && el.type !== 'password' && el.type !== 'file' && el.value) row.value = clean(el.value);
    out.push(row);
    i += 1;
  }
  return { url: location.href, host: location.host, title: document.title, text: (document.body ? document.body.innerText : '').slice(0, 6000),
           elements: out, frames: [...document.querySelectorAll('iframe')].map(f => f.src || '').filter(Boolean).slice(0, 20) };
})
"""

_CAPTCHA_FRAMES = re.compile(r"recaptcha|hcaptcha|challenges\.cloudflare\.com|turnstile|arkoselabs|funcaptcha|geetest", re.I)
_CHALLENGES = (
    ("captcha", re.compile(r"unusual traffic|are you a robot|not a robot|verify you are human|verifikasi bahwa anda (adalah )?manusia|"
                           r"bukan robot|lalu lintas tidak biasa|checking your browser|just a moment\.\.\.", re.I)),
    ("browser_blocked", re.compile(r"this browser or app may not be secure|browser atau aplikasi ini mungkin tidak aman|"
                                   r"couldn.t sign you in|tidak dapat membuat anda login", re.I)),
    ("verify_device", re.compile(r"verify it.s you|verifikasi bahwa ini (adalah )?anda|2-step verification|verifikasi 2 langkah|"
                                 r"check your phone|periksa ponsel anda|confirm it.s you|konfirmasi bahwa ini anda|"
                                 r"enter the code|masukkan kode|security code|kode keamanan|one-time code", re.I)),
)
_SAY = {
    "captcha": "Situs ini meminta bukti bahwa kamu manusia (CAPTCHA atau cek lalu lintas).",
    "browser_blocked": "Situs ini menolak login dari browser otomatis.",
    "verify_device": "Situs ini meminta verifikasi perangkat atau kode (2 langkah).",
    "blocked": "Situs ini menolak akses (403 atau terlalu banyak permintaan).",
}


def detect(url: str, title: str, text: str, frames: list[str]) -> dict[str, str] | None:
    """A check that needs a human, or None. Pure, so it can be tested on any page text."""
    if any(_CAPTCHA_FRAMES.search(src) for src in frames) or "challenges.cloudflare.com" in url:
        return {"kind": "captcha", "reason": _SAY["captcha"]}
    blob = f"{title}\n{text[:4000]}"
    for kind, pattern in _CHALLENGES:
        match = pattern.search(blob)
        if match:
            return {"kind": kind, "reason": _SAY[kind], "seen": match.group(0)}
    if re.search(r"\b(403 forbidden|429 too many requests|access denied|akses ditolak)\b", blob, re.I):
        return {"kind": "blocked", "reason": _SAY["blocked"]}
    return None


# ── the browsers ────────────────────────────────────────────────────────────────
@dataclass
class Browser:
    session: str
    profile: Profile
    port: int
    process: subprocess.Popen[bytes] | None
    headless: bool
    allowed: set[str] = field(default_factory=set)        # sites the user asked for: typing and uploads may happen there
    index: dict[int, str] = field(default_factory=dict)   # element number -> target id that holds it
    page: str = ""                                        # the tab being worked in
    known: set[str] = field(default_factory=set)          # tabs seen, so a tab a site opens becomes the one worked in
    used: float = field(default_factory=time.time)


_browsers: dict[str, Browser] = {}       # bounded by MAX_BROWSERS
_lock = asyncio.Lock()


def _key(session: str, profile: Profile) -> str:
    return f"{session}|{profile.root}|{profile.dir}"


def _session() -> str:
    return get_active_session() or "terminal"


def _has_screen() -> bool:
    if os.getenv("SQ_BROWSER_HEADLESS", "").strip() == "1":
        return False
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def _port_of(folder: Path, after: float = 0.0) -> int | None:
    """The DevTools port Chrome wrote into the profile folder (only a file written since ``after``)."""
    path = folder / "DevToolsActivePort"
    with contextlib.suppress(OSError, ValueError, IndexError):
        if path.stat().st_mtime >= after - 1:
            return int(path.read_text(encoding="utf-8").splitlines()[0])
    return None


async def _alive(port: int, timeout: float = 5.0) -> bool:
    try:
        await cdp.targets(port, timeout)
        return True
    except (OSError, ValueError):
        return False


async def _ready(port: int, seconds: float) -> bool:
    """Wait until Chrome's DevTools answers: a profile starting for the first time is slow to."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        if await _alive(port, timeout=2.0):
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.3)


def _lock_holder(folder: Path) -> int | None:
    """The assistant's Chrome that holds ``folder`` (its SingletonLock names host and pid), while it runs.

    Only a process started with this very ``--user-data-dir`` counts, so the user's own Chrome is never touched.
    Where that cannot be confirmed (no /proc), None."""
    try:
        target = os.readlink(folder / "SingletonLock")
    except OSError:
        return None
    host, _, pid_text = target.rpartition("-")
    if host != socket.gethostname() or not pid_text.isdigit():
        return None
    pid = int(pid_text)
    if not process_alive(pid):
        return None
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return None
    return pid if f"--user-data-dir={folder}".encode() in command else None


async def _free(folder: Path, pid: int) -> None:
    """Stop the assistant's Chrome ``pid`` that holds ``folder`` and does not answer, and wait until it is gone."""
    logger.warning(f"[browser] Chrome {pid} holds {folder.name} and does not answer; stopping it")
    kill_tree(pid)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    while process_alive(pid) and loop.time() < deadline:
        await asyncio.sleep(0.1)


async def _start(session: str, profile: Profile) -> Browser:
    binary = chrome_binary()
    if not binary:
        raise BrowserError("Chrome atau Chromium belum terpasang di komputer ini.")
    folder = agent_dir(profile)
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    headless = not _has_screen()
    # A Chrome left from an earlier run of the app still holds this folder: use it instead of a second one,
    # or stop it when it no longer answers (a second Chrome on the same folder only hands over to it and exits).
    old = _port_of(folder)
    if old is not None and await _alive(old):
        return Browser(session, profile, old, None, headless)
    holder = _lock_holder(folder)
    if holder is not None:
        if old is not None and await _ready(old, 10.0):
            return Browser(session, profile, old, None, headless)
        await _free(folder, holder)
    args = [binary, f"--user-data-dir={folder}", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            "--no-first-run", "--no-default-browser-check", "--window-size=1280,900", "about:blank"]
    if headless:
        args.insert(1, "--headless=new")
    started = time.time()
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               **new_group_kwargs())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + START_SECONDS
    port = None
    while port is None and loop.time() < deadline and process.poll() is None:
        port = _port_of(folder, started)
        if port is None:
            await asyncio.sleep(0.2)
    if port is not None and await _ready(port, max(1.0, deadline - loop.time())):
        return Browser(session, profile, port, process, headless)
    with contextlib.suppress(OSError):
        kill_tree(process.pid)
    if process.poll() is not None and port is None:
        raise BrowserError("Chrome langsung tertutup lagi: profil asisten ini sedang dipakai jendela Chrome lain yang "
                           "tidak bisa dihentikan dari sini. Tutup jendela Chrome asisten itu, lalu coba lagi.")
    raise BrowserError(f"Chrome tidak siap dalam {int(START_SECONDS)} detik (laptop mungkin sedang sibuk). Coba lagi "
                       "sebentar lagi; kalau tetap gagal, tutup jendela Chrome asisten yang macet.")


async def browser_for(profile: Profile, session: str = "") -> Browser:
    """This chat's Chrome for ``profile``, started when needed."""
    session = session or _session()
    key = _key(session, profile)
    async with _lock:
        current = _browsers.get(key)
        if current and await _alive(current.port):
            current.used = time.time()
            return current
        if current and current.process and current.process.poll() is None:
            # Our own Chrome, still running but slow to answer (busy, or still starting): give it time before
            # treating it as gone, and stop it when it stays silent, so the next one gets the folder.
            if await _ready(current.port, 15.0):
                current.used = time.time()
                return current
            _stop(current)
        _browsers.pop(key, None)
        while len(_browsers) >= MAX_BROWSERS:
            oldest = min(_browsers, key=lambda k: _browsers[k].used)
            _stop(_browsers.pop(oldest))
        browser = await _start(session, profile)
        _browsers[key] = browser
        return browser


def current(session: str = "") -> Browser:
    """The Chrome this chat used last."""
    session = session or _session()
    mine = [b for b in _browsers.values() if b.session == session]
    if not mine:
        raise BrowserError("Belum ada browser terbuka di chat ini. Mulai dengan browser_open.")
    return max(mine, key=lambda b: b.used)


def _stop(browser: Browser) -> None:
    if browser.process and browser.process.poll() is None:
        with contextlib.suppress(OSError):
            kill_tree(browser.process.pid)


def close(session: str = "") -> int:
    """Close this chat's Chrome windows (a chat being deleted, or the user asked). Logins stay saved."""
    session = session or _session()
    gone = [k for k, b in _browsers.items() if b.session == session]
    for k in gone:
        _stop(_browsers.pop(k))
    return len(gone)


def close_all() -> None:
    for k in list(_browsers):
        _stop(_browsers.pop(k))


# ── targets ─────────────────────────────────────────────────────────────────────
async def _page(browser: Browser) -> cdp.Target:
    tabs = [t for t in await cdp.targets(browser.port) if t.type == "page" and not t.url.startswith(("devtools://", "chrome-extension://"))]
    if not tabs:
        tab = await cdp.new_page(browser.port)
        browser.page, browser.known = tab.id, {tab.id}
        return tab
    fresh = [t for t in tabs if t.id not in browser.known]
    browser.known |= {t.id for t in tabs}
    if fresh and browser.page:                         # the site opened a new tab: work there
        browser.page = fresh[0].id
    chosen = next((t for t in tabs if t.id == browser.page), None) or tabs[0]
    browser.page = chosen.id
    return chosen


async def _frames(browser: Browser) -> list[cdp.Target]:
    return [t for t in await cdp.targets(browser.port) if t.type == "iframe"]


async def _target(browser: Browser, index: int) -> cdp.Target:
    holder = browser.index.get(index)
    if holder is None:
        raise BrowserError(f"Elemen [{index}] tidak ada di tampilan terakhir. Panggil browser_view lalu pakai nomor yang baru.")
    for target in [await _page(browser), *await _frames(browser)]:
        if target.id == holder:
            return target
    raise BrowserError(f"Bagian halaman yang memuat [{index}] sudah tertutup. Panggil browser_view lagi.")


async def _wait_loaded(conn: cdp.Connection) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOAD_SECONDS
    while loop.time() < deadline:
        with contextlib.suppress(cdp.CdpError, TimeoutError):
            if await conn.evaluate("document.readyState", timeout=5) == "complete":
                break
        await asyncio.sleep(0.3)
    await asyncio.sleep(SETTLE_SECONDS)


def _host(url: str) -> str:
    return re.sub(r"^[a-z]+://", "", (url or "").lower()).split("/")[0]


def _check_site(browser: Browser, host: str, what: str) -> None:
    if logins.site_of(host) not in browser.allowed:
        asked = ", ".join(sorted(browser.allowed)) or "belum ada"
        raise BrowserError(f"{what} hanya dilakukan di situs yang diminta pengguna ({asked}), bukan di {host}. "
                           "Kalau pengguna memang meminta situs ini, buka dulu dengan browser_open.")


# ── what the model calls ────────────────────────────────────────────────────────
async def open_url(profile: Profile, url: str) -> dict[str, Any]:
    """Open ``url`` in this chat's Chrome for ``profile``; the site joins the sites the user asked for."""
    if not re.match(r"^https?://", url or ""):
        url = f"https://{(url or '').strip()}"
    browser = await browser_for(profile)
    browser.allowed.add(logins.site_of(url))
    tab = await _page(browser)
    async with cdp.connect(tab) as conn:
        await conn.call("Page.enable")
        await conn.call("Page.navigate", url=url)
        await _wait_loaded(conn)
    return await view()


async def view(session: str = "") -> dict[str, Any]:
    """The page now: address, title, the start of its text, numbered elements, and any check that needs a human."""
    browser = current(session)
    browser.used = time.time()
    tab = await _page(browser)
    browser.index.clear()
    async with cdp.connect(tab) as conn:
        snap = await conn.evaluate(f"({SNAPSHOT_JS})(1)")
    elements = list(snap["elements"])
    browser.index.update({row["i"]: tab.id for row in elements})
    frame_urls = list(snap["frames"])
    for frame in await _frames(browser):
        start = (max(browser.index) + 1) if browser.index else 1
        with contextlib.suppress(cdp.CdpError, OSError, TimeoutError, KeyError):
            async with cdp.connect(frame) as conn:
                part = await conn.evaluate(f"({SNAPSHOT_JS})({start})", timeout=8)
            for row in part["elements"]:
                row["frame"] = _host(part["url"])
            elements += part["elements"]
            browser.index.update({row["i"]: frame.id for row in part["elements"]})
            frame_urls.append(part["url"])
    out: dict[str, Any] = {"url": snap["url"], "title": snap["title"], "account": browser.profile.email or browser.profile.name,
                           "text": snap["text"][:TEXT_CHARS], "elements": [_line(r) for r in elements[:MAX_ELEMENTS]]}
    challenge = detect(snap["url"], snap["title"], snap["text"], frame_urls)
    if challenge:
        out["needs_user"] = {**challenge, "url": snap["url"], "window": "tersembunyi (tanpa layar)" if browser.headless else "terbuka",
                             "say": _handover(challenge, snap["url"], browser)}
    return out


def _line(row: dict[str, Any]) -> str:
    kind = row["tag"] + (f":{row['type']}" if row.get("type") and row["type"] != row["tag"] else "")
    parts = [f"[{row['i']}] {kind}"]
    if row.get("label"):
        parts.append(json.dumps(row["label"], ensure_ascii=False))
    for key in ("value", "accept", "href", "frame"):
        if row.get(key):
            parts.append(f"{key}={row[key]}")
    if row.get("options"):
        parts.append("options=" + " | ".join(row["options"]))
    if "checked" in row:
        parts.append("checked" if row["checked"] else "unchecked")
    if row.get("disabled"):
        parts.append("disabled")
    return " ".join(parts)


def _handover(challenge: dict[str, str], url: str, browser: Browser) -> str:
    where = (f"di jendela Chrome akun {browser.profile.email or browser.profile.name}" if not browser.headless else
             "Chrome asisten berjalan tanpa layar di server ini, jadi bagian ini perlu dibuka di komputer itu")
    return f"{challenge['reason']} Halaman: {url}. Selesaikan {where}, lalu balas 'lanjut' supaya aku teruskan dari langkah ini."


async def _element_center(conn: cdp.Connection, index: int) -> dict[str, Any]:
    found = await conn.evaluate(f"""(() => {{
      const el = document.querySelector('[data-sq-i="{index}"]');
      if (!el) return null;
      el.scrollIntoView({{block: 'center', inline: 'center'}});
      const r = el.getBoundingClientRect();
      return {{x: r.left + r.width / 2, y: r.top + r.height / 2, tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(),
               host: location.host}};
    }})()""")
    if not found:
        raise BrowserError(f"Elemen [{index}] sudah hilang dari halaman. Panggil browser_view lagi.")
    return dict(found)


async def click(index: int) -> dict[str, Any]:
    browser = current()
    target = await _target(browser, index)
    page = await _page(browser)
    async with cdp.connect(target) as conn:
        await conn.call("Page.enable")
        # A button that opens the file dialog must not open the system window: the chooser is caught instead.
        with contextlib.suppress(cdp.CdpError):
            await conn.call("Page.setInterceptFileChooserDialog", enabled=True)
        spot = await _element_center(conn, index)
        if target.id == page.id:
            for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                await conn.call("Input.dispatchMouseEvent", type=kind, x=spot["x"], y=spot["y"], button="left", clickCount=1)
        else:
            await conn.evaluate(f"document.querySelector('[data-sq-i=\"{index}\"]').click()")
        chooser = await conn.wait_event("Page.fileChooserOpened", 0.8)
    async with cdp.connect(await _page(browser)) as conn:
        await _wait_loaded(conn)
    out = await view()
    if chooser:
        out["note"] = f"Jendela pilih file terbuka dari [{index}]. Pakai browser_upload({index}, path) untuk memasang filenya."
    return out


async def type_text(index: int, text: str, enter: bool = False) -> dict[str, Any]:
    browser = current()
    target = await _target(browser, index)
    async with cdp.connect(target) as conn:
        spot = await _element_center(conn, index)
        _check_site(browser, spot["host"], "Mengetik")
        await _focus_and_clear(conn, index)
    await _insert(browser, text, enter)
    return await view()


async def _focus_and_clear(conn: cdp.Connection, index: int) -> None:
    await conn.evaluate(f"""(() => {{
      const el = document.querySelector('[data-sq-i="{index}"]');
      el.focus();
      if (typeof el.select === 'function') el.select();
      else if (el.isContentEditable) document.execCommand('selectAll');
    }})()""")


async def _insert(browser: Browser, text: str, enter: bool) -> None:
    # Keys go to the tab; Chrome routes them to the focused element, also inside an iframe.
    async with cdp.connect(await _page(browser)) as conn:
        await conn.call("Input.insertText", text=text)
        if enter:
            await _press_key(conn, "Enter")
            await _wait_loaded(conn)


_KEYS = {"Enter": 13, "Tab": 9, "Escape": 27, "Backspace": 8, "ArrowDown": 40, "ArrowUp": 38, "Space": 32}


async def _press_key(conn: cdp.Connection, name: str) -> None:
    code = _KEYS[name]
    key = " " if name == "Space" else name
    down: dict[str, Any] = {"type": "keyDown", "key": key, "code": name, "windowsVirtualKeyCode": code}
    if name == "Enter":
        down["text"] = "\r"
    await conn.call("Input.dispatchKeyEvent", **down)
    await conn.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=name, windowsVirtualKeyCode=code)


async def press(name: str) -> dict[str, Any]:
    if name not in _KEYS:
        raise BrowserError(f"Tombol yang bisa: {', '.join(_KEYS)}.")
    browser = current()
    async with cdp.connect(await _page(browser)) as conn:
        await _press_key(conn, name)
        await _wait_loaded(conn)
    return await view()


async def choose(index: int, option: str) -> dict[str, Any]:
    browser = current()
    target = await _target(browser, index)
    async with cdp.connect(target) as conn:
        picked = await conn.evaluate(f"""(() => {{
          const el = document.querySelector('[data-sq-i="{index}"]');
          if (!el || el.tagName !== 'SELECT') return 'not-select';
          const want = {json.dumps(option)}.toLowerCase();
          const opt = [...el.options].find(o => o.text.trim().toLowerCase() === want || o.value.toLowerCase() === want)
            || [...el.options].find(o => o.text.toLowerCase().includes(want));
          if (!opt) return 'no-option';
          el.value = opt.value;
          el.dispatchEvent(new Event('input', {{bubbles: true}}));
          el.dispatchEvent(new Event('change', {{bubbles: true}}));
          return opt.text;
        }})()""")
    if picked == "not-select":
        raise BrowserError(f"[{index}] bukan daftar pilihan. Untuk menu buatan situs, klik menunya lalu klik pilihannya.")
    if picked == "no-option":
        raise BrowserError(f"Pilihan '{option}' tidak ada di [{index}].")
    return await view()


async def scroll(direction: str = "down") -> dict[str, Any]:
    browser = current()
    amount = {"down": "0.8", "up": "-0.8", "top": "-1e6", "bottom": "1e6"}.get(direction, "0.8")
    async with cdp.connect(await _page(browser)) as conn:
        await conn.evaluate(f"window.scrollBy(0, window.innerHeight * {amount})")
        await asyncio.sleep(0.4)
    return await view()


async def back() -> dict[str, Any]:
    browser = current()
    async with cdp.connect(await _page(browser)) as conn:
        await conn.evaluate("history.back()")
        await _wait_loaded(conn)
    return await view()


async def upload(index: int, path: str) -> dict[str, Any]:
    """Put a file into the upload field [index] (or the button that opens the file dialog)."""
    file = Path(path).expanduser()
    if not file.is_file():
        raise BrowserError(f"File tidak ada: {path}. Cari dulu dengan browser_find_file.")
    browser = current()
    target = await _target(browser, index)
    async with cdp.connect(target) as conn:
        await conn.call("Page.enable")
        await conn.call("DOM.enable")
        spot = await _element_center(conn, index)
        _check_site(browser, spot["host"], "Mengunggah file")
        if spot["tag"] == "input" and spot["type"] == "file":
            handle = await conn.call("Runtime.evaluate", expression=f"document.querySelector('[data-sq-i=\"{index}\"]')")
            await conn.call("DOM.setFileInputFiles", files=[str(file)], objectId=handle["result"]["objectId"])
        else:
            await conn.call("Page.setInterceptFileChooserDialog", enabled=True)
            # Chrome opens a file dialog only for a real click (user activation), so the tab gets mouse events.
            if target.id == (await _page(browser)).id:
                for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                    await conn.call("Input.dispatchMouseEvent", type=kind, x=spot["x"], y=spot["y"], button="left", clickCount=1)
            else:
                await conn.evaluate(f"document.querySelector('[data-sq-i=\"{index}\"]').click()")
            chooser = await conn.wait_event("Page.fileChooserOpened", CHOOSER_SECONDS)
            if not chooser:
                raise BrowserError(f"[{index}] tidak membuka pemilih file. Cari elemen input:file atau tombol unggah lain di browser_view.")
            await conn.call("DOM.setFileInputFiles", files=[str(file)], backendNodeId=chooser["params"]["backendNodeId"])
        await asyncio.sleep(1.5)
    out = await view()
    out["uploaded"] = file.name
    out["check"] = f"Pastikan nama {file.name} terlihat di halaman sebelum menekan tombol kirim."
    return out


async def type_login(index: int, field_name: str, email_hint: str = "") -> dict[str, Any]:
    """Type the saved email or password for this page's site into [index]. The value never reaches the model."""
    browser = current()
    target = await _target(browser, index)
    async with cdp.connect(target) as conn:
        spot = await _element_center(conn, index)
    host = spot["host"]
    found = logins.find(host, email_hint)
    if not found:
        site = logins.site_of(host)
        link = login_link(site)
        return {"ok": False, "need_login": True, "site": site, "login_url": link,
                "say": f"Aku belum punya email dan password untuk {site}. Isi lewat formulir aman ini: {link} "
                       "(password tidak lewat chat), lalu balas 'lanjut'."}
    if len(found) > 1:
        return {"ok": False, "choose_account": [e for e in logins.entries() if e["id"] in found],
                "say": "Ada lebih dari satu akun untuk situs ini. Panggil lagi dengan email_hint."}
    entry_site, value = logins.secret(found[0], field_name)
    if not logins.allowed(entry_site, host):
        raise BrowserError(f"Login untuk {entry_site} tidak diketik di {host}.")
    browser.allowed.add(entry_site)
    async with cdp.connect(target) as conn:
        await _focus_and_clear(conn, index)
    await _insert(browser, value, enter=False)
    out = await view()
    out["typed"] = f"{field_name} untuk {entry_site} (tidak ditampilkan)"
    return out


def login_link(site: str) -> str:
    """The login form's address: full when the web app has a public one (so it opens from Telegram too).

    Only the owner's own address or the web server's tunnel count; both lead to the whole app behind its access
    PIN. The small page server Telegram falls back to does not serve this form.
    """
    from urllib.parse import quote

    from brain.config import credentials
    from brain.utils.tunnel import get_public_url

    path = f"/browser/login?site={quote(site)}"
    base = credentials.get("telegram_web_url").strip().rstrip("/") or (get_public_url() or "").rstrip("/")
    return f"{base}{path}" if base else path


async def screenshot() -> dict[str, Any]:
    """A picture of the page, shared in the chat (for the user, or when the text view is not enough)."""
    browser = current()
    async with cdp.connect(await _page(browser)) as conn:
        shot = await conn.call("Page.captureScreenshot", format="jpeg", quality=70)
    import base64

    workspace = session_workspace(browser.session)
    relative = f"browser/layar-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    target = workspace / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(base64.b64decode(shot["data"]))
    shared_files.add(workspace, relative)
    return {"file": relative, "markdown": shared_files.markdown(browser.session, relative, "Layar browser")}
