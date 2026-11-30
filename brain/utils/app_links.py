"""An HTML file the agent made, opened as an app: in the web chat, in Telegram (a Mini App), or from the terminal.

``publish(html)`` freezes a copy of the page and the files beside it (CSS, JS, images) under a random token, and
``/a/<token>/<file>`` serves that copy. The copy means a later edit or a deleted chat does not break a link that was
already sent, and only that folder is exposed, never the rest of the workspace.

Every response carries ``Content-Security-Policy: sandbox ...``: the page's scripts run, but in an origin of their
own, so they cannot read this server's cookies or call its API, even though the page comes from the same host.
The token is the only key (32 random bytes), which is why ``/a/`` needs no access PIN. Copies older than
``KEEP_DAYS`` are removed.
"""

from __future__ import annotations

import contextlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import time
from pathlib import Path

from brain.config import paths

KEEP_DAYS = 30
# What one app may hold. Big files are hard links (no extra disk), so this is about what a phone can load,
# not about disk space. It was 30 MB counted over the whole chat folder, which refused even a small page
# that happened to sit next to a video.
MAX_BYTES = 1024 * 1024 * 1024
MAX_FILES = 2000
LINK_FROM_BYTES = 1024 * 1024          # files this size and up are hard-linked instead of copied
UNREFERENCED_MAX_BYTES = 25 * 1024 * 1024
# Files the page does not name are copied only when they are web assets a script might load by itself.
WEB_ASSETS = frozenset({
    ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".json", ".map", ".wasm", ".txt", ".csv", ".xml", ".md",
    ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".wav", ".ogg", ".m4a", ".mp4", ".webm", ".m4v", ".glb", ".gltf", ".bin", ".hdr", ".vtt", ".srt",
})
_REF = re.compile(r"""(?:\b(?:src|href|poster|data-src|data)\s*=\s*["']([^"'#?]+)|url\(\s*["']?([^"')#?]+)|"""
                  r"""\bimport\s*(?:[^"']*?from\s*)?["']([^"']+)["']|\bsrcset\s*=\s*["']([^"']+))""", re.IGNORECASE)
_SKIP_DIRS = frozenset({"node_modules", ".git", ".agent_memory", ".vault", "__pycache__", "uploads", ".venv", "vendor"})
_SKIP_FILES = re.compile(r"(^\.env.*|.*\.(pem|key|p12|pfx|sqlite|db)$|^id_(rsa|ed25519|ecdsa)$)", re.IGNORECASE)
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
HEADERS = {
    # frame-ancestors 'self': only this server's own pages (the Studio's Video Editor preview) may frame an app.
    "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads; frame-ancestors 'self'",
    # The sandbox gives the page an origin of its own, so its own scripts, fonts and textures count as
    # cross-origin: the server-wide CORP same-origin would block them, and fonts, modules, WebGL textures
    # and fetch() need CORS. Only this app's files are served under its token, so nothing else opens up.
    "Cross-Origin-Resource-Policy": "cross-origin",
    "Access-Control-Allow-Origin": "*",
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
    "Cache-Control": "no-store",
}


def store() -> Path:
    return paths.data_dir() / "apps"


def is_app(path: Path | str) -> bool:
    return Path(path).suffix.lower() in {".html", ".htm"}


def _referenced(html: Path, root: Path) -> set[Path]:
    """Files the page names (src, href, url(), imports, srcset), and the files those CSS, JS and HTML files name."""
    found: set[Path] = set()
    queue = [html]
    while queue and len(found) < MAX_FILES:
        current = queue.pop()
        try:
            text = current.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _REF.finditer(text):
            raw = next(group for group in match.groups() if group)
            for item in raw.split(",") if match.group(4) else [raw]:
                ref = item.strip().split(" ")[0]
                if not ref or ref.startswith(("http:", "https:", "data:", "//", "mailto:", "javascript:", "#")):
                    continue
                target = (root / ref.lstrip("/") if ref.startswith("/") else current.parent / ref).resolve()
                if target in found or not target.is_relative_to(root) or not target.is_file():
                    continue
                found.add(target)
                if target.suffix.lower() in {".css", ".js", ".mjs", ".html", ".htm"}:
                    queue.append(target)
    return found


