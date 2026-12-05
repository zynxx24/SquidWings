"""model_3d and model_3d_spec: Forma scripts to checked 3D models, offline.

The engine is faked for the parsing and safety rules; one test runs the real ``forma`` when it is installed,
and one builds the game-3d kit's assets with it.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.toolbox import CATALOG, model3d_tools

KIT = Path(__file__).resolve().parents[1] / "skills" / "builtin" / "game-3d" / "templates"
HAS_FORMA = shutil.which("forma") is not None
OBSERVATION = {
    "ok": True, "elapsed_ms": 4.2, "warnings": [],
    "parts": {"plate": {"watertight": True, "non_manifold_edges": 0, "non_manifold_verts": 0, "size": [80, 40, 6],
                        "volume": 18719.06, "components": 1},
              "knob": {"watertight": True, "non_manifold_edges": 0, "non_manifold_verts": 0, "size": [16, 16, 12],
                       "volume": 2405.86, "components": 1}},
    "lint": {"clean": False,
             "contacts": [{"a": "knob", "b": "plate", "kind": "FlushContact"}, {"a": "pin", "b": "plate", "kind": "Disjoint"}],
             "findings": [{"severity": "warn", "code": "FLOATING_SHELL", "part": "pin", "message": "2 shells"}]},
}


def call(tool: str, **kwargs: Any) -> dict[str, Any]:
    return asyncio.run(CATALOG[tool].func(**kwargs))


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A fake forma: records each command, writes the files it names, answers like ``--json``."""
    ran: list[list[str]] = []

    def fake_run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        for flag in ("--out", "--render", "--draw"):
            if flag in argv:
                (cwd / argv[argv.index(flag) + 1]).write_bytes(b"glTF" if flag == "--out" else b"\x89PNG")
        out = "spec text: box(sx, sy, sz)" if argv[1] == "spec" else json.dumps(OBSERVATION)
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(model3d_tools, "_forma", lambda: "forma")
    monkeypatch.setattr(model3d_tools, "_run", fake_run)
    return ran


def test_one_call_checks_the_parts_and_exports_every_format(engine: list[list[str]], tmp_path: Path) -> None:
    out = call("model_3d", script="plate = box(80, 40, 6)", name="models/bracket", formats=["glb", "stl", "svg"],
               share=False, workspace_path=str(tmp_path))
    assert out["ok"] and [p["name"] for p in out["parts"]] == ["knob", "plate"]
    assert out["parts"][1] == {"name": "plate", "watertight": True, "non_manifold": 0, "size": [80, 40, 6],
                               "volume": 18719.06, "pieces": 1}
    assert out["check"]["contacts"] == ["pin - plate: Disjoint"], "touching parts are not a problem to report"
    assert out["check"]["findings"][0]["code"] == "FLOATING_SHELL"
    assert out["files"] == ["models/bracket.png", "models/bracket.glb", "models/bracket.stl", "models/bracket.svg"]
    assert (tmp_path / "models" / "bracket.forma").read_text() == "plate = box(80, 40, 6)\n"
    # forma keeps only the last --out, so the first run checks and previews, each further format is its own run
    assert [a[a.index("--strict") + 1:] for a in engine] == [
        ["--critique", "--scene", "--render", "models/bracket.png", "--view", "quad", "--out", "models/bracket.glb",
         "models/bracket.forma"],
        ["--scene", "--out", "models/bracket.stl", "models/bracket.forma"],
        ["--scene", "--draw", "models/bracket.svg", "models/bracket.forma"]]


def test_a_script_error_comes_back_with_the_line_to_fix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(model3d_tools, "_forma", lambda: "forma")
    monkeypatch.setattr(model3d_tools, "_run", lambda argv, cwd: subprocess.CompletedProcess(
        argv, 1, '{"ok":false,"error":"line 2: expected \')\', got end of input"}', ""))
    out = call("model_3d", script="a = box(1, 1", workspace_path=str(tmp_path))
    assert out["ok"] is False and out["error"].startswith("line 2") and out["script_saved"] == "model.forma"
    monkeypatch.setattr(model3d_tools, "_run", lambda argv, cwd: subprocess.CompletedProcess(argv, 139, "", "killed"))
    assert call("model_3d", script="a = box(1, 1, 1)", workspace_path=str(tmp_path))["error"] == "killed"


