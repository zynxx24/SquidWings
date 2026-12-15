"""
main.py — Agent Router entry point.

Provides a rich interactive terminal IDE with:
- Model selector (switch models interactively)
- Project workspace system (organize projects by date/name)
- File browser / project tree
- File preview & editing from terminal
- AI file read/write/edit authority in active workspace
- Beautiful Rich-powered UI with panels and themes

Usage:
    python main.py chat          # Interactive chat mode (IDE)
    python main.py ask "query"   # One-shot question
    python main.py models        # List available models
    python main.py health        # Check API health
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import os
import re
import shutil
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.tree import Tree

from brain.agent import session_stack
from brain.agent.orchestrator import Orchestrator
from brain.config.constants import ResponseStatus
from brain.config.paths import terminal_format_file
from brain.config.secrets import get_secrets
from brain.config.settings import get_settings
from brain.memory.project_memory import ProjectMemory
from brain.model.connection.api_client import APIClient
from brain.model.registry.model_info import ModelInfo
from brain.model.registry.model_registry import ModelRegistry
from brain.security import sandbox
from brain.security.web_access import is_loopback_host
from brain.utils import cli_ui, daily_brief, platform_compat, repo_update, voice_io
from brain.utils.cli_formatter import (
    SESSION_CODE_TRACKER,
    TerminalFormatConfig,
    TerminalStreamRenderer,
    handle_code_command,
    handle_format_command,
    render_terminal_markdown,
)
from brain.utils.helpers import format_tokens, generate_session_id
from brain.utils.logger import get_logger, quiet_console
from brain.utils.session_settings import PONYTAIL_MODES
from brain.utils.workspace_context import PROJECTS_ROOT, folder_label, set_active_ponytail
from tools.edit_change_file.file_editor import FileEditor
from tools.local_memory import user_profile

logger = get_logger(__name__)
console = Console()

# File extension → syntax language mapping
EXT_LANG_MAP: dict[str, str] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".jsx": "jsx", ".tsx": "tsx", ".json": "json",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
    ".md": "markdown", ".html": "html", ".css": "css",
    ".sh": "bash", ".bash": "bash", ".sql": "sql",
    ".xml": "xml", ".ini": "ini", ".cfg": "ini",
    ".txt": "text", ".env": "bash", ".gitignore": "text",
    ".rs": "rust", ".go": "go", ".java": "java",
    ".c": "c", ".cpp": "cpp", ".h": "c", ".hpp": "cpp",
    ".rb": "ruby", ".php": "php", ".swift": "swift",
    ".kt": "kotlin", ".dart": "dart", ".lua": "lua",
    ".r": "r", ".R": "r", ".csv": "text",
}

# Ignored directories for file browser
IGNORED_DIRS: set[str] = {
    "__pycache__", ".git", ".venv", "venv", "node_modules",
    ".pytest_cache", ".mypy_cache", ".tox", ".eggs",
    "dist", "build", ".egg-info", ".idea", ".vscode",
    ".agent_backups", "vendor", "storage", ".gradle",
}

# Ignored file patterns
IGNORED_FILES: set[str] = {
    ".DS_Store", "Thumbs.db", ".gitkeep",
}



def _flush_stdin_buffer() -> None:
    """Flush any buffered stdin input after AI streaming ends.

    Saat AI streaming teks panjang, user yang tidak sadar masih dalam mode input mungkin menekan
    Enter atau mengetik sesuatu. Tombol itu dibuang supaya prompt berikutnya benar-benar menunggu
    input baru (termios di Linux/Mac, msvcrt di Windows).
    """
    platform_compat.flush_stdin()


def _read_user_input(prompt: str) -> str:
    """Read user input, seamlessly combining multi-line pastes into a single message."""
    # input() rather than console.input(): readline must draw the prompt itself,
    # or arrow keys and history redraw over it.
    first_line = input(prompt)

    is_bracketed_paste = "\x1b[200~" in first_line
    first_line = first_line.replace("\x1b[200~", "").replace("\x1b[201~", "")

    lines = [first_line]

    # Check if more lines are immediately buffered in stdin (multi-line paste)
    timeout = 0.1 if is_bracketed_paste else 0.05
    while platform_compat.stdin_ready(timeout):
        extra_line = sys.stdin.readline()
        if not extra_line:
            break
        cleaned = extra_line.replace("\x1b[200~", "").replace("\x1b[201~", "").rstrip("\r\n")
        lines.append(cleaned)
        if "\x1b[201~" in extra_line:
            break

    total_text = "\n".join(lines).strip()
    if len(lines) > 1 and total_text:
        console.print(f"  [dim cyan]📋 Multi-line paste terdeteksi ({len(lines)} baris)[/dim cyan]")

    return total_text


class _VoiceState:
    """Whether answers are read aloud in this terminal session (/voice on|off)."""

    speak = False


async def _voice_command(arg: str, state: _VoiceState) -> str | None:
    """/voice: record one message and return it as text. /voice on|off|status only return None."""
    caps = voice_io.capabilities()
    if arg in ("on", "off"):
        if arg == "on" and not caps.can_speak:
            console.print(f"  [yellow]Belum bisa membacakan jawaban: {escape(_why_cannot_speak(caps))}[/yellow]")
            return None
        state.speak = arg == "on"
        console.print(f"  [bright_cyan]🔊 Jawaban {'dibacakan' if state.speak else 'tidak dibacakan'}.[/bright_cyan]")
        return None
    if arg in ("status", "?", "help", "-h"):
        ok = lambda flag: "[green]siap[/green]" if flag else "[red]belum[/red]"  # noqa: E731
        console.print(f"  🎙  Bicara ke agent: {ok(caps.can_listen)}  [dim](perekam: {caps.recorder or '-'}, pengenal: {caps.stt or '-'})[/dim]")
        console.print(f"  🔊 Jawaban dibacakan: {ok(caps.can_speak)}  [dim](ElevenLabs key: {'ada' if caps.tts else 'belum'}, pemutar: {caps.player or '-'})[/dim]")
        console.print(f"  [dim]Sekarang: {'membacakan jawaban' if state.speak else 'jawaban tidak dibacakan'}. /voice rekam · /voice on|off[/dim]")
        return None
    if not caps.can_listen:
        console.print(f"  [yellow]Belum bisa mendengar: {escape(_why_cannot_listen(caps))}[/yellow]")
        return None
    if caps.stt == "google":
        console.print("  [dim]Catatan: suara dikirim ke layanan pengenal online Google. Pasang faster-whisper agar lokal.[/dim]")
    console.print(f"  [bold bright_cyan]🎙  Bicara sekarang…[/bold bright_cyan] [dim]tekan Enter kalau sudah (maks {voice_io.MAX_RECORD_SECONDS} detik)[/dim]")
    try:
        heard = await asyncio.to_thread(
            voice_io.listen, input, voice_io.MAX_RECORD_SECONDS, lambda: console.print("  [dim]Mengenali suara…[/dim]")
        )
    except voice_io.VoiceIOError as exc:
        console.print(f"  [yellow]{escape(str(exc))}[/yellow]")
        return None
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.print("  [dim]Rekaman dibatalkan.[/dim]")
        return None
    if not heard:
        console.print("  [yellow]Tidak ada suara yang terdengar. Coba lagi, lebih dekat ke mikrofon.[/yellow]")
        return None
    # The agent can edit files, so a misheard sentence is checked before it is sent.
    console.print(f"  🗣  [white]{escape(heard)}[/white]")
    try:
        answer = input("  Enter = kirim · ketik perbaikan · x = batal  ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if answer.lower() == "x":
        console.print("  [dim]Dibatalkan.[/dim]")
        return None
    return answer or heard


def _why_cannot_listen(caps: voice_io.Capabilities) -> str:
    if caps.recorder is None:
        return "tidak ada perekam. Pasang alsa-utils (arecord) atau pulseaudio-utils (parecord)."
    return "tidak ada pengenal suara. pip install faster-whisper (lokal) atau SpeechRecognition."


def _why_cannot_speak(caps: voice_io.Capabilities) -> str:
    if not caps.tts:
        return "isi ElevenLabs API key di halaman Tim → Kredensial (atau ELEVENLABS_API_KEY di .env)."
    return "tidak ada pemutar audio. Pasang ffmpeg (ffplay) atau mpv."


def _show_brief(store: Any, *, force: bool = False) -> None:
    """The daily brief as Markdown in the terminal. At start-up it appears once a day, and only when there is something to say."""
    try:
        brief = daily_brief.ensure_today(store, force=force)
        if not force and (brief["empty"] or not daily_brief.due()):
            return
        console.print()
        console.print(Panel(Markdown(daily_brief.render(brief)), title="☀ Brief", border_style="bright_cyan", padding=(0, 2)))
        daily_brief.mark_seen(brief["day"])
    except Exception as exc:  # noqa: BLE001 - a brief is a nicety; it must never stop the chat from starting
        logger.warning("[chat_mode] daily brief failed: %s", exc)


async def _speak_reply(text: str) -> None:
    """Read an answer aloud; a failure is a dim note, never an error for the chat."""
    try:
        await voice_io.say(text)
    except voice_io.VoiceIOError as exc:
        console.print(f"  [dim yellow]🔇 {escape(str(exc))}[/dim yellow]")
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.print("  [dim]🔇 Dihentikan.[/dim]")


def _get_provider_theme(provider: str) -> dict[str, str]:
    """Get color theme and icon for a provider prefix."""
    return {"color": "white", "icon": "⚡", "label": provider.upper()}


def _build_project_tree(
    root_path: Path,
    tree: Tree | None = None,
    max_depth: int = 3,
    current_depth: int = 0,
) -> Tree:
    """Recursively build a Rich Tree from the directory.

    Args:
        root_path: Root directory path.
        tree: Parent tree node (or None for root).
        max_depth: Maximum recursion depth.
        current_depth: Current recursion depth.

    Returns:
        Rich Tree object representing the directory structure.
    """
    if tree is None:
        tree = Tree(
            f"[bold bright_cyan]📁 {root_path.name}/[/bold bright_cyan]",
            guide_style="dim cyan",
        )

    if current_depth >= max_depth:
        tree.add("[dim]...[/dim]")
        return tree

    try:
        entries = sorted(
            root_path.iterdir(),
            key=lambda p: (not p.is_dir(), p.name.lower()),
        )
    except PermissionError:
        tree.add("[dim red]⛔ Permission denied[/dim red]")
        return tree

    dirs: list[Path] = []
    files: list[Path] = []

    for entry in entries:
        if entry.name.startswith(".") and entry.name not in (".env", ".env.example", ".gitignore"):
            continue
        if entry.is_dir() and entry.name in IGNORED_DIRS:
            continue
        if entry.is_file() and entry.name in IGNORED_FILES:
            continue

        if entry.is_dir():
            dirs.append(entry)
        else:
            files.append(entry)

    for d in dirs:
        subtree = tree.add(
            f"[bold bright_yellow]📂 {d.name}/[/bold bright_yellow]"
        )
        _build_project_tree(d, subtree, max_depth, current_depth + 1)

    for f in files:
        ext = f.suffix.lower()
        size = f.stat().st_size
        size_str = _format_file_size(size)

        if ext == ".py":
            icon, color = "🐍", "green"
        elif ext in (".js", ".ts", ".jsx", ".tsx"):
            icon, color = "📜", "yellow"
        elif ext in (".yaml", ".yml", ".toml", ".json"):
            icon, color = "⚙️ ", "bright_blue"
        elif ext == ".md":
            icon, color = "📝", "white"
        elif ext in (".html", ".css"):
            icon, color = "🌐", "bright_magenta"
        elif ext in (".txt", ".env", ".gitignore"):
            icon, color = "📄", "dim"
        elif ext in (".png", ".jpg", ".svg", ".webp"):
            icon, color = "🖼️ ", "bright_magenta"
        else:
            icon, color = "📄", "dim white"

        tree.add(
            f"{icon} [{color}]{f.name}[/{color}] [dim]({size_str})[/dim]"
        )

    return tree


def _format_file_size(size: int) -> str:
    """Format file size in human-readable format."""
    if size >= 1_048_576:
        return f"{size / 1_048_576:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _preview_file(file_path: Path, max_lines: int = 50) -> None:
    """Preview a file with syntax highlighting.

    Args:
        file_path: Path to the file.
        max_lines: Maximum number of lines to show.
    """
    if not file_path.exists():
        console.print(f"[red]❌ File not found: {file_path}[/red]")
        return

    if not file_path.is_file():
        console.print(f"[red]❌ Not a file: {file_path}[/red]")
        return

    size = file_path.stat().st_size
    if size > 512_000:
        console.print(f"[yellow]⚠️  File too large to preview ({_format_file_size(size)})[/yellow]")
        return

    ext = file_path.suffix.lower()
    lang = EXT_LANG_MAP.get(ext, "text")

    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        console.print(f"[red]❌ Cannot read file: {escape(str(e))}[/red]")
        return

    lines = content.split("\n")
    total_lines = len(lines)
    truncated = total_lines > max_lines

    if truncated:
        content = "\n".join(lines[:max_lines])

    syntax = Syntax(
        content,
        lexer=lang,
        theme="monokai",
        line_numbers=True,
        word_wrap=True,
    )

    title = f"📄 {file_path.name} ({lang}) [{_format_file_size(size)}]"
    subtitle = f"Showing {min(max_lines, total_lines)} of {total_lines} lines" if truncated else f"{total_lines} lines"

    console.print()
    console.print(Panel(
        syntax,
        title=f"[bold bright_cyan]{title}[/bold bright_cyan]",
        subtitle=f"[dim]{subtitle}[/dim]",
        border_style="cyan",
        padding=(0, 1),
    ))


def _display_model_selector(registry: ModelRegistry, current_model: str | None = None) -> str | None:
    """Display an interactive model selector.

    Shows all available models grouped by provider with capabilities.
    Returns the selected model ID or None if cancelled.

    Args:
        registry: The model registry.
        current_model: Currently active model ID.

    Returns:
        Selected model ID or None.
    """
    models = registry.get_all()

    # Group by provider
    by_provider: dict[str, list[ModelInfo]] = {}
    for m in models:
        provider = m.provider or "unknown"
        by_provider.setdefault(provider, []).append(m)

    console.print()
    console.print(Rule("[bold bright_cyan]🤖 Model Selector[/bold bright_cyan]", style="cyan"))
    console.print()

    all_models: list[ModelInfo] = []
    idx = 1

    for provider, provider_models in sorted(by_provider.items()):
        theme = _get_provider_theme(provider)

        table = Table(
            title=f"{theme['icon']} {theme['label']} Provider ({provider}/)",
            title_style=f"bold {theme['color']}",
            border_style=theme["color"],
            box=box.ROUNDED,
            show_lines=False,
            pad_edge=True,
            expand=True,
        )

        table.add_column("#", style="bold bright_white", width=4, justify="right")
        table.add_column("Model ID", style="bold", min_width=30)
        table.add_column("Display Name", style="bright_white")
        table.add_column("👁️ ", width=3, justify="center")
        table.add_column("🔊", width=3, justify="center")
        table.add_column("🔍", width=3, justify="center")
        table.add_column("🔧", width=3, justify="center")
        table.add_column("🧠", width=3, justify="center")
        table.add_column("Context", justify="right")
        table.add_column("Max Out", justify="right")

        for m in sorted(provider_models, key=lambda x: x.id):
            is_current = m.id == current_model
            marker = " ◀ [bold green]ACTIVE[/bold green]" if is_current else ""
            row_style = "on grey15" if is_current else ""
            model_id_display = f"[bold bright_green]{m.id}[/bold bright_green]" if is_current else m.id

            table.add_row(
                str(idx),
                model_id_display + marker,
                m.display_name,
                "✅" if m.supports_vision else "·",
                "✅" if m.supports_audio else "·",
                "✅" if m.supports_search else "·",
                "✅" if m.supports_tools else "·",
                "✅" if m.supports_reasoning else "·",
                f"[dim]{format_tokens(m.context_window)}[/dim]",
                f"[dim]{format_tokens(m.max_output)}[/dim]",
                style=row_style,
            )
            all_models.append(m)
            idx += 1

        console.print(table)
        console.print()

    console.print(
        "[dim]Legend: 👁️ =Vision  🔊=Audio  🔍=Search  🔧=Tools  🧠=Reasoning[/dim]"
    )
    console.print()

    # Get user selection
    try:
        choice = console.input(
            "[bold bright_cyan]Select model number (or 'c' to cancel): [/bold bright_cyan]"
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return None

    if choice.lower() in ("c", "cancel", ""):
        return None

    try:
        choice_idx = int(choice) - 1
        if 0 <= choice_idx < len(all_models):
            selected = all_models[choice_idx]
            return selected.id
        else:
            console.print("[red]❌ Invalid selection[/red]")
            return None
    except ValueError:
        # Try matching by model ID directly
        for m in all_models:
            if choice in m.id:
                return m.id
        console.print("[red]❌ Invalid selection[/red]")
        return None


def _display_file_browser(target_path: Path, title: str | None = None) -> None:
    """Show the file browser with tree view.

    Args:
        target_path: Directory path to show.
        title: Optional custom header title.
    """
    display_title = title or f"📁 {target_path.name}"
    console.print()
    console.print(Rule(f"[bold bright_cyan]{display_title}[/bold bright_cyan]", style="cyan"))
    console.print()

    tree = _build_project_tree(target_path, max_depth=4)
    console.print(Panel(
        tree,
        title=f"[bold bright_cyan]{display_title}[/bold bright_cyan]",
        subtitle=f"[dim]{target_path}[/dim]",
        border_style="cyan",
        padding=(1, 2),
    ))
    console.print()


def _display_workspace_list(workspace_dir: Path, active_workspace: Path | None) -> None:
    """Display list of all workspace projects grouped by date/name."""
    projects = sorted([p for p in workspace_dir.iterdir() if p.is_dir()]) if workspace_dir.exists() else []

    console.print()
    console.print(Rule("[bold bright_cyan]📁 Workspace Projects[/bold bright_cyan]", style="cyan"))
    console.print()

    if not projects:
        console.print(Panel(
            "[yellow]Belum ada proyek di folder workspace/projects/.[/yellow]\n\n"
            "Buat proyek baru dengan perintah:\n"
            "  [bold cyan]/tree YYYYMMDD-namaproyek[/bold cyan] (contoh: [cyan]/tree 20261009-appcash[/cyan])",
            title="[bold yellow]Workspace Masih Kosong[/bold yellow]",
            border_style="yellow",
            padding=(1, 2),
        ))
        return

    table = Table(
        title="📂 Daftar Proyek di workspace/projects/",
        title_style="bold bright_cyan",
        border_style="cyan",
        box=box.ROUNDED,
        expand=True,
    )
    table.add_column("#", style="bold", width=4, justify="right")
    table.add_column("Project Folder", style="bold bright_white", min_width=25)
    table.add_column("Status", width=12, justify="center")
    table.add_column("Files", width=8, justify="right")
    table.add_column("Size", width=10, justify="right")
    table.add_column("Modified", style="dim", justify="right")

    for i, p in enumerate(projects, 1):
        is_active = active_workspace and p.resolve() == active_workspace.resolve()
        status = "[bold green]▶ ACTIVE[/bold green]" if is_active else "[dim]—[/dim]"
        files = [f for f in p.rglob("*") if f.is_file() and not any(part in IGNORED_DIRS for part in f.parts)]
        file_count = len(files)
        total_size = sum(f.stat().st_size for f in files)
        try:
            mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except Exception:
            mtime = "—"

        row_style = "on grey15" if is_active else ""
        table.add_row(
            str(i),
            f"📁 {p.name}",
            status,
            str(file_count),
            _format_file_size(total_size),
            mtime,
            style=row_style,
        )

    console.print(table)
    console.print(
        "[dim]Beralih / buat proyek baru: [bold cyan]/tree <nama-proyek>[/bold cyan] "
        "(contoh: [cyan]/tree 20261009-appcash[/cyan])[/dim]\n"
    )


def _is_safe_rel_path(rel_path: str) -> bool:
    """Validate that a parsed relative path is a real file path, not prose/regex garbage.

    Blocks:
    - Empty or whitespace-only
    - Path traversal (../)
    - Absolute paths
    - Paths > 200 chars (Errno 36: File name too long)
    - Paths containing markdown/regex noise: |, <, >, *, \\n, \\, backtick, #
    - Paths with multiple consecutive spaces (prose, not filenames)
    - Paths starting with punctuation that indicates prose: (, ), [, ], {, }
    - Paths containing common prose indicators: ' — ', ' | ', '...'
    """
    if not rel_path or not rel_path.strip():
        return False
    if len(rel_path) > 200:
        return False
    if rel_path.startswith("/") or rel_path.startswith("~"):
        return False
    if ".." in rel_path.split("/"):
        return False
    # Block markdown/regex noise characters
    banned_chars = set('|<>*\\`#\n\r\t"\'')
    if banned_chars & set(rel_path):
        return False
    # Block prose-like paths (multiple spaces, ellipsis, em-dash)
    if "  " in rel_path or "..." in rel_path or " — " in rel_path:
        return False
    # Block paths starting with brackets/parens (prose fragments)
    if rel_path[0] in "()[]{}!?;:,":
        return False
    # Each path component must be reasonable
    for part in rel_path.split("/"):
        if not part:
            continue
        # Component with spaces must end in known extension
        if " " in part:
            valid_ext = (
                ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".json",
                ".md", ".txt", ".yaml", ".yml", ".sh", ".toml", ".cfg", ".ini",
                ".xml", ".csv", ".sql", ".env", ".php", ".rb", ".go", ".rs",
                ".java", ".kt", ".swift", ".c", ".cpp", ".h", ".hpp",
                ".vue", ".svelte", ".scss", ".less", ".lock", ".blade.php",
            )
            if not any(part.endswith(ext) for ext in valid_ext):
                return False
    return True


def _apply_workspace_changes(workspace_path: Path, response_text: str) -> list[str]:
    """Parse and automatically apply file changes from AI response into workspace."""
    if not workspace_path.exists() or not workspace_path.is_dir():
        return []

    editor = FileEditor(backup_before_edit=True)
    actions: list[str] = []

    # 1. Parse replace blocks: ```replace:<path>\n<<<<<<< SEARCH\n...\n=======\n...\n>>>>>>>\n```
    replace_pattern = re.compile(
        r"```replace:([^\n]+)\s*\n<<<<<<<\s*SEARCH\n(.*?)\n=======\n(.*?)\n>>>>>>>\s*```",
        re.DOTALL
    )
    for match in replace_pattern.finditer(response_text):
        rel_path = match.group(1).strip()
        if not _is_safe_rel_path(rel_path):
            logger.warning(f"[workspace] Skipped replace — invalid path: {rel_path!r}")
            continue
        target = match.group(2)
        replacement = match.group(3)
        file_path = workspace_path / rel_path
        if not file_path.resolve().is_relative_to(workspace_path.resolve()):
            logger.warning(f"[workspace] Skipped — {rel_path!r} leads outside the project (symlink)")
            continue

        try:
            res = editor.replace_content(file_path, target, replacement)
            if res.success:
                actions.append(f"✏️  Replaced in: {rel_path}")
                console.print(f"  [bold green]✅ Applied replace in:[/bold green] [cyan]{rel_path}[/cyan]")
            else:
                console.print(f"  [yellow]⚠️  Replace notice for {rel_path}: {res.message}[/yellow]")
        except Exception as e:
            console.print(f"  [red]❌ Replace error in {escape(str(rel_path))}: {escape(str(e))}[/red]")

    # 2. Parse file blocks: ```file:<path>\ncontent\n```
    file_pattern_1 = re.compile(r"```file:([^\n]+)\n(.*?)```", re.DOTALL)
    for match in file_pattern_1.finditer(response_text):
        rel_path = match.group(1).strip()
        if not _is_safe_rel_path(rel_path):
            logger.warning(f"[workspace] Skipped file block — invalid path: {rel_path!r}")
            continue
        content = match.group(2)
        file_path = workspace_path / rel_path
        if not file_path.resolve().is_relative_to(workspace_path.resolve()):
            logger.warning(f"[workspace] Skipped — {rel_path!r} leads outside the project (symlink)")
            continue
        try:
            res = editor.create_file(file_path, content, overwrite=True)
            actions.append(f"💾 Saved: {rel_path} ({res.lines_changed} lines)")
            console.print(f"  [bold green]✅ Saved file:[/bold green] [cyan]{rel_path}[/cyan] [dim]({res.lines_changed} lines)[/dim]")
        except Exception as e:
            console.print(f"  [red]❌ File write error {escape(str(rel_path))}: {escape(str(e))}[/red]")

    # 3. Parse headers: ### File: <path>\n```lang\ncontent\n``` or **File:** <path>\n```lang\ncontent\n```
    file_pattern_2 = re.compile(
        r"(?:###\s*File:|\*\*File:\*\*)\s*([^\n\*\#]+?)\s*\n```[a-zA-Z0-9_\-\.]*\n(.*?)```",
        re.DOTALL
    )
    for match in file_pattern_2.finditer(response_text):
        rel_path = match.group(1).strip().strip("`").strip("*")
        if not _is_safe_rel_path(rel_path):
            logger.warning(f"[workspace] Skipped header file — invalid path: {rel_path!r}")
            continue
        content = match.group(2)
        file_path = workspace_path / rel_path
        if not file_path.resolve().is_relative_to(workspace_path.resolve()):
            logger.warning(f"[workspace] Skipped — {rel_path!r} leads outside the project (symlink)")
            continue
        # A heading over a code block is how answers quote a piece of a file, too: it may start a new
        # file, never replace one that exists (that takes a ```file: or ```replace: block, or a tool).
        if file_path.exists():
            console.print(f"  [dim]↷ {escape(rel_path)} sudah ada; potongan di jawaban tidak menimpanya.[/dim]")
            continue
        try:
            res = editor.create_file(file_path, content, overwrite=True)
            actions.append(f"💾 Saved: {rel_path} ({res.lines_changed} lines)")
            console.print(f"  [bold green]✅ Saved file:[/bold green] [cyan]{rel_path}[/cyan] [dim]({res.lines_changed} lines)[/dim]")
        except Exception as e:
            console.print(f"  [red]❌ File write error {escape(str(rel_path))}: {escape(str(e))}[/red]")

    return actions



# Notes about files uploaded with /upload, put in front of the next message so the agent knows they are there.
_UPLOAD_NOTES: list[str] = []


def _upload_command(arg: str) -> None:
    """/upload <path>: the same intake as the web and Telegram (a ZIP is scanned, a skill installed)."""
    from brain.utils import intake
    from brain.utils.workspace_context import get_active_workspace

    source = Path(arg.strip().strip("'\"")).expanduser()
    if not arg.strip() or not source.is_file():
        console.print("[yellow]Pakai: /upload <path file>  (contoh: /upload ~/Downloads/skill.zip)[/yellow]")
        return
    workspace = get_active_workspace()
    if not workspace:
        console.print("[yellow]Belum ada folder chat. Kirim satu pesan dulu, lalu /upload lagi.[/yellow]")
        return
    try:
        received = intake.accept(Path(workspace), source.name, source.read_bytes())
    except (OSError, ValueError) as exc:
        console.print(f"[red]Gagal mengunggah: {escape(str(exc))}[/red]")
        return
    style = "red" if received.blocked else "green"
    console.print(f"[{style}]{escape(received.note)}[/{style}]")
    _UPLOAD_NOTES.append(received.note)


def _shared_now() -> set[str]:
    from brain.utils import shared_files
    from brain.utils.workspace_context import get_active_workspace

    workspace = get_active_workspace()
    return set(shared_files.shared(workspace)) if workspace else set()


def _show_shared_files(before: set[str]) -> None:
    """Files the agent shared this turn: where they are, and an HTML file as an app to open."""
    from brain.utils import app_links, shared_files
    from brain.utils.workspace_context import get_active_workspace

    workspace = get_active_workspace()
    if not workspace:
        return
    for relative in sorted(set(shared_files.shared(workspace)) - before):
        path = shared_files.resolve(workspace, relative)
        if path is None:
            continue
        console.print(f"[bold]📎 {escape(path.name)}[/bold] [dim]{escape(str(path))}[/dim]")
        if app_links.is_app(path):
            try:
                token = app_links.publish(path)
            except (OSError, ValueError) as exc:
                console.print(f"   [dim]tidak bisa dibuka sebagai aplikasi: {escape(str(exc))}[/dim]")
                continue
            port = int(os.getenv("WEB_PORT", "8080") or 8080)
            if _port_open(port):
                console.print(f"   [green]Buka aplikasi:[/green] http://127.0.0.1:{port}{app_links.path_for(token)}")
            else:
                console.print(f"   [green]Buka di browser:[/green] {path.resolve().as_uri()}")


def _port_open(port: int) -> bool:
    import socket

    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _handle_ide_command(
    cmd: str,
    registry: ModelRegistry,
    project_root: Path,
    workspace_dir: Path,
    current_model: str | None,
    active_workspace: Path | None,
    terminal_config: TerminalFormatConfig | None = None,
    terminal_cfg_path: Path | None = None,
) -> tuple[bool, str | None, Path | None]:
    """Handle IDE slash commands.

    Args:
        cmd: The command string (without leading /).
        registry: Model registry.
        project_root: Project root path.
        workspace_dir: Root directory for workspace projects.
        current_model: Currently selected model.
        active_workspace: Currently active project workspace.

    Returns:
        Tuple of (was_handled, new_model_id_or_None, new_workspace_or_None).
    """
    parts = cmd.strip().split(maxsplit=1)
    command = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if command in ("model", "models", "m"):
        if arg.lower() == "auto":
            console.print("\n[bold green]✅ Mode Auto:[/bold green] [dim]autopilot memilih model termurah yang andal per permintaan[/dim]")
            return True, "", active_workspace        # "" = Auto (no model locked)
        if arg:
            if registry.get(arg) is None:
                console.print(f"[yellow]Model tidak dikenal: {escape(arg)}. Ketik /model untuk daftar, atau /model auto.[/yellow]")
                return True, None, active_workspace
            selected: str | None = arg
        else:
            selected = _display_model_selector(registry, current_model)
        if selected:
            console.print(f"\n[bold green]✅ Model dipilih:[/bold green] {escape(selected)} "
                          "[dim](dikunci: kalau error, alasannya ditampilkan dan tidak diganti otomatis)[/dim]")
        return True, selected, active_workspace

    elif command in ("upload", "unggah"):
        _upload_command(arg)
        return True, None, active_workspace

    elif command == "cache":
        from brain.utils import cache as cache_registry

        if arg.lower() == "clear":
            console.print(f"[green]✓ {cache_registry.clear()} entri cache dihapus[/green]")
            return True, None, active_workspace
        rows = [c for c in cache_registry.stats() if c["entries"] or c["hits"] or c["misses"]]
        if not rows:
            console.print("[dim]Cache masih kosong di sesi terminal ini.[/dim]")
            return True, None, active_workspace
        table = Table(box=box.SIMPLE, title="Cache")
        for col in ("Nama", "Entri", "Hit", "Miss", "Hit rate"):
            table.add_column(col, justify="left" if col == "Nama" else "right")
        for row in rows:
            rate = f"{row['hit_rate']:.0%}" if row["hit_rate"] is not None else "-"
            table.add_row(row["name"], f"{row['entries']}/{row['max']}", str(row["hits"]), str(row["misses"]), rate)
        console.print(table)
        return True, None, active_workspace

    elif command in ("tree", "t", "files", "browse", "ls"):
        if arg:
            # Handle root/all view
            if arg.lower() in ("all", "root", ".", "--all"):
                _display_file_browser(project_root, title=f"Agent Root ({project_root.name})")
                return True, None, active_workspace

            # User specified project name: e.g. /tree 20261009-appcash
            target = _project_path(workspace_dir, arg)
            if target is None:
                console.print(f"[yellow]Nama proyek tidak valid: {escape(arg)}[/yellow]")
                return True, None, active_workspace
            is_new = not target.exists()
            target.mkdir(parents=True, exist_ok=True)

            if is_new:
                console.print(f"[bold bright_green]✨ Proyek baru dibuat: workspace/projects/{target.name}[/bold bright_green]")
                console.print(f"[dim]📁 Path: {target}[/dim]")
                console.print("[dim]🤖 AI sekarang memiliki akses penuh untuk baca, buat, edit, dan replace file di sini.[/dim]")
            else:
                console.print(f"[bold bright_cyan]📁 Beralih ke proyek: workspace/projects/{target.name}[/bold bright_cyan]")

            _display_file_browser(target, title=f"Workspace: {target.name}")
            return True, None, target
        else:
            # No argument passed:
            if active_workspace and active_workspace.exists():
                _display_file_browser(active_workspace, title=f"Workspace: {active_workspace.name}")
                console.print(
                    f"[dim]💡 Workspace aktif: [bold cyan]{active_workspace.name}[/bold cyan] | "
                    f"Gunakan [cyan]/tree <nama-proyek>[/cyan] untuk beralih, atau [cyan]/tree all[/cyan] untuk lihat root.[/dim]\n"
                )
                return True, None, active_workspace
            else:
                # Show list of existing projects in workspace/
                projects = sorted([p for p in workspace_dir.iterdir() if p.is_dir()]) if workspace_dir.exists() else []
                if projects:
                    _display_workspace_list(workspace_dir, active_workspace)
                else:
                    console.print("[dim]Belum ada proyek di workspace. Menampilkan root agent:[/dim]")
                    _display_file_browser(project_root, title=f"Agent Root ({project_root.name})")
                    console.print(
                        "[dim]💡 Buat proyek baru dengan: [bold cyan]/tree YYYYMMDD-namaproyek[/bold cyan] "
                        "(contoh: [cyan]/tree 20261009-appcash[/cyan])[/dim]\n"
                    )
                return True, None, active_workspace

    elif command in ("ws", "workspace", "project"):
        if not arg or arg.lower() in ("list", "ls"):
            _display_workspace_list(workspace_dir, active_workspace)
            return True, None, active_workspace
        elif arg.lower() in ("none", "exit", "close", "clear"):
            console.print("[yellow]Workspace dinonaktifkan. Mode general agent.[/yellow]")
            return True, None, None
        else:
            # Switch / create workspace
            target = _project_path(workspace_dir, arg)
            if target is None:
                console.print(f"[yellow]Nama proyek tidak valid: {escape(arg)}[/yellow]")
                return True, None, active_workspace
            target.mkdir(parents=True, exist_ok=True)
            console.print(f"[bold bright_cyan]📁 Proyek aktif: workspace/projects/{target.name}[/bold bright_cyan]")
            _display_file_browser(target, title=f"Workspace: {target.name}")
            return True, None, target

    elif command in ("view", "cat", "open", "v"):
        if not arg:
            console.print("[yellow]⚠️  Usage: /view <file_path>[/yellow]")
            return True, None, active_workspace
        file_path = Path(arg)
        if not file_path.is_absolute():
            # Check active workspace first
            if active_workspace and (active_workspace / file_path).exists():
                file_path = active_workspace / file_path
            else:
                file_path = project_root / file_path
        _preview_file(file_path)
        return True, None, active_workspace

    elif command in ("create", "touch", "new"):
        if not arg:
            console.print("[yellow]⚠️  Usage: /create <filename>[/yellow]")
            return True, None, active_workspace
        base_dir = (active_workspace if active_workspace else workspace_dir / "default").resolve()
        target_file = (base_dir / arg.strip()).resolve()
        if not target_file.is_relative_to(base_dir) or target_file == base_dir:
            console.print("[yellow]⚠️  File harus berada di dalam proyek aktif.[/yellow]")
            return True, None, active_workspace
        # Shown from the project: runtime data lives outside the checkout, so no path to the checkout applies.
        shown = escape(f"{base_dir.name}/{target_file.relative_to(base_dir).as_posix()}")
        try:
            target_file.parent.mkdir(parents=True, exist_ok=True)
            if target_file.exists():
                console.print(f"[yellow]⚠️  File sudah ada: {shown}[/yellow]")
            else:
                target_file.write_text("", encoding="utf-8")
                console.print(f"[bold green]✅ File dibuat: {shown}[/bold green]")
        except OSError as exc:
            console.print(f"[yellow]⚠️  File tidak bisa dibuat: {escape(str(exc))}[/yellow]")
        return True, None, active_workspace

    elif command in ("help", "h", "?"):
        _display_help()
        return True, None, active_workspace

    elif command in ("status", "info", "i"):
        _display_status(registry, current_model, project_root, active_workspace)
        return True, None, active_workspace

    elif command in ("stack", "sesi", "session"):
        _display_stack("")
        return True, None, active_workspace

    elif command == "ponytail":
        _display_stack(arg)
        return True, None, active_workspace

    elif command in ("memory", "mem", "memori"):
        _display_memory(arg, active_workspace)
        return True, None, active_workspace

    elif command in ("sandbox", "doctor"):
        _display_doctor()
        return True, None, active_workspace

    elif command in ("search", "find", "grep", "s"):
        if not arg:
            console.print("[yellow]⚠️  Usage: /search <pattern>[/yellow]")
            return True, None, active_workspace
        search_root = active_workspace if active_workspace else project_root
        _search_files(search_root, arg)
        return True, None, active_workspace

    elif command in ("code", "c"):
        cfg = terminal_config or TerminalFormatConfig()
        cfg_path = terminal_cfg_path or terminal_format_file()
        handle_code_command(arg, console, cfg, SESSION_CODE_TRACKER, cfg_path)
        return True, None, active_workspace

    elif command in ("format", "fmt"):
        cfg = terminal_config or TerminalFormatConfig()
        cfg_path = terminal_cfg_path or terminal_format_file()
        handle_format_command(arg, console, cfg, cfg_path)
        return True, None, active_workspace

    elif command in ("theme",):
        cfg = terminal_config or TerminalFormatConfig()
        cfg_path = terminal_cfg_path or terminal_format_file()
        handle_format_command(f"theme {arg}".strip(), console, cfg, cfg_path)
        return True, None, active_workspace

    elif command in ("md", "markdown"):
        cfg = terminal_config or TerminalFormatConfig()
        if not arg or arg.lower() in ("render", "view", "show"):
            if SESSION_CODE_TRACKER.last_full_response:
                console.print("\n[bold cyan]📖 Render Ulang Markdown Respons Terakhir:[/bold cyan]\n")
                render_terminal_markdown(
                    SESSION_CODE_TRACKER.last_full_response,
                    console=console,
                    config=cfg,
                    tracker=SESSION_CODE_TRACKER,
                )
            else:
                console.print("[yellow]⚠️  Belum ada respons AI yang tersimpan di sesi ini.[/yellow]")
        else:
            cfg_path = terminal_cfg_path or terminal_format_file()
            handle_format_command(f"md {arg}".strip(), console, cfg, cfg_path)
        return True, None, active_workspace

    return False, None, active_workspace


def _display_help() -> None:
    """Display the available commands, grouped by what they are for."""
    sections = [
        ("Proyek", [
            ("/tree <nama>", "Buka atau buat proyek, misalnya /tree 20261009-appcash"),
            ("/tree, /t", "Struktur file proyek aktif, atau daftar proyek"),
            ("/tree all", "Struktur seluruh repository agent"),
            ("/ws [nama], /workspace", "Daftar proyek, atau pindah proyek"),
            ("/create <file>", "Buat file baru di proyek aktif"),
            ("/view <file>, /v", "Lihat isi file"),
            ("/search <pola>, /s", "Cari file berdasarkan nama"),
        ]),
        ("Model", [
            ("/model, /m", "Pilih model (dikunci: error ditampilkan, tidak diganti otomatis)"),
            ("/model auto", "Mode Auto: model termurah yang andal per permintaan"),
            ("/model <id>", "Langsung pakai model itu"),
            ("/cache [clear]", "Statistik cache (hit, miss), atau kosongkan"),
            ("/status, /info, /i", "Model, proyek, sandbox, dan provider aktif"),
        ]),
        ("Memori", [
            ("/memory", "Lihat apa yang diingat tentang kamu dan proyek ini"),
            ("/memory add <teks>", "Ingat sesuatu di semua proyek"),
            ("/memory forget <teks>", "Hapus yang salah atau sudah usang"),
        ]),
        ("Sesi ini", [
            ("/stack", "Folder, vault, graph, skor aislop, dan memori milik chat ini"),
            ("/ponytail <off|lite|full|ultra>", "Ganti mode Ponytail untuk chat ini"),
        ]),
        ("Keamanan", [
            ("/sandbox", "Uji isolasi perintah agent (sama dengan: python main.py doctor)"),
        ]),
        ("Tampilan", [
            ("/code [1|min|full|copy]", "Lipat, buka, atau salin blok kode"),
            ("/format", "Atur Markdown, tema, dan tampilan thinking"),
            ("/theme <nama>", "Tema syntax highlighting (monokai, dracula, nord, ...)"),
            ("/md", "Tampilkan ulang jawaban terakhir sebagai Markdown"),
            ("/paste", "Tempel teks beberapa baris"),
        ]),
        ("Suara", [
            ("/voice", "Rekam pesan lewat mikrofon, cek hasilnya, lalu kirim"),
            ("/voice on|off", "Bacakan jawaban dengan ElevenLabs (perlu API key)"),
            ("/voice status", "Apa yang sudah siap: perekam, pengenal suara, pemutar"),
        ]),
        ("Chat", [
            ("/chats", "Chat terakhir: [terminal] dan [web], dengan judul dari AI"),
            ("/chats <nomor>", "Lanjutkan chat itu di proyek aktif"),
            ("/brief", "Ringkasan sejak kemarin: yang dikerjakan dan yang masih menggantung"),
            ("/help, /h, /?", "Bantuan ini"),
            ("clear", "Hapus riwayat obrolan sesi ini"),
            ("/exit, exit, q", "Keluar"),
        ]),
    ]
    table = Table(box=box.SIMPLE, expand=True, show_header=False, pad_edge=False)
    table.add_column(style="bold bright_green", min_width=26, no_wrap=True)
    table.add_column(style="white")
    for title, commands in sections:
        table.add_row(f"[bold bright_cyan]{title}[/bold bright_cyan]", "")
        for command, description in commands:
            table.add_row(f"  {command}", description)
        table.add_section()
    console.print()
    console.print(table)


def _display_memory(arg: str, active_workspace: Path | None) -> None:
    """Show or change what the agent remembers."""
    project = ProjectMemory.for_path(active_workspace)
    action, _, text = arg.partition(" ")
    action = action.lower()
    text = text.strip()

    if action == "add" and text:
        if user_profile.remember(text):
            console.print(f"[green]✓ diingat[/green] {escape(text)}")
        else:
            console.print("[yellow]Tidak disimpan: sudah ada, atau terlihat seperti kredensial.[/yellow]")
        return
    if action == "forget" and text:
        removed = user_profile.forget(text) + (project.forget(text) if project else 0)
        console.print(f"[green]✓ {removed} item dihapus[/green]" if removed else "[dim]Tidak ada yang cocok.[/dim]")
        return

    profile = user_profile.entries()
    console.print()
    console.print("[bold bright_cyan]Tentang kamu[/bold bright_cyan] [dim](semua proyek)[/dim]")
    if profile:
        for line in profile:
            console.print(f"  • {escape(line)}")
    else:
        console.print("  [dim]Belum ada. Coba: ingat: saya memakai pnpm[/dim]")
    console.print()
    label = active_workspace.name if active_workspace else "tidak ada proyek aktif"
    console.print(f"[bold bright_cyan]Proyek[/bold bright_cyan] [dim]({escape(label)})[/dim]")
    summary = project.summary() if project else ""
    if summary:
        console.print(escape(summary.replace("[MEMORY]\n", "").replace("\n[/MEMORY]", "")))
    else:
        console.print("  [dim]Belum ada.[/dim]")
    console.print()


def _display_stack(arg: str) -> None:
    """Show what this chat owns, or change its Ponytail mode."""
    stack = session_stack.current()
    if stack is None:
        console.print("[dim]Belum ada sesi aktif.[/dim]")
        return
    if arg:
        if arg not in PONYTAIL_MODES:
            console.print(f"[yellow]Mode tidak dikenal. Pilih: {', '.join(PONYTAIL_MODES)}[/yellow]")
            return
        stack.update(ponytail=arg)
        set_active_ponytail(arg)
        console.print(f"[green]✓ Ponytail sesi ini: {arg}[/green]")
        return
    info = stack.status()
    graph = info["graphify"]
    slop = info["aislop"]
    last = slop.get("last") or {}
    memory = info["memory"]
    graph_text = f"{graph.get('nodes', 0)} node" if graph.get("built") else "belum dibangun"
    rows = [
        ("Folder", info["folder"]),
        ("Ponytail", info["ponytail"]["mode"]),
        ("Graphify", graph_text if graph["installed"] else "belum terpasang"),
        ("aislop", (f"skor {last.get('score')}" if last else "belum dipindai") if slop["installed"] else "belum terpasang"),
        ("Vault", f"{info['vault']['notes']} catatan"),
        ("Memori", f"{memory['decisions']} keputusan, {memory['facts']} fakta, {memory['files']} file"),
    ]
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column(style="dim")
    table.add_column()
    for label, value in rows:
        table.add_row(label, escape(str(value)))
    console.print()
    console.print("[bold bright_cyan]Sesi ini[/bold bright_cyan]")
    console.print(table)


def _display_doctor() -> bool:
    """Try to break out of the sandbox and show what happened."""
    console.print()
    console.print("[bold bright_cyan]Uji sandbox[/bold bright_cyan]")
    results = sandbox.self_check()
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column(width=2)
    table.add_column()
    table.add_column(style="dim")
    for check, passed, detail in results:
        table.add_row("[green]✓[/green]" if passed else "[red]✗[/red]", escape(check), escape(detail))
    console.print(table)
    healthy = all(passed for _, passed, _ in results)
    if healthy:
        console.print("[green]Sandbox bekerja.[/green]")
    else:
        console.print("[red]Ada yang gagal. Kirim output ini untuk diperiksa.[/red]")
    for backend in (sandbox.BACKEND_BWRAP, sandbox.BACKEND_DOCKER):
        works, detail = sandbox.probe(backend)
        console.print(f"[dim]{backend}: {'tersedia' if works else 'tidak tersedia'} ({escape(detail)})[/dim]")
    console.print()
    return healthy


def _display_status(
    registry: ModelRegistry,
    current_model: str | None,
    project_root: Path,
    active_workspace: Path | None = None,
) -> None:
    """Display session status info."""
    model_info = registry.get(current_model) if current_model else None
    theme = _get_provider_theme(model_info.provider) if model_info else {"icon": "❓", "color": "white"}

    status_lines: list[str] = []
    status_lines.append(f"[bold]Current Model:[/bold]     {theme.get('icon', '❓')} [bold {theme.get('color', 'white')}]{current_model or 'auto (router)'}[/]")

    if active_workspace:
        status_lines.append(f"[bold]Active Workspace:[/bold]  📁 [bold bright_green]workspace/projects/{active_workspace.name}[/bold bright_green]")
    else:
        status_lines.append("[bold]Active Workspace:[/bold]  [dim]None (gunakan /tree YYYYMMDD-namaproyek)[/dim]")

    if model_info:
        caps: list[str] = []
        if model_info.supports_vision:
            caps.append("👁️  Vision")
        if model_info.supports_audio:
            caps.append("🔊 Audio")
        if model_info.supports_search:
            caps.append("🔍 Search")
        if model_info.supports_tools:
            caps.append("🔧 Tools")
        if model_info.supports_reasoning:
            caps.append("🧠 Reasoning")
        status_lines.append(f"[bold]Capabilities:[/bold]      {', '.join(caps) if caps else 'None'}")
        status_lines.append(f"[bold]Context Window:[/bold]    {format_tokens(model_info.context_window)}")
        status_lines.append(f"[bold]Max Output:[/bold]        {format_tokens(model_info.max_output)}")
        status_lines.append(f"[bold]Thinking:[/bold]          {model_info.thinking_format or 'N/A'}")

    status_lines.append(f"[bold]Sandbox:[/bold]           {cli_ui.sandbox_label()}")
    status_lines.append(f"[bold]Project Root:[/bold]      {project_root}")
    status_lines.append(f"[bold]Total Models:[/bold]      {registry.count}")

    # Count by provider
    providers: dict[str, int] = {}
    for m in registry.get_all():
        p = m.provider or "unknown"
        providers[p] = providers.get(p, 0) + 1
    provider_str = " · ".join(f"{p}: {c}" for p, c in sorted(providers.items()))
    status_lines.append(f"[bold]Providers:[/bold]         {provider_str}")

    console.print()
    console.print(Panel(
        "\n".join(status_lines),
        title="[bold bright_cyan]📊 Session Status[/bold bright_cyan]",
        border_style="cyan",
        padding=(1, 2),
    ))
    console.print()


def _search_files(root: Path, pattern: str, max_results: int = 30) -> None:
    """Search for files by name pattern.

    Args:
        root: Root directory to search.
        pattern: Search pattern (substring match).
        max_results: Maximum results to show.
    """
    results: list[Path] = []
    pattern_lower = pattern.lower()

    for path in root.rglob("*"):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.is_file() and pattern_lower in path.name.lower():
            results.append(path)
        if len(results) >= max_results:
            break

    if not results:
        console.print(f"[yellow]No files matching '{pattern}' found in {root.name}.[/yellow]")
        return

    table = Table(
        title=f"🔍 Search Results for '{pattern}' in {root.name}",
        title_style="bold bright_cyan",
        border_style="cyan",
        box=box.ROUNDED,
    )
    table.add_column("#", style="bold", width=4, justify="right")
    table.add_column("File", style="bright_green")
    table.add_column("Path", style="dim")
    table.add_column("Size", style="dim", justify="right")

    for i, f in enumerate(results, 1):
        rel = f.relative_to(root)
        table.add_row(
            str(i),
            f.name,
            str(rel.parent),
            _format_file_size(f.stat().st_size),
        )

    console.print()
    console.print(table)
    console.print(f"[dim]Found {len(results)} file(s). Use /view <path> to preview.[/dim]")
    console.print()


async def process_input(
    user_input: str,
    session_id: str,
    orchestrator: Orchestrator,
    stream: bool = True,
    override_model: str | None = None,
    active_workspace: Path | None = None,
    terminal_config: TerminalFormatConfig | None = None,
    persist: bool = True,
) -> str:
    """Run one turn through the orchestrator and show it in the terminal.

    All agent behaviour lives in the orchestrator, so the CLI, the web chat, and
    team runs behave the same. This function only draws what happens, and writes
    files from fenced blocks in the reply when a workspace is open.

    Returns:
        The final response text.
    """
    cfg = terminal_config or TerminalFormatConfig()
    stack = session_stack.enter(session_id, active_workspace)

    def new_renderer() -> TerminalStreamRenderer:
        return TerminalStreamRenderer(console=console, config=cfg, tracker=SESSION_CODE_TRACKER)

    renderer = new_renderer()
    activity = cli_ui.Activity(console)
    showed_text = False
    started = time.monotonic()

    def on_content(chunk: str) -> None:
        nonlocal showed_text
        activity.stop()
        showed_text = True
        renderer.on_content_chunk(chunk)

    def on_thinking(chunk: str) -> None:
        # The spinner shows progress, so hidden thinking prints nothing of its own.
        if cfg.thinking_display in ("collapsed", "hide"):
            renderer.thinking_buffer.append(chunk)
            activity.update(f"Berpikir ({sum(len(c) for c in renderer.thinking_buffer)} karakter)")
            return
        activity.stop()
        renderer.on_thinking_chunk(chunk)

    def on_reset() -> None:
        # A terminal cannot unprint, so mark where the corrected answer starts.
        nonlocal renderer, showed_text
        activity.stop()
        renderer.finish("")
        renderer = new_renderer()
        if showed_text:
            console.print("\n  [yellow]↻ Jawaban diperbarui setelah pemeriksaan:[/yellow]\n")
        showed_text = False
        activity.start("Memperbaiki")

    def on_event(event: dict[str, Any]) -> None:
        nonlocal renderer
        kind = event.get("type")
        if kind == "route":
            console.print(cli_ui.route_line(
                str(event.get("task_type")), str(event.get("difficulty")), str(event.get("model")),
                reason=str(event.get("reason") or ""), locked=bool(event.get("locked")),
            ))
            activity.start("Menunggu model")
        elif kind == "remembered":
            for item in event.get("items") or []:
                console.print(f"[green]✓ diingat[/green] [dim]{escape(str(item))}[/dim]")
        elif kind == "tool" and event.get("phase") == "start" or kind == "tool" and event.get("phase") == "prepare":
            activity.stop()
            renderer.finish("")
            renderer = new_renderer()
            activity.start(cli_ui.describe_tool(str(event.get("name")), str(event.get("detail") or "")))
        elif kind == "tool":
            activity.stop()
            console.print(cli_ui.tool_line(
                str(event.get("name")), str(event.get("detail") or ""), bool(event.get("ok")),
                int(event.get("ms") or 0), str(event.get("error") or ""), str(event.get("meta") or ""),
            ))
            activity.start("Menunggu model")
        elif kind == "status":
            if event.get("note"):
                activity.stop()
                console.print(f"  [yellow]•[/yellow] [dim]{escape(str(event.get('text') or ''))}[/dim]")
                activity.start("Menunggu model")
            else:
                activity.update(str(event.get("text") or ""))

    # What the AI changes in the folder this turn, as in the web chat: the IDE shows it and can undo it.
    from brain.utils import file_history

    folder = getattr(stack, "workspace", None)
    history = file_history.FileHistory(folder) if folder else None
    history_started = 0.0
    if history is not None:
        try:
            history_started = await asyncio.to_thread(history.begin)
        except OSError:
            history = None
    try:
        response = await orchestrator.process(
            user_input=user_input,
            session_id=session_id,
            override_model=override_model,
            model_locked=override_model is not None,   # a model chosen with /model or --model stays the model
            stream=stream,
            on_content_chunk=on_content if stream else None,
            on_thinking_chunk=on_thinking if stream else None,
            on_reset=on_reset,
            on_event=on_event,
            persist=persist,
        )
    finally:
        activity.stop()
        changed = None
        if history is not None:
            try:
                changed = await asyncio.to_thread(history.end, history_started, user_input, session_id)
            except OSError:
                changed = None
        if changed is not None:
            stats = changed.public()
            console.print(f"  [dim]↳ {len(changed.changes)} file diubah AI (+{stats['added']} −{stats['removed']}); "
                          "lihat atau urungkan di IDE (Alt+6 di web)[/dim]")

    if response.status == ResponseStatus.ERROR:
        renderer.finish("")
        cli_ui.error_panel(console, response.content)
        return response.content

    renderer.finish(response.content)
    if not showed_text:
        render_terminal_markdown(response.content, console=console, config=cfg, tracker=SESSION_CODE_TRACKER)

    console.print()
    console.print(cli_ui.result_line(response, time.monotonic() - started))

    if stack.workspace.is_dir():
        actions = _apply_workspace_changes(stack.workspace, response.content)
        if actions:
            console.print(f"[dim]{len(actions)} file dari jawaban diterapkan ke proyek[/dim]")
            project = ProjectMemory.for_path(stack.workspace)
            if project:
                project.record_file_actions(actions)

    return response.content


def _project_path(root: Path, name: str) -> Path | None:
    """The folder for a project name, or None if the name points outside ``root``."""
    clean = name.strip().strip("/").replace("workspace/projects/", "").replace("workspace/", "")
    target = (root / clean).resolve()
    return target if clean and target != root.resolve() and target.is_relative_to(root.resolve()) else None


def _start_project(root: Path, session_id: str, requested: str | None = None) -> tuple[Path, bool]:
    """Open the folder a CLI session works in, as soon as it starts.

    Returns:
        The folder, and whether it was created just for this session. Such a
        folder is removed at exit if the session never used it.
    """
    target = _project_path(root, requested) if requested else None
    if requested and target is None:
        console.print(f"[yellow]Nama proyek tidak valid: {escape(requested)}. Membuat proyek baru.[/yellow]")
    if target is None:
        stamp = datetime.datetime.now().strftime("%Y%m%d")
        target = root / f"{stamp}-{session_id.removeprefix('sess-')[:6]}"
    is_new = not target.exists()
    target.mkdir(parents=True, exist_ok=True)
    return target, is_new and not requested


def _remove_if_unused(folder: Path) -> None:
    """Delete a session's auto-created project if nothing happened in it."""
    with contextlib.suppress(OSError):
        has_files = any(not item.name.startswith(".") for item in folder.iterdir())
        if not has_files and ProjectMemory(folder).state.get("turn_count", 0) == 0:
            shutil.rmtree(folder)


