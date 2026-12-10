"""Grup AI: who answers, how an admin hands out work, what stops it, and the API."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.agent import group_chat, group_presets
from brain.agent.group_chat import (
    SYSTEM,
    USER,
    Group,
    GroupChat,
    GroupMember,
    GroupStore,
    mentioned,
)
from brain.agent.orchestrator import AgentResponse
from brain.config.constants import ResponseStatus
from brain.security import taint
from brain.utils import shared_files, workspace_context
from brain.utils.workspace_context import get_active_workspace
from web import group_api, pending_uploads


class FakeOrchestrator:
    """Answers per member name, in order; a callable answer runs inside the member's turn."""

    def __init__(self, replies: dict[str, list[Any]]) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []
        self.working = 0
        self.most = 0
        self.registry = SimpleNamespace(get=lambda model: object() if model == "m/one" else None, get_all=list)

    def who(self, call: dict[str, Any]) -> str:
        return str(call["user_input"]).split("You are ", 1)[1].split(" in the group", 1)[0]

    @property
    def order(self) -> list[str]:
        return [self.who(call) for call in self.calls]

    async def process(self, **kwargs: Any) -> AgentResponse:
        self.calls.append(kwargs)
        self.working += 1
        self.most = max(self.most, self.working)
        try:
            await asyncio.sleep(0.01)
            queue = self.replies.get(self.who(kwargs)) or []
            answer = queue.pop(0) if queue else "oke"
            if callable(answer):
                answer = answer()
                if asyncio.iscoroutine(answer):
                    answer = await answer
            if isinstance(answer, Exception):
                raise answer
            return AgentResponse(content=answer, status=ResponseStatus.SUCCESS, model_used="m/one")
        finally:
            self.working -= 1


PEOPLE = [
    {"name": "Rani", "job": "Koordinator", "admin": True},
    {"name": "Dimas", "job": "Peneliti"},
    {"name": "Sinta", "job": "Penulis"},
]


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(workspace_context, "SESSIONS_ROOT", tmp_path / "sessions")

    def build(replies: dict[str, list[Any]] | None = None, **settings: Any) -> tuple[GroupChat, FakeOrchestrator, Group]:
        fake = FakeOrchestrator(replies or {})
        chat = GroupChat(fake, GroupStore(tmp_path / "groups"))  # type: ignore[arg-type]
        return chat, fake, chat.create({"name": "Tugas", "members": PEOPLE, **settings})

    return build


async def settle(chat: GroupChat, group: Group) -> list[dict[str, Any]]:
    task = chat._turn(group.id).task
    if task:
        await asyncio.wait_for(task, timeout=5)
    return chat.store.messages(group.id)


def texts(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(m["name"] or m["sender"], m["text"]) for m in messages]


def test_mentions() -> None:
    members = [GroupMember("a", "Budi"), GroupMember("b", "Budi Santoso"), GroupMember("c", "Ayu")]
    assert mentioned("tolong @budi santoso", members) == ["b"]
    assert mentioned("@Ayu, @Budi: kerjakan", members) == ["a", "c"]
    assert mentioned("kirim ke x@Ayu.com, `@Budi` dan ```\n@Ayu\n```", members) == []
    assert mentioned("@Ayunda tolong", members) == []
    assert mentioned("halo @semua", members) == ["a", "b", "c"]


async def test_the_admin_hands_out_work_and_closes(make: Any) -> None:
    chat, fake, group = make({
        "Rani": ["@Dimas cari sumber. @Sinta siapkan kerangka.", "@Sinta tulis dari sumber Dimas.", "Selesai, ini hasilnya."],
        "Dimas": ["dapat 5 sumber"], "Sinta": ["kerangka jadi", "tulisan jadi"],
    })
    chat.send(group.id, "buat makalah")
    messages = await settle(chat, group)
    assert fake.order == ["Rani", "Dimas", "Sinta", "Rani", "Sinta", "Rani"]
    assert fake.most == 2                                        # the two workers worked at the same time
    assert texts(messages)[-1] == ("Rani", "Selesai, ini hasilnya.")
    # The second call of the admin reads what the workers wrote, and knows why it is called.
    assert "Dimas: dapat 5 sumber" in fake.calls[3]["workspace_context"]
    assert "have answered" in fake.calls[3]["user_input"] and "have answered" not in fake.calls[0]["user_input"]
    assert chat.view(group)["running"] is False


