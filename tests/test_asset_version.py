"""Fingerprinted static URLs: pages name /static files with ?v=, and those answers are kept by the browser."""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from brain.security.web_access import WebSecurityMiddleware
from web.asset_version import AssetVersions, fingerprint

IMMUTABLE = "private, max-age=31536000, immutable"


def versions(root: Path, addon: Path | None = None) -> AssetVersions:
    mounts = [SimpleNamespace(path="/static/game", app=SimpleNamespace(directory=str(addon)))] if addon else []
    mounts.append(SimpleNamespace(path="/static", app=SimpleNamespace(directory=str(root))))
    assets = AssetVersions()
    assets.use_mounts([SimpleNamespace(path="/api/x", app=None), *mounts])
    return assets


def test_stamp_adds_a_fingerprint_to_real_files_only(tmp_path: Path) -> None:
    (tmp_path / "js").mkdir()
    (tmp_path / "js" / "app.js").write_text("let a = 1;")
    (tmp_path / "app.css").write_text("body{}")
    html = ('<script src="/static/js/app.js"></script><link rel="stylesheet" href="/static/app.css">'
            '<script src="/static/js/gone.js"></script><script src="/static/js/app.js?x=1"></script>'
            "<script src='/static/js/app.js'></script><img src=\"/api/session/x/file\">")
    out = versions(tmp_path).stamp(html)
    stamp = fingerprint(tmp_path / "js" / "app.js")
    assert stamp and re.fullmatch(r"[0-9a-f]{10}", stamp)
    assert f'src="/static/js/app.js?v={stamp}"' in out
    assert re.search(r'href="/static/app\.css\?v=[0-9a-f]{10}"', out)
    assert 'src="/static/js/gone.js"' in out, "a missing file keeps its plain URL"
    assert 'src="/static/js/app.js?x=1"' in out, "a URL with its own query is left alone"
    assert "src='/static/js/app.js'" in out and 'src="/api/session/x/file"' in out


def test_an_edit_changes_the_fingerprint(tmp_path: Path) -> None:
    target = tmp_path / "a.js"
    target.write_text("1")
    before = fingerprint(target)
    target.write_text("12")
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert fingerprint(target) != before
    assert fingerprint(tmp_path / "missing.js") is None and fingerprint(tmp_path) is None


def test_urls_follow_the_mount_that_serves_them_and_never_leave_it(tmp_path: Path) -> None:
    root, addon = tmp_path / "core", tmp_path / "game"
    root.mkdir()
    addon.mkdir()
    (addon / "game.js").write_text("x")
    (tmp_path / "secret.py").write_text("x")
    assets = versions(root, addon)
    assert assets.file_for("/static/game/game.js") == (addon / "game.js").resolve()
    assert assets.file_for("/static/../secret.py") is None
    assert assets.file_for("/static/game/../../secret.py") is None
    assert assets.stamp('<script src="/static/../secret.py"></script>') == '<script src="/static/../secret.py"></script>'


def test_fingerprinted_static_is_kept_and_the_rest_is_asked_again(tmp_path: Path) -> None:
    (tmp_path / "lab.js").write_text("let x = 1;")
    app = FastAPI()
    app.add_middleware(WebSecurityMiddleware, allowed_hosts=("testserver",), max_users=1000, requests_per_minute=10_000)
    app.mount("/static", StaticFiles(directory=str(tmp_path)))
    client = TestClient(app)
    assert client.get("/static/lab.js?v=3f9a1c07d2").headers.get_list("cache-control") == [IMMUTABLE]
    assert client.get("/static/lab.js").headers.get_list("cache-control") == ["no-cache"]
    assert client.get("/static/lab.js?v=../x").headers.get_list("cache-control") == ["no-cache"]
    missing = client.get("/static/nope.js?v=3f9a1c07d2")
    assert missing.status_code == 404 and missing.headers.get_list("cache-control") == ["no-cache"], \
        "a 404 must not be kept for a year"


def test_the_chat_page_names_its_files_with_fingerprints() -> None:
    from web import server

    client = TestClient(server.app)
    page = client.get("/").text
    urls = re.findall(r'(?:src|href)="(/static/[^"]+)"', page)
    assert urls and all(re.search(r"\?v=[0-9a-f]{10}$", url) for url in urls), [u for u in urls if "?v=" not in u]
    app_js = next(url for url in urls if url.startswith("/static/js/app.js?"))
    assert client.get(app_js).headers["cache-control"] == IMMUTABLE
    lazy = re.search(r'<template id="lazy-assets">(.*?)</template>', page, re.S)
    assert lazy and "/static/js/team.js?v=" in lazy.group(1), "code loaded later is fingerprinted too"
    head = page[: page.index('<template id="lazy-assets">')]
    assert "/static/js/team.js" not in head and "katex.min.js" not in head, "Tim agent and KaTeX load on first use"
