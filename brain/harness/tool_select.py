"""Choose which tool schemas to offer for a request."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import skills
from brain.config.constants import TaskType
from brain.config.edition import studio_module
from brain.utils import cache, session_settings
from brain.utils.workspace_context import get_active_workspace
from tools import toolbox
from tools.registry.tool_registry import WORKSPACE_TOOLS

from .references import kind_of
from .tiers import Scaffold

if TYPE_CHECKING:
    from .runtime import RunLimits

# Most important first: the list is cut to the tier's limit.
_BY_TASK: dict[TaskType, list[str]] = {
    TaskType.CODE: [
        "read_file", "file_patch", "file_write", "file_search", "execute_command", "run_checks",
        "find_symbol", "code_outline", "project_overview", "code_graph", "aislop_scan",
        "list_directory", "web_research", "web_read", "load_skill", "git_diff", "vault_recall",
    ],
    TaskType.ACTIVITY: [
        "web_research", "web_read", "read_file", "file_write", "file_patch", "file_search",
        "execute_command", "list_directory", "time_now", "vault_recall", "vault_write", "load_skill", "extract_files",
    ],
    TaskType.SCHOOL_TASK: ["web_research", "web_read", "read_file", "file_write", "vault_recall", "time_now", "extract_files", "calc"],
    # Small models make arithmetic slips; an exact tool avoids them.
    TaskType.MATH: ["calc", "execute_command", "solve_equation", "stats_describe", "unit_convert", "fraction"],
    TaskType.REASON: ["web_research", "web_read", "read_file", "vault_recall", "load_skill"],
    TaskType.MULTIMODAL: ["read_file", "web_read"],
    # No image model here: a picture is drawn in code (SVG, HTML or canvas), rendered, and shared.
    TaskType.GENERATE_IMG: [
        "style_pick", "file_write", "execute_command", "share_file", "read_file", "load_skill", "file_patch",
        "media_convert", "web_research", "list_directory",
    ],
}

_REFERENCE_TOOLS = ["reference_search", "reference_check"]

# How many of the task's tools always make the cut. A mention of "memory" must
# add memory tools without pushing out the ability to run anything.
_CORE_TOOLS = 8
# Hidden toolbox tools a request's words may pull in, at most.
_MATCHED_TOOLS = 5

# The tool set a chat was last offered, per (session, model). Tools sit in front of the prompt in every
# provider's cache, so a set that changes with each request's wording makes every turn a cache miss.
_STEADY = cache.cache("steady_tools", max_entries=1024, ttl=6 * 3600)

# Extra tools pulled in only when the request talks about them.
_ON_DEMAND: dict[tuple[str, ...], list[str]] = {
    ("vault", "obsidian", "catatan", "note", "ingat", "remember", "memory", "memori", "lupa", "forget"): [
        "memory_remember", "memory_forget", "memory_recall", "vault_search", "vault_read", "vault_write", "vault_recall",
    ],
    ("graph", "graphify", "relasi", "hubungan"): [
        "vault_graph_build", "vault_neighbours", "vault_explain", "graphify_query", "graphify_ingest",
    ],
    ("git", "commit", "diff", "branch"): ["git_status", "git_diff"],
    # Platforms web search reads badly: Agent Reach (subtitles, threads with comments, posts, issues).
    ("youtube", "youtu", "reddit", "subreddit", "twitter", "tweet", "bilibili", "v2ex", "linkedin", "xiaohongshu",
     "xueqiu", "instagram", "facebook", "subtitle", "transkrip", "transcript", "agent reach", "agent-reach",
     "github issue", "pull request", "lowongan", "loker"): ["reach_read", "reach", "reach_status", "reach_manage"],
    # A video's voice: a timed script spoken line by line onto its scenes, or added to a rendered video.
    ("voice over", "voiceover", "isi suara", "suara video", "narasi", "narator", "mic.txt", "dubbing", "tts",
     "naskah suara", "sulih suara", "gemini tts"): ["voice_track", "video_add_voice", "voice_speak", "voice_list"],
    # Asking for something different: more angles than the first idea.
    ("ide", "ideas", "brainstorm", "alternatif", "alternative", "beda", "lain", "variasi", "kreatif", "creative",
     "inovatif", "innovative", "jangan sama", "itu itu aja", "monoton", "cara lain", "pendekatan"): ["think_wider"],
    # Building any screen: a direction first, so an app or a page does not fall back to the same default look.
    ("desain", "design", "tampilan", "landing", "website", "dashboard", "aplikasi", "ui", "frontend", "halaman",
     "blade", "laravel", "react", "vue", "css", "admin", "redesign", "ganti gaya", "style"): ["style_pick", "design_explore"],
    ("hapus", "delete", "pindah", "rename", "move", "folder", "direktori"): [
        "file_move", "file_delete", "dir_create", "file_copy",
    ],
    ("cari file", "find file", "temukan file", "file mana", "which file", "where is", "di mana file", "glob",
     "locate", "semua file", "all files", "file terbaru", "newest", "latest file", "terakhir dibuat"): ["file_find"],
    ("baca semua", "read all", "baca file", "read files", "read the files", "beberapa file", "multiple files",
     "several files", "files"): ["file_read_many"],
    ("copy", "salin", "duplikat", "duplicate", "cadangkan", "backup"): ["file_copy"],
    ("ganti semua", "replace all", "replace", "cari dan ganti", "find and replace", "search and replace",
     "ganti nama", "rename all", "refactor", "di semua file", "across files"): ["file_replace_all"],
    ("zip", "unzip", "arsip", "archive", "kompres", "compress", "ekstrak", "extract"): ["archive"],
    ("ffmpeg", "konversi", "convert", "gif", "webp", "webm", "mp4", "video", "poster", "thumbnail",
     "animasi", "animation"): ["media_convert"],
    ("trading", "trade", "trader", "mt4", "mt5", "metatrader", "forex", "xauusd", "eurusd", "gbpusd", "usdjpy",
     "stop loss", "take profit", "sinyal trading", "trading signal", "scalp", "scalping", "backtest",
     "akun trading", "ekuitas", "open posisi", "posisi trading", "floating"): ["trading_snapshot"],
    ("sudo", "apt", "apt-get", "systemctl", "service ", "root", "permission denied", "artisan", "laravel", "composer",
     "mysql", "mariadb", "postgres", "redis", "nginx", "apache", "php", "npm run dev", "serve", "server lokal",
     "localhost", "port", "terminal", "install paket", "pasang paket"): ["terminal_run", "preview_url"],
    ("preview", "pratinjau", "lihat hasil", "liat hasil", "lihat hasilnya", "liat hasilnya", "link", "jalankan web",
     "jalanin web", "run web", "website", "web app", "flask", "django", "fastapi", "vite", "react", "next",
     "http.server", "html"): ["preview_url", "terminal_run"],
    ("json",): ["json_query"],
    ("pdf", "dokumen", "ekstrak", "extract", "docx", "word", "excel", "pptx", "gambar", "file", "folder"): ["extract_files"],
    ("kirim file", "kirimkan file", "kirim ke chat", "kirimkan", "lampirkan", "attach", "send file", "bagikan", "share",
     "download", "unduh", "mp4", "render", "excel", "csv", "pdf", "gambar", "foto", "laporan"): ["share_file"],
}
# A tool that makes a file is only half the job if the file cannot reach the chat.
_MAKES_FILES = frozenset({"file_write", "execute_command", "media_convert", "archive", "file_patch"})
_SHARE = "share_file"


def _keyword_pattern(keywords: tuple[str, ...]) -> re.Pattern[str]:
    """A keyword must start a word: "file" is in "filenya" but not in "profile", "git" not in "digital"."""
    alternatives = "|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9_])(?:{alternatives})")


# Compiled once: one regex per group instead of a substring scan per keyword per request.
_ON_DEMAND_RE: tuple[tuple[re.Pattern[str], list[str]], ...] = tuple(
    (_keyword_pattern(keywords), names) for keywords, names in _ON_DEMAND.items()
)


@lru_cache(maxsize=512)
def _whole_word(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])")


def _for_model(schema: dict[str, Any]) -> dict[str, Any]:
    """Hide workspace_path. The loop fills it in, and a model that could set it
    could also point a tool outside the session workspace."""
    function = schema.get("function", {})
    parameters = function.get("parameters") or {}
    properties = parameters.get("properties") or {}
    hidden = WORKSPACE_TOOLS.get(function.get("name", ""), "workspace_path")
    if hidden not in properties:
        return schema
    trimmed = {k: v for k, v in properties.items() if k != hidden}
    return {**schema, "function": {**function, "parameters": {**parameters, "properties": trimmed}}}


def _session() -> tuple[list[str], list[str]]:
    """(awake skills, unlocked toolbox tools) of the active session."""
    workspace = get_active_workspace()
    if not workspace:
        return [], []
    settings = session_settings.load(workspace)
    return list(settings.skills), list(settings.tools)


def _skill_tools(user_input: str, active: list[str], task: str) -> list[str]:
    """Tools an awake contextual skill needs, in this session or woken by this request, and the tools
    of the built-in companions (aislop_scan for a web page or a video made in code)."""
    awake = [*active, *skills.woken(user_input, task)]
    picked = [s.name for s in skills.select(user_input, active=awake, task=task)]
    return list(dict.fromkeys(skills.tools_for([*awake, *picked])))


def _named(by_name: dict[str, Any], lowered: str, deferred: frozenset[str]) -> list[str]:
    """Tools the user names. Core names may appear inside words; a hidden tool needs its whole name."""
    named = []
    for name in by_name:
        if name in deferred:
            if _whole_word(name).search(lowered):
                named.append(name)
        elif name in lowered:
            named.append(name)
    return named


def select_tools(
    schemas: list[dict[str, Any]],
    task_type: TaskType,
    user_input: str,
    scaffold: Scaffold,
    disabled: frozenset[str] = frozenset(),
    limits: RunLimits | None = None,
    steady_key: tuple[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return the schemas to offer, sorted by name, capped for the tier.

    The hidden toolbox never rides along by default, not even for a frontier model:
    only the tools this request, an awake skill, or an earlier find_tools call asks for.
    ``steady_key`` ((session, model)) keeps a chat's tool set the same across turns when it can
    (see ``steady``), so the provider's prompt cache survives from one turn to the next.
    """
    by_name = {s.get("function", {}).get("name", ""): s for s in schemas}
    by_name = {name: s for name, s in by_name.items() if name and name not in disabled}
    if limits is not None and limits.only_tools is not None:
        # A run held to a short list gets exactly that list: no skills, no toolbox search, nothing it asks for.
        return [_for_model(by_name[n]) for n in sorted(limits.only_tools) if n in by_name]
    extra = list(limits.extra_tools) if limits is not None else []
    studio_context = studio_module("addons.studio.studio_context")   # optional module: the video Studio
    if studio_context and studio_context.current():
        extra += list(studio_context.STUDIO_TOOLS)   # a turn from the video editor always gets its tools

    if kind_of(user_input):
        extra += _REFERENCE_TOOLS   # work that cites is refused without a search, so the search is always there

    lowered = user_input.lower()
    deferred = toolbox.deferred_names()
    active, unlocked = _session()
    named = _named(by_name, lowered, deferred)
    for_skills = _skill_tools(user_input, active, task_type.value)
    matched = toolbox.match(user_input, limit=_MATCHED_TOOLS)

    if scaffold.max_tools is None:
        asked = {*named, *extra, *for_skills, *unlocked, *matched}
        names = [n for n in by_name if n not in deferred or n in asked]
        names = steady(steady_key, names, by_name, None)
        return [_for_model(by_name[n]) for n in sorted(names)]

    base = _BY_TASK.get(task_type, _BY_TASK[TaskType.ACTIVITY])
    # A tool the user names is always offered, then what an awake skill needs, then
    # the task's core tools and find_tools, then what the request's words pull in,
    # then what this chat unlocked earlier, then the task's remaining tools.
    wanted = [*named, *extra, *for_skills, *base[:_CORE_TOOLS], toolbox.FIND_TOOLS, *matched]
    for pattern, names in _ON_DEMAND_RE:
        if pattern.search(lowered):
            wanted.extend(names)
    wanted.extend(reversed(unlocked))
    wanted.extend(base[_CORE_TOOLS:])

    # dict.fromkeys de-duplicates while keeping the priority order above.
    names = [n for n in dict.fromkeys(wanted) if n in by_name][: scaffold.max_tools]
    if _SHARE in by_name and _SHARE not in names and _MAKES_FILES & set(names):
        # The last name is the least wanted one, so it makes way when the tier is full.
        names = [*names[: scaffold.max_tools - 1], _SHARE] if len(names) >= scaffold.max_tools else [*names, _SHARE]
    # Tools sit ahead of the prompt in provider caches, so a stable order keeps
    # the same set from invalidating the cached prefix.
    names = steady(steady_key, names, by_name, scaffold.max_tools)
    return [_for_model(by_name[n]) for n in sorted(names)]


