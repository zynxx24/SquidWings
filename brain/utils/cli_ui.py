"""The look of the interactive terminal: banner, prompt, activity, and result lines."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from brain.security import sandbox

# \001 and \002 tell readline these bytes take no space on screen. Without them,
# arrow keys and long lines redraw in the wrong place.
PROMPT = "\001\033[1;36m\002❯\001\033[0m\002 "
_HISTORY_FILE = Path.home() / ".squidwings_history"
_HISTORY_LENGTH = 2_000
_TICK_SECONDS = 0.25


def enable_line_editing() -> None:
    """Arrow keys, Ctrl+R, and history that survives restarts, where available."""
    try:
        import readline
    except ImportError:
        return
    with contextlib.suppress(OSError):
        readline.read_history_file(_HISTORY_FILE)
    readline.set_history_length(_HISTORY_LENGTH)
    atexit.register(_write_history, readline)


def _write_history(readline: Any) -> None:
    with contextlib.suppress(OSError):
        readline.write_history_file(_HISTORY_FILE)


def sandbox_label() -> str:
    """One line on how commands are isolated. Plain about the unsafe states."""
    policy = sandbox.load_policy()
    try:
        backend = sandbox.active_backend(policy)
    except sandbox.SandboxError:
        return "[bold red]tidak tersedia, perintah ditolak[/bold red] [dim](jalankan: python main.py doctor)[/dim]"
    if backend == sandbox.BACKEND_NONE:
        return "[bold yellow]mati, perintah berjalan langsung di mesin ini[/bold yellow]"
    network = "internet nyala" if policy.network else "internet mati"
    return f"[green]{backend}[/green] [dim]· {network}[/dim]"


def banner(console: Console, *, models: int, providers: list[str], session_id: str, project: Path,
           chat: str = "") -> None:
    """The first panel. ``chat`` is the chat's name; a new chat gets it from the AI after its first message."""
    title = Text.assemble(("SquidWings", "bold bright_cyan"), ("  agent untuk semua model", "dim"))
    named = (f"[bright_white]{escape(chat)}[/bright_white]" if chat
             else "[bright_white]\\[terminal][/bright_white] [dim]judul ≤28 huruf dibuat AI setelah pesan pertama[/dim]")
    rows = [
        f"[dim]chat     [/dim]{named}",
        f"[dim]proyek   [/dim][bright_green]{escape(project.name)}[/bright_green] [dim]{escape(str(project))}[/dim]",
        f"[dim]model    [/dim]{models} model [dim]· {escape(', '.join(providers) or 'tidak ada provider')}[/dim]",
        f"[dim]sandbox  [/dim]{sandbox_label()}",
        "",
        "[dim]Ketik tugasmu, atau[/dim] [cyan]/tree nama-proyek[/cyan] [dim]untuk pindah proyek ·[/dim] "
        "[cyan]/chats[/cyan] [dim]·[/dim] [cyan]/model[/cyan] [dim]·[/dim] [cyan]/memory[/cyan] [dim]·[/dim] "
        "[cyan]/help[/cyan] [dim]·[/dim] [cyan]exit[/cyan]",
    ]
    console.print(Panel("\n".join(rows), title=title, title_align="left", border_style="bright_cyan", padding=(0, 2)))


def context_line(model: str | None, workspace: Path | None, chat: str = "") -> str:
    """What applies to the next message, printed above the prompt."""
    short_model = escape((model or "auto").split("/")[-1])
    place = f"[bright_green]{escape(workspace.name)}[/bright_green]" if workspace else "[dim]tanpa proyek[/dim]"
    named = f" [dim]· {escape(chat)}[/dim]" if chat and (not workspace or chat != workspace.name) else ""
    return f"[dim]{short_model} ·[/dim] {place}{named}"


def chats_table(console: Console, chats: list[dict[str, Any]], current: str) -> None:
    """Recent chats from every place (``[terminal]``, ``[web]``), newest first, numbered for ``/chats <n>``."""
    if not chats:
        console.print("[dim]Belum ada chat tersimpan.[/dim]")
        return
    lines = []
    for k, chat in enumerate(chats, 1):
        mark = "[bright_cyan]●[/bright_cyan]" if chat["session_id"] == current else " "
        when = time.strftime("%d %b %H:%M", time.localtime(chat.get("updated_at") or 0))
        lines.append(f"{mark} [bold]{k:>2}[/bold]  {escape(chat['title'])}  "
                     f"[dim]{chat.get('message_count', 0)} pesan · {when}[/dim]")
    lines.append("")
    lines.append("[dim]Lanjutkan chat dengan[/dim] [cyan]/chats <nomor>[/cyan][dim]; proyek aktif tetap sama.[/dim]")
    console.print(Panel("\n".join(lines), title="Chat terakhir", title_align="left", border_style="bright_cyan",
                        padding=(0, 1)))


def route_line(task_type: str, difficulty: str, model: str, reason: str = "", locked: bool = False) -> str:
    """One dim line per turn: what kind of request, and which model answers it (and why, on Auto)."""
    name = escape(model.split("/")[-1])
    if locked:
        return f"[dim]{escape(task_type)} · {escape(difficulty)} · 🔒 {name}[/dim]"
    if reason:
        return f"[dim]{escape(task_type)} · {escape(difficulty)} · Auto → {name} · {escape(reason.removeprefix('Auto: '))}[/dim]"
    return f"[dim]{escape(task_type)} · {escape(difficulty)} · {name}[/dim]"