def _place(source: Path, destination: Path) -> None:
    """A big file becomes a hard link (no extra disk); a small one, or one on another disk, is copied."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.stat().st_size >= LINK_FROM_BYTES:
        try:
            os.link(source, destination)
            return
        except OSError:
            pass
    shutil.copy2(source, destination)


def publish(html: Path) -> str:
    """Freeze ``html`` and what it needs from its folder; returns the token. Raises ValueError when that is too big.

    Copied: every file the page names (and what those name), plus the web assets beside it up to 25 MB each,
    which a script may load without naming them in the markup. Videos, archives and documents the page does
    not use stay behind, so a page next to a big download is still shared.
    """
    html = html.resolve()
    if not html.is_file() or not is_app(html):
        raise ValueError(f"{html.name} is not an HTML file")
    prune()
    root = html.parent
    referenced = _referenced(html, root)
    token = secrets.token_urlsafe(32)
    target = store() / token
    target.mkdir(parents=True)
    copied, size = 0, 0
    try:
        for source in sorted(root.rglob("*")):
            relative = source.relative_to(root)
            if source.is_symlink() or not source.is_file() or _SKIP_FILES.match(source.name):
                continue
            if any(part in _SKIP_DIRS or part.startswith(".") for part in relative.parts[:-1]):
                continue
            bytes_ = source.stat().st_size
            wanted = source == html or source.resolve() in referenced or (
                source.suffix.lower() in WEB_ASSETS and bytes_ <= UNREFERENCED_MAX_BYTES)
            if not wanted:
                continue
            size += bytes_
            copied += 1
            if size > MAX_BYTES or copied > MAX_FILES:
                raise ValueError(f"{html.name} needs more than {MAX_BYTES // 2**20} MB or {MAX_FILES} files "
                                 "to open as an app")
            _place(source, target / "files" / relative)
        (target / "meta.json").write_text(json.dumps({"entry": html.name, "made_at": time.time(), "source": str(root)}),
                                          encoding="utf-8")
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return token


def source_of(token: str) -> str:
    """The folder app ``token`` was copied from ('' for an unknown token or one made before this was kept)."""
    if not _TOKEN.match(token or ""):
        return ""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        return str(json.loads((store() / token / "meta.json").read_text(encoding="utf-8")).get("source") or "")
    return ""


def copy_path(token: str, relative: str) -> Path | None:
    """Where ``relative`` lives in app ``token``'s copy (it may not exist yet), or None when it would escape it.

    For the Video Editor's live preview, which rewrites one file of its own copy. Write a new file and move
    it into place: a big file in the copy is a hard link to the chat's own file.
    """
    if entry(token) is None:
        return None
    root = (store() / token / "files").resolve()
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) and candidate != root else None


_SCRIPT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,60}\.js$")


def add_script(token: str, name: str, source: str) -> None:
    """Add a script to app ``token``'s frozen copy and load it at the end of its page (the Video Editor's player).

    Both files are written as new files and moved into place, so a page that was hard-linked to the
    original is replaced in the copy and never changed in the chat's folder.
    """
    page = resolve(token, "")
    if page is None or not _SCRIPT_NAME.match(name):
        raise ValueError("unknown app or bad script name")
    folder = page.parent
    html = page.read_text(encoding="utf-8", errors="replace")
    tag = f'<script src="{name}"></script>'
    cut = html.lower().rfind("</body>")
    html = html + tag if cut < 0 else html[:cut] + tag + html[cut:]
    for target, text in ((folder / name, source), (page, html)):
        fresh = target.with_name(f".{target.name}.{secrets.token_hex(4)}")
        fresh.write_text(text, encoding="utf-8")
        os.replace(fresh, target)


def publish_file(path: Path) -> str:
    """Freeze one file of any kind behind a token (a download link for a file too big for Telegram)."""
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"{path.name} is not a file")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path.name} is more than {MAX_BYTES // 2**20} MB")
    prune()
    token = secrets.token_urlsafe(32)
    target = store() / token
    target.mkdir(parents=True)
    try:
        _place(path, target / "files" / path.name)
        (target / "meta.json").write_text(json.dumps({"entry": path.name, "made_at": time.time()}), encoding="utf-8")
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return token


def entry(token: str) -> str | None:
    if not _TOKEN.match(token or ""):
        return None
    with contextlib.suppress(OSError, ValueError):
        return str(json.loads((store() / token / "meta.json").read_text(encoding="utf-8"))["entry"])
    return None


def path_for(token: str) -> str:
    """The link (path only) that opens the app."""
    return f"/a/{token}/{entry(token) or 'index.html'}"


def resolve(token: str, relative: str) -> Path | None:
    """The frozen file ``relative`` of app ``token``, or None (unknown token, a path that escapes, a missing file)."""
    if entry(token) is None:
        return None
    root = (store() / token / "files").resolve()
    candidate = (root / (relative or entry(token) or "")).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def content_type(path: Path) -> str:
    kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith("text/") or kind in {"application/javascript", "application/json"} else kind


def prune(now: float | None = None) -> int:
    now = time.time() if now is None else now
    removed = 0
    root = store()
    if not root.is_dir():
        return 0
    for folder in root.iterdir():
        made = 0.0
        with contextlib.suppress(OSError, ValueError, KeyError):
            made = float(json.loads((folder / "meta.json").read_text(encoding="utf-8"))["made_at"])
        if now - made > KEEP_DAYS * 86400:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


def response(token: str, relative: str = "") -> object:
    """The Starlette response for ``/a/<token>/<relative>``."""
    from starlette.responses import FileResponse, HTMLResponse

    path = resolve(token, relative)
    if path is None:
        return HTMLResponse("<!doctype html><meta charset=utf-8><p>Aplikasi ini tidak ada atau sudah kedaluwarsa.</p>",
                            status_code=404, headers=HEADERS)
    if is_app(path):
        return FileResponse(path, media_type=content_type(path), headers=HEADERS)
    # Anything else downloads under its own name, also from a download link (publish_file).
    return FileResponse(path, media_type=content_type(path), headers=HEADERS, filename=path.name,
                        content_disposition_type="attachment" if path.name == entry(token) else "inline")