def steady(key: tuple[str, str] | None, names: list[str], available: dict[str, Any], cap: int | None) -> list[str]:
    """The tool names to offer this turn, kept equal to the chat's last set whenever that loses nothing.

    - This turn's picks are all in the last set: offer the last set again (same bytes, cache hit).
    - Some are new and the union still fits the tier's cap: offer the union, so later turns reuse it.
    - Otherwise: this turn's picks, which become the chat's set.
    A tool that was switched off or removed since leaves the set at once.
    """
    if not key or not key[0]:
        return names
    last = [n for n in (_STEADY.get(key) or []) if n in available]
    wanted = set(names)
    if last and wanted <= set(last):
        chosen = last
    elif last and (cap is None or len(wanted | set(last)) <= cap):
        chosen = sorted(wanted | set(last))
    else:
        chosen = sorted(wanted)
    _STEADY.set(key, chosen)
    return chosen


def toolbox_hint(tools: list[dict[str, Any]]) -> str:
    """One prompt line about the hidden tools, when find_tools is on offer."""
    if not any(t.get("function", {}).get("name") == toolbox.FIND_TOOLS for t in tools):
        return ""
    return "\n\n" + toolbox.groups_line()


def text_tool_protocol(schemas: list[dict[str, Any]]) -> str:
    """How to call tools for a model without native tool calling.

    Many cheap models have no tool support in their API. The loop reads calls from
    their text instead, so they can still do real work.
    """
    if not schemas:
        return ""
    lines = [
        "\n\n[TOOLS] To use a tool, write a block like this and stop. The result comes back in the next message.",
        '```tool:read_file\n{"file_path": "app.py"}\n```',
    ]
    for schema in schemas:
        function = schema.get("function", {})
        parameters = ", ".join((function.get("parameters") or {}).get("properties", {}))
        summary = str(function.get("description", "")).split(". ")[0][:100]
        lines.append(f"- {function.get('name')}({parameters}): {summary}")
    return "\n".join(lines)
