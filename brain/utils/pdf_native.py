"""pdfplumber pages filled from the Rust worker, so pdfminer does not read them.

pdfplumber builds every page from pdfminer, which reads the page's content stream in Python: 80% of
the time a PDF took (35 to 50 ms a page). The Rust worker reads the same characters, rectangles and
lines with pdfium in about 1.5 ms a page (brain/utils/rust_worker.py ``pdf``), and they are put in
``page._objects``, the cache pdfplumber fills on first use. Everything after that (lines, words,
tables, crops, brain/utils/reading_order.py) is the same pdfplumber code on the same numbers:
measured on 186,000 characters, the same letters in the same order, top and bottom equal, x within
2.4 pt.

A page pdfium and pdfminer might read differently is left to pdfminer: a turned page, a cropped page,
a page whose size the two disagree on, or a page where pdfium made up spaces from gaps (it drops some
real space glyphs, so words would run together: "AgenAIberbahasa"). A page box that does not start at zero (common in PDFs
exported from Canva and PowerPoint) is read here, shifted as pdfplumber shifts it.
"""

from __future__ import annotations

import os
from typing import Any

from brain.utils import rust_worker
from brain.utils.logger import get_logger

logger = get_logger(__name__)

SIZE_SLACK = 0.5      # points the two may disagree on a page's size


def attach(reader: Any, data: bytes) -> int:
    """Fill the pages of an open pdfplumber PDF from Rust. Returns how many pages were filled."""
    pages = rust_worker.pdf_pages(data)
    if pages is None or len(pages) != len(reader.pages):
        return 0
    filled = 0
    for page, native in zip(reader.pages, pages, strict=True):
        if _comparable(page, native):
            page._objects = _objects(page, native)
            filled += 1
    return filled


def _comparable(page: Any, native: dict[str, Any]) -> bool:
    width, height = float(native.get("width") or 0), float(native.get("height") or 0)
    box = tuple(float(v) for v in page.mediabox)
    # pdfium drops some real space glyphs and makes up spaces from gaps instead; on such a page the
    # words pdfplumber finds may run together or split, so pdfminer reads it.
    # PDF_REAL_SPACES=on (experimental) takes the page when the worker put the PDF's own spaces back
    # from the content stream: 212 of 292 real pages, but 9 of 28 PDFs still differ from pdfminer where
    # pdfium's glyph widths open gaps in letter-spaced text (docs/RUST_MIGRATION.md, phase 5).
    trusted = native.get("real_spaces") and os.getenv("PDF_REAL_SPACES", "off").strip().lower() in {"1", "on", "true"}
    if native.get("guessed_spaces", 1) and not trusted:
        return False
    return (page.rotation == 0 and tuple(page.cropbox) == tuple(page.mediabox)
            and abs(box[2] - box[0] - width) < SIZE_SLACK and abs(box[3] - box[1] - height) < SIZE_SLACK)


def _objects(page: Any, native: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """pdfplumber's objects from pdfium's numbers. pdfium measures from the PDF's own origin; for a page
    box that does not start at zero, pdfplumber keeps x and top in those units too, while y0 and y1 are
    measured from the box's corner (pdfminer's), hence ``lift``."""
    number, height, doc = page.page_number, float(page.height), float(page.initial_doctop)
    left, lift = float(page.mediabox[0]), float(page.mediabox[1])
    fonts = native.get("fonts") or []
    chars = [
        {"object_type": "char", "page_number": number, "text": text, "fontname": fonts[font] if font < len(fonts) else "",
         "size": size, "upright": upright, "x0": x0, "x1": x1, "top": top, "bottom": bottom,
         "doctop": doc + top, "y0": height - bottom + lift, "y1": height - top + lift, "width": x1 - x0,
         "height": bottom - top, "adv": x1 - x0, "matrix": (1, 0, 0, 1, x0 - left, height - bottom + lift), "stroking_color": None,
         "non_stroking_color": None, "ncs": None, "mcid": None, "tag": None}
        for text, x0, x1, top, bottom, size, font, upright in native.get("chars") or []
    ]
    objects: dict[str, list[dict[str, Any]]] = {"char": chars}
    for shape in native.get("shapes") or []:
        pts = [(float(x), float(y)) for x, y in shape["pts"]]
        xs, ys = [x for x, _ in pts], [y for _, y in pts]
        x0, x1, top, bottom = min(xs), max(xs), min(ys), max(ys)
        objects.setdefault(shape["kind"], []).append({
            "object_type": shape["kind"], "page_number": number, "pts": pts, "path": None,
            "x0": x0, "x1": x1, "top": top, "bottom": bottom, "doctop": doc + top,
            "y0": height - bottom + lift, "y1": height - top + lift, "width": x1 - x0, "height": bottom - top,
            "linewidth": shape["linewidth"], "stroke": shape["stroke"], "fill": shape["fill"], "evenodd": False,
            "dash": None, "stroking_color": None, "non_stroking_color": None, "mcid": None, "tag": None,
        })
    return objects
