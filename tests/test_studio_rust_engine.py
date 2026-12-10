"""The Studio engine's Rust port (rust/src/studio, `squidwings studio`) against the C engine it replaces
(addons/studio/engine/sqengine.c): the same scene must give the same pixels, the same raw video frames
and the same editor blocks. Offline; skipped without cargo (or a built binary) and a C compiler."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from addons.studio import fonts, renderer
from brain.utils import rust_worker

pytestmark = pytest.mark.skipif(
    (shutil.which("cargo") is None and not rust_worker.binary_path().exists())
    or not (shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")),
    reason="needs cargo (or the built Rust binary) and a C compiler")


@pytest.fixture(scope="module")
def engines() -> tuple[list[str], list[str]]:
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    return [str(renderer.build())], [str(rust_worker.binary_path()), "studio"]


def _layer(lid: str, kind: str, **extra):
    layer = {"id": lid, "type": kind, "start": 0, "end": 2, "props": {}}
    layer.update(extra)
    return layer


def _doc(project: Path) -> dict:
    from PIL import Image

    assets = project / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (40, 30))
    for x in range(40):
        for y in range(30):
            img.putpixel((x, y), (x * 6, y * 8, 120, 255 if x < 30 else 128))
    img.save(assets / "pic.png")
    lut = ["LUT_3D_SIZE 2"] + [f"{r * 0.9:.2f} {g * 0.8:.2f} {b * 0.7 + 0.1:.2f}" for b in (0, 1) for g in (0, 1) for r in (0, 1)]
    (assets / "look.cube").write_text("\n".join(lut) + "\n")
    move = {"x": [{"t": 0, "v": 40, "ease": "inOut"}, {"t": 1.5, "v": 150}]}
    return {
        "version": 1, "width": 200, "height": 140, "fps": 12, "duration": 2.0, "background": "#18202a",
        "grade": {"contrast": 0.1, "saturation": 0.2, "vignette": 0.4},
        "fonts": [], "audio": [], "notes": [],
        "layers": [
            _layer("r", "rect", w=80, h=40, radius=10, fill="#e04040", stroke="#ffffff", strokeWidth=3,
                   props={"x": 60, "y": 40, "rotation": 12}, keys=move,
                   shadow={"opacity": 0.6, "distance": 8, "angle": 45, "blur": 4, "color": "#000000"}),
            _layer("e", "ellipse", w=50, h=30, fill="#40c0e0", props={"x": 140, "y": 90, "blur": 2},
                   motionBlur={"samples": 4, "shutter": 180}, keys={"y": [{"t": 0, "v": 30}, {"t": 2, "v": 120}]}),
            _layer("s", "polygon", sides=5, star=True, inner=0.45, radius=26, fill="#f0c020",
                   props={"x": 100, "y": 70, "rotateY": 35, "rotateX": -15},
                   transIn={"type": "iris", "duration": 0.6}, transOut={"type": "wipeLeft", "duration": 0.5}),
            _layer("p", "path", d="M10 10 C 40 -10, 70 40, 90 10 L 90 50 Q 50 70 10 50 Z", w=100, h=60, draw=0.7,
                   fill="#8040ff", stroke="#000000", strokeWidth=2, props={"x": 60, "y": 105, "draw": 0.7, "hue": 40},
                   mask={"shape": "ellipse", "x": 0, "y": 0, "w": 80, "h": 50, "feather": 6}),
            _layer("t", "text", text="Halo Rust\nbaris dua", size=18, fill="#ffffff", stroke="#202020", strokeWidth=2,
                   props={"x": 100, "y": 30, "draw": 1}, keys={"draw": [{"t": 0, "v": 0}, {"t": 1.2, "v": 1}]},
                   wiggle={"freq": 2, "pos": 3, "rot": 4, "scale": 0.05, "seed": 7}),
            _layer("i", "image", src="assets/pic.png", w=60, h=45, fit="cover", radius=8,
                   props={"x": 160, "y": 40, "brightness": 0.1, "temperature": 0.3},
                   lut={"src": "assets/look.cube", "mix": 0.8}, chroma={"color": "#00ff00", "similarity": 0.3}),
        ],
    }


@pytest.fixture
def scene_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fonts, "ttf", lambda family, weight=400: fonts.system_font())
    doc = _doc(tmp_path / "p")
    out = tmp_path / "scene.txt"
    out.write_text(renderer.scene(doc, tmp_path / "p").text, encoding="utf-8")
    return out


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    done = subprocess.run(argv, capture_output=True, timeout=300, check=False, **kw)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-600:]
    return done


def test_stills_match_the_c_engine_pixel_for_pixel(engines, scene_file: Path, tmp_path: Path):
    from PIL import Image, ImageChops

    c, rust = engines
    times = "0.05,0.3,0.7,1.0,1.45,1.8"
    for threads in ("1", "3"):
        for name, cmd in (("c", c), ("r", rust)):
            _run([*cmd, "still", str(scene_file), str(tmp_path / f"{name}{threads}.png"), "--times", times,
                  "--scale", "1.5", "--threads", threads, "--mem", "512"])
        with Image.open(tmp_path / f"c{threads}.png") as a, Image.open(tmp_path / f"r{threads}.png") as b:
            assert a.size == b.size
            diff = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA"))
            assert max(high for _, high in diff.getextrema()) == 0, f"Rust differs from C with {threads} thread(s)"
            assert len(a.convert("RGB").getcolors(maxcolors=1 << 20) or []) > 200, "the scene drew something"


def test_video_frames_match_the_c_engine(engines, scene_file: Path):
    c, rust = engines
    a = _run([*c, "video", str(scene_file), "--threads", "2", "--mem", "512"])
    b = _run([*rust, "video", str(scene_file), "--threads", "2", "--mem", "512"])
    assert len(a.stdout) == 200 * 140 * 4 * 24
    assert a.stdout == b.stdout
    progress = [line for line in b.stderr.decode().splitlines() if line.startswith("frame ")]
    assert progress[0] == "frame 1 24" and progress[-1] == "frame 24 24"


def test_the_c_engine_draws_the_same_frames_every_time(engines, scene_file: Path):
    """Its pool let a late worker take a task into the next job: a row blurred twice, or a crash. With more threads
    than cores that happened to about half the renders."""
    c, rust = engines
    want = _run([*rust, "video", str(scene_file), "--threads", "32", "--mem", "512"]).stdout
    for attempt in range(10):
        got = _run([*c, "video", str(scene_file), "--threads", "32", "--mem", "512"]).stdout
        assert got == want, f"render {attempt + 1} of 10 differs"


def _yuv420(rgba: bytes, w: int, h: int, nv12: bool) -> bytes:
    """swscale's BT.601 limited-range maths, with chroma the mean of each 2x2 block."""
    import numpy as np

    px = np.frombuffer(rgba, dtype=np.uint8).reshape(-1, h, w, 4)[..., :3].astype(np.int32)
    r, g, b = px[..., 0], px[..., 1], px[..., 2]
    y = ((66 * r + 129 * g + 25 * b + 128) >> 8) + 16
    block = (px.reshape(-1, h // 2, 2, w // 2, 2, 3).sum(axis=(2, 4)) + 2) >> 2
    br, bg, bb = block[..., 0], block[..., 1], block[..., 2]
    u = ((-38 * br - 74 * bg + 112 * bb + 128) >> 8) + 128
    v = ((112 * br - 94 * bg - 18 * bb + 128) >> 8) + 128
    frames = []
    for i in range(px.shape[0]):
        chroma = np.stack([u[i], v[i]], axis=-1).reshape(-1) if nv12 else np.concatenate([u[i].ravel(), v[i].ravel()])
        frames.append(np.concatenate([y[i].ravel(), chroma]).astype(np.uint8).tobytes())
    return b"".join(frames)


def test_video_frames_come_as_the_encoders_yuv(engines, scene_file: Path):
    """The export hands x264 and VAAPI their own 4:2:0 YUV: ffmpeg made it on one core, 7 ms a 1080p frame."""
    _, rust = engines
    rgba = _run([*rust, "video", str(scene_file), "--threads", "2", "--mem", "512"]).stdout
    for pix, nv12 in (("yuv420p", False), ("nv12", True)):
        out = _run([*rust, "video", str(scene_file), "--threads", "2", "--mem", "512", "--pix", pix]).stdout
        assert len(out) == 200 * 140 * 3 // 2 * 24
        assert out == _yuv420(rgba, 200, 140, nv12), pix


def test_the_export_asks_the_rust_engine_for_the_encoders_frames():
    from brain.utils import render_hub
    from brain.utils.platform_compat import IS_LINUX, widen_pipe

    rust, c = ["/x/squidwings", "studio"], ["/x/sqengine"]
    vaapi = render_hub.Encoder("vaapi", True, vf="format=nv12,hwupload", args=["-c:v", "h264_vaapi"])
    cpu = render_hub.cpu_encoder("high")
    assert renderer.frame_format(rust, vaapi, 1920, 1080) == "nv12"
    assert renderer.frame_format(rust, cpu, 1920, 1080) == "yuv420p"
    assert renderer.frame_format(c, cpu, 1920, 1080) == "rgba", "the C engine writes RGBA only"
    assert renderer.frame_format(rust, cpu, 1919, 1080) == "rgba", "4:2:0 needs an even size"
    alpha = render_hub.Encoder("prores", False, args=["-c:v", "prores_ks", "-pix_fmt", "yuva444p10le"])
    assert renderer.frame_format(rust, alpha, 1920, 1080) == "rgba"
    if IS_LINUX:
        import fcntl
        import os

        read, write = os.pipe()
        with os.fdopen(read, "rb") as stream:
            assert widen_pipe(stream, renderer.PIPE_BYTES)
            assert fcntl.fcntl(stream.fileno(), fcntl.F_GETPIPE_SZ) == renderer.PIPE_BYTES
        os.close(write)
    assert not widen_pipe(None, renderer.PIPE_BYTES)


def test_a_memory_cap_too_small_fails_like_the_c_engine(engines, scene_file: Path):
    c, rust = engines
    for cmd in (c, rust):
        done = subprocess.run([*cmd, "video", str(scene_file), "--mem", "0.01"], capture_output=True, timeout=60, check=False)
        assert done.returncode == 3 and b"--mem" in done.stderr


SAMPLES = {
    "page.html": '<style>:root{--brand:#ff8800;--font:"Inter"}</style>\n<h1 id="title" data-start="0.5" data-duration="2">Halo</h1>'
                 '<img id="logo" src="assets/logo.png"><script>var x="<b>"</script><p id="n">a <b>b</b></p>',
    "data.json": json.dumps({"title": "Promo", "colors": ["#112233", 4.5], "deep": {"items": [{"name": "x", "n": -2e3}]}}),
    "Video.tsx": 'export const V = () => {\n  const c = "#00ff88";\n  return (<AbsoluteFill style={{background: c}}>\n'
                 '    <Sequence from={15} durationInFrames={45}><h1 title="Judul">Teks {name} lagi</h1></Sequence>\n'
                 '    <Img src={staticFile("foto.jpg")} />\n  </AbsoluteFill>);\n};\n',
    "style.css": "/* --no: 1 */ .a{--gap: 12px; --accent:#abc}",
}


def test_editor_blocks_and_patches_match_the_c_engine(engines, tmp_path: Path):
    c, rust = engines
    for name, text in SAMPLES.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        a, b = _run([*c, "blocks", str(path)]).stdout, _run([*rust, "blocks", str(path)]).stdout
        assert a == b and a, name
        first = json.loads(a.splitlines()[0])
        edits = tmp_path / "edits.tsv"
        edits.write_text(f"{first['start']}\t{first['len']}\t{studio_doc_escape(first['value'])}\tbaru%09x\n", encoding="utf-8")
        results = []
        for cmd in (c, rust):
            path.write_text(text, encoding="utf-8")
            done = _run([*cmd, "patch", str(path), str(edits)])
            results.append((done.stdout, path.read_bytes()))
        assert results[0] == results[1], name
    stale = tmp_path / "edits.tsv"
    stale.write_text("0\t3\tzzz\tnew\n", encoding="utf-8")
    codes = [subprocess.run([*cmd, "patch", str(tmp_path / "page.html"), str(stale)], capture_output=True, check=False).returncode
             for cmd in (c, rust)]
    assert codes == [4, 4], "a span that changed is refused the same way"


def studio_doc_escape(value: str) -> str:
    return value.replace("%", "%25").replace("\t", "%09").replace("\n", "%0A").replace("\r", "%0D")


def test_the_renderer_prefers_rust_and_falls_back_to_c(engines, monkeypatch: pytest.MonkeyPatch):
    assert renderer.engine()[-1] == "studio"
    monkeypatch.setenv("STUDIO_ENGINE", "c")
    assert renderer.engine() == [str(renderer.build())]
    monkeypatch.delenv("STUDIO_ENGINE")
    monkeypatch.setattr(rust_worker, "build", lambda wait=False: False)
    assert renderer.engine() == [str(renderer.build())], "a stale or missing Rust binary is never used"


def test_the_render_hub_knows_the_rust_engine():
    from brain.utils import render_hub

    assert render_hub.is_render_command("/x/rust/bin/squidwings studio video scene.txt --threads 4")
    assert not render_hub.is_render_command("squidwings studio blocks page.html")