def _start_terminal_naming(orchestrator: Orchestrator, session_id: str, text: str) -> asyncio.Task[str | None] | None:
    """Tag the chat ``[terminal]`` and, on its first message, ask a cheap model for a title."""
    try:
        store = orchestrator.conversation_store
        store.set_source(session_id, "terminal")
        if store.needs_ai_title(session_id) is not True or text.startswith("/"):
            return None
        return asyncio.create_task(orchestrator.title_for(text))
    except Exception as exc:  # noqa: BLE001 - naming must never stop a chat
        logger.debug(f"[chat_mode] chat naming skipped: {exc}")
        return None


async def _finish_terminal_naming(
    orchestrator: Orchestrator, session_id: str, task: asyncio.Task[str | None], project: Path | None
) -> Path | None:
    """Keep the AI's title and, for a project made for this session, rename it ``[terminal] <title>``.

    Returns the project's new folder, or None when it kept its place.
    """
    try:
        title = await asyncio.wait_for(task, timeout=5)
    except Exception:  # noqa: BLE001 - slow or failed: the quick title stays, the next message asks again
        task.cancel()
        return None
    store = orchestrator.conversation_store
    if title:
        store.set_title(session_id, title, ai=True)
    if project is None or not project.is_dir():
        return None
    name = folder_label("terminal", store.get_session_meta(session_id).get("title", ""))
    target = project.parent / name
    k = 1
    while target.exists() and target.resolve() != project.resolve():
        k += 1
        target = project.parent / f"{name} {k}"
    if target == project:
        return None
    try:
        project.rename(target)
    except OSError as exc:
        logger.warning(f"[chat_mode] could not rename project to {target.name}: {exc}")
        return None
    return target


