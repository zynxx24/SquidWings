"""One guide leads a request, the rest support it: video, 3D, colour and assistant work get a clear lead, and
work words no longer pull in the friend guide or the Rust guide (skills/builtin, rust/core/src/skills/book.rs)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import skills
from brain.config.constants import TaskType
from brain.harness import briefing

ROOT = Path(__file__).resolve().parents[1]
ROOM = 400_000
UI_DESIGN = {"design-ui", "frontend-design", "ui-ux-pro-max", "impeccable", "accessibility"}


@pytest.fixture(autouse=True)
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    # No chat folder: what wakes is decided by this request alone.
    monkeypatch.setattr(briefing, "get_active_workspace", lambda: None)


def guide(message: str, task: TaskType = TaskType.ACTIVITY) -> tuple[str, list[str], str | None]:
    text, used = briefing.skill_guidance(message, task, ROOM)
    lead = text.split("Lead: ", 1)[1].split(".", 1)[0] if "Lead: " in text else None
    return text, used, lead


@pytest.mark.parametrize(("message", "lead"), [
    ("jadi sutradara: bikin video pendek 30 detik tentang pantai kuta, atur shot, kamera, warna", "sutradara"),
    ("buatkan video 3d logo kopi berputar dengan grading warna sinematik", "sutradara"),
    ("bikin video explainer tentang sejarah bali pakai narasi dan musik", "sutradara"),
    ("buat storyboard dan shot list untuk iklan sepatu", "sutradara"),
    ("bikin animasi 3d planet berputar untuk intro youtube", "sutradara"),
    ("render adegan 3d rumah minimalis dengan pencahayaan sore", "adegan-3d"),
    ("bikin model 3d kursi lalu render jadi gambar", "adegan-3d"),
    ("warnai ulang foto ini biar lebih hangat", "warna"),
    ("grading warna video vlog saya biar kayak film", "warna"),
    ("animasikan judul ini biar masuk mantul di studio", "gerak"),
    ("cek frame studio detik 3, teksnya kepotong nggak", "baca-gambar"),
    ("ingetin aku besok jam 9 bayar listrik", "asisten-pribadi"),
    ("tolong rangkum jadwal kuliah minggu ini dan buat to do list", "asisten-pribadi"),
])
def test_production_and_assistant_work_has_one_lead_and_no_web_design_partner(message: str, lead: str) -> None:
    text, used, found = guide(message)
    assert found == lead and used[0] == lead
    assert not UI_DESIGN & set(used), "a video, 3D, colour or errand job gets no rotating web design guide"


def test_the_lead_comes_whole_and_first_and_its_crew_as_short_entries() -> None:
    text, used, _ = guide("buatkan video 3d logo kopi berputar dengan grading warna sinematik")
    assert {"warna", "adegan-3d", "aislop"} <= set(used)
    assert text.index("# Sutradara") < text.index("[SUPPORTING GUIDE warna:") < text.index("[SUPPORTING GUIDE adegan-3d:")
    assert "# Warna:" not in text and "# Adegan 3D" not in text, "supporting guides are opened per section"
    assert 'load_skill(name="warna", section=...)' in text
    assert "Checks that still apply before you finish: aislop." in text


@pytest.mark.parametrize("message", [
    "pusing nih error npm install terus", "aku bingung kenapa hasil render video saya gelap banget",
    "tolong perbaiki error di fungsi login python saya",
])
def test_work_with_feeling_words_gets_no_friend_guide_and_no_rust_guide(message: str) -> None:
    _, used, _ = guide(message)
    assert "teman-curhat" not in used and "build-rust" not in used


def test_a_rust_bug_still_gets_the_rust_guide() -> None:
    _, used, _ = guide("error borrow checker di program rust saya", TaskType.CODE)
    assert "build-rust" in used


@pytest.mark.parametrize("message", ["aku lagi sedih banget, putus sama pacar, pengen cerita",
                                     "aku capek kerja, rasanya pengen resign, gimana ya"])
def test_someone_who_wants_to_talk_still_gets_only_the_friend(message: str) -> None:
    _, used, lead = guide(message)
    assert used == ["teman-curhat"] and lead is None


def test_colour_inside_a_web_job_does_not_take_it_over() -> None:
    text, used, lead = guide("buat landing page untuk kedai kopi dengan warna hangat")
    assert lead is None and "HOW TO USE THE GUIDES" not in text
    assert "build-web" in used and "[SUPPORTING GUIDE" not in text


def test_fetching_a_video_needs_no_director_and_no_voice_guide() -> None:
    _, used, lead = guide("unduh video youtube ini https://youtu.be/x")
    assert "video-audio" in used and lead is None
    assert not {"sutradara", "voice-over"} & set(used)


def test_the_assistant_never_promises_a_reminder_it_cannot_send() -> None:
    body = skills.load_all()["asisten-pribadi"].body
    assert "tidak bisa berbunyi sendiri" in body and "Alarm bangun dan pengingat jadwal" in body


def test_every_guide_a_lead_names_exists() -> None:
    known = set(skills.load_all())
    sources = json.loads((ROOT / "skills" / "sources.json").read_text(encoding="utf-8"))["sources"]
    known |= {entry["name"] for source in sources for entry in source.get("active", [])}
    known |= {p.parent.name for p in (ROOT / "addons").glob("*/skills/*/SKILL.md")}
    for skill in skills.load_all().values():
        assert set(skill.leads) <= known, (skill.name, set(skill.leads) - known)


def test_a_video_with_moving_camera_and_text_brings_the_motion_guide_under_the_director() -> None:
    text, used, lead = guide("bikin video 30 detik pantai kuta dengan kamera dolly dan teks kinetik")
    assert lead == "sutradara" and "gerak" in used
    assert "[SUPPORTING GUIDE gerak:" in text


def test_checking_a_picture_offers_image_look() -> None:
    from skills import selection

    for message in ("lihat screenshot ini, warna apa aja dan teksnya di mana", "baca tulisan di foto struk ini"):
        _, used, _ = guide(message)
        assert "baca-gambar" in used, message
        assert "image_look" in selection.tools_for(used), message


def test_new_guides_have_no_em_dash() -> None:
    for name in ("sutradara", "adegan-3d", "warna", "asisten-pribadi", "gerak", "baca-gambar"):
        assert "—" not in (ROOT / "skills" / "builtin" / f"{name}.md").read_text(encoding="utf-8"), name
