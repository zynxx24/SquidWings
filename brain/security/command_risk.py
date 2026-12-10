"""Judge a shell command by what it does, not by how it is spelled.

The command is split into its parts with ``shlex`` rules (``;``, ``&&``, ``||``, ``|``, ``&``, new lines), wrappers
such as ``sudo``, ``env``, ``nohup`` and ``timeout`` are peeled off, ``~`` and ``$HOME`` are expanded, and each part
is judged:

* **Recursive deletes** (``rm -r``, ``find -delete``, ``chmod/chown -R``) are fine inside the folder being worked in,
  inside the chat workspace and in ``/tmp``; aimed at the home folder, a parent of it, or a system folder they are
  refused.
* **Running fetched or decoded text** (``curl … | sh``, ``base64 -d | bash``, ``bash <(curl …)``,
  ``sh -c "$(curl …)"``) is refused unless it comes straight from a known installer (nvm, composer, bun, rustup ...).
  The agent can always download the script to a file, read it, and run the file.
* **Key material** (``~/.ssh`` private keys, ``authorized_keys``, ``~/.aws``, ``~/.gnupg``, browser profiles,
  agent login files, SquidWings' own credential stores) is never read, copied or sent by a command.
* **Inline code** (``python -c``, ``node -e`` ...) that deletes trees while naming the home folder or ``/`` is refused.
* **Root shells** (``sudo -i``, ``sudo su``, ``sudo bash``) are refused; ``sudo <one command>`` is judged as that
  command, so framework work (apt, nginx, MySQL) still runs.

A second look (``second_look`` in the same file) catches what the first one cannot see: secret paths glued to a
flag, ``@`` or ``=``, or relative to a ``cd`` or ``tar -C``; copying a whole folder that holds keys; recursive
deletes fed by ``xargs``, a loop or ``$(...)``; and ``env`` piped to the network. Local files sent to another
machine are allowed but marked ``uploads``, so a chat holding outside text asks first (brain/security/taint.py).

The judging is Rust (``rust/core/src/command_risk.rs``: Python's ``shlex``, ``normpath``, ``pathlib`` and
``urlsplit`` rules reproduced, checked against the old Python on 25,562 commands in
``tests/eval_data/command_risk_golden.json.gz``). This file looks up what lives on the machine: the home folder,
the secret paths, the resolved workspace and the process folder. The result is a ``Risk``; like ``urlsplit``,
a URL with a malformed host raises ``ValueError``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from brain.utils import rust_core


@dataclass(frozen=True)
class Risk:
    blocked: bool = False
    reason: str = ""
    root: bool = False          # the command asks for sudo (judged by the rest of it)
    fetches: bool = False       # it runs something fetched from the network (an installer)
    uploads: bool = False       # it sends local files to another machine

    @property
    def ok(self) -> bool:
        return not self.blocked


def _home() -> Path:
    return Path(os.path.expanduser("~")).resolve()


def secret_paths(home: Path | None = None) -> list[Path]:
    """Files and folders a command must never read or send."""
    h = home or _home()
    from brain.config import paths

    found = [h / ".gnupg", h / ".aws", h / ".netrc", h / ".git-credentials", h / ".docker" / "config.json",
             h / ".kube", h / ".config" / "gh" / "hosts.yml", h / ".codex" / "auth.json",
             h / ".claude" / ".credentials.json", h / ".mozilla", h / ".config" / "google-chrome",
             h / ".config" / "chromium", h / ".password-store", h / ".pgpass", Path("/etc/shadow"),
             *paths.secret_stores()]
    # The stores moved out of the repo are reached through links: guard the real place as well.
    return list(dict.fromkeys([*found, *(p.resolve() for p in found)]))


def _process_cwd() -> str | None:
    """``Path.cwd()``, or None when the folder the process runs in has been removed."""
    try:
        return os.getcwd()
    except OSError:
        return None


def assess(command: str, cwd: str | Path | None = None, workspace: str | Path | None = None) -> Risk:
    """How dangerous ``command`` is when run from ``cwd`` in the chat's ``workspace``."""
    if not (command or "").strip():
        return Risk()
    home = _home()
    base = str(Path(workspace).resolve()) if workspace else None
    judge = rust_core.core().security.assess_command
    where = str(cwd) if cwd else None
    # The secret paths cost ~20 link lookups, so they are looked up only when a word names an absolute path
    # (Rust answers None then), exactly where the old Python looked them up.
    out = judge(command, where, base, str(home), None, _process_cwd())
    if out is None:
        out = judge(command, where, base, str(home), [str(p) for p in secret_paths(home)], _process_cwd())
    if out is None:  # with the secret paths given, the judge always answers
        raise RuntimeError("command_risk: the Rust judge asked for the secret paths twice")
    blocked, reason, root, fetches = out
    if blocked:
        return Risk(blocked, reason, root, fetches)
    blocked, reason, uploads = rust_core.core().security.second_look(
        command, where, base, str(home), [str(p) for p in secret_paths(home)], _process_cwd())
    return Risk(blocked, reason, root, fetches, uploads)
