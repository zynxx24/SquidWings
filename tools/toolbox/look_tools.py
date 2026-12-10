"""``image_look``: what a picture or a video frame shows, in words and numbers (brain/utils/image_look.py).

A tool result is text, so a render, a Studio still, a 3D preview or a photo is invisible to the model
unless something measures it. This answers where each colour sits, what each third of the frame holds,
where the eye goes, the empty space, and every line of text with its box, colour, background and
contrast. A model that takes images also gets the picture itself, attached after the result
(brain/agent/agent_loop.py), so it can check what pixels cannot say (faces, objects, style).
"""

from __future__ import annotations

import asyncio
from typing import Any

from brain.utils import image_look as looking

from . import _files
from .catalog import group, param, spec

group("look", "See a picture or video frame: colours and where they are, text and where it is, layout, contrast",
      "lihat gambar, isi gambar, baca gambar, cek gambar, cek frame, lihat frame, posisi teks, letak teks, "
      "posisi warna, warna apa, palet gambar, tata letak, layout gambar, komposisi gambar, screenshot, "
      "tangkapan layar, foto ini, poster ini, thumbnail, hasil render, cek render, frame video, kontras teks, "
      "teks terbaca, ocr posisi, image look, what is in the image")

# A model that takes images sees at most this many of the pictures per call.
SEE_MAX = 4


@spec("image_look", "Look at a picture or video in the workspace and get back what it shows: the palette (hex, "
      "name, share, which thirds of the frame each colour covers), the nine thirds (main colour, lightness, "
      "plain or busy), where the eye goes, the empty space, every line of text with its box in px and %, its "
      "colour, the colour behind it, the WCAG contrast and whether it is readable or too near the edge, and a "
      "character sketch of the layout. For a video, frames at the seconds in `at` (default near the start, "
      "middle and end). Use it to check your own render, poster, slide, 3D preview or Studio still against "
      "the plan, and to read a photo the user sent. It measures pixels; it does not name objects.",
      "look", [param("path", description="Image (.png .jpg .webp ...) or video (.mp4 .mov .webm) in the workspace."),
               param("at", "list", "Video only: seconds to look at (up to 6).", required=False, items="num"),
               param("text", "bool", "Also find text and its place (OCR). False is faster.", required=False,
                     default=True)],
      keywords="image_look, cek gambar, lihat gambar, posisi teks, warna gambar", lead=True, workspace=True)
async def image_look(path: str, at: list[float] | None = None, text: bool = True,
                     workspace_path: str | None = None) -> dict[str, Any]:
    source = _files.source(path, workspace_path)
    try:
        found = await asyncio.to_thread(looking.sources, source, at)
        maps = await asyncio.to_thread(looking.measured, found, text=text)
    except (OSError, looking.LookError) as exc:
        return {"ok": False, "error": str(exc)}
    summary = "\n\n".join(
        (f"[Detik {m['second']:g}]\n" if m.get("second") is not None else "") + str(m.get("summary", "")) for m in maps
    )
    out: dict[str, Any] = {"ok": True, "file": _files.relative(source, workspace_path), "summary": summary,
                           "pictures": [{k: v for k, v in m.items() if k not in {"summary", "sketch"}} for m in maps]}
    seen = await asyncio.to_thread(lambda: [url for _, data in found[:SEE_MAX] if (url := looking.small_data_url(data))])
    if seen:
        out["_see"] = seen
    return out