@pytest.mark.parametrize("path", ["/etc/passwd", "~/.ssh/id_rsa", "../secret.stl", "models/../../x.glb", "C:/x.stl"])
def test_load_stays_inside_the_workspace(engine: list[list[str]], tmp_path: Path, path: str) -> None:
    out = call("model_3d", script=f'a = load("{path}")', workspace_path=str(tmp_path))
    assert out["ok"] is False and "inside the workspace" in out["error"] and engine == []


def test_a_load_inside_the_workspace_and_bad_arguments(engine: list[list[str]], tmp_path: Path) -> None:
    assert call("model_3d", script='a = load("assets/chair.glb")', share=False, workspace_path=str(tmp_path))["ok"]
    assert "unknown format fbx" in call("model_3d", script="a = box(1,1,1)", formats=["fbx"],
                                        workspace_path=str(tmp_path))["error"]
    assert "script is empty" in call("model_3d", script="  ", workspace_path=str(tmp_path))["error"]


def test_without_forma_both_tools_say_how_to_install_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(model3d_tools, "_forma", lambda: None)
    for out in (call("model_3d", script="a = box(1,1,1)", workspace_path=str(tmp_path)), call("model_3d_spec")):
        assert out["ok"] is False and "program_install(name='forma')" in out["fix"]


def test_spec_returns_the_reference(engine: list[list[str]]) -> None:
    assert call("model_3d_spec")["spec"].startswith("spec text")
    call("model_3d_spec", topic="deform")
    assert engine[-1][1:] == ["spec", "--topic", "deform"]


@pytest.mark.skipif(not HAS_FORMA, reason="forma is not installed (npm install -g forma-3d)")
def test_the_real_engine_builds_a_printable_part(tmp_path: Path) -> None:
    script = ('units("mm")\nplate = box(40, 20, 4, z0=0) | cut(cyl(2, 10, segs=48), at=[(-14, 0, 2), (14, 0, 2)])\n'
              "knob = cyl(5, 8, z0=4)\n")
    out = call("model_3d", script=script, name="part", formats=["glb", "stl"], share=False, workspace_path=str(tmp_path))
    assert out["ok"], out
    assert {p["name"]: p["size"] for p in out["parts"]} == {"knob": [10.0, 10.0, 8.0], "plate": [40.0, 20.0, 4.0]}
    assert all(p["watertight"] and p["non_manifold"] == 0 for p in out["parts"])
    assert (tmp_path / "part.glb").read_bytes()[:4] == b"glTF" and (tmp_path / "part.png").stat().st_size > 1000
    assert (tmp_path / "part.stl").stat().st_size > 0


def test_the_game_template_is_complete_and_names_the_parts_assets_forma_makes() -> None:
    page = (KIT / "game.html").read_text(encoding="utf-8")
    for needed in ("const CONFIG", "function collect(", "function hit(", "function finished(", "GLTFLoader",
                   "models/assets.glb", "requestAnimationFrame", "window.gameState", 'lang="id"', "<button"):
        assert needed in page, needed
    assert "—" not in page and "setInterval" not in page
    script = (KIT / "assets.forma").read_text(encoding="utf-8")
    named = set(re.findall(r"^([a-z]\w*) = ", script, flags=re.MULTILINE))
    assert named == {"player", "gem", "rock"}
    assert all(f"{name}:" in page for name in named), "the game has a stand-in shape for every part"


@pytest.mark.skipif(not HAS_FORMA, reason="forma is not installed (npm install -g forma-3d)")
def test_the_kit_assets_build_clean(tmp_path: Path) -> None:
    script = (KIT / "assets.forma").read_text(encoding="utf-8")
    out = call("model_3d", script=script, name="models/assets", share=False, workspace_path=str(tmp_path))
    assert out["ok"], out
    assert sorted(p["name"] for p in out["parts"]) == ["gem", "player", "rock"]
    assert all(p["watertight"] for p in out["parts"])
