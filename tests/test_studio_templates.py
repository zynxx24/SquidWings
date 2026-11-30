"""New videos as editable HyperFrames projects (the Toba pattern) and copies of any video to change. Offline."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from addons.studio import code_projects, studio_doc, video_templates

needs_cc = pytest.mark.skipif(not (shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")),
                              reason="needs a C compiler to build the engine")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
CHROME = next((p for n in ("google-chrome", "chromium", "chromium-browser") if (p := shutil.which(n))), None)


@pytest.mark.parametrize(("width", "height", "res", "unit"), [(1080, 1920, "portrait", "10.8"), (1920, 1080, "landscape", "10.8"),
                                                               (1080, 1080, "square", "10.8"), (1080, 1350, "portrait", "10.8")])
def test_a_new_video_is_a_hyperframes_project_in_every_shape(tmp_path: Path, width: int, height: int, res: str, unit: str) -> None:
    made = video_templates.create(tmp_path, "Promo Kopi", width, height, "Kopi <Pagi> & teman")
    folder = tmp_path / made["project"]
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert made["project"] == "video/promo-kopi" and made["kind"] == "hyperframes"
    assert "{{" not in page and f'data-width="{width}" data-height="{height}"' in page and f'data-resolution="{res}"' in page
    assert f"--u: {unit}px" in page and "Kopi &lt;Pagi&gt; &amp; teman" in page, "the title is escaped"
    assert json.loads((folder / "package.json").read_text(encoding="utf-8"))["name"] == "promo-kopi"
    assert [p["path"] for p in code_projects.find(tmp_path)] == ["video/promo-kopi"]
    assert (folder / "assets" / "js" / "gsap.min.js").is_file() and (folder / "assets" / "fonts" / "PlusJakartaSans-latin.woff2").is_file()


def test_names_never_collide_and_odd_shapes_are_refused(tmp_path: Path) -> None:
    assert video_templates.create(tmp_path, "intro")["project"] == "video/intro"
    assert video_templates.create(tmp_path, "intro")["project"] == "video/intro-2"
    with pytest.raises(video_templates.TemplateError):
        video_templates.create(tmp_path, "aneh", 1000, 1000)


@needs_cc
def test_the_template_is_editable_like_toba(tmp_path: Path) -> None:
    made = video_templates.create(tmp_path, "promo", 1080, 1920, "Promo")
    blocks = code_projects.blocks(tmp_path, made["project"], "index.html")["blocks"]
    keys = {b["kind"]: [x["key"] for x in blocks if x["kind"] == b["kind"]] for b in blocks}
    assert {"label-1", "judul-1", "keterangan-1", "judul-4"} <= set(keys["text"])
    assert {"--latar", "--aksen", "--teks", "--panel"} <= set(keys["color"])
    assert "adegan-2.data-duration" in keys["time"]


@needs_node
def test_render_writes_the_ripple_back_into_the_page(tmp_path: Path) -> None:
    made = video_templates.create(tmp_path, "tes", 1080, 1080)
    page = tmp_path / made["project"] / "index.html"
    page.write_text(page.read_text(encoding="utf-8").replace('id="adegan-2" class="clip adegan" data-start="3.5" data-duration="4"',
                                                             'id="adegan-2" class="clip adegan" data-start="3.5" data-duration="6.25"'),
                    encoding="utf-8")
    done = subprocess.run(["node", "alat/waktu.mjs"], cwd=page.parent, capture_output=True, text=True, timeout=60, check=True)
    text = page.read_text(encoding="utf-8")
    starts = re.findall(r'id="adegan-(\d)" class="clip adegan" data-start="([\d.]+)"', text)
    assert starts == [("1", "0"), ("2", "3.5"), ("3", "9.75"), ("4", "13.75")] and "18,25" in done.stdout
    assert 'data-composition-id="main" data-start="0" data-duration="18.25"' in text


@pytest.mark.skipif(CHROME is None, reason="needs Chrome")
def test_the_template_plays_in_a_browser(tmp_path: Path) -> None:
    made = video_templates.create(tmp_path, "main", 1920, 1080, "Main")
    page = tmp_path / made["project"] / "index.html"
    done = subprocess.run([str(CHROME), "--headless=new", "--no-sandbox", f"--user-data-dir={tmp_path / 'chrome'}",
                           "--allow-file-access-from-files", "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                          capture_output=True, text=True, timeout=90, check=False)
    dom = done.stdout
    assert 'data-composition-id="main"' in dom
    assert re.search(r'id="judul-1" class="judul"[^>]*style="[^"]*opacity', dom), "adegan.js ran and set up the motion"


def _project_with_caches(root: Path) -> Path:
    made = video_templates.create(root, "asli", 1080, 1920, "Asli")
    folder = root / made["project"]
    for cache, file in (("renders", "a.mp4"), (".layers", "x"), (".thumbnails", "t.png"), (".hyperframes", "c")):
        (folder / cache).mkdir()
        (folder / cache / file).write_bytes(b"cache")
    (folder / "src" / "node_modules" / "pkg").mkdir(parents=True)
    (folder / "src" / "node_modules" / "pkg" / "index.js").write_text("1", encoding="utf-8")
    (folder / "meta.json").write_text(json.dumps({"id": "asli", "name": "asli", "createdAt": "x"}), encoding="utf-8")
    return folder


def test_a_copy_leaves_caches_and_renders_and_the_original_alone(tmp_path: Path) -> None:
    source = _project_with_caches(tmp_path)
    before = (source / "index.html").read_text(encoding="utf-8")
    made = video_templates.duplicate_code(tmp_path, "video/asli", "Versi Cabang")
    copy = tmp_path / made["project"]
    assert made["project"] == "video/versi-cabang"
    assert not any((copy / c).exists() for c in ("renders", ".layers", ".thumbnails", ".hyperframes"))
    assert (copy / "src" / "node_modules" / "pkg" / "index.js").is_file(), "the copy's own build still runs"
    assert json.loads((copy / "meta.json").read_text(encoding="utf-8"))["id"] == "versi-cabang"
    assert (copy / "index.html").stat().st_ino != (source / "index.html").stat().st_ino, "a real copy, never a link"
    (copy / "index.html").write_text("diubah", encoding="utf-8")
    assert (source / "index.html").read_text(encoding="utf-8") == before
    assert video_templates.duplicate_code(tmp_path, "video/asli")["project"] == "video/asli-salinan"


def test_a_studio_project_is_copied_without_its_exports(tmp_path: Path) -> None:
    studio_doc.save(tmp_path, "intro", studio_doc.template())
    (studio_doc.folder(tmp_path, "intro") / "out").mkdir()
    (studio_doc.folder(tmp_path, "intro") / "out" / "intro.mp4").write_bytes(b"mp4")
    made = video_templates.duplicate_studio(tmp_path, "intro", "Intro Baru")
    assert made["project"] == "intro-baru" and studio_doc.load(tmp_path, "intro-baru")[0]["width"] == 1080
    assert not (studio_doc.folder(tmp_path, "intro-baru") / "out").exists()
    with pytest.raises(video_templates.TemplateError):
        video_templates.duplicate_studio(tmp_path, "tidak-ada")


def test_the_api_makes_and_copies_videos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from web.server import app

    monkeypatch.setenv("SQUIDWINGS_WORKSPACE", str(tmp_path))
    client = TestClient(app, client=("127.0.0.1", 50000))
    base = "/api/studio/sess-abcdef123456"
    made = client.post(f"{base}/code/new", json={"name": "Promo", "width": 1920, "height": 1080}).json()
    assert made["project"] == "video/promo" and made["url"].startswith("/studio/code?session=sess-abcdef123456&project=video%2Fpromo")
    assert client.post(f"{base}/code/new", json={"name": "x", "width": 1000, "height": 10}).status_code == 422
    copy = client.post(f"{base}/code/duplicate", json={"project": "video/promo", "name": "promo b"}).json()
    assert copy["project"] == "video/promo-b"
    assert client.post(f"{base}/code/duplicate", json={"project": "../luar"}).status_code == 422
    studio_doc.save(tmp_path, "intro", studio_doc.template())
    assert client.post(f"{base}/project/intro/duplicate", json={"name": "intro 2"}).json()["project"] == "intro-2"
    page = client.get("/studio?embed=1").text
    assert 'name="kind" value="hf" checked' in page and 'id="dup-dialog"' in page
    assert 'id="duplicate"' in client.get("/studio/code").text


def test_the_ai_makes_hyperframes_videos_by_default(tmp_path: Path) -> None:
    from addons.studio.tools import studio_tools

    made = studio_tools.studio_video_new("promo kopi", "4:5", "Kopi", workspace_path=str(tmp_path))
    assert made["ok"] and made["project"] == "video/promo-kopi" and "Video kode" in made["markdown"]
    copy = studio_tools.studio_duplicate("video/promo-kopi", "promo kopi 2", workspace_path=str(tmp_path))
    assert copy["ok"] and copy["project"] == "video/promo-kopi-2"
    assert studio_tools.studio_video_new("x", "3:2", workspace_path=str(tmp_path))["ok"] is False
