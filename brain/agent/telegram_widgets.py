"""The owner's own Telegram buttons, and the commands that go with them.

Telegram lets a bot put a keyboard of its own under the message box (a reply keyboard). Here the owner chooses
what is on it: each button either asks the AI something they ask often ("Berita hari ini"), or does one thing
right away (Menu cepat, Status, Chat baru). Pressing a button sends its label as a message, so ``match`` maps
the label back to its button.

* ``/start``  a welcome card and the keyboard
* ``/status`` the chat's flow, what it remembers, the buttons
* ``/baru``   forget this chat's recent turns, to start a new topic
* ``/tombol`` list the buttons; ``/tombol tambah Label = pertanyaan``, ``/tombol hapus 3``, ``/tombol reset``
* ``/antrean`` the owner's tasks, running and waiting; ``/batal 3``, ``/batal``, ``/batal semua`` cancel them

The buttons are kept in the data folder (``telegram_widgets.json``) and can also be edited on the web page
(Tim agent > Kredensial > Tombol Telegram, ``/api/teams/telegram/widgets``). Only the owner's private chat gets
any of this; customers of a public bot never see the keyboard.
"""

from __future__ import annotations

import contextlib
import html
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.agent.team_outputs import OutputError, clip_html, telegram_call
from brain.config.paths import data_dir
from brain.utils.logger import get_logger

if TYPE_CHECKING:
    from brain.agent.team_orchestrator import Team, TeamOrchestrator

logger = get_logger(__name__)

KINDS = {
    "prompt": "Tanya AI",
    "menu": "Menu cepat",
    "status": "Status",
    "new": "Chat baru",
    "help": "Bantuan",
}
MAX_WIDGETS = 12
MAX_LABEL = 32
MAX_PROMPT = 2000
PER_ROW = 2
COMMANDS = {"/start", "/status", "/baru", "/tombol", "/bantuan", "/help", "/antrean", "/batal"}
PLACEHOLDER = "Tulis tugas, atau pilih tombol"

DEFAULTS: list[dict[str, str]] = [
    {"label": "⚡ Menu cepat", "kind": "menu", "text": ""},
    {"label": "🧹 Chat baru", "kind": "new", "text": ""},
    {"label": "📰 Berita hari ini", "kind": "prompt",
     "text": "Cari 5 berita teknologi terpenting hari ini. Rangkum masing-masing dalam dua kalimat, lengkap dengan sumbernya."},
    {"label": "📅 Rencana hari ini", "kind": "prompt",
     "text": "Bantu saya menyusun rencana kerja hari ini. Tanyakan dulu apa saja yang harus selesai, lalu urutkan."},
    {"label": "📊 Status", "kind": "status", "text": ""},
    {"label": "❓ Bantuan", "kind": "help", "text": ""},
]


class WidgetError(ValueError):
    """A button the owner typed cannot be saved. The message says how to fix it."""


@dataclass(frozen=True)
class Widget:
    label: str
    kind: str
    text: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"label": self.label, "kind": self.kind, "text": self.text}


def _clean_label(raw: Any) -> str:
    label = " ".join("".join(ch for ch in str(raw or "") if ch.isprintable()).split())
    if not label:
        raise WidgetError("Nama tombol kosong.")
    if len(label) > MAX_LABEL:
        raise WidgetError(f"Nama tombol paling panjang {MAX_LABEL} huruf: \"{label[:40]}\".")
    if label.startswith("/"):
        raise WidgetError("Nama tombol tidak boleh diawali garis miring, itu dipakai untuk perintah.")
    return label


def validate(items: Any) -> list[Widget]:
    """The buttons as given by the page or a command, checked. Raises WidgetError with what to fix."""
    if not isinstance(items, list):
        raise WidgetError("Daftar tombol harus berupa list.")
    if len(items) > MAX_WIDGETS:
        raise WidgetError(f"Paling banyak {MAX_WIDGETS} tombol.")
    out: list[Widget] = []
    seen: set[str] = set()
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise WidgetError(f"Tombol ke-{number} tidak terbaca.")
        label = _clean_label(item.get("label"))
        kind = str(item.get("kind") or "prompt")
        if kind not in KINDS:
            raise WidgetError(f"Jenis tombol \"{kind}\" tidak dikenal. Pilih salah satu: {', '.join(KINDS)}.")
        text = str(item.get("text") or "").strip() if kind == "prompt" else ""
        if kind == "prompt" and not text:
            raise WidgetError(f"Tombol \"{label}\" butuh pertanyaan yang dikirim ke AI.")
        if len(text) > MAX_PROMPT:
            raise WidgetError(f"Pertanyaan di tombol \"{label}\" paling panjang {MAX_PROMPT} huruf.")
        if label.casefold() in seen:
            raise WidgetError(f"Ada dua tombol bernama \"{label}\".")
        seen.add(label.casefold())
        out.append(Widget(label, kind, text))
    return out


