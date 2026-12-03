"""Wi-Fi add-on, Python side: request checks, the API key file, settings detection. No router, no network."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from addons.wifi import service
from addons.wifi.web import wifi_api


@pytest.fixture
def wifi_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SQUIDWINGS_WIFI_DIR", str(tmp_path))
    for key in (*service.SETTINGS, "WIFI_LISTEN"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_action_validation() -> None:
    assert wifi_api.Action(kind="block", mac="aa-bb-cc-dd-ee-ff", minutes=60).mac == "aa-bb-cc-dd-ee-ff"
    assert wifi_api.Action(kind="advanced", band="5g", channel=36, width=3, power=100, standard="11ac").width == 3
    for bad in ({"kind": "block", "mac": "not-a-mac"}, {"kind": "wifi", "band": "6g"}, {"kind": "advanced", "band": "2g", "power": 70},
                {"kind": "advanced", "band": "2g", "width": 4}, {"kind": "wifi", "band": "2g", "password": "short"}, {"kind": "shell"}):
        with pytest.raises(ValidationError):
            wifi_api.Action(**bad)


def test_missing_fields_and_empty_change_are_refused() -> None:
    with pytest.raises(HTTPException) as missing:
        asyncio.run(wifi_api.action(wifi_api.Action(kind="rename", mac="02:00:00:00:00:01")))
    assert missing.value.status_code == 422
    with pytest.raises(HTTPException) as empty:
        asyncio.run(wifi_api.action(wifi_api.Action(kind="advanced", band="2g")))
    assert empty.value.status_code == 422


def test_key_is_made_once_and_private(wifi_dir: Path) -> None:
    path = service.ensure_key()
    key = path.read_text(encoding="utf-8")
    assert len(key) == 48 and service.ensure_key().read_text(encoding="utf-8") == key
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_configured_from_env_or_config(wifi_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not service.configured()
    for key in service.SETTINGS:
        monkeypatch.setenv(key, "x")
    assert service.configured()
    for key in service.SETTINGS:
        monkeypatch.delenv(key)
    (wifi_dir / "config.json").write_text("{}", encoding="utf-8")
    assert service.configured()


def test_listen_from_env(wifi_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (wifi_dir / "key").write_text("k" * 48, encoding="utf-8")
    assert wifi_api._config() == ("http://127.0.0.1:8766", "k" * 48)
    monkeypatch.setenv("WIFI_LISTEN", "127.0.0.1:9000")
    assert wifi_api._config()[0] == "http://127.0.0.1:9000"


def test_unit_points_at_env_file() -> None:
    text = service.unit_text()
    assert f"SQUIDWINGS_ENV_FILE={service.ENV_FILE}" in text and "Restart=always" in text