@contextlib.contextmanager
def _ctrl_c_stops(turn: asyncio.Future[Any]) -> Any:
    """While a turn runs, Ctrl+C stops that turn and nothing else.

    ``asyncio.run`` only turns the first Ctrl+C into a cancel; every later one raises
    KeyboardInterrupt from the signal handler and quits the whole CLI. At the prompt
    the usual handler is back, so Ctrl+C there still exits.
    """
    loop = asyncio.get_running_loop()
    installed = False
    with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):   # Windows, or not the main thread
        loop.add_signal_handler(signal.SIGINT, turn.cancel)
        installed = True
    try:
        yield
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGINT)


# Notices from the background update check, shown before the next prompt (not mid-typing).
_update_notices: list[str] = []


async def chat_mode(project: str | None = None) -> None:
    """Interactive chat REPL that works inside a project folder from the start.

    Args:
        project: Project to open. Without one, the session gets a new project.
    """
    settings = get_settings()
    secrets = get_secrets()

    # One orchestrator: the same agent the web chat and team runs use.
    api_client = APIClient(
        settings.api_base_url, secrets.api_key, int(settings.timeout_seconds)
    )
    orchestrator = Orchestrator.from_settings(settings, api_client=api_client)
    registry = orchestrator.registry
    conversation_store = orchestrator.conversation_store

    # Auto-fetch /models from every provider and register everything, so new
    # models appear without editing config.
    synced = await api_client.sync_all_models(registry)
    logger.info(f"[main] Auto-synced models: {synced}")

    session_id = generate_session_id()
    project_root = settings.project_root

    # Terminal CLI Formatting Config (Markdown, Minimizer, Custom Theme)
    terminal_cfg_path = terminal_format_file()
    terminal_config = TerminalFormatConfig.load(terminal_cfg_path)

    # Workspace directory
    workspace_dir = PROJECTS_ROOT
    workspace_dir.mkdir(parents=True, exist_ok=True)
    # An explicit SQUIDWINGS_WORKSPACE wins over the projects folder.
    configured = os.getenv("SQUIDWINGS_WORKSPACE", "").strip()
    if configured:
        started_in, auto_project = Path(configured), False
    else:
        started_in, auto_project = _start_project(workspace_dir, session_id, project)
    active_workspace: Path | None = started_in

    # Track user-selected model override
    override_model: str | None = None
    voice = _VoiceState()

    cli_ui.enable_line_editing()
    cli_ui.banner(
        console,
        models=registry.count,
        providers=sorted({m.provider or "unknown" for m in registry.get_all()}),
        session_id=session_id,
        project=started_in,
    )
    conversation_store.set_source(session_id, "terminal")
    if daily_brief.enabled():
        _show_brief(conversation_store)

    try:
        while True:
            console.print()

            session_stack.enter(session_id, active_workspace)
            chat_name = "" if conversation_store.needs_ai_title(session_id) else conversation_store.label(session_id)
            console.print(cli_ui.context_line(override_model, active_workspace, chat_name))
            while _update_notices:
                console.print(_update_notices.pop(0))
            try:
                user_input = _read_user_input(cli_ui.PROMPT)
            except (EOFError, KeyboardInterrupt):
                break

            user_input = user_input.strip()
            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit", "q", "keluar", "/exit", "/quit", "/q", "/keluar"):
                break
            if user_input.lower() == "clear":
                conversation_store.clear_session(session_id)
                console.print("[dim]Histori obrolan berhasil dibersihkan. ✨[/dim]")
                continue

            # Dedicated multi-line paste command
            if user_input.lower() in ("/paste", "/multi", "/multiline"):
                console.print("\n  [bold cyan]📋 Mode Multi-line / Paste Aktif[/bold cyan]")
                console.print("  [dim]Paste teks Anda di bawah ini, lalu ketik [bold white]END[/bold white] di baris baru untuk kirim (atau Ctrl+D):[/dim]\n")
                paste_lines = []
                try:
                    while True:
                        line = input()
                        if line.strip() == "END":
                            break
                        paste_lines.append(line)
                except (EOFError, KeyboardInterrupt):
                    pass
                user_input = "\n".join(paste_lines).strip()
                if not user_input:
                    console.print("  [yellow]Paste dibatalkan (teks kosong).[/yellow]")
                    continue
                console.print(f"  [dim green]✓ {len(paste_lines)} baris berhasil dimuat. Mengirim ke AI...[/dim green]")

            # Recent chats, and picking one up again
            elif user_input.lower().split(" ")[0] in ("/chats", "/chat", "/resume"):
                chats = conversation_store.list_sessions()[:20]
                _, _, pick = user_input.partition(" ")
                if pick.strip().isdigit() and 1 <= int(pick) <= len(chats):
                    session_id = chats[int(pick) - 1]["session_id"]
                    session_stack.enter(session_id, active_workspace)
                    console.print(f"[bright_cyan]↺ Melanjutkan {escape(conversation_store.label(session_id))}[/bright_cyan]")
                elif pick.strip():
                    console.print(f"[yellow]Tidak ada chat nomor {escape(pick.strip())}. Lihat /chats.[/yellow]")
                else:
                    cli_ui.chats_table(console, chats, session_id)
                continue

            elif user_input.lower() in ("/brief", "/ringkasan"):
                _show_brief(conversation_store, force=True)
                continue

            # Talk to the agent, or have its answers read aloud
            elif user_input.lower().split(" ")[0] in ("/voice", "/suara"):
                spoken = await _voice_command(user_input.partition(" ")[2].strip().lower(), voice)
                if not spoken:
                    continue
                user_input = spoken

            # Handle IDE slash commands
            elif user_input.startswith("/"):
                try:
                    handled, new_model, new_ws = _handle_ide_command(
                        user_input[1:],
                        registry,
                        project_root,
                        workspace_dir,
                        override_model,
                        active_workspace,
                        terminal_config,
                        terminal_cfg_path,
                    )
                except Exception as exc:  # noqa: BLE001 - one failing command must not end the whole chat
                    logger.exception("slash command failed")
                    console.print(f"[red]Perintah gagal: {escape(f'{type(exc).__name__}: {exc}')}[/red]")
                    continue
                if handled:
                    if new_model is not None:
                        override_model = new_model or None   # "" from /model auto means no model locked
                    if new_ws != active_workspace:
                        active_workspace = new_ws
                    continue
                if re.fullmatch(r"/[A-Za-z][\w-]*", user_input.split()[0]):
                    # A typo must not cost a model call; a path ("/etc/hosts ...") still goes to the model.
                    console.print(f"[yellow]Perintah {escape(user_input.split()[0])} tidak ada. "
                                  "Ketik /help untuk daftar perintah.[/yellow]")
                    continue

            if _UPLOAD_NOTES:
                user_input = "\n".join(f"[Unggahan] {note}" for note in _UPLOAD_NOTES) + "\n\n" + user_input
                _UPLOAD_NOTES.clear()
            shared_before = _shared_now()

            # "[terminal] <title>": the AI names the chat (at most 28 characters) while it answers
            title_task = _start_terminal_naming(orchestrator, session_id, user_input)

            # Process the message
            console.print()
            reply = ""
            try:
                turn = asyncio.ensure_future(process_input(
                    user_input=user_input,
                    session_id=session_id,
                    orchestrator=orchestrator,
                    stream=settings.stream_enabled,
                    override_model=override_model,
                    active_workspace=active_workspace,
                    terminal_config=terminal_config,
                ))
                with _ctrl_c_stops(turn):
                    reply = await turn
            except (KeyboardInterrupt, asyncio.CancelledError):
                # Ctrl+C must not print a traceback or kill the session. Note
                # that CancelledError and KeyboardInterrupt are BaseException
                # subclasses, so a plain ``except Exception`` would miss them.
                logger.info("[chat_mode] turn interrupted by user")
                console.print()
                console.print("[dim]⏹ Dihentikan (Ctrl+C). Sesi tetap aktif.[/dim]")
            except Exception as proc_err:
                logger.exception(f"[chat_mode] Unhandled error during process_input: {proc_err}")
                cli_ui.error_panel(console, str(proc_err))

            _show_shared_files(shared_before)

            if voice.speak and reply:
                await _speak_reply(reply)

            # ──── AI SELESAI ────────────────────────────────────────────────
            # Flush stdin buffer: buang semua keystroke yang tidak sengaja
            # diketik user selama AI sedang streaming (jeda panjang).
            # Tanpa ini, Enter/karakter yang terketik saat streaming akan
            # langsung dikonsumsi console.input() berikutnya → re-trigger.
            _flush_stdin_buffer()

            if title_task is not None:
                # Only the folder made for this session is renamed, never a project the user opened.
                own = started_in if auto_project and active_workspace == started_in else None
                renamed = await _finish_terminal_naming(orchestrator, session_id, title_task, own)
                if renamed is not None and active_workspace == started_in:
                    started_in = active_workspace = renamed
                    session_stack.enter(session_id, active_workspace)
                if renamed is not None or not conversation_store.needs_ai_title(session_id):
                    console.print(f"[dim]🏷  {escape(conversation_store.label(session_id))}[/dim]")
    finally:
        if auto_project:
            _remove_if_unused(started_in)
        # The client may already be mid-teardown when the user interrupts the
        # loop; a second interrupt here would replace a clean exit with a
        # traceback.
        try:
            await orchestrator.close()
        except (KeyboardInterrupt, asyncio.CancelledError):
            logger.info("[chat_mode] client close interrupted")
        except Exception as exc:  # noqa: BLE001 - shutdown must not raise
            logger.warning("[chat_mode] client close failed: %s", exc)
        console.print("\n[dim]Goodbye! 👋[/dim]")


