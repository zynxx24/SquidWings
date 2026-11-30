"""New videos as HyperFrames projects that can be edited like the Toba film, and copies of any video to change.

``create`` makes a project from ``templates/hyperframes-dasar``: every text has an id, every colour is a CSS
variable, every scene has its own length, so the Video Editor (Studio > Video kode) edits them without code.
``duplicate`` copies a code video (HyperFrames, Remotion) or a Studio project next to the original, under a new
name, so its content can be changed while the original stays as it is.

Copies are full copies, never hard links: a project's own build may rewrite a file in place (the Toba build
remakes its sound), which would change the original through a link. Caches and finished renders are left out;
``node_modules`` is copied so the copy's build still runs.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path
from typing import Any

from addons.studio import code_projects, studio_doc
from addons.studio.studio_doc import StudioError

TEMPLATE = Path(__file__).resolve().parent / "templates" / "hyperframes-dasar"
FORMATS = {(1080, 1920): "portrait", (1920, 1080): "landscape", (1080, 1080): "square", (1080, 1350): "portrait"}
SKIP_ON_COPY = frozenset({"renders", "out", "proxies", ".layers", ".thumbnails", ".waveform-cache", ".hyperframes", ".git",
                          ".cache", "__pycache__", ".agent_memory"})
MAX_COPY_BYTES = 2 * 1024 ** 3


class TemplateError(StudioError):
    """A video that cannot be made or copied, with the reason in words a person can act on."""


def slug(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")[:48]
    return cleaned or "video"


def _free(parent: Path, name: str) -> Path:
    candidate, n = parent / name, 2
    while candidate.exists():
        candidate, n = parent / f"{name[:44]}-{n}", n + 1
    return candidate


def _ignore(folder: str, names: list[str]) -> set[str]:
    return {n for n in names if n in SKIP_ON_COPY or n.startswith(".") and n not in (".gitignore",)}


def _size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        if any(part in SKIP_ON_COPY for part in path.relative_to(folder).parts):
            continue
        if path.is_file() and not path.is_symlink():
            total += path.stat().st_size
    return total


def create(workspace: Path, name: str, width: int = 1080, height: int = 1920, title: str = "") -> dict[str, Any]:
    """A new HyperFrames video from the basic template in ``video/<name>`` of the chat's folder."""
    if (width, height) not in FORMATS:
        raise TemplateError("Bentuk video yang bisa: 1080x1920 (9:16), 1920x1080 (16:9), 1080x1080 (1:1), 1080x1350 (4:5).")
    parent = workspace / "video"
    parent.mkdir(parents=True, exist_ok=True)
    folder = _free(parent, slug(name))
    shutil.copytree(TEMPLATE, folder)
    shown = (title or name or "Judul video").strip()[:80]
    values = {"{{W}}": str(width), "{{H}}": str(height), "{{U}}": f"{min(width, height) / 100:g}",
              "{{RES}}": FORMATS[(width, height)], "{{JUDUL}}": html.escape(shown), "{{NAMA}}": folder.name}
    for file in ("index.html", "package.json", "README.md"):
        path = folder / file
        text = path.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace(key, json.dumps(value)[1:-1] if file == "package.json" else value)
        path.write_text(text, encoding="utf-8")
    return {"project": folder.relative_to(workspace).as_posix(), "name": folder.name, "kind": "hyperframes"}


def duplicate_code(workspace: Path, project: str, name: str = "") -> dict[str, Any]:
    """Copy a code video next to the original under a new name; returns the copy's project path."""
    folder, kind = code_projects.project_folder(workspace, project)
    root = workspace.resolve()
    if folder == root:
        raise TemplateError("Proyek ini adalah seluruh folder chat; minta AI memindahkannya ke foldernya sendiri dulu.")
    if _size(folder) > MAX_COPY_BYTES:
        raise TemplateError("Proyek ini lebih dari 2 GB tanpa cache dan render; duplikat lewat IDE atau minta AI.")
    target = _free(folder.parent, slug(name or f"{folder.name}-salinan"))
    shutil.copytree(folder, target, ignore=_ignore, symlinks=True)
    _rename_inside(target)
    return {"project": target.relative_to(root).as_posix(), "name": target.name, "kind": kind}


def _rename_inside(folder: Path) -> None:
    """The copy's own name in the files that carry one (package.json, HyperFrames meta.json)."""
    for file in ("package.json", "meta.json"):
        path = folder / file
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key in ("name", "id"):
            if key in data and isinstance(data[key], str):
                data[key] = folder.name
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def duplicate_studio(workspace: Path, name: str, new_name: str = "") -> dict[str, Any]:
    """Copy a Studio (motion.json) project under a new name, without its exports."""
    source = studio_doc.folder(workspace, name)
    if not (source / "motion.json").is_file():
        raise TemplateError(f"Proyek Studio {name} tidak ada di chat ini.")
    target = _free(source.parent, studio_doc.slug(new_name or f"{name}-salinan"))
    shutil.copytree(source, target, ignore=_ignore)
    return {"project": target.name, "name": target.name, "kind": "studio"}
