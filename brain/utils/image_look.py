"""Pictures and video frames as words, for a model that cannot see them.

A tool result is text, and many models take no images at all, so a render, a photo or a frame the
agent made is invisible to it. ``look`` sends the picture to the Rust worker (rust/src/look), which
measures it: the palette and where each colour sits, the nine thirds of the frame, where the eye goes,
the empty space, and every line of text with its box, ink and background colour and contrast. The
answer keeps a ``summary`` in plain Indonesian that a small model can act on.

It measures pixels; it does not recognise things. The summary says so, so the model never claims to
have seen a face or a logo it was only told is "a pink shape in the middle".
"""

from __future__ import annotations

import base64
import io
import re
import subprocess
from pathlib import Path
from typing import Any

from brain.utils import local_ocr, render_hub, rust_worker
from brain.utils.logger import get_logger
from brain.utils.native_worker import WorkerError

logger = get_logger(__name__)

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"})
VIDEO_SUFFIXES = frozenset({".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"})
LOOK_TIMEOUT_S = 45.0
FRAME_TIMEOUT_S = 30.0
MAX_FRAMES = 6
# A video looked at without times: near the start, the middle and near the end.
DEFAULT_MOMENTS = (0.1, 0.5, 0.9)
MAX_BYTES = 40 << 20
# The picture itself, for a model that takes images: this long on its longest side, as JPEG.
SEE_SIDE = 768
_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_DATA_URL = re.compile(r"^data:image/[\w.+-]+;base64,(.+)$", re.S)


class LookError(RuntimeError):
    """The picture could not be looked at; the message says why and what to do."""


def picture(data: bytes, *, text: bool = True) -> dict[str, Any]:
    """The map of one picture's bytes. ``text=False`` skips OCR (colours and places only, faster)."""
    if not data:
        raise LookError("gambarnya kosong")
    if len(data) > MAX_BYTES:
        raise LookError(f"gambar terlalu besar ({len(data) >> 20} MB, batas {MAX_BYTES >> 20} MB)")
    engine = rust_worker.ocr_engine(local_ocr.tier()) if text and local_ocr.enabled() else None
    try:
        found = rust_worker.look(data, engine, LOOK_TIMEOUT_S)
    except WorkerError as exc:
        raise LookError(f"worker Rust tidak bisa melihat gambar ini: {exc}") from exc
    if text and engine is None:
        found["ocr_note"] = ("OCR tidak terpasang di mesin ini (paket rapidocr atau onnxruntime), jadi tulisan "
                             "tidak dibaca. Pasang dengan ./linux.sh setup.")
    return found


def video_seconds(path: Path) -> float | None:
    """Length of a video from ffmpeg's own report, or None when it cannot be read."""
    try:
        done = subprocess.run([render_hub.ffmpeg(), "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True,
                              text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    match = _DURATION.search(done.stderr or "")
    if not match:
        return None
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))


def frame(path: Path, seconds: float) -> bytes:
    """One frame of a video as PNG bytes."""
    argv = [render_hub.ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{max(0.0, seconds):.3f}",
            "-i", str(path), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=FRAME_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LookError(f"ffmpeg tidak bisa mengambil frame: {exc}") from exc
    if done.returncode != 0 or not done.stdout:
        reason = (done.stderr or b"").decode("utf-8", "replace").strip()[-300:] or "frame kosong"
        raise LookError(f"frame detik {seconds:g} tidak bisa diambil: {reason}")
    return done.stdout


def moments(path: Path, at: list[float] | None) -> list[float]:
    """The seconds to look at: the ones asked for (at most MAX_FRAMES, inside the video), or three
    spread over it."""
    length = video_seconds(path)
    if at:
        times = [float(t) for t in at][:MAX_FRAMES]
        return [min(t, max(0.0, length - 0.05)) for t in times] if length else times
    if not length:
        return [0.0]
    return [round(length * share, 2) for share in DEFAULT_MOMENTS]


def sources(path: Path, at: list[float] | None = None) -> list[tuple[float | None, bytes]]:
    """The pictures in a file: an image once (second None), a video's frames with their seconds."""
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return [(None, path.read_bytes())]
    if suffix in VIDEO_SUFFIXES:
        return [(t, frame(path, t)) for t in moments(path, at)]
    raise LookError(f"{path.name} bukan gambar atau video ({', '.join(sorted(IMAGE_SUFFIXES | VIDEO_SUFFIXES))})")


def measured(found: list[tuple[float | None, bytes]], *, text: bool = True) -> list[dict[str, Any]]:
    """The map of each picture, a frame's with its ``second``."""
    return [({"second": t} if t is not None else {}) | picture(data, text=text) for t, data in found]


def file(path: Path, at: list[float] | None = None, *, text: bool = True) -> list[dict[str, Any]]:
    """Maps of an image file, or of a video's frames."""
    return measured(sources(path, at), text=text)


def data_url_bytes(url: str) -> bytes | None:
    match = _DATA_URL.match(url or "")
    if not match:
        return None
    try:
        return base64.b64decode(match.group(1), validate=False)
    except ValueError:
        return None


def attached_notes(images: list[str]) -> str:
    """Text maps of the pictures the user attached, for a model that takes no images.

    Without this the pictures were dropped and the model answered as if none were sent. A picture
    that cannot be measured is still named, so the model can say so instead of guessing."""
    parts: list[str] = []
    for n, url in enumerate(images, 1):
        data = data_url_bytes(url)
        if data is None:
            parts.append(f"[Gambar {n}: bukan gambar yang bisa dibaca]")
            continue
        try:
            found = picture(data)
        except LookError as exc:
            logger.info(f"[look] gambar {n} tidak terukur: {exc}")
            parts.append(f"[Gambar {n}: tidak bisa diukur ({exc}). Bilang terus terang ke pengguna.]")
            continue
        parts.append(f"[Gambar {n}, diukur per piksel karena model ini tidak menerima gambar]\n{found.get('summary', '')}")
    if not parts:
        return ""
    return ("Pengguna melampirkan gambar. Model ini tidak bisa melihatnya, jadi ini hasil ukurnya: warna dan "
            "posisinya, dan tulisan beserta letaknya. Jawab dari sini; untuk isi yang tidak bisa diukur "
            "(siapa orangnya, benda apa), tanya pengguna.\n\n" + "\n\n".join(parts))


def small_data_url(data: bytes) -> str | None:
    """A small JPEG of the picture as a data URL, for a model that takes images (agent_loop ``_see``)."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as opened:
            small = opened.convert("RGB")
        small.thumbnail((SEE_SIDE, SEE_SIDE))
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=80)
    except (OSError, ValueError):
        return None
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
