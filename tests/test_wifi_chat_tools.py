"""The chat agent's Wi-Fi tools (``wifid tool``, addons/wifi/rust/src/tool.rs, run through addons/native.py)
against a stand-in for the running daemon on a loopback port: reading, and changing the router only after the
user's own yes in their next message. Skipped where Rust is not installed and the program was never built."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from addons import native
from brain.config import edition
from brain.security import taint
from brain.utils.workspace_context import set_active_session

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not native.binary("wifi").exists(), reason="Rust is not installed here"
)

CHAT = "chat-wifi-tools"
KEY = "k" * 48
PHONE = "A4:5E:60:12:34:56"
SERVER = "10:20:30:40:50:60"
STATUS = {
    "t": 1, "router": {"model": "EG8145V5", "software": "V5R020", "uptime_s": 3600, "serial": "rahasia"},
    "host": "192.168.1.1", "internet": {"status": "Connected", "ip": "10.0.0.2"}, "optic": {"rx_dbm": -19.5},
    "speed": {"down_bps": 1_000_000, "up_bps": 200_000, "t": 1}, "today": {"down": 5, "up": 1, "date": "2026-12-06"},
    "ssids": [{"index": 1, "band": "2g", "ssid": "Rumah", "enabled": True, "visible": True, "clients": 1,
               "security": "WPA2", "channel": 6, "width": "20 MHz", "power": 100, "security_mode": "x"}],
    "counts": {"online": 2, "blocked": 0}, "health": [], "rebooting_until": None,
    "devices": [
        {"mac": PHONE, "name": "HP Adik", "hostname": "adik", "ip": "192.168.1.5", "online": True, "conn": "wifi",
         "band": "2g", "activity": "aktif", "signal": "baik", "rssi": -50, "blocked": False, "this_server": False,
         "vendor_class": "android"},
        {"mac": SERVER, "name": "Laptop", "ip": "192.168.1.9", "online": True, "conn": "wifi", "activity": "aktif",
         "blocked": False, "this_server": True},
        {"mac": "00:11:22:33:44:55", "name": "TV", "online": False, "conn": "wifi", "activity": "mati",
         "blocked": False, "this_server": False},
    ],
}


class Daemon:
    """What wifid answers on its loopback API, and every change it was sent."""

    def __init__(self) -> None:
        self.actions: list[dict[str, Any]] = []
        self.key = KEY


@pytest.fixture()
def daemon(loopback_only: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Daemon]:
    state = Daemon()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            pass

        def reply(self, code: int, body: Any) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def answer(self, method: str) -> None:
            if self.headers.get("X-Wifi-Key") != state.key:
                return self.reply(401, {"ok": False, "message": "kunci salah"})
            path = self.path.split("?", 1)[0]
            if (method, path) == ("GET", "/status"):
                return self.reply(200, STATUS)
            if (method, path) == ("GET", "/history"):
                return self.reply(200, {"usage": [{"date": f"d{i}", "down": i, "up": 0} for i in range(40)],
                                        "minutes": {}, "activity": {}})
            if (method, path) == ("GET", "/events"):
                return self.reply(200, {"events": [{"id": i, "kind": "new_device", "text": f"e{i}"} for i in range(30)],
                                        "last": 29})
            if (method, path) == ("POST", "/scan"):
                return self.reply(200, {"ok": True, "error": None, "networks": [{"ssid": "Tetangga", "channel": 1}],
                                        "channels": {"2g": {"best": 11}}})
            if (method, path) == ("POST", "/action"):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                state.actions.append(body)
                return self.reply(200, {"ok": True, "message": f"{body['kind']} selesai", "verified": True})
            return self.reply(404, {"ok": False, "message": "tidak ada"})

        def do_GET(self) -> None:  # noqa: N802 - the http.server name
            self.answer("GET")

        def do_POST(self) -> None:  # noqa: N802
            self.answer("POST")

    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    (tmp_path / "key").write_text(KEY, encoding="utf-8")
    (tmp_path / "config.json").write_text(json.dumps({"listen": f"127.0.0.1:{web.server_address[1]}"}), encoding="utf-8")
    monkeypatch.setenv("SQUIDWINGS_WIFI_DIR", str(tmp_path))
    monkeypatch.delenv("WIFI_LISTEN", raising=False)
    taint.forget(CHAT)
    set_active_session(CHAT)
    yield state
    web.shutdown()
    thread.join(10)
    taint.forget(CHAT)


@pytest.fixture(scope="module", autouse=True)
def wifi_on() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ADDON_WIFI", "1")
        edition.clear_cache()
        if native.stale("wifi"):
            native.build("wifi")
        native.register_tools()
        yield
    edition.clear_cache()


def tool(tool_name: str, /, **arguments: Any) -> dict[str, Any]:
    from tools.toolbox.catalog import CATALOG

    return asyncio.run(CATALOG[tool_name].func(**arguments))


def user_says(text: str, number: int) -> None:
    taint.new_turn(CHAT, text, number)


def test_the_status_shows_the_house_without_the_noise(daemon: Daemon) -> None:
    out = tool("wifi_status")
    assert out["ok"] is True, out
    assert [d["mac"] for d in out["devices"]] == [PHONE, SERVER], "only the online ones by default"
    assert "hostname" not in out["devices"][0] and "serial" not in out["router"]
    assert out["ssids"][0]["ssid"] == "Rumah" and "security_mode" not in out["ssids"][0]
    assert "wifi_action" in out["note"]
    assert len(tool("wifi_status", devices="semua")["devices"]) == 3


def test_history_and_scan_come_back_cut_to_the_newest(daemon: Daemon) -> None:
    history = tool("wifi_history")
    assert history["ok"] is True and [e["id"] for e in history["events"]] == list(range(10, 30))
    assert len(history["usage"]["usage"]) == 20 and history["usage"]["usage"][-1]["date"] == "d39"
    scan = tool("wifi_scan")
    assert scan["ok"] is True and scan["networks"][0]["ssid"] == "Tetangga" and scan["channels"]["2g"]["best"] == 11


def test_a_daemon_that_is_down_or_has_another_key_says_what_to_do(daemon: Daemon, tmp_path: Path) -> None:
    daemon.key = "x" * 48
    out = tool("wifi_status")
    assert out["ok"] is False and "systemctl --user restart squidwings-wifi" in out["error"]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (tmp_path / "config.json").write_text(json.dumps({"listen": f"127.0.0.1:{port}"}), encoding="utf-8")
    out = tool("wifi_status")
    assert out["ok"] is False and "belum jalan" in out["error"]
    (tmp_path / "config.json").write_text(json.dumps({"listen": "0.0.0.0:8766"}), encoding="utf-8")
    assert "komputer ini" in tool("wifi_status")["error"]


def test_blocking_a_device_waits_for_the_users_own_yes_and_runs_once(daemon: Daemon) -> None:
    user_says("blokir hp adik setengah jam", 1)
    first = tool("wifi_action", kind="block", mac=PHONE.lower().replace(":", "-"), minutes=30)
    assert first["ok"] is True and first["waiting_for_yes"] is True, first
    assert first["ask"].startswith(f"Blokir HP Adik ({PHONE}) selama 30 menit?") and "Jawab ya" in first["ask"]
    # the model cannot approve: calling again, or passing confirmed itself, still only asks
    assert tool("wifi_action", kind="block", mac=PHONE, minutes=30)["waiting_for_yes"] is True
    again = tool("wifi_action", kind="block", mac=PHONE, minutes=30, confirmed=True, approved=first["action"])
    assert again["waiting_for_yes"] is True and daemon.actions == []
    user_says("ya", 2)
    done = tool("wifi_action", kind="block", mac=PHONE, minutes=30)
    assert done == {"ok": True, "done": "block selesai", "verified": True}
    assert daemon.actions == [{"kind": "block", "mac": PHONE, "minutes": 30}]
    assert tool("wifi_action", kind="block", mac=PHONE, minutes=30)["waiting_for_yes"] is True, "one yes, one change"


def test_a_yes_covers_only_the_change_it_was_asked_about(daemon: Daemon) -> None:
    user_says("blokir hp adik", 1)
    assert tool("wifi_action", kind="block", mac=PHONE, minutes=30)["waiting_for_yes"] is True
    user_says("ya", 2)
    longer = tool("wifi_action", kind="block", mac=PHONE, minutes=600)
    assert longer.get("waiting_for_yes") is True and daemon.actions == [], longer


def test_the_server_itself_cannot_be_blocked_and_no_yes_is_asked_for(daemon: Daemon) -> None:
    out = tool("wifi_action", kind="block", mac=SERVER)
    assert out["ok"] is False and "menjalankan SquidWings" in out["error"] and "waiting_for_yes" not in out
    assert "sampai dibuka lagi" in tool("wifi_action", kind="block", mac=PHONE)["ask"]


def test_a_new_password_is_never_shown_but_is_sent_after_the_yes(daemon: Daemon) -> None:
    user_says("ganti password wifi 2,4 jadi rahasia-baru-123", 1)
    first = tool("wifi_action", kind="wifi", band="2g", password="rahasia-baru-123", ssid="Rumah Baru")
    assert first["waiting_for_yes"] is True
    assert "rahasia-baru-123" not in json.dumps(first) and "password diganti" in first["ask"]
    assert 'nama jadi "Rumah Baru"' in first["ask"] and "2,4 GHz" in first["ask"]
    user_says("iya", 2)
    tool("wifi_action", kind="wifi", band="2g", password="rahasia-baru-123", ssid="Rumah Baru")
    assert daemon.actions == [{"kind": "wifi", "band": "2g", "ssid": "Rumah Baru", "password": "rahasia-baru-123"}]


def test_a_restart_is_sent_with_the_daemons_own_check_only_after_the_yes(daemon: Daemon) -> None:
    user_says("restart router", 1)
    first = tool("wifi_action", kind="reboot")
    assert "2 sampai 3 menit" in first["ask"] and daemon.actions == []
    user_says("ya", 2)
    tool("wifi_action", kind="reboot")
    assert daemon.actions == [{"kind": "reboot", "confirm": "RESTART"}]


def test_safe_changes_run_straight_away(daemon: Daemon) -> None:
    assert tool("wifi_action", kind="unblock", mac=PHONE)["done"] == "unblock selesai"
    assert tool("wifi_action", kind="rename", mac=PHONE, name="HP Adek")["ok"] is True
    assert tool("wifi_action", kind="refresh")["ok"] is True
    assert [a["kind"] for a in daemon.actions] == ["unblock", "rename", "refresh"]
    assert daemon.actions[1] == {"kind": "rename", "mac": PHONE, "name": "HP Adek"}


def test_wrong_input_is_refused_before_anything_is_asked(daemon: Daemon) -> None:
    cases = [
        ({"kind": "block", "mac": "bukan-mac"}, "alamat MAC"),
        ({"kind": "block", "mac": "AA:BB:CC:DD:EE:FF"}, "tidak dikenal router"),
        ({"kind": "wifi", "band": "2g"}, "Tidak ada yang diubah"),
        ({"kind": "wifi", "band": "2g", "password": "pendek"}, "8 sampai 64"),
        ({"kind": "advanced", "band": "5g", "power": 70}, "20, 40, 60, 80"),
        ({"kind": "radio", "band": "5g"}, "enabled"),
        ({"kind": "format"}, "kind harus"),
    ]
    for arguments, words in cases:
        out = tool("wifi_action", **arguments)
        assert out["ok"] is False and words in out["error"], (arguments, out)
    assert daemon.actions == []


def test_the_tools_reach_the_agent() -> None:
    from tools.toolbox.catalog import CATALOG, match

    assert CATALOG["wifi_status"].read_only and not CATALOG["wifi_action"].read_only
    assert {p.name for p in CATALOG["wifi_action"].params} >= {"kind", "mac", "password"}
    assert "confirmed" not in {p.name for p in CATALOG["wifi_action"].params}
    assert "wifi_action" in match("tolong blokir wifi hp adik")
    assert "wifi_status" in match("siapa yang pakai wifi sekarang")
    assert match("restart router dong") == ["wifi_action"]
    assert match("wifi putus terus") == ["wifi_status"]