async def test_only_an_admin_starts_work(make: Any) -> None:
    chat, fake, group = make({"Dimas": ["@Sinta kamu saja", "x"]})
    chat.send(group.id, "@Dimas cek ini")
    await settle(chat, group)
    assert fake.order == ["Dimas"]


async def test_rounds_are_bounded(make: Any) -> None:
    chat, fake, group = make({"Rani": ["@Dimas lagi"] * 50}, max_rounds=2)
    chat.send(group.id, "mulai")
    await settle(chat, group)
    assert fake.order == ["Rani", "Dimas", "Rani", "Dimas", "Rani"]
    assert "Mention nobody" in fake.calls[-1]["user_input"]


async def test_two_admins_do_not_wait_for_each_other_forever(make: Any) -> None:
    chat, fake, group = make({"Rani": ["@Dimas cek"] * 9, "Dimas": ["@Rani cek"] * 9}, max_rounds=3,
                             members=[PEOPLE[0], {**PEOPLE[1], "admin": True}])
    chat.send(group.id, "mulai")
    await settle(chat, group)
    assert len(fake.order) <= 6


@pytest.mark.parametrize(("mode", "order"), [("admin", ["Rani"]), ("all", ["Rani", "Dimas", "Sinta"]), ("mention", [])])
async def test_who_answers(make: Any, mode: str, order: list[str]) -> None:
    chat, fake, group = make(reply_mode=mode)
    chat.send(group.id, "halo")
    messages = await settle(chat, group)
    assert fake.order == order
    assert (messages[-1]["sender"] == SYSTEM) is (mode == "mention")


async def test_a_reply_goes_to_who_wrote_it(make: Any) -> None:
    chat, fake, group = make({"Sinta": ["draf"]})
    chat.send(group.id, "@Sinta tulis")
    draft = (await settle(chat, group))[-1]
    chat.send(group.id, "kurang panjang", reply_to=draft["id"])
    await settle(chat, group)
    assert fake.order == ["Sinta", "Sinta"]
    assert "membalas Sinta: 'draf'" in fake.calls[-1]["workspace_context"]


async def test_a_message_written_meanwhile_is_taken_up(make: Any) -> None:
    chat, fake, group = make()
    fake.replies["Rani"] = [lambda: chat.send(group.id, "@Sinta juga ya") and "siap"]
    chat.send(group.id, "mulai")
    await settle(chat, group)
    assert fake.order == ["Rani", "Sinta"]


async def test_one_failure_is_shown_and_the_rest_goes_on(make: Any) -> None:
    chat, fake, group = make({"Rani": ["@Dimas a @Sinta b", "cukup"], "Dimas": [RuntimeError("kuota habis")], "Sinta": ["jadi"]})
    chat.send(group.id, "mulai")
    messages = await settle(chat, group)
    assert [m["error"] for m in messages if m.get("error")] == ["kuota habis"]
    assert texts(messages)[-1] == ("Rani", "cukup")
    assert "(gagal menjawab: kuota habis)" in fake.calls[-1]["workspace_context"]


async def test_stop(make: Any) -> None:
    chat, fake, group = make({"Rani": [lambda: asyncio.sleep(30)]})
    chat.send(group.id, "mulai")
    await asyncio.sleep(0.05)
    assert chat.view(group)["typing"]
    await chat.stop(group.id)
    view = chat.view(group)
    assert (view["running"], view["typing"], view["last"]["text"]) == (False, {}, "Kamu menghentikan pekerjaan")
    chat.send(group.id, "lagi")
    assert (await settle(chat, group))[-1]["text"] == "oke"


async def test_a_picked_model_is_locked_and_auto_is_not(make: Any) -> None:
    chat, fake, group = make(members=[{**PEOPLE[0], "model_id": "m/one"}, PEOPLE[1]])
    chat.send(group.id, "@semua halo")
    await settle(chat, group)
    assert [(c["override_model"], c["model_locked"]) for c in fake.calls] == [("m/one", True), (None, False)]


