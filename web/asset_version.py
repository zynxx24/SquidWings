"""Fingerprinted static URLs: ``/static/js/app.js`` in a page becomes ``/static/js/app.js?v=3f9a1c07d2``.

A URL with a fingerprint names one exact version of the file, so the browser may keep it for a year
without asking again (``brain/security/web_access.py`` and the Go gateway send the long cache header
for ``?v=``). Editing the file changes its size or modification time, so the next page load names a new
URL and the browser fetches the new file. Over the phone tunnel this saves one round trip per file on
every page load, where before each file was asked about again and answered with a 304.

Only double-quoted ``src="/static/..."`` and ``href="/static/..."`` in pages this server sends are
rewritten. A URL with its own query or fragment, or one that names no file, is left as it is.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

_REF = re.compile(r'(\b(?:src|href)=")(/static/[^"?#]+)(")')


def fingerprint(path: Path) -> str | None:
    """Ten hex characters from the file's size and modification time, or None when it is not a file."""
    try:
        info = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return hashlib.blake2b(f"{info.st_mtime_ns}:{info.st_size}".encode(), digest_size=5).hexdigest()


class AssetVersions:
    """Maps /static URL prefixes to folders, the way the server's static mounts do, and stamps pages."""

    def __init__(self) -> None:
        self._roots: list[tuple[str, Path]] = []

    def use_mounts(self, routes: Iterable[Any]) -> None:
        """Take the folders from the app's static mounts, so this map never drifts from what is served."""
        roots = []
        for route in routes:
            directory = getattr(getattr(route, "app", None), "directory", None)
            path = getattr(route, "path", "")
            if directory and path.startswith("/static"):
                roots.append((path.rstrip("/") + "/", Path(directory).resolve()))
        # Starlette serves from the first matching mount, and the specific ones are mounted first.
        self._roots = roots

    def file_for(self, url: str) -> Path | None:
        """The file a /static URL is served from, or None when no mount holds it."""
        for prefix, root in self._roots:
            if url.startswith(prefix):
                target = (root / url[len(prefix):]).resolve()
                return target if root in target.parents else None
        return None

    def stamp(self, html: str) -> str:
        """Append ?v=<fingerprint> to every static file URL in the page that names a real file."""
        def swap(match: re.Match[str]) -> str:
            target = self.file_for(match.group(2))
            stamp = fingerprint(target) if target else None
            return f"{match.group(1)}{match.group(2)}?v={stamp}{match.group(3)}" if stamp else match.group(0)

        return _REF.sub(swap, html)
