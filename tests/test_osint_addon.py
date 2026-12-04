"""The OSINT add-on (addons/osint) end to end, through the harness's native add-on path (addons/native.py):
the Rust program against a local HTTP server that plays the profile sites, Ahmia and GitHub. Nothing leaves
the loopback. Skipped where Rust is not installed and the program was never built."""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from addons import native

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not native.binary("osint").exists(), reason="Rust is not installed here"
)

NEW = "2" * 40
HOME = ('<form id="searchForm" action="/search/" method="get"><input id="id_q" type="search" name="q">'
        '<input type="hidden" name="a1b2c3" value="d4e5f6"><input type="submit" value="Search"></form>')
RESULTS = ('<li class="result"><h4><a href="/search/redirect?search_term=x&amp;redirect_url=http://'
           'tokokopiabcdefgh.onion/">Toko &amp; Kopi</a></h4><p>Cuplikan <b>kopi</b>.</p>'
           '<cite>tokokopiabcdefgh.onion</cite><span class="lastSeen" data-timestamp="Dec. 1, 2026">4 days</span></li>')
# Longer than the 2 s a search may take, shorter than the background run's time.
SLOW_S = 2.5


def _pkt(text: str) -> str:
    return f"{len(text.encode()) + 4:04x}{text}"


class _Handler(BaseHTTPRequestHandler):
    upstream_db = b""
    asked: list[str] = []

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
        self.asked.append(url.path)
        if url.path.startswith("/u/"):
            self._send(200, f"profil {name}") if name == "budi" else self._send(404, "tidak ada")
        elif url.path.startswith("/msg/"):
            self._send(200, '{"login":"Budi"}' if name == "budi" else "Not Found")
        elif url.path.startswith("/blocked/"):
            self._send(403, "forbidden")
        elif url.path.startswith("/wall/"):
            self._send(200, "<title>Just a moment...</title>")
        elif url.path.startswith("/slow/"):
            time.sleep(SLOW_S)
            self._send(200, f"profil lambat {name}")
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
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module", autouse=True)
def built() -> None:
    if native.stale("osint"):
        native.build("osint")


def _sites(base: str, extra: int = 0, slow: bool = False) -> dict[str, Any]:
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
    if slow:
        sites["Lambat"] = {"url": f"{base}/slow/{{username}}", "checkType": "status_code", "alexaRank": 7}
    for i in range(extra):
        sites[f"Situs{i}"] = {"url": f"{base}/u/{{username}}", "checkType": "status_code"}
    return {"engines": {}, "sites": sites}


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: str) -> Iterator[Path]:
    """A site database of local sites, a fresh data folder, and the add-on switched on."""
    from brain.config import edition

    bundled = tmp_path / "bundled.json.gz"
    bundled.write_bytes(gzip.compress(json.dumps(_sites(server, slow=True)).encode()))
    monkeypatch.setenv("SQUIDWINGS_OSINT_DB", str(bundled))
    monkeypatch.setenv("SQUIDWINGS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADDON_OSINT", "1")
    edition.clear_cache()
    yield tmp_path
    edition.clear_cache()


def _tool(name: str, **arguments: Any) -> dict[str, Any]:
    """Call the tool the way the agent does: through the toolbox catalog."""
    from tools.toolbox.catalog import CATALOG

    native.register_tools()
    return asyncio.run(CATALOG[name].func(**arguments))


def test_the_osint_addon_has_no_python() -> None:
    folder = Path(native.__file__).parent / "osint"
    assert not list(folder.rglob("*.py")), "the add-on is the Rust program and its data"
    assert native.spec("osint") == {"crate": "addons/osint/rust", "binary": "addons/osint/bin/osint"}