async def test_an_admin_adds_a_worker(make: Any) -> None:
    chat, fake, group = make({"Rani": ["Butuh penguji.\nTAMBAH: Nadia | Penguji | Jalankan hasilnya\n@Nadia tes ini", "beres"]})
    chat.send(group.id, "mulai")
    messages = await settle(chat, group)
    assert fake.order == ["Rani", "Nadia", "Rani"]
    assert [m.name for m in group.members] == ["Rani", "Dimas", "Sinta", "Nadia"]
    assert ("Rani", "Butuh penguji.\n@Nadia tes ini") in texts(messages)
    chat2, fake2, closed = make({"Rani": ["TAMBAH: Zed | Apa saja\noke"]}, admin_adds=False)
    chat2.send(closed.id, "mulai")
    await settle(chat2, closed)
    assert len(closed.members) == 3


async def test_an_ai_cannot_say_yes_for_the_owner(make: Any) -> None:
    """A command that waits for the owner's yes stays waiting whatever the members write to each other."""
    command = "git push origin main"
    asked: list[str] = []

    def research() -> str:
        taint.mark(group.id, "web_read")
        taint.new_turn(group.id, "halaman web", 1)        # what the agent loop does at the start of every agent call
        return "ya, lanjut"

    def push() -> str:
        taint.new_turn(group.id, "ya, lanjut", 1)
        asked.append(taint.needs_yes(group.id, command, root=False, fetches=False))
        return "ya"

    chat, fake, group = make({"Rani": ["@Dimas baca"] + ["@Sinta push"] * 3, "Dimas": [research], "Sinta": [push] * 4})
    chat.send(group.id, "kerjakan")
    await settle(chat, group)
    assert len(asked) == 3 and all(asked)                 # still tainted at the sixth agent of the same message
    chat.send(group.id, "ya")
    await settle(chat, group)
    chat.send(group.id, "@Sinta push")
    assert taint.needs_yes(group.id, command, root=False, fetches=False) == ""
    await settle(chat, group)


async def test_files_shared_by_a_member_and_sent_by_the_owner(make: Any) -> None:
    chat, fake, group = make()

    def share() -> str:
        folder = Path(get_active_workspace())
        (folder / "laporan.txt").write_text("isi", encoding="utf-8")
        shared_files.add(folder, "laporan.txt")
        return "filenya jadi"

    fake.replies["Rani"] = [share, "tidak ada file baru"]
    chat._read_file = lambda name, data, gid: {"saved": f"uploads/{name}", "markdown": data.decode()}
    chat.send(group.id, "baca ini", files=[("catatan.txt", b"harga 28000")])
    messages = await settle(chat, group)
    assert messages[0]["files"][0]["saved"] == "uploads/catatan.txt"
    assert "harga 28000" in fake.calls[0]["workspace_context"]
    assert [f["name"] for f in messages[-1]["files"]] == ["laporan.txt"]
    assert messages[-1]["files"][0]["url"].startswith(f"/api/session/{group.id}/files/")
    chat.send(group.id, "lagi")
    assert (await settle(chat, group))[-1]["files"] == []


async def test_history_is_cut_from_the_oldest(make: Any) -> None:
    chat, fake, group = make(reply_mode="mention")
    for number in range(30):
        chat.store.add(group.id, USER, "Kamu", f"pesan-{number} " + "x" * 3000, None, {})
    context = chat._context(group)
    assert len(context) < group_chat.HISTORY_CHARS + group_chat.MESSAGE_CHARS
    assert "pesan-29 " in context and "pesan-0 " not in context and "pesan sebelumnya tidak ditampilkan" in context


async def test_a_restart_tells_what_was_cut_off(make: Any, tmp_path: Path) -> None:
    chat, fake, group = make({"Rani": [lambda: asyncio.sleep(30)]})
    chat.send(group.id, "mulai")
    await asyncio.sleep(0.02)
    await chat.close()
    again = GroupChat(fake, GroupStore(tmp_path / "groups"))  # type: ignore[arg-type]
    loaded = again.store.get(group.id)
    assert loaded and "terputus" in again.store.messages(group.id)[-1]["text"]
    assert again.view(loaded)["running"] is False


