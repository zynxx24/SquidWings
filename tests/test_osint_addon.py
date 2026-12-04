"""The OSINT add-on (addons/osint) end to end: the Rust engine against a local HTTP server that plays the
profile sites, Ahmia and GitHub. Nothing leaves the loopback. Skipped where Rust is not installed and the
engine was never built."""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from addons.osint import service

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not service.BINARY.exists(), reason="Rust is not installed here"
)

NEW = "2" * 40
HOME = ('<form id="searchForm" action="/search/" method="get"><input id="id_q" type="search" name="q">'
        '<input type="hidden" name="a1b2c3" value="d4e5f6"><input type="submit" value="Search"></form>')
RESULTS = ('<li class="result"><h4><a href="/search/redirect?search_term=x&amp;redirect_url=http://'
           'tokokopiabcdefgh.onion/">Toko &amp; Kopi</a></h4><p>Cuplikan <b>kopi</b>.</p>'
           '<cite>tokokopiabcdefgh.onion</cite><span class="lastSeen" data-timestamp="Dec. 1, 2026">4 days</span></li>')


def _pkt(text: str) -> str:
    return f"{len(text.encode()) + 4:04x}{text}"


class _Handler(BaseHTTPRequestHandler):
    upstream_db = b""

    def log_message(self, *args: Any) -> None:  # quiet
        pass

    def _send(self, status: int, body: str | bytes, kind: str = "text/html") -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        name = url.path.rsplit("/", 1)[-1]
        if url.path.startswith("/u/"):
            self._send(200, f"profil {name}") if name == "budi" else self._send(404, "tidak ada")
        elif url.path.startswith("/msg/"):
            self._send(200, '{"login":"Budi"}' if name == "budi" else "Not Found")
        elif url.path.startswith("/blocked/"):
            self._send(403, "forbidden")
        elif url.path.startswith("/wall/"):
            self._send(200, "<title>Just a moment...</title>")
        elif url.path == "/ahmia/":
            self._send(200, HOME)
        elif url.path == "/ahmia/search/":
            ok = query.get("a1b2c3") == ["d4e5f6"] and query.get("q") == ["kopi bali"]
            self._send(200, f"<ol>{RESULTS}</ol>") if ok else self._send(403, "token salah")
        elif url.path == "/git/soxoj/maigret.git/info/refs":
            advert = (_pkt("# service=git-upload-pack\n") + "0000"
                      + _pkt(f"{NEW} HEAD\0multi_ack symref=HEAD:refs/heads/main\n")
                      + _pkt(f"{NEW} refs/heads/main\n") + "0000")
            self._send(200, advert, "application/x-git-upload-pack-advertisement")
        elif url.path == f"/raw/soxoj/maigret/{NEW}/maigret/resources/data.json":
            self._send(200, self.upstream_db, "application/json")
        else:
            self._send(404, "?")


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module", autouse=True)
def built() -> None:
    if service.stale():
        service.build()


def _sites(base: str, extra: int = 0) -> dict[str, Any]:
    sites: dict[str, Any] = {
        "Lokal": {"url": f"{base}/u/{{username}}", "urlMain": base, "checkType": "status_code", "alexaRank": 1,
                  "tags": ["id"]},
        "Pesan": {"url": f"{base}/msg/{{username}}", "urlMain": base, "checkType": "message", "alexaRank": 2,
                  "presenseStrs": ['"login":"{username}"'], "absenceStrs": ["Not Found"]},
        "Blokir": {"url": f"{base}/blocked/{{username}}", "checkType": "status_code", "alexaRank": 3},
        "Tembok": {"url": f"{base}/wall/{{username}}", "checkType": "status_code", "alexaRank": 4},
        "Ketat": {"url": f"{base}/u/{{username}}", "checkType": "status_code", "alexaRank": 5,
                  "regexCheck": "^[a-z]{6,}$"},
        "Mati": {"url": f"{base}/u/{{username}}", "checkType": "status_code", "alexaRank": 6, "disabled": True},
    }
    for i in range(extra):
        sites[f"Situs{i}"] = {"url": f"{base}/u/{{username}}", "checkType": "status_code"}
    return {"engines": {}, "sites": sites}


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: str) -> Path:
    bundled = tmp_path / "bundled.json.gz"
    bundled.write_bytes(gzip.compress(json.dumps(_sites(server)).encode()))
    monkeypatch.setattr(service, "DATABASE", bundled)
    monkeypatch.setenv("SQUIDWINGS_OSINT_DIR", str(tmp_path / "data"))
    return tmp_path


