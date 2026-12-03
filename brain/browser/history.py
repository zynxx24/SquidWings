"""Find a site the way the address bar does: from the profile's history and bookmarks.

Chrome keeps ``History`` locked while it runs, so a copy is read and deleted at once. Nothing from the
history is stored; only the rows that match the task go back to the model.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from brain.utils import rust_core

from .profiles import Profile

MAX_ROWS = 20000            # most recent history rows read per profile
_CHROME_EPOCH = 11644473600  # seconds between 1601-01-01 (Chrome's clock) and 1970-01-01


def _url_words(url: str) -> str:
    return " ".join(w for w in re.split(r"[^A-Za-z0-9]+", re.sub(r"^https?://", "", url)) if w)


def _rows(profile: Profile) -> list[dict[str, Any]]:
    source = profile.path / "History"
    if not source.is_file():
        return []
    with tempfile.TemporaryDirectory(prefix="sq-history-") as scratch:
        copy = Path(scratch) / "History"
        try:
            shutil.copy2(source, copy)
        except OSError:
            return []
        with contextlib.closing(sqlite3.connect(f"file:{copy}?mode=ro", uri=True)) as db:
            try:
                rows = db.execute("SELECT url, title, visit_count, typed_count, last_visit_time FROM urls "
                                  "WHERE hidden = 0 ORDER BY last_visit_time DESC LIMIT ?", (MAX_ROWS,)).fetchall()
            except sqlite3.DatabaseError:
                return []
    out = []
    for url, title, visits, typed, last in rows:
        if not str(url).startswith(("http://", "https://")):
            continue
        out.append({"url": url, "title": title or "", "visits": int(visits or 0), "typed": int(typed or 0),
                    "last_visit": max(0.0, (last or 0) / 1e6 - _CHROME_EPOCH), "source": "history"})
    return out


def _bookmarks(profile: Profile) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((profile.path / "Bookmarks").read_text(encoding="utf-8"))
        stack = list((data.get("roots") or {}).values())
        while stack:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            if node.get("type") == "url" and str(node.get("url", "")).startswith(("http://", "https://")):
                out.append({"url": node["url"], "title": node.get("name") or "", "visits": 0, "typed": 0,
                            "last_visit": 0.0, "source": "bookmark"})
            stack.extend(node.get("children") or [])
    return out


def search(query: str, profiles: list[Profile], limit: int = 8) -> list[dict[str, Any]]:
    """Pages from history and bookmarks that fit ``query``, best first, with the profile they came from."""
    entries: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        for row in _bookmarks(profile) + _rows(profile):
            key = f"{profile.dir}|{row['url']}"
            if key in entries:
                entries[key]["source"] = "bookmark"   # a bookmarked page that is also in history
                continue
            entries[key] = {**row, "profile": profile.dir, "account": profile.email}
    if not entries:
        return []
    index = rust_core.core().Index({key: [(row["title"], 3.0), (_url_words(row["url"]), 2.0)] for key, row in entries.items()})
    now = time.time()
    ranked = []
    for key, score in index.rank(query, limit=200):
        row = entries[key]
        days = (now - row["last_visit"]) / 86400 if row["last_visit"] else 365.0
        bonus = 0.4 * math.log1p(row["visits"]) + 0.6 * math.log1p(row["typed"]) + 1.0 / (1 + days / 14)
        bonus += 0.8 if row["source"] == "bookmark" else 0.0
        ranked.append((score + bonus, row))
    ranked.sort(key=lambda item: -item[0])
    seen: set[str] = set()
    out = []
    for score, row in ranked:
        if row["url"] in seen:
            continue
        seen.add(row["url"])
        out.append({"url": row["url"], "title": row["title"][:160], "profile": row["profile"], "account": row["account"],
                    "source": row["source"], "visits": row["visits"],
                    "last_visit": time.strftime("%Y-%m-%d", time.localtime(row["last_visit"])) if row["last_visit"] else "",
                    "score": round(score, 2)})
        if len(out) >= limit:
            break
    return out