async def list_models_cmd() -> None:
    """List all available models with rich display."""
    settings = get_settings()

    # Load from config
    ModelRegistry.reset_singleton()
    registry = ModelRegistry()
    registry.load_from_config(settings.models_config_path)

    # Also try to fetch from API
    try:
        secrets = get_secrets()
        async with APIClient(settings.api_base_url, secrets.api_key) as client:
            raw_models = await client.list_models()
        api_model_ids = {m["id"] for m in raw_models}
        if raw_models:
            registry.register_from_api_models(raw_models)
    except Exception:
        raw_models = []
        api_model_ids = set()

    models = registry.get_all()

    # Group by provider
    by_provider: dict[str, list[ModelInfo]] = {}
    for m in models:
        by_provider.setdefault(m.provider or "unknown", []).append(m)

    console.print()
    console.print(Rule("[bold bright_cyan]🤖 Available Models[/bold bright_cyan]", style="cyan"))
    console.print()

    for provider, provider_models in sorted(by_provider.items()):
        theme = _get_provider_theme(provider)

        table = Table(
            title=f"{theme['icon']} {theme['label']} Provider ({provider}/)",
            title_style=f"bold {theme['color']}",
            border_style=theme["color"],
            box=box.ROUNDED,
            show_lines=False,
            expand=True,
        )

        table.add_column("Model ID", style="bold")
        table.add_column("Display Name")
        table.add_column("Vision", width=6, justify="center")
        table.add_column("Audio", width=6, justify="center")
        table.add_column("Video", width=6, justify="center")
        table.add_column("Search", width=6, justify="center")
        table.add_column("Tools", width=6, justify="center")
        table.add_column("Thinking", width=16)
        table.add_column("Context", justify="right")
        table.add_column("Max Out", justify="right")

        for m in sorted(provider_models, key=lambda x: x.id):
            api_status = "🟢" if m.id in api_model_ids else "⚪"

            table.add_row(
                f"{api_status} {m.id}",
                m.display_name,
                "✅" if m.supports_vision else "❌",
                "✅" if m.supports_audio else "❌",
                "✅" if m.supports_video else "❌",
                "✅" if m.supports_search else "❌",
                "✅" if m.supports_tools else "❌",
                m.thinking_format or "—",
                format_tokens(m.context_window),
                format_tokens(m.max_output),
            )

        console.print(table)
        console.print()

    console.print(f"[dim]Total: {len(models)} models across {len(by_provider)} providers[/dim]")
    console.print("[dim]🟢 = Available via API  ⚪ = Config only[/dim]")
    console.print()