def test_username_search_reports_found_missing_and_unknown_honestly(isolated: Path) -> None:
    from addons.osint.tools import osint_tools

    answer = asyncio.run(osint_tools.username_search("@budi", top=50))
    assert answer["ok"] is True
    assert [f["site"] for f in answer["found"]] == ["Lokal", "Pesan"], "the {username} marker matches without case"
    assert answer["could_not_check"] == {"Access denied": ["Blokir"], "Bot protection": ["Tembok"]}
    assert answer["sites_checked"] == 5, "a disabled site is not checked"
    assert answer["skipped_count"] == 1, "Ketat wants 6+ letters (regexCheck)"

    nobody = asyncio.run(osint_tools.username_search("siti", top=50, tags="id"))
    assert (nobody["found"], nobody["not_found_count"], nobody["sites_checked"]) == ([], 1, 1)


def test_bad_input_comes_back_as_a_message(isolated: Path) -> None:
    from addons.osint.tools import osint_tools

    assert asyncio.run(osint_tools.username_search("  "))["error"] == "username kosong"
    assert "tidak ada situs dengan tag" in asyncio.run(osint_tools.username_search("budi", tags="zz"))["error"]
    # A name that starts with dashes is a name, not a flag.
    assert asyncio.run(osint_tools.username_search("--top"))["ok"] is True


def test_ahmia_search_sends_the_form_token_and_keeps_only_onion_links(server: str) -> None:
    answer = service.ahmia("kopi bali", 5, base=f"{server}/ahmia/")
    assert answer["total"] == 1
    assert answer["results"][0] == {
        "title": "Toko & Kopi", "url": "http://tokokopiabcdefgh.onion/", "snippet": "Cuplikan kopi .",
        "site": "tokokopiabcdefgh.onion", "last_seen": "Dec. 1, 2026", "last_seen_ago": "4 days",
    }
    with pytest.raises(service.OsintError, match="kode 403"):
        service.ahmia("kata lain", 5, base=f"{server}/ahmia/")


def test_darkweb_results_are_marked_as_outside_text() -> None:
    from brain.security import taint

    assert "darkweb_search" in taint.UNTRUSTED_TOOLS


def test_the_site_database_follows_upstream_and_keeps_a_history(isolated: Path, server: str,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    _Handler.upstream_db = json.dumps(_sites(server, extra=1100)).encode()
    upstream = {"git": f"{server}/git", "raw": f"{server}/raw"}
    monkeypatch.setenv("SKILL_SOURCES_AUTO_APPROVE", "0")
    held = service.update(force=True, upstream=upstream)
    assert held["action"] == "pending" and held["pending"] == NEW
    assert service.status()["source"] == "bundled", "a held update is not used"
    assert service.approve_command()[0].startswith("database situs diperbarui: 8bc467279abd -> 222222222222")
    state = service.status()
    assert (state["source"], state["commit"], state["sites"]) == ("update", NEW, 1106)
    assert state["history"][-1]["added_count"] == 1100
    assert service.update()["action"] == "not_due"
    lines = service.history_command()
    assert lines[0].startswith(f"dipakai: commit {NEW[:12]} (update), 1106 situs")

    # A broken upstream is refused and the database in use stays.
    _Handler.upstream_db = b"<html>rate limited</html>"
    (isolated / "data" / "state.json").write_text(json.dumps({**json.loads(
        (isolated / "data" / "state.json").read_text()), "commit": "1" * 40}))
    with pytest.raises(service.OsintError, match="bukan JSON"):
        service.update(force=True, upstream=upstream)
    assert service.status()["sites"] == 1106


def test_addon_commands_run_only_when_the_addon_is_on(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from addons import manager
    from brain.config import edition

    assert set(manager.commands("osint")) == {"update", "approve", "history"}
    monkeypatch.setenv("ADDON_OSINT", "0")
    edition.clear_cache()
    ok, lines = manager.run_command("osint", "history")
    assert not ok and "belum aktif" in lines[0]
    monkeypatch.setenv("ADDON_OSINT", "1")
    edition.clear_cache()
    try:
        ok, lines = manager.run_command("osint", "history")
        assert ok and lines[0].startswith("dipakai: commit 8bc467279abd (bundled), 6 situs")
        assert manager.run_command("osint", "hapus") == (False, [
            "add-on 'osint' tidak punya perintah 'hapus' (yang ada: approve, history, update)"])
    finally:
        edition.clear_cache()
