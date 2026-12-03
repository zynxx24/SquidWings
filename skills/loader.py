"""Reading skills: ``load_all`` over the Skill records the Rust core reads from SKILL.md and *.md files.

``load_all`` merges our own skills (``builtin/``), the add-ons' skills (only when an add-on is on),
``SKILLS_DIR``, and the active GitHub skills (``sources.py``). It is cached and rebuilt by itself
when any of those files change (``FileWatch``), so an edited skill applies without a restart.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from brain.utils import rust_core
from brain.utils.cache import FileWatch
from brain.utils.logger import get_logger
from brain.utils.rust_core import Skill  # the record itself is built in Rust

logger = get_logger(__name__)

_BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"
_ADDONS_DIR = Path(__file__).resolve().parents[1] / "addons"
ALWAYS_MAX_CHARS = 40_000


def _guides(root: Path) -> tuple[str, ...]:
    """Companion guides of a folder skill (every *.md but SKILL.md, none under a dot folder)."""
    return rust_core.core().skill_guides(root)


def _parse(path: Path) -> Skill | None:
    """The skill in a SKILL.md or *.md file (rust/core/src/skills/skill.rs), or None."""
    from brain.config.edition import trading_enabled

    skill = rust_core.core().parse_skill(path, trading_enabled())
    if skill is None and not path.read_text(encoding="utf-8").startswith("---\n"):
        logger.warning(f"[skills] {path.name} has no header; skipped")
    return skill


def _user_dir() -> Path:
    """Skills the owner uploaded (skills/installer.py), in the user's data folder."""
    from brain.config.paths import user_data_root

    return user_data_root() / "skills"


def _addon_dirs() -> list[Path]:
    """Skill folders of the add-ons that are switched on (addons/<name>/skills)."""
    from brain.config.edition import addon_enabled

    return [folder for folder in sorted(_ADDONS_DIR.glob("*/skills")) if addon_enabled(folder.parent.name)]


def _watched_files() -> list[Path]:
    """What load_all is built from: edit, add or remove one and the next call rebuilds."""
    from skills import adapters

    folders = [_BUILTIN_DIR, adapters.ADAPTERS_DIR, *_addon_dirs(), _user_dir()]
    custom = os.getenv("SKILLS_DIR", "").strip()
    if custom:
        folders.append(Path(custom).expanduser())
    files: list[Path] = []
    for folder in folders:
        if folder.is_dir():
            files.append(folder)
            files.extend([*folder.glob("*.md"), *folder.glob("*/SKILL.md")])
    sources_root = Path(__file__).resolve().parent
    files += [sources_root / "sources.json", sources_root / ".sources" / ".state.json"]
    return files


_WATCH = FileWatch(_watched_files, interval=3.0)


def load_all() -> dict[str, Skill]:
    """Every usable skill by name. Rebuilt by itself when a skill file, adapter, or clone changes."""
    if _WATCH.changed():
        _clear_load_all()
    return _load_all_cached()


def _clear_load_all() -> None:
    _load_all_cached.cache_clear()
    from skills import selection as _select

    _select.clear_indexes()
    try:
        from skills import adapters

        adapters.reload()
    except Exception:  # noqa: BLE001
        pass

load_all.cache_clear = _clear_load_all  # type: ignore[attr-defined]


@lru_cache(maxsize=1)
def _load_all_cached() -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    custom = os.getenv("SKILLS_DIR", "").strip()
    disabled = {name.strip().lower() for name in os.getenv("SKILLS_DISABLED", "").split(",") if name.strip()}
    for directory in (_BUILTIN_DIR, *_addon_dirs(), _user_dir(), Path(custom).expanduser() if custom else None):
        if directory is None or not directory.is_dir():
            continue
        for path in sorted([*directory.glob("*.md"), *directory.glob("*/SKILL.md")]):
            try:
                skill = _parse(path)
            except OSError as exc:
                logger.warning(f"[skills] could not read {path}: {exc}")
                continue
            if skill and skill.name.lower() not in disabled:
                if skill.scope == "always" and len(skill.body) > ALWAYS_MAX_CHARS:
                    logger.warning(f"[skills] {skill.name} is scope: always but {len(skill.body)} chars; kept as core")
                    skill = skill.with_scope("core")
                skills[skill.name] = skill
    # Active skills cloned from GitHub. Built-ins and SKILLS_DIR win on a name clash.
    # Loading skills from any entry point (chat, web, ask, a team run) starts the downloader.
    try:
        from skills import sources

        sources.start_background()

        for name, skill in sources.active().items():
            if name not in skills and name.lower() not in disabled:
                skills[name] = skill
    except Exception as exc:  # noqa: BLE001 - a broken clone must not take the built-ins down
        logger.warning(f"[skills] GitHub skills unavailable: {exc}")
    return skills


def stored(name: str) -> Skill | None:
    """A stored GitHub skill by exact name: kept out of the index, opened only when asked for."""
    try:
        from skills import sources

        return sources.stored().get(name)
    except Exception:  # noqa: BLE001
        return None


def always(task: str = "") -> list[Skill]:
    """Skills that are in every prompt of this kind of task."""
    return [
        s for s in load_all().values()
        if s.scope == "always" and not (task and s.tasks and task not in s.tasks)
    ]


def always_text(task: str = "") -> str:
    """The always-on rules for this task, ready for the system prompt. Empty when there are none."""
    bodies = [s.body for s in always(task)]
    return "\n\n" + "\n\n".join(bodies) if bodies else ""

