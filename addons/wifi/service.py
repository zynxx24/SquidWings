"""The Wi-Fi daemon (wifid, Rust) as a service: build it, install the systemd user unit, start it.

The daemon keeps reading the router whether the web page is open or not, so it runs as its own service
(``squidwings-wifi.service``, restarted when it stops). Without systemd (Windows, macOS) the web server starts it
as a child process the first time the page asks for it.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

from brain.config.paths import ROOT, user_data_root

ADDON = Path(__file__).resolve().parent
CRATE = ADDON / "rust"
BIN_DIR = ADDON / "bin"
BINARY = BIN_DIR / ("wifid.exe" if os.name == "nt" else "wifid")
UNIT = "squidwings-wifi.service"
UNIT_FILE = Path.home() / ".config" / "systemd" / "user" / UNIT
ENV_FILE = ROOT / ".env"
SETTINGS = ("WIFI_ROUTER_HOST", "WIFI_ROUTER_USER", "WIFI_ROUTER_PASSWORD")


def data_dir() -> Path:
    custom = os.getenv("SQUIDWINGS_WIFI_DIR", "").strip()
    return Path(custom) if custom else user_data_root() / "addons" / "wifi"


def build() -> str:
    """Compile wifid (release) and copy it to addons/wifi/bin. Raises when cargo is missing or fails."""
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError("Rust (cargo) belum terpasang. Pasang dari https://rustup.rs, lalu jalankan addon install wifi lagi.")
    done = subprocess.run([cargo, "build", "--release", "--offline"], cwd=CRATE, capture_output=True, text=True, check=False)
    if done.returncode:
        done = subprocess.run([cargo, "build", "--release"], cwd=CRATE, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"Build wifid gagal:\n{done.stderr[-1500:]}")
    BIN_DIR.mkdir(exist_ok=True)
    built = CRATE / "target" / "release" / BINARY.name
    tmp = BINARY.with_suffix(".new")
    shutil.copy2(built, tmp)
    os.replace(tmp, BINARY)
    return f"wifid dibangun: {BINARY}"


def unit_text() -> str:
    return (
        "[Unit]\n"
        "Description=SquidWings Wi-Fi: memantau dan mengatur router rumah\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        f"ExecStart={BINARY}\n"
        f"Environment=SQUIDWINGS_WIFI_DIR={data_dir()}\n"
        f"Environment=SQUIDWINGS_ENV_FILE={ENV_FILE}\n"
        "Restart=always\n"
        "RestartSec=5\n"
        "Nice=10\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def has_systemd() -> bool:
    return sys.platform.startswith("linux") and shutil.which("systemctl") is not None


def install_unit() -> str:
    if not has_systemd():
        return "Tanpa systemd: wifid dijalankan oleh server web saat halaman Wi-Fi dibuka."
    UNIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    UNIT_FILE.write_text(unit_text(), encoding="utf-8")
    for args in (["daemon-reload"], ["enable", "--now", UNIT], ["restart", UNIT]):
        subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=False, timeout=30)
    return f"Layanan {UNIT} terpasang dan berjalan."


def install() -> str:
    """addon.json post_install: build, then run it as a service."""
    notes = [build()]
    ensure_key()
    if not configured():
        notes.append(f"Isi {', '.join(SETTINGS)} di .env (lihat addons/wifi/README.md), lalu restart {UNIT}.")
    notes.append(install_unit())
    return " ".join(notes)


def ensure_key() -> Path:
    """wifid's API key (made here so every OS gets a strong one; wifid reads it on start). Owner-only file."""
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "key"
    try:
        if len(path.read_text(encoding="utf-8").strip()) >= 32:
            return path
    except OSError:
        pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(secrets.token_hex(24), encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def configured() -> bool:
    """The router login is set: in the environment (.env is loaded into it) or in the older config.json."""
    if all(os.getenv(k, "").strip() for k in SETTINGS):
        return True
    return (data_dir() / "config.json").is_file()


def start() -> str:
    """Start the daemon now: through systemd when its unit is installed, else as a detached child."""
    ensure_key()
    if has_systemd() and UNIT_FILE.is_file():
        done = subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True, text=True, check=False, timeout=20)
        return "systemd" if done.returncode == 0 else f"systemctl gagal: {done.stderr.strip()[:200]}"
    if not BINARY.is_file():
        return "wifid belum dibangun: python main.py addon install wifi"
    env = {**os.environ, "SQUIDWINGS_WIFI_DIR": str(data_dir()), "SQUIDWINGS_ENV_FILE": str(ENV_FILE)}
    offset = time.localtime().tm_gmtoff
    if offset is not None:
        env.setdefault("WIFI_UTC_OFFSET_MINUTES", str(offset // 60))
    from brain.utils import platform_compat

    subprocess.Popen([str(BINARY)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **platform_compat.new_group_kwargs())
    return "child"