class WidgetStore:
    """The owner's buttons in one JSON file. A missing or broken file means the defaults."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "telegram_widgets.json"
        self._lock = threading.Lock()

    def load(self) -> list[Widget]:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return validate(DEFAULTS)
            except (OSError, ValueError):
                logger.warning("[telegram] %s is unreadable; using the default buttons", self.path.name)
                return validate(DEFAULTS)
        try:
            return validate(data.get("widgets") if isinstance(data, dict) else data)
        except WidgetError as exc:
            logger.warning("[telegram] Saved buttons are invalid (%s); using the defaults", exc)
            return validate(DEFAULTS)

    def save(self, items: Any) -> list[Widget]:
        widgets = validate(items)
        payload = {"widgets": [w.as_dict() for w in widgets], "updated_at": time.time()}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            with contextlib.suppress(OSError):
                os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        return widgets

    def reset(self) -> list[Widget]:
        with self._lock:
            self.path.unlink(missing_ok=True)
        return validate(DEFAULTS)


def store() -> WidgetStore:
    return WidgetStore()


# ── what Telegram gets ─────────────────────────────────────────────────────────
def reply_keyboard(widgets: list[Widget]) -> dict[str, Any]:
    """The keyboard under the message box. Without buttons it is taken away."""
    if not widgets:
        return {"remove_keyboard": True}
    rows = [[{"text": w.label} for w in widgets[i:i + PER_ROW]] for i in range(0, len(widgets), PER_ROW)]
    return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True, "input_field_placeholder": PLACEHOLDER}


def command_of(text: str) -> tuple[str, str]:
    """("/tombol", "tambah X = y") for a command this module answers, ("", "") for anything else."""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return "", ""
    head, _, rest = stripped.partition(" ")
    command = head.split("@", 1)[0].lower()
    return (command, rest.strip()) if command in COMMANDS else ("", "")


def match(text: str, widgets: list[Widget]) -> Widget | None:
    """The button whose label is exactly this message (a press sends the label)."""
    wanted = " ".join((text or "").split()).casefold()
    return next((w for w in widgets if w.label.casefold() == wanted), None) if wanted else None


def describe(widgets: list[Widget]) -> str:
    if not widgets:
        return "Belum ada tombol. Tambah dengan <code>/tombol tambah Nama = pertanyaan</code>."
    lines = []
    for number, widget in enumerate(widgets, 1):
        what = html.escape(widget.text[:80] + ("…" if len(widget.text) > 80 else "")) if widget.kind == "prompt" else KINDS[widget.kind]
        lines.append(f"{number}. <b>{html.escape(widget.label)}</b> · <i>{what}</i>")
    return "\n".join(lines)


HELP = (
    "<b>Cara pakai</b>\n"
    "• Tulis tugas atau pertanyaan seperti biasa. Boleh kirim beberapa sekaligus: "
    "dikerjakan satu per satu dan kamu dikabari tiap tugas mulai.\n"
    "• Kirim link atau file tanpa keterangan: tombol yang cocok muncul sendiri.\n"
    "• Tombol di bawah kolom ketik bisa kamu atur sendiri.\n\n"
    "<b>Perintah</b>\n"
    "/menu · Menu cepat\n"
    "/baru · mulai topik baru (ingatan chat dikosongkan)\n"
    "/status · keadaan chat ini\n"
    "/antrean · tugas yang jalan dan menunggu\n"
    "/batal 3 · batalkan tugas nomor 3 (<code>/batal</code> yang terakhir, <code>/batal semua</code>)\n"
    "/tombol · lihat dan atur tombol\n\n"
    "<b>Atur tombol</b>\n"
    "<code>/tombol tambah 📈 Harga emas = Berapa harga emas hari ini?</code>\n"
    "<code>/tombol hapus 3</code>\n"
    "<code>/tombol reset</code>\n"
    "Atau lewat web: Tim agent › Kredensial › Tombol Telegram."
)


def manage(rest: str, widgets_store: WidgetStore) -> str:
    """Carry out ``/tombol ...`` and say what happened (HTML)."""
    action, _, argument = rest.partition(" ")
    action = action.lower()
    argument = argument.strip()
    widgets = widgets_store.load()
    try:
        if action in {"", "lihat", "list"}:
            return f"<b>Tombol kamu</b>\n{describe(widgets)}\n\n{HELP.split(chr(10) + chr(10))[-1]}"
        if action in {"tambah", "add"}:
            label, sep, prompt = argument.partition("=")
            if not sep:
                return "Formatnya: <code>/tombol tambah Nama tombol = pertanyaan untuk AI</code>"
            new = [*[w.as_dict() for w in widgets], {"label": label, "kind": "prompt", "text": prompt}]
            saved = widgets_store.save(new)
            return f"✅ Tombol <b>{html.escape(saved[-1].label)}</b> ditambahkan.\n\n{describe(saved)}"
        if action in {"hapus", "delete", "del"}:
            gone: Widget | None = (widgets[int(argument) - 1] if argument.isdigit() and 1 <= int(argument) <= len(widgets)
                                   else match(argument, widgets))
            if gone is None:
                return f"Tombol \"{html.escape(argument)}\" tidak ada. Pakai nomornya dari /tombol."
            saved = widgets_store.save([w.as_dict() for w in widgets if w is not gone])
            return f"🗑 Tombol <b>{html.escape(gone.label)}</b> dihapus.\n\n{describe(saved)}"
        if action == "reset":
            return f"↩️ Tombol kembali ke bawaan.\n\n{describe(widgets_store.reset())}"
    except WidgetError as exc:
        return f"⚠️ {html.escape(str(exc))}"
    return "Perintah tombol: <code>tambah</code>, <code>hapus</code>, <code>reset</code>. Ketik /tombol untuk daftarnya."


# ── talking to the owner ───────────────────────────────────────────────────────
async def send_card(chat_id: str, text_html: str, widgets: list[Widget] | None = None) -> None:
    """An HTML message; with ``widgets`` it also (re)places the keyboard under the message box. Best effort."""
    payload: dict[str, Any] = {"chat_id": chat_id, "text": clip_html(text_html), "parse_mode": "HTML",
                               "link_preview_options": {"is_disabled": True}}
    if widgets is not None:
        payload["reply_markup"] = reply_keyboard(widgets)
    try:
        await telegram_call("sendMessage", payload)
    except OutputError as exc:
        logger.info("[telegram] Could not send a card: %s", exc)


def welcome(name: str, widgets: list[Widget]) -> str:
    who = html.escape(name) if name else "kamu"
    return (f"👋 <b>Halo, {who}.</b> SquidWings siap.\n\n"
            "Tulis tugas apa saja: riset, bikin web, analisa file, download video. "
            "Semua alat dan skill harness ikut jalan dari sini.\n\n"
            f"Tombol di bawah bisa diatur sendiri ({len(widgets)} sekarang). Ketik /tombol untuk mengubahnya, "
            "atau /bantuan untuk semua perintah.")


def status_text(orch: TeamOrchestrator, team: Team, chat_id: str, widgets: list[Widget]) -> str:
    remembered = orch._chats.count(team.id, chat_id)
    keep = int(team.schedule.get("history") or 0)
    flows = len(orch._telegram_teams())
    return (f"📊 <b>Status</b>\n"
            f"Alur yang menjawab: <b>{html.escape(team.name)}</b>\n"
            f"Tugas: {len(orch.owner_tasks.tasks(chat_id))} di antrean (/antrean)\n"
            f"Ingatan chat: {remembered} pesan" + (f" (dipakai {keep} giliran terakhir)" if keep else " (tidak dipakai)") + "\n"
            f"Alur Telegram aktif: {flows}\n"
            f"Tombol: {len(widgets)}\n"
            f"Waktu server: {time.strftime('%d-%m-%Y %H:%M')}")


def wants(text: str) -> bool:
    """True when this message is one of the owner's commands or buttons (``answer`` takes it)."""
    return bool(command_of(text)[0]) or match(text, store().load()) is not None