def test_username_search_answers_within_two_seconds_and_finishes_the_rest_later(isolated: Path) -> None:
    started = time.monotonic()
    answer = _tool("username_search", username="@budi", top=50)
    took = time.monotonic() - started
    assert took < 2.0, f"the tool took {took:.2f} s"
    assert answer["ok"] is True
    assert [f["site"] for f in answer["found"]] == ["Lokal", "Pesan"], "the {username} marker matches without case"
    assert answer["could_not_check"] == {"Access denied": ["Blokir"], "Bot protection": ["Tembok"],
                                         "Timeout": ["Lambat"]}
    assert answer["sites_checked"] == 6, "a disabled site is not checked"
    assert answer["skipped_count"] == 1, "Ketat wants 6+ letters (regexCheck)"
    assert answer["pending_count"] == 1 and "lagi" in answer["pending_note"]

    # The slow site finishes in the background; the next ask answers from the kept answers at once.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        time.sleep(0.5)
        again = _tool("username_search", username="budi", top=50)
        if "pending_count" not in again:
            break
    assert [f["site"] for f in again["found"]] == ["Lokal", "Pesan", "Lambat"]
    assert again["from_cache_count"] >= 3

    nobody = _tool("username_search", username="siti", top=50, tags="id")
    assert (nobody["found"], nobody["not_found_count"], nobody["sites_checked"]) == ([], 1, 1)


def test_bad_input_comes_back_as_a_message(isolated: Path) -> None:
    assert _tool("username_search", username="  ")["error"] == "username kosong"
    assert "tidak ada situs dengan tag" in _tool("username_search", username="budi", tags="zz")["error"]
    assert "angka bulat" in _tool("username_search", username="budi", top="banyak")["error"]
    # A name that starts with dashes is a name, not a flag.
    assert _tool("username_search", username="--top", tags="id")["ok"] is True


def test_ahmia_search_sends_the_form_token_keeps_only_onion_links_and_remembers(isolated: Path, server: str) -> None:
    base = f"{server}/ahmia/"
    answer = native.run("osint", ["ahmia", "--limit", "5", "--base", base, "--", "kopi bali"])
    assert answer["total"] == 1
    assert answer["results"][0] == {
        "title": "Toko & Kopi", "url": "http://tokokopiabcdefgh.onion/", "snippet": "Cuplikan kopi .",
        "site": "tokokopiabcdefgh.onion", "last_seen": "Dec. 1, 2026", "last_seen_ago": "4 days",
    }
    _Handler.asked.clear()
    again = native.run("osint", ["ahmia", "--limit", "5", "--base", base, "--", "Kopi  Bali"])
    assert again["total"] == 1 and "cached_at" in again and _Handler.asked == [], "the same search, no trip"
    refused = native.run("osint", ["ahmia", "--limit", "5", "--base", base, "--", "kata lain"])
    assert "kode 403" in refused["error"]


def test_darkweb_results_are_marked_as_outside_text() -> None:
    from brain.security import taint

    assert "darkweb_search" in taint.UNTRUSTED_TOOLS


def test_the_site_database_follows_upstream_and_keeps_a_history(isolated: Path, server: str,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    _Handler.upstream_db = json.dumps(_sites(server, extra=1100)).encode()
    upstream = ["--git", f"{server}/git", "--raw", f"{server}/raw"]
    monkeypatch.setenv("SKILL_SOURCES_AUTO_APPROVE", "0")
    held = native.run("osint", ["update", "--force", "1", *upstream])
    assert held["action"] == "pending" and held["pending"] == NEW
    assert native.run("osint", ["status"])["source"] == "bundled", "a held update is not used"
    ok, lines = native.run_command("osint", "approve")
    assert ok and lines[0].startswith("database situs diperbarui: 8bc467279abd -> 222222222222")
    state = native.run("osint", ["status"])
    assert (state["source"], state["commit"], state["sites"]) == ("update", NEW, 1106)
    assert state["history"][-1]["added_count"] == 1100
    assert native.run("osint", ["tick"])["action"] == "not_due"
    ok, lines = native.run_command("osint", "history")
    assert ok and lines[0].startswith(f"dipakai: commit {NEW[:12]} (update), 1106 situs")

    # A broken upstream is refused and the database in use stays.
    _Handler.upstream_db = b"<html>rate limited</html>"
    data = native.data_dir("osint") / "state.json"
    data.write_text(json.dumps({**json.loads(data.read_text()), "commit": "1" * 40}))
    broken = native.run("osint", ["update", "--force", "1", *upstream])
    assert "bukan JSON" in broken["error"]
    assert native.run("osint", ["status"])["sites"] == 1106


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
    ok, lines = manager.run_command("osint", "history")
    assert ok and lines[0].startswith("dipakai: commit 8bc467279abd (bundled), 7 situs")
    assert manager.run_command("osint", "hapus") == (False, [
        "add-on 'osint' tidak punya perintah 'hapus' (yang ada: approve, history, update)"])
