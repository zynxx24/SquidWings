"""Web pages inside Telegram (Mini Apps), for the owner, so web work never needs another browser.

* The bot's menu button opens SquidWings itself inside Telegram. It follows the public link: every new
  Cloudflare link (``tunnel.announce``) moves the button to it.
* Links the agent gives in a Telegram answer that point to this machine (its public link, a ``preview_url``
  quick tunnel) become buttons that open inside Telegram.
* When a command in the chat's Terminal asks for a password while the owner writes from Telegram, the owner
  gets a button that opens this chat's Terminal inside Telegram (``/?session=...&panel=terminal``). The page
  proves it is the owner's Telegram with Telegram's signed data (brain/security/telegram_webapp.py) before
  the Terminal opens over the tunnel.

Only the owner's private chat gets any of this. A customer of a public bot must never get a button into the
owner's app: with REMOTE_PIN off it is the whole agent.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from brain.config import credentials
from brain.utils.logger import get_logger
from brain.utils.workspace_context import get_telegram_chat

logger = get_logger(__name__)

MENU_TEXT = "SquidWings"
MAX_LINK_BUTTONS = 3
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]{1,80})\]\((https://[^)\s]+)\)")
_BARE_LINK = re.compile(r"https://[^\s<>()\[\]\"'`]+")


def owner_chat() -> str:
    """The owner's private chat id, or "" when Telegram is not set up (or the id is not a private chat)."""
    chat = str(credentials.get("telegram_chat_id") or "").strip()
    return chat if re.fullmatch(r"\d{1,20}", chat) else ""


def is_owner(chat_id: str) -> bool:
    owner = owner_chat()
    return bool(owner) and str(chat_id).strip() == owner


def public_base() -> str:
    """This app's public https address (the kept Cloudflare link), or "" when it has none."""
    from brain.utils import tunnel

    url = tunnel.get_public_url() or ""
    return url.rstrip("/") if url.startswith("https://") else ""


def terminal_url(session: str, base: str | None = None) -> str:
    """The address that opens ``session``'s chat with its Terminal panel, or "" without a public link."""
    base = public_base() if base is None else base.rstrip("/")
    if not base or not session:
        return ""
    return f"{base}/?{urlencode({'session': session, 'panel': 'terminal'})}"


def _ours(url: str, base: str) -> bool:
    """A link to this machine: its own public address or a quick tunnel to one of its dev servers."""
    host = (urlsplit(url).hostname or "").lower()
    own = (urlsplit(base).hostname or "").lower() if base else ""
    return bool(host) and (host == own or host.endswith(".trycloudflare.com"))


def link_buttons(text: str, chat_id: str, base: str | None = None) -> list[dict[str, str]]:
    """Buttons that open, inside Telegram, the links of ``text`` that point to this machine. Empty for any
    chat but the owner's."""
    if not is_owner(chat_id):
        return []
    base = public_base() if base is None else base
    found: dict[str, str] = {}
    for label, url in _MARKDOWN_LINK.findall(text or ""):
        url = url.rstrip(".,;:!?")
        if _ours(url, base) and url not in found:
            found[url] = label.strip()
    for url in _BARE_LINK.findall(text or ""):
        url = url.rstrip(".,;:!?")
        if _ours(url, base) and url not in found:
            found[url] = ""
    buttons = []
    for url, label in list(found.items())[:MAX_LINK_BUTTONS]:
        name = label or ("Buka di Telegram" if len(found) == 1 else f"Buka {urlsplit(url).hostname}")
        buttons.append({"label": name[:64], "url": url, "kind": "web"})
    return buttons


async def set_menu(url: str) -> bool:
    """Point the bot's menu button, in the owner's chat only, at ``url`` (opened inside Telegram)."""
    from brain.agent.team_outputs import OutputError, telegram_call

    chat = owner_chat()
    if not chat or not url.startswith("https://"):
        return False
    try:
        await telegram_call("setChatMenuButton", {
            "chat_id": int(chat),
            "menu_button": {"type": "web_app", "text": MENU_TEXT, "web_app": {"url": url}},
        })
    except OutputError as exc:
        logger.info(f"[telegram] menu button not set: {exc}")
        return False
    return True


async def ask_for_password(session: str) -> bool:
    """When this turn came from the owner's Telegram: send a button that opens the chat's Terminal inside
    Telegram, to type the password there. True when the button went out."""
    from brain.agent.team_outputs import OutputError, send_rich

    chat = get_telegram_chat()
    if not chat or not is_owner(chat):
        return False
    url = terminal_url(session)
    try:
        if not url:
            await send_rich(["<b>Perintah ini minta password sudo.</b>\n\nBelum ada link publik untuk membuka "
                             "Terminal dari HP, jadi ketik password-nya di panel Terminal di komputer."], chat)
            return False
        await send_rich([
            "<b>Perintah ini minta password sudo.</b>\n\nKetuk <b>Ketik password</b>: Terminal chat ini terbuka di "
            "dalam Telegram. Ketik password di sana, lalu tekan Enter. Password tidak lewat chat dan tidak dilihat AI."
        ], chat, buttons=[{"label": "Ketik password", "url": url, "kind": "web"}])
    except (OutputError, httpx.HTTPError) as exc:
        logger.warning(f"[telegram] could not send the Terminal button: {exc}")
        return False
    return True


def announce_text(public_url: str, pin: bool) -> str:
    """The message that goes with a new public link."""
    where = html.escape(public_url)
    if pin:
        return (f"<b>SquidWings sudah jalan</b>\n\nKetuk <b>Buka di Telegram</b> untuk memakainya di sini, atau buka "
                f"di browser. Link masuk berlaku 30 menit, setelah itu browser tetap masuk 30 hari.\n\nAlamat: {where}")
    return (f"<b>SquidWings sudah jalan</b>\n\nKetuk <b>Buka di Telegram</b> untuk memakainya di sini, tanpa browser "
            f"lain. Tombol menu bot juga membukanya.\n\nAlamat: {where}")


def announce_buttons(link: str) -> list[dict[str, Any]]:
    return [{"label": "Buka di Telegram", "url": link, "kind": "web"}, {"label": "Buka di browser", "url": link}]


__all__ = ["announce_buttons", "announce_text", "ask_for_password", "is_owner", "link_buttons", "owner_chat",
           "public_base", "set_menu", "terminal_url"]