async def health_cmd() -> None:
    """Check API health."""
    settings = get_settings()
    secrets = get_secrets()

    async with APIClient(settings.api_base_url, secrets.api_key) as client:
        healthy = await client.health_check()

    if healthy:
        console.print("[green]✅ API is healthy[/green]")
    else:
        console.print("[red]❌ API is not responding[/red]")


async def fetch_models_cmd() -> None:
    """List what the configured endpoint offers."""
    settings = get_settings()
    secrets = get_secrets()
    console.print()
    console.print(Rule(f"[bold]Model dari {settings.api_base_url}[/bold]"))
    console.print()
    async with APIClient(settings.api_base_url, secrets.api_key) as client:
        try:
            models = await client.list_models()
        except Exception as e:
            console.print(f"[bold red]❌ Failed to connect to API:[/bold red] {e}")
            return

    table = Table(title=f"{len(models)} model", box=box.ROUNDED)
    table.add_column("Model ID", style="bold")
    table.add_column("Owned By")
    table.add_column("Vision", width=6, justify="center")
    table.add_column("Tools", width=6, justify="center")
    table.add_column("Context", justify="right")
    table.add_column("Max Out", justify="right")
    for m in sorted(models, key=lambda x: x.get("id", "")):
        caps = m.get("capabilities", {})
        ctx = m.get("context_length") or caps.get("contextWindow", 0)
        max_out = m.get("max_completion_tokens") or caps.get("maxOutput", 0)
        table.add_row(str(m.get("id")), str(m.get("owned_by", "")), "✅" if caps.get("vision") else "—",
                      "✅" if caps.get("tools") else "—", format_tokens(ctx), format_tokens(max_out))
    console.print(table)


