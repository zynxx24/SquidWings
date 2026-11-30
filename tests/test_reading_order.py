"""Reading order for PDF text and OCR: columns one after the other, tables and staggered blocks left alone,
drop caps and letter-spaced headings joined, garbage text layers sent to OCR, and dropped spaces put back."""

from __future__ import annotations

from typing import Any

from brain.utils import extract, local_ocr
from brain.utils.reading_order import Span, blocks, join_drop_caps, join_spaced_letters, lines

LEFT = ["Jalan-jalan di kota tua itu", "tidak pernah benar lurus dan", "setiap belokan menyimpan cerita",
        "toko jahit yang tutup sejak", "tahun enam puluhan masih ada"]
RIGHT = ["Aku datang ke kota itu untuk", "mencari kakekku atau jejak yang", "ia tinggalkan di kantor arsip",
         "seorang pegawai menyerahkan map", "berisi surat bertinta ungu"]


def _words(row_texts: list[str], x: float, top: float, step: float = 16, height: float = 11) -> list[Span]:
    """Word boxes of left-aligned rows, 6 units per character, as a PDF's text layer gives them."""
    out = []
    for i, text in enumerate(row_texts):
        cursor = x
        for word in text.split():
            out.append(Span(cursor, top + i * step, cursor + 6 * len(word), top + i * step + height, word))
            cursor += 6 * len(word) + 4
    return out


def _page(title: bool = True) -> list[Span]:
    spans = _words(LEFT, 50, 100) + _words(RIGHT, 260, 100)
    if title:
        spans += _words(["Catatan dari Kota Tua yang Lama Sekali"], 50, 70, height=14)
    return spans


def test_two_columns_are_read_one_after_the_other_under_their_heading() -> None:
    found, columns = blocks(_page())
    assert columns
    text = [lines(b) for b in found]
    assert text == [["Catatan dari Kota Tua yang Lama Sekali"], LEFT, RIGHT]


def test_a_single_column_keeps_its_rows() -> None:
    spans = _words(LEFT + RIGHT, 50, 100)
    found, columns = blocks(spans)
    assert not columns and lines(found[0]) == LEFT + RIGHT


def test_a_table_is_not_taken_for_columns() -> None:
    # Short cells side by side with a wide empty band between them: rows stay rows.
    cells = []
    for i, (name, price) in enumerate([("Kopi", "32.000"), ("Gula", "17.500"), ("Teh", "9.000"), ("Susu", "12.000"),
                                       ("Roti", "15.000"), ("Telur", "28.000")]):
        cells += [Span(50, 100 + i * 16, 80, 111 + i * 16, name), Span(300, 100 + i * 16, 336, 111 + i * 16, price)]
    found, columns = blocks(cells)
    assert not columns and lines(found[0])[0] == "Kopi 32.000"


def test_blocks_one_above_the_other_are_not_columns() -> None:
    # Two signature blocks, the right one higher up: they are read top to bottom as before.
    spans = _words(RIGHT, 260, 100) + _words(LEFT, 50, 200)
    found, columns = blocks(spans)
    assert not columns and lines(found[0]) == RIGHT + LEFT


def test_a_full_width_line_with_a_space_at_the_gutter_stays_one_line() -> None:
    spans = _page(title=False) + _words(["Intinya kota ini tidak menunggu", "siapa pun tetapi selalu ingat"], 50, 190)
    # The full-width closing lines: two pieces whose gap falls on the gutter, but narrower than it.
    closing = [Span(50, 190, 236, 201, "Intinya kota ini tidak menunggu"), Span(242, 190, 440, 201, "dan tetap mengingat")]
    spans = [s for s in spans if s.top < 190] + closing
    found, columns = blocks(spans)
    assert columns and lines(found[-1]) == ["Intinya kota ini tidak menunggu dan tetap mengingat"]


def test_a_drop_cap_joins_its_word() -> None:
    body = _words(["ujan turun sejak subuh dan", "Larasati masih duduk di sana"], 80, 100)
    cap = Span(50, 100, 72, 128, "H")
    joined = join_drop_caps([cap, *body])
    assert lines(joined)[0].startswith("Hujan turun")
    # A letter that is a word on its own keeps its space.
    assert lines(join_drop_caps([Span(50, 100, 72, 128, "A"), *_words(["man walked in", "and sat"], 80, 100)]))[0] == "A man walked in"


def test_letter_spaced_headings_become_words() -> None:
    assert join_spaced_letters("P R O L O G") == "PROLOG"
    assert join_spaced_letters("Bab s e n j a di sini") == "Bab senja di sini"
    assert join_spaced_letters("pilih A B C") == "pilih A B C", "three letters may be a list"
    assert join_spaced_letters("J. R. R. Tolkien") == "J. R. R. Tolkien"


def test_a_garbled_text_layer_is_recognised() -> None:
    assert extract._garbled("(cid:10)AI(cid:236).Apq (cid:113)(cid:92)n" * 2)
    assert extract._garbled("pqmq nqIqU LA pqmq` ntq]n] nqmq ]bjV yA`T nqLAU ^A_A LV`TV`Æ pVmAVÇ VA _N^VUAp " * 2)
    assert not extract._garbled("Hujan turun sejak subuh, dan Larasati masih duduk di beranda dengan secangkir kopi.")
    assert not extract._garbled("SMKN 1 PPLG TKJ DKV RPL " * 5 + "dan siswa kelas dua belas belajar bersama di sana.")


class _ColumnPage:
    """A pdfplumber page set in two columns, as far as extract.py looks at it."""

    chars: list[dict[str, Any]] = []
    bbox = (0, 0, 500, 800)

    def find_tables(self) -> list[Any]:
        return []

    def extract_text(self) -> str:
        return "\n".join(f"{a} {b}" for a, b in zip(LEFT, RIGHT, strict=True))      # line across line

    def extract_words(self, **_options: Any) -> list[dict[str, Any]]:
        return [{"x0": s.x0, "x1": s.x1, "top": s.top, "bottom": s.bottom, "text": s.text} for s in _page()]


def test_a_two_column_pdf_page_comes_out_a_column_at_a_time() -> None:
    blocks_ = extract._page_blocks(_ColumnPage())
    assert blocks_ == ["Catatan dari Kota Tua yang Lama Sekali", "  \n".join(LEFT), "  \n".join(RIGHT)]


def test_the_spaces_a_recogniser_dropped_are_put_back() -> None:
    def pieces(*words: str) -> list[tuple[str, float, None]]:
        return [(w, 0.99, None) for w in words]

    assert local_ocr._spaced("tahunenampuluhan,", pieces("tahun", "enam", "puluhan,")) == "tahun enam puluhan,"
    assert local_ocr._spaced("meskipun anginsudah", pieces("meskipun", "angin", "sudah")) == "meskipun angin sudah"
    assert local_ocr._spaced("中文abc", pieces("中文", "abc")) == "中文abc", "no space between CJK and Latin"
    assert local_ocr._spaced("PROLOG", pieces("PR", "OL", "OG")) == "PROLOG", "letter-spaced text is left alone"
    assert local_ocr._spaced("surat-surat", pieces("surat-", "x")) == "surat-surat", "pieces that do not match are ignored"