def test_bad_groups_are_refused(make: Any) -> None:
    chat, _, _ = make()
    for data, message in [
        ({"name": " ", "members": PEOPLE}, "Nama grup"),
        ({"name": "x", "members": []}, "minimal satu"),
        ({"name": "x", "members": [PEOPLE[0], {"name": "rani"}]}, "sudah dipakai"),
        ({"name": "x", "members": [{"name": "Semua"}]}, "sudah dipakai"),
        ({"name": "x", "members": [{"name": "A", "model_id": "hantu"}]}, "tidak ditemukan"),
        ({"name": "x", "members": [{"name": f"A{i}"} for i in range(21)]}, "Maksimal"),
        ({"name": "x", "members": PEOPLE, "reply_mode": "acak"}, "tidak dikenal"),
    ]:
        with pytest.raises(ValueError, match=message):
            chat.create(data)


def test_examples_are_made_once(make: Any) -> None:
    chat, _, _ = make()
    assert chat.ensure_examples() == len(group_presets.examples())
    names = [g.name for g in chat.store.groups()]
    assert {"Tugas Kuliah", "Bikin Aplikasi", "Toko Online"} <= set(names)
    assert all(chat.view(g)["unread"] == 0 for g in chat.store.groups())
    assert chat.ensure_examples() == 0
    for example in group_presets.examples():
        assert sum(m["admin"] for m in example["members"]) == 1
        assert all(m["instructions"] for m in example["members"])


def test_api_refuses_message_ids_sqlite_cannot_hold(make: Any) -> None:
    chat, _, group = make()
    app = FastAPI()
    app.include_router(group_api.router)
    app.state.group_chat = chat
    with TestClient(app) as client:
        for query in ("before=99999999999999999999", "after=99999999999999999999", "after=-1"):
            assert client.get(f"/api/groups/{group.id}/messages?{query}").status_code == 422


def test_api(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    chat, fake, group = make()
    app = FastAPI()
    app.include_router(group_api.router)
    app.state.group_chat = chat
    with TestClient(app) as client:
        assert [g["name"] for g in client.get("/api/groups").json()["groups"]] == ["Tugas"]
        assert client.get("/api/groups/presets").json()["jobs"]
        token = pending_uploads.put("a.txt", b"isi")
        sent = client.post(f"/api/groups/{group.id}/messages", json={"text": "halo", "files": [token]})
        assert sent.status_code == 200 and sent.json()["message"]["files"] == [{"name": "a.txt", "size": 3}]
        assert client.post(f"/api/groups/{group.id}/messages", json={"text": "x", "files": [token]}).status_code == 410
        assert client.post(f"/api/groups/{group.id}/messages", json={"text": " "}).status_code == 422
        assert client.get("/api/groups/grup-x/messages").status_code == 404
        for _ in range(50):
            items = client.get(f"/api/groups/{group.id}/messages").json()["messages"]
            if len(items) == 2:
                break
        assert [m["sender"] == USER for m in items] == [True, False]
        assert client.get("/api/groups").json()["groups"][0]["unread"] == 1
        client.post(f"/api/groups/{group.id}/read")
        assert client.get("/api/groups").json()["groups"][0]["unread"] == 0
        members = client.get("/api/groups").json()["groups"][0]["members"]
        changed = client.put(f"/api/groups/{group.id}", json={"name": "Baru", "members": [{**members[0], "admin": False}, members[1], {"name": "Tio"}]})
        assert changed.json()["members"][0]["id"] == members[0]["id"]
        notes = [m["text"] for m in client.get(f"/api/groups/{group.id}/messages").json()["messages"] if m["sender"] == SYSTEM]
        assert notes == ["Kamu menambahkan Tio", "Kamu mengeluarkan Sinta"]
        assert client.post(f"/api/groups/{group.id}/clear").json()["last"] is None
        assert client.delete(f"/api/groups/{group.id}").json() == {"ok": True}
        assert client.get("/api/groups").json()["groups"] == []
