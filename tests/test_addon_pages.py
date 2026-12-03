"""Add-on pages: an addon.json "page" section gives an add-on its own menu entry and route, checked first."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.config import edition


@pytest.fixture
def addon_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    addons = tmp_path / "addons"
    (addons / "demo" / "web" / "static").mkdir(parents=True)
    (addons / "demo" / "web" / "static" / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    monkeypatch.setattr(edition, "ROOT", tmp_path)
    monkeypatch.setattr(edition, "ADDONS_DIR", addons)
    return tmp_path


def _page(**over: object) -> dict[str, object]:
    page: dict[str, object] = {
        "path": "/demo", "title": "Demo", "icon": "wifi", "hint": "contoh",
        "index": "addons/demo/web/static/index.html", "static": "addons/demo/web/static",
        "api": "addons.demo.web.api:router", "start": "addons.demo.web.api:start",
    }
    page.update(over)
    return {"page": page}


def test_valid_page(addon_root: Path) -> None:
    spec = edition.page_spec("demo", _page())
    assert spec is not None
    assert spec["path"] == "/demo" and spec["title"] == "Demo" and spec["icon"] == "wifi"
    assert spec["index"] == (addon_root / "addons/demo/web/static/index.html").resolve()
    assert spec["static"] == (addon_root / "addons/demo/web/static").resolve()
    assert spec["api"] == "addons.demo.web.api:router"


@pytest.mark.parametrize("over", [
    {"path": "/api"},                       # a reserved route
    {"path": "/Demo"},                      # not a plain lower-case path
    {"path": "/de/mo"},
    {"title": "  "},
    {"index": "addons/demo/../../etc/passwd"},   # outside the add-on folder
    {"index": "addons/demo/web/static/missing.html"},
])
def test_rejected_pages(addon_root: Path, over: dict[str, object]) -> None:
    assert edition.page_spec("demo", _page(**over)) is None


def test_hooks_must_stay_in_the_addon(addon_root: Path) -> None:
    spec = edition.page_spec("demo", _page(api="os:system", start="addons.other.x:start"))
    assert spec is not None
    assert spec["api"] == "" and spec["start"] == ""


def test_unknown_icon_and_static_outside(addon_root: Path) -> None:
    spec = edition.page_spec("demo", _page(icon="rocket", static="web/static"))
    assert spec is not None
    assert spec["icon"] == "app" and spec["static"] is None


def test_pages_only_for_enabled_addons(addon_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (addon_root / "addons/demo/addon.json").write_text(json.dumps({"name": "demo", **_page()}), encoding="utf-8")
    monkeypatch.setattr(edition, "addon_enabled", lambda name: False)
    assert edition.pages() == []
    monkeypatch.setattr(edition, "addon_enabled", lambda name: name == "demo")
    assert [p["path"] for p in edition.pages()] == ["/demo"]