async def ask_cmd(question: str, model: str | None = None) -> None:
    """One-shot question mode.

    Args:
        question: The question to ask.
        model: Optional model override.
    """
    settings = get_settings()
    secrets = get_secrets()

    api_client = APIClient(
        settings.api_base_url, secrets.api_key, int(settings.timeout_seconds)
    )
    orchestrator = Orchestrator.from_settings(settings, api_client=api_client)
    await api_client.sync_all_models(orchestrator.registry)

    terminal_config = TerminalFormatConfig.load(terminal_format_file())
    workspace = os.getenv("SQUIDWINGS_WORKSPACE", "").strip()

    try:
        # One-shot: nothing to carry over, so it stays out of chat history.
        await process_input(
            user_input=question,
            session_id=generate_session_id(),
            orchestrator=orchestrator,
            stream=False,
            override_model=model,
            active_workspace=Path(workspace) if workspace else None,
            terminal_config=terminal_config,
            persist=False,
        )
    finally:
        await orchestrator.close()


def _update_cmd() -> int:
    """``python main.py update``: pull the newest version now, even with AUTO_UPDATE off."""
    console.print("[dim]Memeriksa versi terbaru di GitHub…[/dim]")
    result = repo_update.update()
    if result.updated:
        console.print(f"[bold green]✓ Diperbarui:[/bold green] {escape(result.message)}")
        console.print("[dim]Jalankan ulang aplikasi untuk memakai versi baru.[/dim]")
        return 0
    if result.status == "current":
        console.print(f"[green]✓ Sudah versi terbaru[/green] [dim]({escape(result.message)})[/dim]")
        return 0
    console.print(f"[yellow]Tidak diperbarui:[/yellow] {escape(result.message)}")
    return 1


def _tools_cmd(action: str, names: list[str]) -> int:
    """``python main.py tools [install ...]``: what the media tools can use, and installing what is missing."""
    from brain.utils import toolkit

    def show() -> list[dict[str, Any]]:
        entries = toolkit.status()
        table = Table(box=box.SIMPLE_HEAD, show_lines=False)
        for column in ("", "Program", "Versi", "Dari", "Untuk"):
            table.add_column(column)
        for e in entries:
            mark = "[green]✓[/green]" if e["ready"] else ("[dim]·[/dim]" if e["optional"] else "[red]✗[/red]")
            table.add_row(mark, e["label"], e["version"] or "-", e["source"] or "-", e["purpose"])
        console.print(table)
        for e in entries:
            if not e["ready"]:
                label = f"{e['label']} (opsional)" if e["optional"] else e["label"]
                console.print(f"  [yellow]{escape(label)}[/yellow]: {escape(e.get('note', 'belum terpasang'))}")
                console.print(f"    [dim]{escape(e['install'])}[/dim]")
        return entries

    if action == "status":
        entries = show()
        return 0 if all(e["ready"] or e["optional"] for e in entries) else 1
    # No name: what is missing and required. "all": everything missing, the optional programs too.
    everything = names == ["all"]
    wanted = [] if everything else names
    if not wanted:
        wanted = [e["key"] for e in toolkit.status() if not e["ready"] and (everything or not e["optional"])
                  and e["key"] != "homebrew"]
    unknown = [n for n in wanted if n not in toolkit.BY_KEY]
    if unknown:
        console.print(f"[red]Tidak dikenal: {', '.join(unknown)}[/red]. Pilih: {', '.join(toolkit.BY_KEY)}")
        return 2
    if not wanted:
        console.print("[green]✓ Semua sudah terpasang.[/green]" if everything else
                      "[green]✓ Semua yang wajib sudah terpasang.[/green] Yang opsional: tools install all")
        return 0
    failed = 0
    for key in wanted:
        console.print(f"[cyan]Memasang {key}…[/cyan]")
        result = toolkit.install(key)
        if result["ok"]:
            console.print(f"  [green]✓ {key} {escape(result.get('version', ''))}[/green]")
            continue
        failed += 1
        console.print(f"  [yellow]✗ {escape(result.get('error', 'gagal'))}[/yellow]")
        hint = result.get("manual") or result.get("output")
        if hint:
            console.print(f"    [dim]{escape(hint)}[/dim]")
    console.print()
    show()
    return 1 if failed else 0


def _run_async(coro_fn: Callable[..., Any], *fn_args: Any, **fn_kwargs: Any) -> None:
    """Run a coroutine function and exit quietly when the user hits Ctrl+C.

    Without this, ``asyncio.run`` lets ``KeyboardInterrupt`` bubble out of
    ``main()`` and Python prints a full traceback for what is a normal way to
    quit a CLI.
    """
    try:
        asyncio.run(coro_fn(*fn_args, **fn_kwargs))
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("[main] interrupted by user")
        console.print("\n[dim]⏹ Dihentikan.[/dim]")


TRADING_LOG = "trading-server.log"
SYSCTL_PORT_80 = "sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80"


def _start_trading_backend() -> tuple[Any, str]:
    """Start the trading server (port 80, where MT4's EA reports) next to the web server.

    Returns the child process (None when not started) and a line for the start panel. Without
    it the trading page still opens, from the web server, but without the EA's data.
    """
    import subprocess

    from addons.trading.web.trading_server import (
        DEFAULT_PORT,
        code_is_stale,
        port_problem,
        prepare_port,
    )

    problem = port_problem("127.0.0.1", DEFAULT_PORT)
    replaced = False
    if problem and "already in use" in problem:
        import asyncio

        from web.server import trading_server_running

        if not asyncio.run(trading_server_running()):
            return None, ("[yellow]⚠ Port 80 dipakai program lain. Halaman Trading memakai panel server web "
                          "(tanpa data EA MT4).[/yellow]")
        if code_is_stale(DEFAULT_PORT) is False:
            return None, "[bold green]✔ Trading (EA MT4):[/bold green] server trading port 80 sudah jalan (kode terbaru)"
        # An older copy, left from an earlier start, would keep running yesterday's code: replace it.
        problem = prepare_port("127.0.0.1", DEFAULT_PORT, say=lambda text: console.print(f"[dim]{text}[/dim]"), interactive=False)
        replaced = problem is None
    elif problem:
        # Not allowed yet: open port 80 once with sudo, here in the terminal, then carry on.
        problem = prepare_port("127.0.0.1", DEFAULT_PORT, say=lambda text: console.print(f"[yellow]{text}[/yellow]"))
    if problem is None:
        from brain.config.paths import log_file

        log = log_file(TRADING_LOG).open("ab")
        try:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "trading"],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                cwd=str(Path(__file__).resolve().parent),
            )
        finally:
            log.close()
        return proc, (f"[bold green]✔ Trading (EA MT4):[/bold green] [underline]http://127.0.0.1/trading[/underline] "
                      f"{'[dim](server lama diganti)[/dim] ' if replaced else ''}[dim](log: data/logs/{TRADING_LOG})[/dim]")
    if "already in use" in problem or "belum berhenti" in problem:
        return None, f"[yellow]⚠ {problem}[/yellow]"
    if not platform_compat.IS_LINUX:
        return None, f"[yellow]⚠ {problem} Halaman Trading memakai panel server web (tanpa data EA MT4).[/yellow]"
    return None, ("[yellow]⚠ Linux belum mengizinkan port 80, jadi halaman Trading memakai panel server web "
                  f"(tanpa data EA MT4).[/yellow]\n[dim]  Untuk EA MT4, jalankan sekali lalu start ulang: {SYSCTL_PORT_80}[/dim]")


