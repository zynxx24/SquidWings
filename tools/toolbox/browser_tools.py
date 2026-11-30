"""Digital assistant tools: do a simple task in Chrome for the user, with the user's own accounts.

The work happens in ``brain.browser``: Chrome profiles, history and bookmarks, file search, encrypted logins,
and one Chrome per chat. The skill ``asisten-digital`` holds the working order and the rules for handing a
step back to the user.
"""

from __future__ import annotations

import asyncio
from typing import Any

from brain.browser import files, history, logins, profiles, session

from .catalog import group, param, spec

group("browser", "Asisten digital: kerjakan tugas di Chrome dengan akun pengguna (buka situs, login, unggah file, isi form, kirim)",
      "upload ke, unggah ke, uploadkan ke, kirim tugas, kumpulkan tugas, serahkan tugas, submit tugas, isi formulir di, "
      "isi google form, google classroom, classroom, elearning, e-learning, moodle, asisten digital, pakai akun, "
      "akun chrome, di chrome, buka chrome")

_PAGE = ("Returns the page as a numbered element list (`elements`), its text, and `needs_user` when the site asks "
         "for a human (CAPTCHA, device check, 2-step code, blocked login): then stop and tell the user `needs_user.say`.")


@spec("browser_accounts", "List the user's Chrome profiles (name and Google account) that fit `query` (empty: all), and "
      "the sites that have a saved login (email masked). Use it to pick the account a task names, e.g. 'akun sekolah'.",
      "browser", [param("query", description="Words naming the account: 'sekolah', an email, a profile name.", required=False,
                        default="")],
      keywords="akun chrome, profil chrome, pakai akun sekolah, pakai akun kerja", lead=True)
def browser_accounts(query: str = "") -> dict[str, Any]:
    found = [p.public() for p in profiles.resolve(query)]
    return {"accounts": found, "saved_logins": logins.entries(),
            "note": "" if found else "Tidak ada profil Chrome yang cocok; tunjukkan daftar lengkap dengan query kosong."}


@spec("browser_find_site", "Find the site of a task in the user's Chrome history and bookmarks, like typing in the "
      "address bar: returns url, title, profile and account, best first. Prefer a page the user visited before. "
      "When nothing fits, use web_search.",
      "browser", [param("query", description="What the site is, e.g. 'classroom xii pplg' or 'portal pkl'."),
                  param("account", description="Only this account's profile (words or email).", required=False, default="")],
      keywords="history chrome, riwayat chrome, bookmark chrome, link tugas", lead=True)
async def browser_find_site(query: str, account: str = "") -> dict[str, Any]:
    pool = profiles.resolve(account) if account else profiles.profiles()
    return {"sites": await asyncio.to_thread(history.search, query, pool)}


@spec("browser_find_file", "Find the file a task names in the user's folders (home and chat folders): returns path, "
      "name, size and date, best first. When two or more look right, ask the user which one before uploading.",
      "browser", [param("query", description="Words from the file name, e.g. 'laporan pkl'."),
                  param("types", description="Allowed types, e.g. 'pdf docx' or the page's accept value '.pdf,.png'.",
                        required=False, default="")],
      keywords="file yang mau diupload, file untuk diunggah", lead=True)
async def browser_find_file(query: str, types: str = "") -> dict[str, Any]:
    return await asyncio.to_thread(files.search, query, types)


@spec("browser_open", "Open a site in Chrome as the user, with the account's own Chrome window (the assistant's twin "
      "of that profile; it stays logged in after the first login). The site becomes one the user asked for: only "
      "there may the assistant type and upload. " + _PAGE,
      "browser", [param("url", description="Address to open."),
                  param("account", description="Which account: words, email or profile from browser_accounts.")],
      keywords="buka di chrome, buka classroom", lead=True, network=True, read_only=False)
async def browser_open(url: str, account: str) -> dict[str, Any]:
    found = profiles.resolve(account)
    if not found:
        return {"ok": False, "error": f"Tidak ada akun Chrome yang cocok dengan '{account}'.",
                "accounts": [p.public() for p in profiles.profiles()]}
    exact = [p for p in found if account.strip().lower() in (p.email.lower(), p.dir.lower(), p.name.lower())]
    if len(found) > 1 and not exact:
        return {"ok": False, "choose_account": [p.public() for p in found[:6]],
                "say": "Ada beberapa akun yang cocok. Tanyakan ke pengguna akun yang mana, lalu panggil lagi dengan email-nya."}
    return await session.open_url((exact or found)[0], url)


