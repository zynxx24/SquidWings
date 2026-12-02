"""The OCR reader's tiers and passes, with fake engines: no model is loaded here."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from brain.utils import local_ocr


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def box(x: float, y: float, w: float, h: float, text: str, score: float = 0.99) -> local_ocr.Box:
    return ([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], text, score)


class Fake:
    """Answers by how the page is turned: ``by_turn`` maps a page signature to its boxes."""

    def __init__(self, read) -> None:
        self.read = read
        self.calls: list[tuple[tuple[int, int], bool, bool]] = []

    def run(self, image, *, det=True, cls=True):
        self.calls.append((image.shape[:2], det, cls))
        return self.read(image, det, cls)


@pytest.fixture(autouse=True)
def fresh_engines(monkeypatch):
    monkeypatch.setattr(local_ocr, "_engines", {})
    monkeypatch.setattr(local_ocr, "_failed", set())


def test_lines_come_out_in_reading_order_with_cells_side_by_side():
    reading = local_ocr.Reading([box(300, 10, 80, 20, "Harga"), box(10, 10, 80, 20, "Barang"),
                                 box(10, 50, 80, 20, "Kopi"), box(300, 52, 80, 20, "45000")])
    assert local_ocr._text(reading) == "Barang  Harga  \nKopi  45000"


def test_a_tilted_line_is_not_merged_with_the_next():
    def tilted(x, y, text):
        return ([[x, y + 30], [x + 400, y], [x + 402, y + 22], [x + 2, y + 52]], text, 0.99)

    reading = local_ocr.Reading([tilted(10, 0, "baris satu"), tilted(10, 40, "baris dua")])
    assert local_ocr._text(reading) == "baris satu  \nbaris dua"


def test_a_page_on_its_side_is_turned_until_it_reads_well():
    page = np.zeros((600, 200, 3), dtype=np.uint8)            # tall: text runs up the page

    def read(image, det, cls):
        if image.shape[0] > image.shape[1]:                     # still on its side: upright boxes, poor text
            return [box(10, 10, 20, 300, "xqz", 0.4)]
        return [box(10, 10, 300, 20, "Faktur Nomor 7", 0.99), box(10, 50, 300, 20, "Total 100", 0.98)]

    engine = Fake(read)
    reading, passes = local_ocr._read(engine, page, deadline=float("inf"))
    assert passes[:3] == ["asli", "putar 90", "putar 270"]
    assert [t for _, t, _ in reading.boxes] == ["Faktur Nomor 7", "Total 100"]


def test_an_upside_down_page_is_turned_so_the_first_line_comes_first(monkeypatch):
    page = np.full((200, 600, 3), 255, dtype=np.uint8)
    page[:, :300] = 0                                          # a mark that shows which way up it is
    upright = {"flag": False}

    def read(image, det, cls):
        if not det:                                            # a probed line: reads better turned over
            turned = image[0, 0, 0] == 255 if image.size else False
            return [box(0, 0, 1, 1, "x", 0.95 if turned else 0.4)]
        upright["flag"] = image[0, 0, 0] == 255
        lines = [box(10, 10, 500, 30, "Jatuh tempo 15"), box(10, 100, 500, 30, "Faktur Nomor 7")]
        if upright["flag"]:
            lines = [box(10, 10, 500, 30, "Faktur Nomor 7"), box(10, 100, 500, 30, "Jatuh tempo 15")]
        return lines

    reading, passes = local_ocr._read(Fake(read), page, deadline=float("inf"))
    assert "putar 180" in passes
    assert local_ocr._text(reading).startswith("Faktur Nomor 7")


def test_an_unsure_reading_tries_cleaned_up_copies_and_keeps_the_best():
    page = np.full((120, 400, 3), 40, dtype=np.uint8)          # dark: an inverted copy is tried too
    seen = []

    def read(image, det, cls):
        seen.append(float(image.mean()))
        if image.mean() > 150:                                 # the inverted copy is light and reads well
            return [box(10, 10, 300, 30, "Terbaca jelas", 0.97)]
        return [box(10, 10, 300, 30, "T3rb4c", 0.5)]

    reading, passes = local_ocr._read(Fake(read), page, deadline=float("inf"))
    assert passes[0] == "asli" and "dibalik" in passes
    assert [t for _, t, _ in reading.boxes] == ["Terbaca jelas"]


def test_a_blank_page_is_not_retried():
    page = np.full((300, 300, 3), 255, dtype=np.uint8)
    engine = Fake(lambda image, det, cls: [])
    reading, passes = local_ocr._read(engine, page, deadline=float("inf"))
    assert passes == ["asli"] and reading.chars == 0 and len(engine.calls) == 1


def test_a_missing_tier_falls_back_to_the_next(monkeypatch):
    class Broken:
        def __init__(self, level):
            raise ImportError("rapidocr not installed")

    class Offline:
        pass

    monkeypatch.setattr(local_ocr, "_V3", Broken)
    monkeypatch.setattr(local_ocr, "_V1", Offline)
    name, engine = local_ocr._engine("best")
    assert name == "fast" and isinstance(engine, Offline)
    assert local_ocr._failed == {"best", "latin"}


def test_the_tier_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("OCR_TIER", "max")
    assert local_ocr.tier() == "max"
    monkeypatch.setenv("OCR_TIER", "nonsense")
    assert local_ocr.tier() == "best"


def test_pictures_are_prepared_upright_flat_and_sized():
    clear = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
    pixels = local_ocr._prepare(png(clear))
    assert pixels.shape == (100, 300, 3) and pixels.min() == 255, "transparency goes onto white"
    huge = local_ocr._prepare(png(Image.new("RGB", (9000, 1000), "white")))
    assert max(huge.shape[:2]) == local_ocr.MAX_SIDE
    tiny = local_ocr._prepare(png(Image.new("RGB", (200, 20), "white")))
    assert min(tiny.shape[:2]) >= local_ocr.MIN_SIDE


def test_read_image_detail_reports_the_engine_and_passes(monkeypatch):
    engine = Fake(lambda image, det, cls: [box(5, 5, 200, 20, "Halo dunia", 0.99)])
    monkeypatch.setattr(local_ocr, "_engine", lambda level: ("best", engine))
    result = local_ocr.read_image_detail(png(Image.new("RGB", (400, 100), "white")))
    assert result.text == "Halo dunia" and result.engine == "best" and result.passes == ["asli"]
    assert result.confidence == pytest.approx(0.99)


def test_the_same_picture_twice_is_read_once(monkeypatch):
    calls: list[bytes] = []
    monkeypatch.setattr(local_ocr, "read_image", lambda data: calls.append(data) or f"teks {len(calls)}")
    logo, other = b"logo", b"lain"
    assert local_ocr.read_images([logo, other, logo, logo]) == ["teks 1", "teks 2", "teks 1", "teks 1"]
    assert calls == [logo, other]


def test_the_engine_order_is_nvidia_then_openvino_then_cpu(monkeypatch):
    def installed(*names):
        monkeypatch.setattr(local_ocr.importlib.util, "find_spec", lambda name: object() if name in names else None)

    monkeypatch.delenv("OCR_ENGINE", raising=False)
    installed("openvino")
    monkeypatch.setattr(local_ocr, "_cuda_available", lambda: True)
    assert local_ocr._backends() == ["cuda", "openvino", "onnxruntime"]
    monkeypatch.setenv("SQUIDWINGS_DEVICE", "cpu")
    assert local_ocr._backends() == ["openvino", "onnxruntime"], "the owner asked for the CPU"
    monkeypatch.delenv("SQUIDWINGS_DEVICE")
    monkeypatch.setattr(local_ocr, "_cuda_available", lambda: False)
    assert local_ocr._backends() == ["openvino", "onnxruntime"], "no NVIDIA card: Intel/AMD engine first"
    installed()
    assert local_ocr._backends() == ["onnxruntime"], "neither: the CPU build reads"
    installed("openvino")
    monkeypatch.setenv("OCR_ENGINE", "onnxruntime")
    assert local_ocr._backends() == ["onnxruntime"]
    monkeypatch.setenv("OCR_ENGINE", "openvino")
    monkeypatch.setattr(local_ocr, "_cuda_available", lambda: True)
    assert local_ocr._backends() == ["openvino", "onnxruntime"], "naming one starts there"


def test_an_engine_that_cannot_load_hands_over_to_the_next(monkeypatch):
    import rapidocr

    tried = []

    class Picky:
        def __init__(self, params):
            uses_cuda = params.get("EngineConfig.onnxruntime.use_cuda")
            tried.append("cuda" if uses_cuda else ("openvino" if "Det.engine_type" in params else "cpu"))
            if uses_cuda:
                raise RuntimeError("CUDA driver too old")

    monkeypatch.setattr(rapidocr, "RapidOCR", Picky)
    monkeypatch.setattr(local_ocr, "_backends", lambda: ["cuda", "openvino", "onnxruntime"])
    engine = local_ocr._V3("best")
    assert tried == ["cuda", "openvino"] and engine.backend == "openvino"


def test_an_icon_is_not_retried_but_a_small_label_is():
    icon = np.full((256, 256, 3), 90, dtype=np.uint8)
    icon[100:150, 100:150] = 250
    engine = Fake(lambda image, det, cls: [box(100, 100, 40, 40, "W", 0.6)])
    reading, passes = local_ocr._read(engine, icon, deadline=float("inf"))
    assert passes == ["asli"] and len(engine.calls) == 1 and reading.chars == 0     # the stray "W" is dropped
    label = np.full((90, 300, 3), 90, dtype=np.uint8)            # wide: a label, still worth a second look
    engine = Fake(lambda image, det, cls: [box(10, 10, 100, 30, "Tot", 0.6)])
    _, passes = local_ocr._read(engine, label, deadline=float("inf"))
    assert "kontras" in passes


def test_a_colour_photo_without_text_is_not_retried_but_a_grey_scan_is():
    rng = np.random.default_rng(0)
    photo = rng.integers(0, 256, (400, 600, 3), dtype=np.uint8)       # noisy colour: a photo
    engine = Fake(lambda image, det, cls: [])
    reading, passes = local_ocr._read(engine, photo, deadline=float("inf"))
    assert passes == ["asli"] and len(engine.calls) == 1 and reading.chars == 0
    scan = np.repeat(rng.integers(150, 256, (400, 600, 1), dtype=np.uint8), 3, axis=2)   # faint grey page
    engine = Fake(lambda image, det, cls: [])
    _, passes = local_ocr._read(engine, scan, deadline=float("inf"))
    assert "kontras" in passes and "tajam" in passes


def test_colourfulness_matches_the_rust_worker():
    image = np.zeros((16, 16, 3), dtype=np.uint8)
    image[:, :8] = (0, 0, 255)
    image[:, 8:] = (255, 0, 0)
    assert local_ocr._colourful(image) == pytest.approx(272.61869388051275)     # rust/src/ocr/read.rs test
    assert local_ocr._colourful(np.full((16, 16, 3), 120, dtype=np.uint8)) == 0.0


def test_missed_lines_are_looked_for_on_grey_pages_only():
    rng = np.random.default_rng(1)
    lines = [box(20, 20, 300, 20, "Baris pertama yang jelas", 0.99), box(20, 160, 300, 20, "Baris terakhir yang jelas", 0.99)]

    def read(image, det, cls):
        return lines if image.shape[:2] == (400, 600) else []

    grey = np.repeat(rng.integers(0, 256, (400, 600, 1), dtype=np.uint8), 3, axis=2)
    engine = Fake(read)
    local_ocr._read(engine, grey, deadline=float("inf"))
    assert any(shape != (400, 600) and det for shape, det, _ in engine.calls)       # the gap was searched
    photo = rng.integers(0, 256, (400, 600, 3), dtype=np.uint8)
    engine = Fake(read)
    local_ocr._read(engine, photo, deadline=float("inf"))
    assert all(shape == (400, 600) or not det for shape, det, _ in engine.calls)   # not on a colour photo