def _stop_child(proc: Any) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()


def _choose_web_port(host: str, port: int, strict: bool = False, replace: bool = False,
                     ask: Callable[[str], str] | None = None) -> int | None:
    """The port the web server can use: ``port``, or a free one after it. None means do not start.

    A busy port used to fail only after everything had loaded ("[Errno 98] address already in
    use"). Now: another SquidWings on it can be replaced (``--replace``, or chosen at the prompt);
    anything else moves to the next free port, unless ``--strict-port``.
    """
    from brain.utils import ports

    if ports.port_free(host, port):
        return port
    holder = ports.holder(host, port)
    alternative = ports.next_free_port(host, port)
    console.print(f"[yellow]⚠ Port {port} sedang dipakai {holder.describe()}.[/yellow]")
    stop_hint = platform_compat.stop_hint(holder.pid) if holder.pid else platform_compat.find_port_hint(port)

    if strict:
        console.print(f"[red]Tidak jalan karena --strict-port.[/red] Bebaskan port-nya dulu ({stop_hint}) "
                      f"atau pakai --port {alternative or port + 1}.")
        return None

    can_replace = holder.squidwings and (holder.pid is not None or bool(holder.unit))
    if can_replace and not replace and ask is None and sys.stdin.isatty():
        ask = console.input
    if can_replace and not replace and ask is not None:
        console.print(f"  [bold]1[/bold]  Pakai port {alternative} (Enter)" if alternative else "  [dim]1  Tidak ada port kosong di dekatnya[/dim]")
        console.print(f"  [bold]2[/bold]  Matikan SquidWings lama lalu pakai port {port}")
        console.print("  [bold]3[/bold]  Batal")
        try:
            choice = ask("Pilih [1/2/3]: ").strip() or "1"
        except (EOFError, KeyboardInterrupt):
            choice = "3"
        if choice == "3":
            return None
        replace = choice == "2"

    if replace and can_replace:
        console.print(f"[dim]Menghentikan SquidWings lama ({holder.describe()})...[/dim]")
        if ports.stop(holder.pid, port, host, unit=holder.unit):
            console.print(f"[green]✔ Port {port} bebas.[/green]")
            return port
        console.print(f"[yellow]Server lama belum berhenti. Coba sendiri: {stop_hint}[/yellow]")
    elif replace:
        console.print("[yellow]--replace hanya menghentikan server SquidWings; port ini dipakai program lain.[/yellow]")

    if alternative is None:
        console.print(f"[red]Port {port + 1}-{port + ports.MAX_TRIES} juga terpakai.[/red] Bebaskan port {port} ({stop_hint}) "
                      "atau pilih yang lain dengan --port.")
        return None
    console.print(f"[green]→ Pindah ke port {alternative}.[/green] [dim]Untuk tetap di {port}: {stop_hint}, "
                  "atau jalankan dengan --replace.[/dim]")
    if holder.squidwings:
        console.print("[dim]Dua server SquidWings memakai folder data yang sama; sebaiknya matikan salah satunya.[/dim]")
    return alternative


def _reach_cmd(action: str, target: str) -> int:
    """Agent Reach from the terminal. Logging in to a platform is `agent-reach login <channel>`, run by the user."""
    import json as _json

    from brain.utils import agent_reach

    if action == "install":
        console.print("[cyan]Memasang Agent Reach dari GitHub (uv tool install), lalu channel bawaannya...[/cyan]")
        result = agent_reach.install()
    elif action == "update":
        result = agent_reach.update()
    elif action in {"add", "remove"}:
        if not target:
            console.print(f"[yellow]Sebutkan platformnya: python main.py reach {action} reddit[/yellow]")
            return 2
        result = agent_reach.explain(agent_reach.run([action, target], timeout=agent_reach.SETUP_TIMEOUT))
    elif action == "read":
        if not target:
            console.print("[yellow]Sebutkan link-nya: python main.py reach read https://youtu.be/...[/yellow]")
            return 2
        result = agent_reach.read(target)
    else:
        result = {"installed": agent_reach.installed(), "version": agent_reach.version(),
                  "latest": agent_reach.latest_release(),
                  "doctor": agent_reach.run(["doctor"], timeout=120) if agent_reach.installed() else None}
    report = result.get("report") if isinstance(result, dict) else None
    if report:
        console.print(report)
    console.print_json(_json.dumps({k: v for k, v in result.items() if k != "report"}, ensure_ascii=False, default=str))
    ok = result.get("ok", result.get("installed", False))
    return 0 if ok else 1


def _addon_cmd(action: str, names: list[str]) -> int:
    """``addon list``, ``addon install <name>`` (packages + switch on), ``addon enable`` (switch on only),
    ``addon remove <name>`` (switch off; files and data stay)."""
    from addons import manager

    if action not in ("list", "install", "enable", "remove"):
        code = 0
        for name in names or []:
            ok, lines = manager.run_command(name, action)
            for line in lines:
                console.print(f"  {escape(line)}" if ok else f"[red]✗ {name}: {escape(line)}[/red]")
            code = code or (0 if ok else 1)
        if not names:
            console.print(f"[red]Sebutkan add-on-nya, misalnya: python main.py addon {action} osint[/red]")
            return 1
        return code
    if action == "list" or not names:
        for item in manager.status():
            state = "[green]aktif[/green]" if item["on"] else "[dim]mati[/dim]"
            missing = f"  [yellow]program belum ada: {', '.join(item['missing_programs'])}[/yellow]" if item["missing_programs"] else ""
            console.print(f"  {item['name']:<9} {state}  {item['description']}{missing}")
        console.print("\n[dim]python main.py addon install <nama>   pasang dan nyalakan\n"
                      "python main.py addon remove <nama>    matikan (file dan data tetap)[/dim]")
        return 0
    code = 0
    for name in names:
        if action == "remove":
            result = manager.remove(name)
        else:
            result = manager.install(name, deps=action == "install")
        if not result.get("ok"):
            console.print(f"[red]✗ {name}: {result.get('error') or 'gagal'}[/red]")
            for step in result.get("steps", []):
                if not step["ok"]:
                    console.print(f"  [red]{step['step']}[/red]\n{escape(step['log'])}")
            code = 1
            continue
        for step in result.get("steps", []):
            mark = "[green]✓[/green]" if step["ok"] else "[yellow]![/yellow]"
            console.print(f"  {mark} {step['step']}" + ("" if step["ok"] else f"\n    {escape(step['log'])}"))
        console.print(f"[green]✓ {name}: {'aktif' if result.get('on') else 'mati'}[/green]")
        if result.get("missing_programs"):
            console.print(f"  [yellow]Program yang masih harus dipasang: {', '.join(result['missing_programs'])}[/yellow]")
        manual = result.get("manual") or []
        if manual:
            console.print(f"  Langkah manual ({manager.os_key()}):")
            for line in manual:
                console.print(f"   - {line}")
        if action != "remove":
            console.print("  [dim]Restart server web/trading supaya add-on ini ikut dimuat.[/dim]")
    return code


def _rtk_cmd(action: str) -> int:
    """rtk: install it (checked against the release's SHA-256), plug it into the agents here, show what it saved."""
    from brain.utils import rtk

    try:
        if action == "install":
            done = rtk.install()
            console.print(f"  rtk {done['version']} ({done['edition']}) terpasang di {done['path']}, sha256 {done['sha256'][:16]}... cocok")
            action = "connect"
        if action == "connect":
            for item in rtk.connect():
                console.print(f"  {item['agent']}: {item['action']}  [dim]{item.get('command', item.get('detail', ''))}[/dim]")
            return 0
        if action == "gain":
            print(rtk.gain() or "rtk belum terpasang: python main.py rtk install")
            return 0
    except rtk.RtkError as exc:
        console.print(f"  [red]{exc}[/red]")
        return 1
    found = rtk.version()
    console.print(f"  rtk: {found or 'belum terpasang (python main.py rtk install)'}")
    console.print(f"  Agent ini memakai rtk: {'ya' if found and rtk.enabled() else 'tidak'} (RTK=off untuk mematikan)")
    return 0


