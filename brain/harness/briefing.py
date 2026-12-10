"""Push relevant memory to the model instead of hoping it asks for it.

Small models rarely call memory tools on their own, so the harness looks up
playbooks, vault notes, and likely files before the first request.
"""

from __future__ import annotations

import asyncio
from typing import Any

import skills
from brain.config.constants import TaskType
from brain.utils import rust_core, session_settings
from brain.utils.logger import get_logger
from brain.utils.rust_core import Skill
from brain.utils.workspace_context import get_active_session, get_active_workspace
from skills import selection
from tools.code_intel import quality_tools
from tools.local_memory import project_memory_tool, vault_tool
from tools.local_memory.vault import constants as C

from . import playbooks

logger = get_logger(__name__)

_MIN_QUERY_CHARS = 12
_NO_SKILLS = frozenset({TaskType.MATH, TaskType.MULTIMODAL})


async def _vault_notes(query: str) -> str:
    lines: list[str] = []
    # This chat's notes first, then the vault shared by all chats.
    for scope, label in (("session", ""), ("global", " (shared vault)")):
        result: dict[str, Any] = await vault_tool.vault_recall(
            query=query, depth=0, limit=2, token_budget=120, scope=scope
        )
        lines += [
            f"- {note.get('path')}{label}: {str(note.get('summary') or note.get('title') or '')[:140]}"
            for note in (result.get("notes") or [])
            if C.FOLDER_PLAYBOOKS not in str(note.get("path"))
        ]
    return "[RELATED VAULT NOTES: use vault_read for details]\n" + "\n".join(lines) if lines else ""



async def _ranked_files(query: str, workspace: str) -> str:
    result = await project_memory_tool.memory_rank_files(query=query, limit=6, workspace_path=workspace)
    paths = [str(f.get("path")) for f in (result.get("files") or []) if float(f.get("score") or 0) > 0]
    return "[LIKELY RELEVANT FILES]\n" + "\n".join(f"- {p}" for p in paths) if paths else ""


def _active_skills(user_input: str, task: str = "") -> list[str]:
    """This session's awake contextual skills, including any this request wakes."""
    woken = skills.woken(user_input, task)
    workspace = get_active_workspace()
    awake = session_settings.load(workspace).skills if workspace else []
    # Design work gets one rotating design guide, kept for the rest of this chat.
    partner = skills.claim_design_partner(user_input, task, [*awake, *woken])
    if partner and partner not in woken:
        woken = [*woken, partner]
    if not workspace:
        return woken
    return session_settings.activate_skills(workspace, woken)


def _supporting(skill: Skill) -> str:
    """A guide that supports the lead, in a few lines: what it is for and the sections to open when its step comes."""
    titles = rust_core.core().section_headings(skill.body)
    sections = "; ".join(titles) if titles else "all of it"
    return (f"[SUPPORTING GUIDE {skill.name}: {skill.description}]\n"
            f"Open it when its step comes: load_skill(name=\"{skill.name}\", section=...). Sections: {sections}")


def _roles(main: Skill, support: list[Skill], gates: list[Skill]) -> str:
    """Which guide decides, which ones help, and which checks still apply, so a pile of guides reads as one plan."""
    lines = ["[HOW TO USE THE GUIDES FOR THIS REQUEST]",
             f"Lead: {main.name}. Follow its order of work; where another guide says otherwise, the lead decides."]
    if support:
        lines.append(f"Supporting (open their sections when that step comes): {', '.join(s.name for s in support)}.")
    if gates:
        lines.append(f"Checks that still apply before you finish: {', '.join(s.name for s in gates)}.")
    return "\n".join(lines)


def _fitting_bodies(guides: list[Skill], room: int) -> dict[str, str]:
    """The guides' texts that fit in ``room`` characters. Built-in companions (aislop) are counted first, so
    the size limit never drops them; the rest keep their relevance order."""
    workspace = get_active_workspace()
    bodies: dict[str, str] = {}
    for skill in sorted(guides, key=lambda guide: not guide.companion):
        # A GitHub skill gets its tool map, and its scripts installed where the sandbox can run them.
        body, _ = skills.runnable(skill, workspace=workspace, session_id=get_active_session())
        # A long guide comes as its introduction and an outline; the model opens the sections it needs.
        body = rust_core.core().section_outline(skill.name, body)
        if len(body) > room:
            continue
        bodies[skill.name] = body
        room -= len(body)
    return bodies


def skill_guidance(user_input: str, task_type: TaskType, max_chars: int) -> tuple[str, list[str]]:
    """The skill index, plus the full guides this request calls for.

    Contextual skills join the index only once woken in this session.
    """
    try:
        if task_type in _NO_SKILLS:
            return "", []
        active = _active_skills(user_input, task_type.value)
        index = skills.index_text(active, task_type.value, query=user_input)
        if not index:
            return "", []
        selected = skills.select(user_input, active=active, task=task_type.value)
        work = [s for s in selected if not s.companion]
        gates = [s for s in selected if s.companion]
        # A guide with `leads` is put first by the skill book and conducts the rest: those come as a short
        # entry the model opens when their step comes, instead of several full guides competing.
        main = selection.lead([s.name for s in work])
        support = [s for s in work if main is not None and s.name != main.name]
        parts = [index]
        if main is not None:
            parts.append(_roles(main, support, gates))
        full = [s for s in selected if s not in support]
        room = max_chars
        if max_chars <= 0:
            # A frontier model reads the index and loads guides itself, but the built-in gate (aislop)
            # still comes with the work, and it is told which guides fit this request.
            suggested = [s.name for s in full if not s.companion]
            if suggested:
                parts.append("[SKILLS FOR THIS REQUEST: load them before you start] " + ", ".join(suggested))
            full = gates
            room = sum(len(s.body) for s in full)
        bodies = _fitting_bodies(full, room)
        # The lead is printed first, where the model starts reading; then the guides that support it.
        lead = [main.name] if main is not None and main.name in bodies else []
        parts += [bodies[name] for name in lead]
        parts += [_supporting(s) for s in support]
        parts += [body for name, body in bodies.items() if name not in lead]
        return "\n\n" + "\n\n".join(parts), [*lead, *(s.name for s in support), *(n for n in bodies if n not in lead)]
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[briefing] skills unavailable: {exc}")
        return "", []


async def build_briefing(
    user_input: str, task_type: TaskType, workspace: str, max_chars: int
) -> tuple[str, int]:
    """Returns ``(text, playbooks_used)``. Never raises."""
    if len(user_input.strip()) < _MIN_QUERY_CHARS or max_chars <= 0:
        return "", 0

    parts: list[str] = []
    notes = playbooks.find_relevant(user_input, task_type.value)
    if notes:
        parts.append(playbooks.render_for_prompt(notes, max_chars))

    try:
        vault_text = await _vault_notes(user_input)
        if vault_text:
            parts.append(vault_text)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[briefing] vault lookup failed: {exc}")

    if task_type == TaskType.CODE and workspace:
        try:
            files_text = await _ranked_files(user_input, workspace)
            if files_text:
                parts.append(files_text)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[briefing] file ranking failed: {exc}")
        graph_text = await asyncio.to_thread(quality_tools.graph_brief, user_input, workspace)
        if graph_text:
            parts.append(f"[CODE GRAPH for this request: use code_graph for more]\n{graph_text}")

    text = "\n\n".join(parts)[:max_chars]
    return (f"\n\n{text}" if text else ""), len(notes)
