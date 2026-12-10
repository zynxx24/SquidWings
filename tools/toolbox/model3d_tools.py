"""3D models from a short Forma-Pipe script (wrong-nebula/forma), for the forma skill and the game-3d kit.

* ``model_3d``: saves the script beside its outputs, runs ``forma eval --strict --critique --scene --json``, and
  answers with each part's health and size, the craftsmanship findings, and the files: a 4-view PNG preview and
  the model (``.glb`` by default; ``.stl``, ``.3mf``, ``.obj``, ``.step`` for printing or CAD; ``.svg`` drawing).
  Preview and model are shown in the chat. A cheap model sends one script and reads numbers back, instead of
  writing shell heredocs and parsing text.
* ``model_3d_spec``: the language reference (about 500 tokens) or one advanced topic.

The engine is the ``forma`` program (npm ``forma-3d``, ``program_install("forma")``). Its npm build refuses
``load()`` from the filesystem; a native build would not, so a ``load`` path must stay inside the workspace.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from brain.utils import image_look

from . import _files
from .catalog import group, param, spec
from .office_tools import deliver

group("model3d", "3D models from code (Forma): objects, game assets, printable parts, previews",
      "model 3d, 3d model, objek 3d, benda 3d, aset 3d, 3d asset, aset game, asset game, game asset, game 3d, "
      "glb, gltf, file stl, ekspor stl, 3mf, cetak 3d, print 3d, 3d print, roda gigi, low poly, forma")

_EXPORTS = ("glb", "stl", "3mf", "obj", "step")
_VIEWS = ["quad", "front", "back", "right", "left", "top", "iso"]
_UNITS = ["m", "cm", "mm", "in"]
_TOPICS = ["deform", "curves", "uv", "remesh", "scene"]
_TIMEOUT_S = 60
_MAX_SCRIPT = 200_000
_MAX_FINDINGS = 12
_LOAD_PATH = re.compile(r"\b(?:load|import)\s*\(\s*[\"']([^\"']*)[\"']")
_INSTALL = {"ok": False, "error": "forma is not installed", "fix": "program_install(name='forma'), then call again"}


def _forma() -> str | None:
    return shutil.which("forma")


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT_S, check=False)


def _outside_loads(script: str) -> list[str]:
    """load()/import() paths that leave the workspace: absolute, home-relative, or climbing with '..'."""
    return [p for p in _LOAD_PATH.findall(script)
            if Path(p).is_absolute() or p.startswith("~") or ".." in Path(p).parts or re.match(r"^[A-Za-z]:", p)]


def _observation(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """forma's --json answer; a crash without JSON becomes an error with its own words."""
    text = done.stdout.strip()
    try:
        found = json.loads(text[text.index("{"):]) if "{" in text else None
    except ValueError:
        found = None
    if isinstance(found, dict):
        return found
    return {"ok": False, "error": (done.stderr or done.stdout or f"forma exited with {done.returncode}").strip()[:800]}


def _part(name: str, facts: dict[str, Any]) -> dict[str, Any]:
    nm = int(facts.get("non_manifold_edges", 0)) + int(facts.get("non_manifold_verts", 0))
    return {"name": name, "watertight": bool(facts.get("watertight")), "non_manifold": nm,
            "size": [round(float(v), 4) for v in facts.get("size", [])],
            "volume": round(float(facts.get("volume", 0.0)), 6), "pieces": int(facts.get("components", 1))}


def _lint(lint: dict[str, Any] | None) -> dict[str, Any]:
    """Only what needs a decision: findings, and contacts that are not a plain touch."""
    if not lint:
        return {}
    findings = [{k: f.get(k) for k in ("severity", "code", "part", "message")} for f in lint.get("findings", [])]
    contacts = [f"{c.get('a')} - {c.get('b')}: {c.get('kind')}" for c in lint.get("contacts", [])
                if not str(c.get("kind", "")).endswith("Contact")]   # Contact, FlushContact: parts that touch
    return {"clean": bool(lint.get("clean")), "findings": findings[:_MAX_FINDINGS], "contacts": contacts[:_MAX_FINDINGS]}


@spec("model_3d", "Build a 3D model from a Forma-Pipe script and show it: saves <name>.forma, checks every part is "
      "watertight (strict), renders a 4-view PNG preview, exports the model (.glb default; stl/3mf for 3D "
      "printing, obj, step, svg drawing) and shows preview and model in the chat. Returns each part's size and "
      "volume and the craftsmanship findings (parts intersecting, floating, too thin). Read model_3d_spec once "
      "before the first script. On an error, fix the line it names and call again.",
      "model3d",
      [param("script", description="Forma-Pipe code: named parts, one per line, e.g. "
             "'base = box(2, 1, 0.2, z0=0) | bevel(vertical, 0.05)'. Helpers start with _ and are not exported."),
       param("name", description="Base path for the files, e.g. 'models/robot' (default 'model').", required=False,
             default="model"),
       param("formats", "list", "Model files to export: glb (games, video, web), stl or 3mf (3D printing), obj, "
             "step, svg (dimensioned drawing). Default ['glb'].", required=False, items="str"),
       param("unit", description="Model unit when the script does not set units(): m (default), cm, mm, in.",
             required=False, enum=_UNITS),
       param("view", description="Preview angle: quad (4 views, default), front, back, right, left, top, iso.",
             required=False, default="quad", enum=_VIEWS),
       param("share", "bool", "Show the preview and model in the chat.", required=False, default=True)],
      keywords="buat model 3d, bikin model 3d, objek 3d, aset game 3d, file glb, file stl, cetak 3d, roda gigi, "
               "gear, model cad, low poly", lead=True, workspace=True, read_only=False)