def _skills_cmd(action: str, query: str = "") -> int:
    """GitHub skill sources: show them, clone what is missing, pull the newest, relink Claude Code, or search."""
    from skills import sources as skill_sources

    if action == "search":
        # Plain output on purpose: Claude Code sessions in other folders read it to find stored skills.
        found = skill_sources.find(query) if query.strip() else []
        for item in found:
            print(f"{item['name']} [{item['status']}] {item['path']}\n    {item['description']}")
        if not found:
            print(f"No skill matches '{query}'." if query.strip() else "Usage: python main.py skills search <what you need>")
        return 0 if found else 1

    if action == "connect":
        # Every AI on this machine gets the skills, through one MCP server (skills/mcp_server.py).
        from skills import connect as skill_connect

        results = skill_connect.connect()
        for item in results:
            console.print(f"  {item['agent']}: {item['action']}  [dim]{item.get('detail', '')}[/dim]")
        return 0 if all(i["action"] != "failed" for i in results) else 1

    if action == "audit":
        report = skill_sources.audit()
        console.print(f"  Dipakai: {len(report['active'])} skill GitHub, bangun sendiri saat permintaan cocok.")
        console.print(f"  Sengaja tidak dipakai: {len(report['off'])}")
        for name, reason in report["off"].items():
            console.print(f"    {name}: [dim]{reason}[/dim]")
        for name, origin in report["undecided"].items():
            console.print(f"  [yellow]Belum diputuskan: {name} ({origin}). Tambahkan ke active atau off di skills/sources.json[/yellow]")
        for name in report["missing"]:
            console.print(f"  [red]Aktif tetapi tidak ada di repo aslinya: {name}[/red]")
        for name in report["stale"]:
            console.print(f"  [yellow]Ada di daftar off tetapi sudah dihapus di repo aslinya: {name}[/yellow]")
        return 1 if report["undecided"] or report["missing"] else 0

    if action == "pending":
        waiting = skill_sources.pending()
        for repo, info in sorted(waiting.items()):
            files = info.get("files", [])
            console.print(f"  {repo}: {str(info.get('commit', ''))[:12]}, {len(files)} file(s) changed")
            for name in files[:30]:
                console.print(f"      {name}")
        if not waiting:
            console.print("  No skill updates are waiting.")
        console.print("  Read the changes (they are instructions for the agent), then: python main.py skills approve <repo|all>")
        return 0
    if action == "history":
        moves = skill_sources.history()[-20:]
        for move in moves:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(move.get("at", 0))))
            console.print(f"  {when}  {move.get('repo')}: {str(move.get('from', ''))[:12]} → {str(move.get('to', ''))[:12]}"
                          f"  ({len(move.get('files', []))} file(s))")
        if not moves:
            console.print("  No skill updates recorded yet.")
        return 0
    if action == "approve":
        target = query.strip() or "all"
        done = skill_sources.approve(target)
        for item in done:
            detail = f" ({item['detail']})" if item.get("detail") else ""
            console.print(f"  {item['repo']}: {item['action']}{detail}")
        if not done:
            console.print(f"  Nothing waiting for {target}.")
        skill_sources.link_claude_code()
        return 0 if all(i["action"] != "failed" for i in done) else 1
    if action in ("sync", "update"):
        for item in skill_sources.sync(update=action == "update"):
            detail = f" ({item['detail']})" if item.get("detail") else ""
            console.print(f"  {item['repo']}: {item['action']}{detail}")
    if action in ("sync", "update", "link"):
        linked = skill_sources.link_claude_code()
        console.print(f"  Claude Code ({skill_sources.claude_skills_dir()}): {len(linked)} skill(s) checked")
        for name, what in sorted(linked.items()):
            if what != "linked":
                console.print(f"    {name}: {what}")
    info = skill_sources.status()
    for src in info["sources"]:
        mark = src["commit"] or "not cloned"
        console.print(f"  {src['repo']:42} {mark}")
    console.print(f"  Active: {len(info['active'])}  ({', '.join(info['active'])})")
    console.print(f"  Stored: {len(info['stored'])}  (load one with load_skill by exact name)")
    import skills
    from skills import adapters

    loaded = skills.load_all()
    adapted = [f"{name} ({a.upstream}{', offline' if a.fallback else ''})"
               for name, a in sorted(adapters.all_adapters().items()) if name in loaded]
    if adapted:
        console.print(f"  Adapters: {', '.join(adapted)}")
    pool = [s.name for s in skills.pool_members(skills.DESIGN_POOL)]
    if pool:
        console.print(f"  Design pool (bergiliran): {', '.join(pool)}")
    cap = skills.index_max()
    console.print(f"  Indeks per prompt: {f'maks {cap} skill' if cap else 'semua skill, paling relevan dulu'} (SKILL_INDEX_MAX)")
    if info["required_missing"]:
        console.print(f"  [red]Required skill missing: {', '.join(info['required_missing'])}[/red]")
        return 1
    return 0


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Agent Router — Multi-Model AI Assistant with Workspace IDE",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py chat                     Interactive chat mode with Workspace IDE
  python main.py ask "What is Python?"    One-shot question
  python main.py ask "Explain OOP" --model your-model-id
  python main.py models                   List all models
  python main.py health                   Check API health
  python main.py web                      Local Web GUI at http://127.0.0.1:8080
  python main.py web --tunnel             Web GUI with optional public tunnel
  python main.py web --replace            Stop the SquidWings already on the port, then start
  python main.py trading --tunnel         Trading panel + MT4 bridge
  python main.py --no-update web          Start without pulling the newest code from GitHub
  python main.py update                   Get the newest version now (a ZIP download too)
  python main.py tools                    Which media programs are installed (tools install: add the rest)
        """,
    )
    parser.add_argument(
        "--no-update", action="store_true",
        help="Do not pull the newest commits from GitHub at start (AUTO_UPDATE=false does the same)",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # chat command
    chat_parser = subparsers.add_parser("chat", help="Interactive chat mode with IDE & Workspace")
    chat_parser.add_argument("--project", "-p", help="Open this project in workspace/projects (default: a new one)")

    # ask command
    ask_parser = subparsers.add_parser("ask", help="One-shot question")
    ask_parser.add_argument("question", help="Question to ask")
    ask_parser.add_argument(
        "--model", "-m", default=None,
        help="Model id from your endpoint"
    )

    # models command
    subparsers.add_parser("models", help="List available models")

    # fetch command
    subparsers.add_parser("fetch", help="Fetch and inspect models from API router")
    subparsers.add_parser("fetch-models", help="Fetch and inspect models from API router")

    # health command
    subparsers.add_parser("health", help="Check API health")

    # Doctor
    subparsers.add_parser("doctor", help="Test that agent commands are really isolated")

    # update command
    subparsers.add_parser("update", help="Get the newest version from GitHub now (also works for a ZIP download)")

    # tools command
    tools_parser = subparsers.add_parser(
        "tools", help="Programs the tools and skills use (ffmpeg, yt-dlp, Node, cloudflared, Tesseract, Pandoc, ...): "
                      "status, install [name|all], never with sudo",
    )
    tools_parser.add_argument("action", nargs="?", choices=["status", "install"], default="status")
    tools_parser.add_argument("names", nargs="*", help="What to install: names, or all (default: the required ones missing)")

    # skills command: GitHub skill sources (skills/sources.json)
    skills_parser = subparsers.add_parser(
        "skills", help="Skills from GitHub: status, clone missing (sync), pull newest (update), link into Claude Code",
    )
    skills_parser.add_argument("action", nargs="?", choices=["status", "sync", "update", "link", "search", "pending", "approve", "history", "audit",
                                                             "connect"],
                               default="status")
    skills_parser.add_argument("query", nargs="*", help="For search: what you need. For approve: a repo or 'all'.")

    # rtk: shorter command output for every AI here (brain/utils/rtk.py)
    rtk_parser = subparsers.add_parser("rtk", help="rtk: compress command output for Claude Code, Codex and this agent")
    rtk_parser.add_argument("action", nargs="?", choices=["status", "install", "connect", "gain"], default="status")

    # addon command: optional parts (trading, video Studio), off until installed
    addon_parser = subparsers.add_parser(
        "addon", help="Add-ons (trading, studio): list, install and switch on, or switch off",
    )
    addon_parser.add_argument("action", nargs="?", default="list",
                              choices=["list", "install", "enable", "remove", "update", "approve", "history"],
                              help="update, approve, history: perintah milik add-on itu (misalnya osint)")
    addon_parser.add_argument("names", nargs="*", help="Which add-ons, e.g. trading studio")

    # reach command: Agent Reach (YouTube subtitles, Reddit, X, GitHub issues...), updated daily with the other tools
    reach_parser = subparsers.add_parser(
        "reach", help="Agent Reach: install, update, status, add/remove a platform, read a link",
    )
    reach_parser.add_argument("action", nargs="?", choices=["status", "install", "update", "add", "remove", "read"],
                              default="status")
    reach_parser.add_argument("target", nargs="?", default="", help="The platform (add/remove) or the link (read)")

    # web command
    web_parser = subparsers.add_parser("web", help="Start the Web GUI server")
    web_parser.add_argument("--host", default="127.0.0.1", help="Host address (default: 127.0.0.1)")
    web_parser.add_argument("--port", "-p", type=int, default=8080, help="Port (default: 8080)")
    web_parser.add_argument(
        "--tunnel",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Expose the Web GUI publicly through Cloudflare Tunnel (default: disabled)",
    )
    web_parser.add_argument(
        "--tunnel-port", type=int, default=None,
        help="Port the tunnel points at, when the Go gateway stands in front of this server (default: this server's port)",
    )
    web_parser.add_argument(
        "--strict-port", action="store_true",
        help="Stop with an error when the port is busy, instead of moving to the next free port",
    )
    web_parser.add_argument(
        "--trading", action=argparse.BooleanOptionalAction, default=True,
        help="Also start the trading server on port 80 for the MT4 EA, when the system allows it (default: on)",
    )
    web_parser.add_argument(
        "--replace", action="store_true",
        help="When another SquidWings web server holds the port, stop it and take the port",
    )

    tunnel_parser = subparsers.add_parser(
        "tunnel", help="Keep one public Cloudflare link to the gateway that outlives app restarts (squidwings-tunnel)")
    tunnel_parser.add_argument("--port", "-p", type=int, default=8080, help="Port the link points at (default: 8080, the gateway)")

    # trading command
    trading_parser = subparsers.add_parser("trading", help="Start the trading backend and MT4 bridge on their own")
    trading_parser.add_argument("--host", default="127.0.0.1", help="Host address (default: 127.0.0.1)")
    trading_parser.add_argument("--port", "-p", type=int, default=80, help="Port (default: 80, what MT4 reaches)")
    trading_parser.add_argument(
        "--tunnel", action=argparse.BooleanOptionalAction, default=False,
        help="Open the trading panel through a Cloudflare Tunnel, to watch it from a phone (no token to view)",
    )

    args = parser.parse_args()

    if not args.no_update and args.command != "update":
        # Fast-forward to GitHub's newest commit, then restart on it (only when something changed).
        repo_update.update_at_start(console.print)
        if args.command in ("chat", "web", None):
            notify = console.print if args.command == "web" else _update_notices.append
            repo_update.start_background(notify)

    if not os.getenv("PYTEST_CURRENT_TEST"):
        # Logs, the audit chain, and reports that older versions wrote into the root go to data/.
        from brain.config.paths import tidy_root

        for line in tidy_root():
            console.print(f"[dim]↳ dirapikan: {line}[/dim]")
        # Runtime data (chats, memory, keys, trading history) lives outside the checkout; a link keeps old paths.
        from brain.config.paths import move_out_of_repo

        for line in move_out_of_repo():
            console.print(f"[dim]↳ data: {line}[/dim]")

    if args.command in ("chat", "web", None):
        # While the terminal or the web runs, and only when online (brain/utils/online.py), every 12 hours:
        # GitHub skills are pulled (and missing ones cloned), and the local tools (Agent Reach, graphify, aislop,
        # yt-dlp...) are upgraded. The repository itself is checked by repo_update above.
        from skills import sources as skill_sources

        skill_sources.start_background()
        if args.command != "web":   # the web server starts its own in its lifespan
            from addons import manager as _addons

            _addons.start_background()
            from brain.config.settings import get_settings as _settings
            from tools.code_intel import tool_updates

            tool_updates.start_background(_settings().project_root / ".agent_memory" / "tool_updates.json")

    if args.command in ("chat", "ask", None):
        quiet_console()

    if (args.command == "chat" or args.command is None) and not os.getenv("PYTEST_CURRENT_TEST"):
        # Telegram answers through the harness while the terminal runs (the web server runs its own).
        from brain.agent import telegram_connector

        console.print(f"[dim]↳ {telegram_connector.start_in_background()}[/dim]")

    if args.command == "chat" or args.command is None:
        _run_async(chat_mode, getattr(args, "project", None))
    elif args.command == "ask":
        _run_async(ask_cmd, args.question, getattr(args, "model", None))
    elif args.command == "models":
        _run_async(list_models_cmd)
    elif args.command in ("fetch", "fetch-models"):
        _run_async(fetch_models_cmd)
    elif args.command == "health":
        _run_async(health_cmd)
    elif args.command == "doctor":
        sys.exit(0 if _display_doctor() else 1)
    elif args.command == "update":
        sys.exit(_update_cmd())
    elif args.command == "tools":
        sys.exit(_tools_cmd(args.action, args.names))
    elif args.command == "skills":
        sys.exit(_skills_cmd(args.action, " ".join(args.query)))
    elif args.command == "rtk":
        sys.exit(_rtk_cmd(args.action))
    elif args.command == "addon":
        sys.exit(_addon_cmd(args.action, args.names))
    elif args.command == "reach":
        sys.exit(_reach_cmd(args.action, args.target))
    elif args.command == "trading":
        from brain.config.edition import ENTERPRISE_NOTE, trading_enabled

        if not trading_enabled():
            console.print(f"[yellow]{ENTERPRISE_NOTE}[/yellow]")
            sys.exit(2)
        from addons.trading.web.trading_server import run as run_trading

        sys.exit(run_trading(args.host, args.port, tunnel=getattr(args, "tunnel", False)))
    elif args.command == "tunnel":
        from dotenv import load_dotenv

        from brain.utils import tunnel as tunnels

        load_dotenv(override=False)   # the Telegram token and REMOTE_PIN live in .env
        console.print(f"[bold cyan]Link tetap ke port {args.port}[/bold cyan] (berhenti: Ctrl+C)")
        # systemd stops the service with SIGTERM: leave through SystemExit so the link file is cleared.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        with contextlib.suppress(KeyboardInterrupt):
            tunnels.keep(args.port, tunnels.announce)
    elif args.command == "web":
        from rich.panel import Panel

        from brain.utils.tunnel import CloudflareTunnel
        from web.server import open_to_public, run_server, send_access_link

        port = _choose_web_port(args.host, args.port, strict=args.strict_port, replace=args.replace)
        if port is None:
            sys.exit(1)
        args.port = port

        tunnel = None
        public_url = None
        enable_tunnel = getattr(args, "tunnel", False)

        is_public = enable_tunnel or not is_loopback_host(args.host)
        if is_public:
            from dotenv import load_dotenv

            load_dotenv(override=False)  # REMOTE_PIN lives in .env, otherwise read only after the tunnel opens
            open_to_public()

        kept = False
        if enable_tunnel:
            from brain.utils import tunnel as tunnels

            # Behind the Go gateway the public link goes to the gateway; the PIN is still checked here,
            # because the gateway passes the tunnel's headers on (go/internal/gateway IsLocal).
            target = args.tunnel_port or args.port
            public_url = tunnels.adopt(target)   # the squidwings-tunnel service keeps one link across restarts
            kept = tunnels.adopted()             # also while it still opens the link: never a second tunnel beside it
            if not kept:
                console.print("[bold yellow]🌐 Starting Cloudflare Tunnel...[/bold yellow]")
                tunnel = CloudflareTunnel(port=target)
                public_url = tunnel.start()

        local_url = f"http://{args.host}:{args.port}"
        panel_lines = [
            f"[bold green]✔ Local Web GUI:[/bold green]   [underline]{local_url}[/underline]"
        ]
        if public_url:
            panel_lines.append(
                f"[bold cyan]✔ Cloudflare Tunnel:[/bold cyan] [bold underline white]{public_url}[/bold underline white]"
            )
            if kept:
                panel_lines.append("[dim]🔗 Link tetap dari layanan squidwings-tunnel: restart aplikasi tidak mengubahnya.[/dim]")
            else:
                panel_lines.append("[dim]🔗 Bisa diakses dari luar jaringan / HP tanpa port forwarding.[/dim]")
                send_access_link(public_url)
        elif kept:
            panel_lines.append("[dim]🔗 Layanan squidwings-tunnel masih membuka link tetap (biasanya menunggu jaringan). "
                               "Link-nya dikirim ke Telegram begitu siap.[/dim]")
        elif enable_tunnel:
            reason = getattr(tunnel, "last_error", None)
            panel_lines.append("[bold red]✘ Cloudflare Tunnel gagal, tidak ada URL publik.[/bold red]")
            if reason:
                panel_lines.append(f"[dim]{reason}[/dim]")
            panel_lines.append(
                "[dim]Jaringan ini tidak bisa menjangkau api.trycloudflare.com. Coba lagi nanti, "
                "pakai hotspot HP, atau akses lewat Tailscale (web UI tetap jalan lokal).[/dim]"
            )

        if is_public:
            from brain.security import access_gate

            panel_lines.append(
                "[bold yellow]Dari luar komputer ini perlu PIN akses, atau link masuk yang dikirim ke "
                "Telegram (berlaku 30 menit).[/bold yellow]" if access_gate.required() else
                "[bold red]REMOTE_PIN=off: siapa pun yang punya URL ini bisa memakai agent tanpa PIN.[/bold red]"
            )

        from brain.config.edition import trading_enabled

        trading_proc = None
        if getattr(args, "trading", True) and trading_enabled():
            trading_proc, trading_line = _start_trading_backend()
            panel_lines.append(trading_line)

        console.print(Panel("\n".join(panel_lines), title="[bold cyan]Agent Router Web Server[/bold cyan]", border_style="cyan"))

        try:
            run_server(host=args.host, port=args.port, enable_tunnel=False)
        finally:
            _stop_child(trading_proc)
            if tunnel:
                tunnel.stop()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
