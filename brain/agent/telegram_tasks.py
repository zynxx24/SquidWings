"""The owner's task queue on Telegram: send several tasks while away, see them, cancel them.

The owner's messages to one flow are answered one at a time (a lock per chat in ``TeamOrchestrator``). Before
this queue, a fourth message while three were waiting was dropped without a word. Now each task gets a number,
the owner is told where it stands ("antrean ke-2"), when a waiting task starts, and ``/antrean`` and ``/batal``
show and cancel them. Customers of a public bot keep their own small limit; this is for the owner only.

The queue lives in memory: a restart of the server forgets the tasks that were still waiting (the owner is told
by the restart notice, not here).
"""

from __future__ import annotations

import html
import time
from dataclasses import dataclass, field

MAX_OWNER_TASKS = 20
TITLE_CHARS = 60


@dataclass
class Task:
    number: int
    team_id: str
    text: str
    queued_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    run_id: str = ""
    cancelled: bool = False
    waited: bool = False  # it had to wait behind another task when it came in

    @property
    def title(self) -> str:
        line = " ".join(self.text.split())
        return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1] + "…"


def _minutes(seconds: float) -> str:
    minutes = int(seconds // 60)
    return "baru saja" if minutes < 1 else f"{minutes} menit"


class OwnerTasks:
    """The owner's tasks per chat, oldest first. Running tasks stay listed until they finish."""

    def __init__(self, limit: int = MAX_OWNER_TASKS) -> None:
        self.limit = limit
        self._tasks: dict[str, list[Task]] = {}
        self._counter = 0

    def add(self, chat_id: str, team_id: str, text: str) -> Task | None:
        """A new task, or None when the chat already has ``limit`` tasks."""
        tasks = self._tasks.setdefault(chat_id, [])
        if len(tasks) >= self.limit:
            return None
        self._counter += 1
        task = Task(self._counter, team_id, text)
        tasks.append(task)
        return task

    def ahead(self, chat_id: str, task: Task) -> int:
        """How many tasks of the same flow come before this one (0: it runs now)."""
        tasks = self._tasks.get(chat_id, [])
        return sum(1 for t in tasks[: tasks.index(task)] if t.team_id == task.team_id) if task in tasks else 0

    def start(self, task: Task, run_id: str = "") -> None:
        task.started_at = task.started_at or time.time()
        task.run_id = run_id or task.run_id

    def finish(self, chat_id: str, task: Task) -> int:
        """Take the task off the list. Returns how many tasks are still left in this chat."""
        tasks = self._tasks.get(chat_id, [])
        if task in tasks:
            tasks.remove(task)
        if not tasks:
            self._tasks.pop(chat_id, None)
        return len(tasks)

    def tasks(self, chat_id: str) -> list[Task]:
        return list(self._tasks.get(chat_id, []))

    def pick(self, chat_id: str, which: str) -> list[Task]:
        """The tasks ``/batal`` means: "semua", one number, or (empty) the newest one."""
        tasks = self.tasks(chat_id)
        word = which.strip().lstrip("#").lower()
        if word in {"semua", "all"}:
            return tasks
        if not word:
            return tasks[-1:]
        if word.isdigit():
            return [t for t in tasks if t.number == int(word)]
        return []

    def describe(self, chat_id: str, now: float | None = None) -> str:
        """The list for ``/antrean`` (Telegram HTML)."""
        now = now or time.time()
        tasks = self.tasks(chat_id)
        if not tasks:
            return "📭 <b>Antrean kosong.</b> Kirim tugas kapan saja, saya kerjakan satu per satu."
        lines = [f"📋 <b>Antrean tugas</b> ({len(tasks)}/{self.limit})"]
        for task in tasks:
            title = html.escape(task.title)
            if task.started_at:
                lines.append(f"▶️ <b>#{task.number}</b> {title}\n    dikerjakan, {_minutes(now - task.started_at)}")
            else:
                lines.append(f"⏳ <b>#{task.number}</b> {title}\n    menunggu, masuk {_minutes(now - task.queued_at)} lalu")
        lines.append("\nBatalkan dengan <code>/batal 3</code> (nomor tugas), <code>/batal</code> (yang terakhir), "
                     "atau <code>/batal semua</code>.")
        return "\n".join(lines)
