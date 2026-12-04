"""Digital assistant: Chrome profiles, history, file search, encrypted logins, the human check, and one real run in
headless Chrome on local pages (log in from the vault, upload, submit, refuse another site, stop at a CAPTCHA)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from brain.browser import files, history, logins, profiles, session

CHROME = profiles.chrome_binary()
needs_chrome = pytest.mark.skipif(CHROME is None, reason="needs Chrome or Chromium")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake Chrome user-data folder with two profiles, and SquidWings' data in a temp folder."""
    chrome = tmp_path / "chrome"
    for folder in ("Default", "Profile 12"):
        (chrome / folder).mkdir(parents=True)
    (chrome / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Pribadi", "user_name": "wira@gmail.com"},
        "Profile 12": {"name": "smk.belajar.id", "user_name": "wira@smk.belajar.id"},
        "Profile 99": {"name": "hilang", "user_name": "x@y.z"}}}}), encoding="utf-8")
    monkeypatch.setenv("SQ_CHROME_USER_DATA", str(chrome))
    monkeypatch.setenv("SQUIDWINGS_HOME", str(tmp_path / "sqdata"))
    monkeypatch.setenv("SQ_BROWSER_HEADLESS", "1")
    return tmp_path


def _history(profile: Path, rows: list[tuple[str, str, int, int, float]]) -> None:
    db = sqlite3.connect(profile / "History")
    db.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, typed_count INTEGER, "
               "last_visit_time INTEGER, hidden INTEGER DEFAULT 0)")
    for url, title, visits, typed, when in rows:
        db.execute("INSERT INTO urls (url, title, visit_count, typed_count, last_visit_time) VALUES (?, ?, ?, ?, ?)",
                   (url, title, visits, typed, int((when + 11644473600) * 1e6)))
    db.commit()
    db.close()


def test_profiles_are_read_by_name_and_email(home: Path) -> None:
    found = profiles.profiles()
    assert [p.dir for p in found] == ["Default", "Profile 12"], "a profile without its folder is left out"
    assert [p.dir for p in profiles.resolve("akun sekolah belajar")] == ["Profile 12"]
    assert [p.dir for p in profiles.resolve("wira@gmail.com")] == ["Default"]
    assert profiles.resolve("tidak ada") == []
    assert profiles.agent_dir(found[1]).is_relative_to(home / "sqdata" / "browser" / "profiles")


def test_history_and_bookmarks_find_the_site(home: Path) -> None:
    school = home / "chrome" / "Profile 12"
    now = time.time()
    _history(school, [("https://classroom.google.com/c/ABC", "XII PPLG - Google Classroom", 40, 3, now - 3600),
                      ("https://classroom.google.com/c/OLD", "X TKJ - Google Classroom", 2, 0, now - 400 * 86400),
                      ("https://news.example.com/", "Berita", 90, 0, now)])
    (school / "Bookmarks").write_text(json.dumps({"roots": {"bookmark_bar": {"children": [
        {"type": "url", "name": "E-learning PKL", "url": "https://elearning.smk.sch.id/pkl"}]}}}), encoding="utf-8")
    found = history.search("classroom pplg", profiles.resolve("sekolah belajar"))
    assert found[0]["url"] == "https://classroom.google.com/c/ABC" and found[0]["account"] == "wira@smk.belajar.id"
    assert history.search("elearning pkl", profiles.profiles())[0]["source"] == "bookmark"
    assert history.search("classroom", [profiles.profiles()[0]]) == [], "only the account's own history"


