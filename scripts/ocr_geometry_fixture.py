"""Write rust/tests/data/ocr_geometry.json: what pyclipper and OpenCV answer for random text boxes, so
the Rust OCR (rust/src/ocr/det.rs) is tested against the code it ports. Run again after upgrading
rapidocr, pyclipper or opencv: `.venv/bin/python scripts/ocr_geometry_fixture.py`."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pyclipper

OUT = Path(__file__).resolve().parent.parent / "rust" / "tests" / "data" / "ocr_geometry.json"


def _box(rng: np.random.Generator) -> np.ndarray:
    cx, cy = rng.uniform(5, 900), rng.uniform(5, 600)
    w, h, angle = rng.uniform(2, 300), rng.uniform(2, 60), rng.choice([0.0, 0.0, rng.uniform(-30, 30)])
    return cv2.boxPoints(((cx, cy), (w, h), angle)).astype(np.float64)


def _unclip(box: np.ndarray) -> list[list[int]]:
    from shapely.geometry import Polygon

    poly = Polygon(box)
    offset = pyclipper.PyclipperOffset()
    offset.AddPath(box, pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
    found = offset.Execute(poly.area * 1.6 / poly.length)
    return sorted({(int(x), int(y)) for path in found for x, y in path})


def _runs(flat: np.ndarray) -> list[int]:
    """The mask as run lengths, starting with a run of zeros."""
    runs, value, count = [], 0, 0
    for pixel in flat.tolist():
        if pixel != value:
            runs.append(count)
            value, count = pixel, 0
        count += 1
    runs.append(count)
    return runs


def main() -> None:
    rng = np.random.default_rng(7)
    unclip = []
    for _ in range(300):
        box = _box(rng)
        unclip.append({"box": box.tolist(), "points": _unclip(box)})
    fill = []
    h, w = 640, 960
    while len(fill) < 300:
        # As DBPostProcess.box_score_fast does it: a box found on a 960 x 640 map (so its corners stay
        # within a pixel of the map), cut to its bounding pixels.
        box = _box(rng)
        if box.min() < -1 or box[:, 0].max() > w or box[:, 1].max() > h:
            continue
        xmin, xmax = (int(np.clip(f(box[:, 0]), 0, w - 1)) for f in (lambda v: np.floor(v.min()), lambda v: np.ceil(v.max())))
        ymin, ymax = (int(np.clip(f(box[:, 1]), 0, h - 1)) for f in (lambda v: np.floor(v.min()), lambda v: np.ceil(v.max())))
        poly = (box - [xmin, ymin]).astype(np.int32)
        mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
        cv2.fillPoly(mask, poly.reshape(1, -1, 2), 1)
        fill.append({"poly": poly.tolist(), "width": int(mask.shape[1]), "height": int(mask.shape[0]),
                     "runs": _runs(mask.ravel())})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"unclip": unclip, "fill": fill}, separators=(",", ":")))
    print(f"{OUT}: {len(unclip)} boxes, {len(fill)} masks, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