@spec("browser_view", "Look at the page again (after waiting, or after the user finished a step). " + _PAGE, "browser",
      network=True)
async def browser_view() -> dict[str, Any]:
    return await session.view()


@spec("browser_click", "Click element [index] from the last browser_view. " + _PAGE, "browser",
      [param("index", "int", "Element number.")], network=True, read_only=False)
async def browser_click(index: int) -> dict[str, Any]:
    return await session.click(int(index))


@spec("browser_type", "Type text into field [index] (it replaces what is there); enter=true presses Enter after. "
      "Only on the sites the user asked for. Never type a password here: use browser_login. " + _PAGE, "browser",
      [param("index", "int", "Element number."), param("text", description="Text to type."),
       param("enter", "bool", "Press Enter after typing.", required=False, default=False)], network=True, read_only=False)
async def browser_type(index: int, text: str, enter: bool = False) -> dict[str, Any]:
    return await session.type_text(int(index), str(text), bool(enter))


@spec("browser_choose", "Pick an option in a dropdown [index] by its text. " + _PAGE, "browser",
      [param("index", "int", "Element number of the <select>."), param("option", description="Option text.")],
      network=True, read_only=False)
async def browser_choose(index: int, option: str) -> dict[str, Any]:
    return await session.choose(int(index), str(option))


@spec("browser_key", "Press a key on the page: Enter, Tab, Escape, Backspace, ArrowDown, ArrowUp, Space. " + _PAGE, "browser",
      [param("key", description="Key name.", enum=["Enter", "Tab", "Escape", "Backspace", "ArrowDown", "ArrowUp", "Space"])],
      network=True, read_only=False)
async def browser_key(key: str) -> dict[str, Any]:
    return await session.press(str(key))


@spec("browser_scroll", "Scroll the page to see more elements. " + _PAGE, "browser",
      [param("direction", description="down, up, top or bottom.", required=False, default="down",
             enum=["down", "up", "top", "bottom"])], network=True)
async def browser_scroll(direction: str = "down") -> dict[str, Any]:
    return await session.scroll(str(direction))


@spec("browser_back", "Go back one page. " + _PAGE, "browser", network=True)
async def browser_back() -> dict[str, Any]:
    return await session.back()


@spec("browser_upload", "Attach a file to the upload field [index] (an input:file, or the button that opens the file "
      "dialog). Only on the sites the user asked for. Check that the file name shows on the page before submitting. " + _PAGE,
      "browser", [param("index", "int", "Element number."), param("path", description="Full path from browser_find_file.")],
      network=True, read_only=False)
async def browser_upload(index: int, path: str) -> dict[str, Any]:
    return await session.upload(int(index), str(path))


@spec("browser_login", "Type the user's saved email or password for this page's site into field [index]. The value "
      "is never shown to you. With no saved login it returns `login_url`: give the user that link (the form keeps "
      "the password out of the chat) and wait for 'lanjut'. Never ask for a password in the chat. " + _PAGE,
      "browser", [param("index", "int", "Element number of the email or password field."),
                  param("field", description="email or password.", enum=["email", "password"]),
                  param("email_hint", description="Part of the email, when the site has more than one saved login.",
                        required=False, default="")],
      network=True, read_only=False)
async def browser_login(index: int, field: str, email_hint: str = "") -> dict[str, Any]:
    return await session.type_login(int(index), str(field), str(email_hint))


@spec("browser_screenshot", "Share a picture of the page in the chat (for the user, or to report the result).", "browser",
      network=True)
async def browser_screenshot() -> dict[str, Any]:
    return await session.screenshot()


@spec("browser_close", "Close this chat's Chrome windows when the task is done. Saved logins and the accounts' "
      "sessions stay.", "browser", read_only=False)
def browser_close() -> dict[str, Any]:
    return {"closed": session.close()}