def test_file_search_ranks_names_and_skips_hidden_and_secret_folders(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = home / "files"
    (root / "Dokumen").mkdir(parents=True)
    (root / ".rahasia").mkdir()
    (root / "node_modules").mkdir()
    (root / "Dokumen" / "laporan-pkl-final.pdf").write_bytes(b"%PDF")
    (root / "Dokumen" / "laporan-pkl-final.docx").write_bytes(b"doc")
    (root / ".rahasia" / "laporan-pkl.pdf").write_bytes(b"%PDF")
    (root / "node_modules" / "laporan-pkl.pdf").write_bytes(b"%PDF")
    monkeypatch.setenv("SQ_FILE_ROOTS", str(root))
    pdfs = files.search("laporan pkl", ".pdf")["files"]
    assert [f["name"] for f in pdfs] == ["laporan-pkl-final.pdf"]
    assert {f["name"] for f in files.search("laporan pkl")["files"]} == {"laporan-pkl-final.pdf", "laporan-pkl-final.docx"}
    assert files.search("", "")["files"] == []


def test_logins_are_encrypted_owner_only_and_typed_only_on_their_site(home: Path) -> None:
    saved = logins.save("https://classroom.google.com/u/0", "wira@smk.belajar.id", "Rahasia#2026")
    assert saved["site"] == "google.com" and "Rahasia" not in json.dumps(saved) and saved["email"].startswith("wi***@")
    raw = logins.store_path().read_text(encoding="utf-8")
    assert "Rahasia#2026" not in raw and "wira@smk.belajar.id" in raw, "the password is sealed, the email names the entry"
    if os.name == "posix":
        assert stat.S_IMODE(logins.store_path().stat().st_mode) == 0o600
        assert stat.S_IMODE(logins.key_path().stat().st_mode) == 0o600
    assert logins.find("accounts.google.com") == [saved["id"]], "a Google site logs in on Google's own page"
    assert logins.find("classroom.google.com") == [saved["id"]]
    assert logins.find("goog1e-login.com") == [], "a look-alike site gets nothing"
    assert logins.secret(saved["id"], "password") == ("google.com", "Rahasia#2026")
    assert logins.allowed("google.com", "accounts.google.com") and not logins.allowed("google.com", "evil.com")
    data = json.loads(raw)
    data["entries"][saved["id"]]["site"] = "evil.com"         # moving a sealed entry to another site breaks it
    logins.store_path().write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(logins.LoginError):
        logins.secret(saved["id"], "password")
    assert logins.delete(saved["id"]) and logins.entries() == []
    with pytest.raises(logins.LoginError):
        logins.save("google.com", "wira@x.id", "")


def test_the_browser_folder_is_a_secret_store(home: Path) -> None:
    from brain.config.paths import secret_stores, user_data_root

    assert user_data_root() / "browser" in secret_stores()


@pytest.mark.parametrize(("url", "title", "text", "frames", "kind"), [
    ("https://a.com", "Masuk", "", ["https://www.google.com/recaptcha/api2/anchor?k=x"], "captcha"),
    ("https://www.google.com/sorry", "Sorry", "Our systems have detected unusual traffic from your computer", [], "captcha"),
    ("https://accounts.google.com", "Masuk", "Browser atau aplikasi ini mungkin tidak aman.", [], "browser_blocked"),
    ("https://accounts.google.com", "Verifikasi", "Verifikasi bahwa ini adalah Anda", [], "verify_device"),
    ("https://a.com", "Just a moment...", "", [], "captcha"),
    ("https://a.com", "Error", "403 Forbidden", [], "blocked"),
])
def test_a_check_that_needs_a_human_is_recognised(url: str, title: str, text: str, frames: list[str], kind: str) -> None:
    found = session.detect(url, title, text, frames)
    assert found is not None and found["kind"] == kind


def test_an_ordinary_page_needs_no_human() -> None:
    assert session.detect("https://classroom.google.com", "Tugas", "Tugas Anda. Tambahkan atau buat. Serahkan", []) is None


# ── one real run in headless Chrome ─────────────────────────────────────────────
FORM = """<!doctype html><html><head><title>Kumpulkan tugas</title></head><body>
<h1>Kumpulkan tugas</h1>
<form id="f" onsubmit="event.preventDefault(); document.getElementById('hasil').textContent =
  'Diterima: ' + document.getElementById('berkas').files[0].name + ' oleh ' + document.getElementById('email').value
  + (document.getElementById('sandi').value === 'Rahasia#2026' ? ' (sandi benar)' : ' (sandi salah)');">
  <label for="email">Email</label><input id="email" type="email">
  <label for="sandi">Password</label><input id="sandi" type="password">
  <label for="catatan">Catatan</label><input id="catatan" type="text">
  <input id="berkas" type="file" accept=".pdf" style="display:none">
  <button type="submit">Serahkan</button>
</form>
<p id="hasil"></p>
<a href="http://localhost:{port}/lain.html">Situs lain</a>
</body></html>"""
OTHER = """<!doctype html><html><head><title>Lain</title></head><body><input id="q" type="text" aria-label="Kolom"></body></html>"""
CAPTCHA = """<!doctype html><html><head><title>Cek</title></head><body><p>Masuk</p>
<iframe src="/recaptcha/api2/anchor.html" title="reCAPTCHA"></iframe></body></html>"""


def _index(page: dict[str, Any], words: str) -> int:
    line = next(line for line in page["elements"] if words in line)
    return int(line.split("]")[0].strip("["))


@needs_chrome
def test_a_real_run_logs_in_uploads_submits_and_stops_for_a_human(home: Path, loopback_only: None) -> None:
    site = home / "site"
    (site / "recaptcha" / "api2").mkdir(parents=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
    port = server.server_address[1]
    (site / "tugas.html").write_text(FORM.replace("{port}", str(port)), encoding="utf-8")
    (site / "lain.html").write_text(OTHER, encoding="utf-8")
    (site / "cek.html").write_text(CAPTCHA, encoding="utf-8")
    (site / "recaptcha" / "api2" / "anchor.html").write_text("<p>robot?</p>", encoding="utf-8")
    report = home / "laporan-pkl.pdf"
    report.write_bytes(b"%PDF-1.4 test")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logins.save("127.0.0.1", "wira@smk.belajar.id", "Rahasia#2026")
    school = profiles.resolve("Profile 12")[0]

    async def run() -> dict[str, Any]:
        out: dict[str, Any] = {}
        page = await session.open_url(school, f"http://127.0.0.1:{port}/tugas.html")
        out["title"] = page["title"]
        page = await session.type_login(_index(page, '"Email"'), "email")
        page = await session.type_login(_index(page, '"Password"'), "password")
        out["typed"] = page["typed"]
        out["leak"] = "Rahasia" in json.dumps(page)
        page = await session.upload(_index(page, "input:file"), str(report))
        page = await session.click(_index(page, '"Serahkan"'))
        out["result"] = page["text"]
        page = await session.click(_index(page, '"Situs lain"'))
        try:
            await session.type_text(_index(page, '"Kolom"'), "isi")
            out["other_site"] = "typed"
        except session.BrowserError as exc:
            out["other_site"] = str(exc)
        page = await session.open_url(school, f"http://127.0.0.1:{port}/cek.html")
        out["needs_user"] = page.get("needs_user")
        return out

    try:
        out = asyncio.run(asyncio.wait_for(run(), 120))
    finally:
        session.close_all()
        server.shutdown()
    assert out["title"] == "Kumpulkan tugas"
    assert out["typed"].startswith("password untuk 127.0.0.1") and not out["leak"], "the password never reaches the model"
    assert "Diterima: laporan-pkl.pdf oleh wira@smk.belajar.id (sandi benar)" in out["result"]
    assert "hanya dilakukan di situs yang diminta" in out["other_site"], "a page cannot steer typing to another site"
    assert out["needs_user"]["kind"] == "captcha" and "lanjut" in out["needs_user"]["say"]


def test_the_login_form_api_masks_and_refuses_other_sites(home: Path) -> None:
    from fastapi.testclient import TestClient

    from web.server import app

    client = TestClient(app, client=("127.0.0.1", 50000))
    assert "bl-form" in client.get("/browser/login").text
    saved = client.post("/api/browser/logins", json={"site": "elearning.smk.sch.id", "email": "wira@smk.belajar.id",
                                                     "password": "Rahasia#2026"})
    assert saved.status_code == 200 and "Rahasia" not in saved.text
    listed = client.get("/api/browser/logins").json()["logins"]
    assert [e["site"] for e in listed] == ["smk.sch.id"] and "Rahasia" not in json.dumps(listed)
    foreign = client.post("/api/browser/logins", json={"site": "a.com", "email": "a@b.co", "password": "x"},
                          headers={"origin": "https://evil.example"})
    assert foreign.status_code == 403
    as_form = client.post("/api/browser/logins", content="site=a.com&email=a@b.co&password=x",
                          headers={"content-type": "application/x-www-form-urlencoded"})
    assert as_form.status_code == 415
    assert client.delete(f"/api/browser/logins/{listed[0]['id']}").status_code == 200


_FAKE_CHROME = r'''#!/usr/bin/env python3
import http.server, os, pathlib, socket, sys, time
folder = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir="))
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
sock.listen()
port = sock.getsockname()[1]
pathlib.Path(folder, "DevToolsActivePort").write_text(f"{port}\n/devtools/browser/x")
time.sleep(float(os.environ.get("FAKE_CHROME_DELAY", "0")))   # connections wait in the backlog, like a busy Chrome


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"[]"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.HTTPServer(("127.0.0.1", port), Handler, bind_and_activate=False)
server.socket = sock
server.serve_forever()
'''


def _fake_chrome(tmp_path: Path) -> str:
    script = tmp_path / "fake-chrome"
    script.write_text(_FAKE_CHROME.replace("#!/usr/bin/env python3", f"#!{os.sys.executable}"), encoding="utf-8")
    script.chmod(0o755)
    return str(script)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process handling")
def test_a_chrome_slow_to_answer_is_waited_for_not_given_up_on(home: Path, monkeypatch: pytest.MonkeyPatch,
                                                             loopback_only: None) -> None:
    """The first start of a new profile on a busy laptop: DevTools takes longer than one 5-second request."""
    monkeypatch.setattr(session, "chrome_binary", lambda: _fake_chrome(home))
    monkeypatch.setenv("FAKE_CHROME_DELAY", "2.5")
    profile = profiles.profiles()[0]
    browser = asyncio.run(session._start("s-slow", profile))
    try:
        assert asyncio.run(session._alive(browser.port, timeout=0.5)), "handed over only once DevTools answers"
        assert browser.process is not None and browser.process.poll() is None
    finally:
        session._stop(browser)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process handling")
def test_a_chrome_that_exits_at_once_fails_fast_with_a_reason(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "chrome_binary", lambda: "/bin/true")
    started = time.monotonic()
    with pytest.raises(session.BrowserError, match="langsung tertutup"):
        asyncio.run(session._start("s-exit", profiles.profiles()[0]))
    assert time.monotonic() - started < 5, "an exited Chrome is not waited for"


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="needs /proc")
def test_a_stuck_assistant_chrome_holding_the_profile_is_stopped(home: Path, monkeypatch: pytest.MonkeyPatch,
                                                                loopback_only: None) -> None:
    """A Chrome left from an earlier run holds the profile and never answers: it is stopped, the new one starts.
    A process that is not the assistant's (another --user-data-dir) is never touched."""
    import socket
    import subprocess
    import sys

    profile = profiles.profiles()[0]
    folder = profiles.agent_dir(profile)
    folder.mkdir(parents=True, exist_ok=True)
    stuck = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={folder}"],
                             start_new_session=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--user-data-dir=/somewhere/else"],
                             start_new_session=True)
    try:
        (folder / "SingletonLock").symlink_to(f"{socket.gethostname()}-{other.pid}")
        assert session._lock_holder(folder) is None, "the user's own Chrome is never a holder"
        (folder / "SingletonLock").unlink()
        (folder / "SingletonLock").symlink_to(f"{socket.gethostname()}-{stuck.pid}")
        assert session._lock_holder(folder) == stuck.pid
        monkeypatch.setattr(session, "chrome_binary", lambda: _fake_chrome(home))
        browser = asyncio.run(session._start("s-stuck", profile))
        try:
            assert stuck.wait(timeout=5) is not None, "the stuck Chrome was stopped"
            assert other.poll() is None, "another process was left alone"
            assert asyncio.run(session._alive(browser.port))
        finally:
            session._stop(browser)
    finally:
        for proc in (stuck, other):
            if proc.poll() is None:
                proc.kill()
                proc.wait()