async def answer(orch: TeamOrchestrator, team: Team, chat_id: str, message: dict[str, Any], text: str) -> None:
    """Carry out a command or a button press of the owner's; an ordinary message is left alone."""
    from brain.agent import telegram_quick

    command, rest = command_of(text)
    widgets_store = store()
    widgets = widgets_store.load()
    widget = None if command else match(text, widgets)
    if not command and widget is None:
        return
    if widget is not None and widget.kind == "prompt":
        orch._take_chat(team, chat_id, message, widget.text, owner=True)
        return
    kind = widget.kind if widget is not None else {"/start": "start", "/status": "status", "/baru": "new",
                                                    "/tombol": "manage", "/bantuan": "help", "/help": "help",
                                                    "/antrean": "queue", "/batal": "cancel"}[command]
    if kind == "start":
        name = str((message.get("from") or {}).get("first_name") or "")
        await send_card(chat_id, welcome(name, widgets), widgets)
        await telegram_quick.show_menu(chat_id)
    elif kind == "menu":
        await telegram_quick.show_menu(chat_id)
    elif kind == "status":
        await send_card(chat_id, status_text(orch, team, chat_id, widgets))
    elif kind == "new":
        orch._chats.forget_chat(team.id, chat_id)
        await send_card(chat_id, "🧹 <b>Chat baru.</b> Ingatan percakapan sebelumnya sudah dikosongkan. File di folder chat tetap ada.")
    elif kind == "queue":
        await send_card(chat_id, orch.owner_tasks.describe(chat_id))
    elif kind == "cancel":
        await send_card(chat_id, await orch.cancel_owner_tasks(chat_id, rest))
    elif kind == "help":
        await send_card(chat_id, HELP, widgets)
    elif kind == "manage":
        reply = manage(rest, widgets_store)
        await send_card(chat_id, reply, widgets_store.load())