async def model_3d(script: str, name: str = "model", formats: list[str] | None = None, unit: str = "",
                   view: str = "quad", share: bool = True, workspace_path: str | None = None) -> dict[str, Any]:
    if not (script or "").strip():
        raise ValueError("script is empty; write the parts first (model_3d_spec shows the language)")
    if len(script) > _MAX_SCRIPT:
        raise ValueError("script longer than 200 KB; split the model into several files")
    if outside := _outside_loads(script):
        raise ValueError(f"load() may only read files inside the workspace, not {outside[0]}")
    wanted = [f.strip().lower().lstrip(".") for f in (formats or ["glb"]) if f.strip()] or ["glb"]
    if unknown := [f for f in wanted if f not in (*_EXPORTS, "svg")]:
        raise ValueError(f"unknown format {unknown[0]}; use {', '.join((*_EXPORTS, 'svg'))}")
    if view not in _VIEWS or (unit and unit not in _UNITS):
        raise ValueError(f"view is one of {', '.join(_VIEWS)}; unit one of {', '.join(_UNITS)}")
    forma = _forma()
    if not forma:
        return dict(_INSTALL)

    root = _files.workspace(workspace_path)
    base = Path((name or "model").strip()).with_suffix("")
    source = _files.destination(f"{base}.forma", workspace_path)
    preview = _files.destination(f"{base}.png", workspace_path)
    exports = {f: _files.destination(f"{base}.{f}", workspace_path) for f in wanted}
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(script.rstrip() + "\n", encoding="utf-8")
    rel = lambda p: p.relative_to(root).as_posix()  # noqa: E731
    common = ["--scene", *(["--unit", unit] if unit else [])]

    first = next((f for f in wanted if f != "svg"), None)
    argv = [forma, "eval", "--json", "--strict", "--critique", *common, "--render", rel(preview), "--view", view]
    if first:
        argv += ["--out", rel(exports[first])]
    seen = _observation(await asyncio.to_thread(_run, [*argv, rel(source)], root))
    if not seen.get("ok"):
        return {"ok": False, "error": seen.get("error", "the script did not build"), "script_saved": rel(source),
                "fix": "Change the line the error names and call model_3d again. Unknown name: model_3d_spec."}
    # forma keeps only the last --out, so every further format is its own (fast, ~50 ms) export.
    for fmt in wanted:
        if fmt == first:
            continue
        extra = ["--draw", rel(exports[fmt])] if fmt == "svg" else ["--out", rel(exports[fmt])]
        done = await asyncio.to_thread(_run, [forma, "eval", "--json", "--strict", *common, *extra, rel(source)], root)
        if not _observation(done).get("ok"):
            return {"ok": False, "error": f"export to .{fmt} failed: {_observation(done).get('error')}",
                    "script_saved": rel(source)}

    parts = [_part(n, facts) for n, facts in sorted((seen.get("parts") or {}).items())]
    out: dict[str, Any] = {
        "ok": True, "parts": parts, "build_ms": seen.get("elapsed_ms"), "script": rel(source),
        "files": [rel(preview), *(rel(p) for p in exports.values())], "check": _lint(seen.get("lint")),
        "warnings": seen.get("warnings") or [],
        "next": "Compare each part's size with what was asked and fix any finding that matters. Read preview_look "
                "(colours of the 4 views); you cannot see shapes, so tell the user the sizes and ask them to check it.",
    }
    out.update(await asyncio.to_thread(_preview_seen, preview))
    if share:
        out["shown"] = [deliver(preview, workspace_path, True, "Pratinjau model 3D"),
                        *(deliver(p, workspace_path, True) for f, p in exports.items() if f in {"glb", "stl", "3mf"})]
    return out


def _preview_seen(preview: Path) -> dict[str, Any]:
    """The preview's colours in words (a grey-only model, a part lost in shadow) and, for a model that takes
    images, the picture itself."""
    if not preview.is_file():
        return {}
    data = preview.read_bytes()
    found: dict[str, Any] = {}
    try:
        found["preview_look"] = image_look.picture(data, text=False).get("summary", "")
    except image_look.LookError as exc:
        found["preview_look"] = f"not measured: {exc}"
    seen = image_look.small_data_url(data)
    if seen:
        found["_see"] = [seen]
    return found


@spec("model_3d_spec", "The Forma-Pipe language for model_3d: primitives, operations, selectors, materials (about "
      "500 tokens). topic adds one advanced area: deform, curves, uv, remesh, scene.",
      "model3d",
      [param("topic", description="Optional advanced topic: deform, curves, uv, remesh, scene.", required=False,
             enum=_TOPICS)],
      keywords="bahasa forma, forma spec, cara tulis model 3d", lead=True)
async def model_3d_spec(topic: str = "") -> dict[str, Any]:
    if topic and topic not in _TOPICS:
        raise ValueError(f"topic is one of {', '.join(_TOPICS)}")
    forma = _forma()
    if not forma:
        return dict(_INSTALL)
    done = await asyncio.to_thread(_run, [forma, "spec", *(["--topic", topic] if topic else [])], Path.cwd())
    if done.returncode != 0:
        return {"ok": False, "error": (done.stderr or done.stdout).strip()[:800]}
    return {"ok": True, "topic": topic or "core", "spec": done.stdout.strip()}