_TOOL_VERBS = {
    "read_file": "Membaca", "list_directory": "Melihat folder", "file_search": "Mencari di file",
    "find_symbol": "Mencari simbol", "code_outline": "Melihat struktur", "file_write": "Menulis",
    "file_patch": "Mengedit", "file_move": "Memindahkan", "file_delete": "Menghapus",
    "dir_create": "Membuat folder", "execute_command": "Menjalankan", "run_checks": "Menjalankan tes",
    "web_research": "Mencari dan membaca web", "web_search": "Mencari di web", "web_read": "Membuka",
    "reference_search": "Mencari karya ilmiah", "reference_check": "Memeriksa referensi",
    "trading_snapshot": "Membaca data trading", "trading_order": "Menyiapkan order", "trading_close": "Menutup posisi",
    "trading_modify": "Mengubah SL/TP", "trading_cancel": "Membatalkan order", "trading_connect": "Menyambung akun trading",
    "trading_disconnect": "Memutus akun trading", "trading_auto": "Mengatur auto trade", "trading_test": "Mengatur simulasi trading",
    "trading_lab": "Mengatur lab model", "trading_brain": "Membaca otak trading", "trading_analyst": "Bertanya ke analyst",
    "wifi_status": "Membaca router", "wifi_history": "Membaca riwayat Wi-Fi", "wifi_scan": "Memindai Wi-Fi sekitar",
    "wifi_action": "Mengatur router", "studio_render": "Merender video", "ai_changes": "Membaca linimasa perubahan",
    "ai_change_diff": "Membandingkan perubahan", "ai_change_restore": "Mengembalikan file",
    "git_status": "Melihat status git", "git_diff": "Melihat perubahan", "code_graph": "Menelusuri graph kode",
    "aislop_scan": "Memeriksa kualitas kode", "project_overview": "Mempelajari proyek",
    "load_skill": "Membuka panduan", "share_file": "Mengirim file", "vault_search": "Mencari catatan", "vault_read": "Membaca catatan",
    "vault_write": "Menulis catatan", "vault_recall": "Mengingat catatan", "memory_recall": "Mengingat",
    "memory_remember": "Menyimpan ke memori", "memory_forget": "Menghapus dari memori", "time_now": "Melihat waktu",
    "file_find": "Mencari file", "file_read_many": "Membaca beberapa file", "file_copy": "Menyalin",
    "file_replace_all": "Mengganti teks di banyak file", "archive": "Mengarsipkan", "media_convert": "Mengonversi media",
}


def describe_tool(name: str, detail: str = "") -> str:
    """What a tool is doing, in words a person would use."""
    verb = _TOOL_VERBS.get(name, f"Menjalankan {name}")
    return f"{verb} {detail[:60]}".strip()


def tool_line(name: str, detail: str, ok: bool, ms: int, error: str = "", meta: str = "") -> str:
    mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
    verb = escape(_TOOL_VERBS.get(name, name))
    shown = f" [dim]{escape(detail[:70])}[/dim]" if detail else ""
    fact = f" [cyan]{escape(meta)}[/cyan]" if meta else ""
    reason = f" [red]{escape(error[:90])}[/red]" if error and not ok else ""
    return f"  {mark} {verb}{shown}{fact} [dim]{ms}ms[/dim]{reason}"


def _format_tokens(count: int) -> str:
    return f"{count / 1000:.1f}k" if count >= 1000 else str(count)


def result_line(response: Any, seconds: float) -> str:
    """The summary under every answer."""
    stats = response.harness or {}
    parts = [f"{seconds:.0f}d", f"{_format_tokens(response.total_tokens)} token"]
    if response.tool_calls:
        parts.append(f"{len(response.tool_calls)} tool")
    parts.append(escape(str(response.model_used).split("/")[-1]))
    if stats.get("escalated_to"):
        parts.append(f"naik ke {escape(stats['escalated_to'].split('/')[-1])}")
    if stats.get("skills_used"):
        parts.append(f"skill {escape(', '.join(stats['skills_used']))}")
    text = "[dim]" + " · ".join(parts) + "[/dim]"
    if stats.get("unresolved"):
        return f"[yellow]! belum terverifikasi[/yellow] {text}"
    if stats.get("verified"):
        return f"[green]✓ terverifikasi[/green] {text}"
    return text


def error_panel(console: Console, message: str) -> None:
    console.print(Panel(escape(message), title="Gagal", title_align="left", border_style="red", padding=(0, 2)))
    console.print("[dim]Sesi tetap aktif. Coba lagi, atau ganti model dengan /model.[/dim]")


class Activity:
    """A spinner with elapsed time, so a slow model does not look like a hang.

    It must be stopped before anything else prints: streamed text and a live
    spinner would overwrite each other.
    """

    def __init__(self, console: Console) -> None:
        self._console = console
        self._status: Any = None
        self._ticker: asyncio.Task[None] | None = None
        self._text = ""
        self._started = 0.0

    def _render(self) -> str:
        elapsed = time.monotonic() - self._started
        return f"[cyan]{escape(self._text)}[/cyan] [dim]{elapsed:.0f}d · Ctrl+C untuk berhenti[/dim]"

    async def _tick(self) -> None:
        while self._status is not None:
            self._status.update(self._render())
            await asyncio.sleep(_TICK_SECONDS)

    def start(self, text: str) -> None:
        self._text = text
        if not self._console.is_terminal:
            return
        if self._status is None:
            self._started = time.monotonic()
            self._status = self._console.status(self._render(), spinner="dots")
            self._status.start()
            self._ticker = asyncio.get_running_loop().create_task(self._tick())

    def update(self, text: str) -> None:
        """Change the message, keeping the timer."""
        self._text = text

    def stop(self) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
