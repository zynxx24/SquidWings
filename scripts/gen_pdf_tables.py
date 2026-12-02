"""Write the tables the Rust PDF reader needs, taken from the pdfminer that pdfplumber uses.

rust/src/pdfread reads a PDF's text the way pdfminer does, so it needs pdfminer's own data: the
Adobe glyph list, the four Latin encodings, the metrics of the standard fonts, and the names of the
predefined CMaps (a page that needs one is left to pdfminer). Run after upgrading pdfminer.six:

    .venv/bin/python scripts/gen_pdf_tables.py
"""

from __future__ import annotations

from pathlib import Path

import pdfminer
from pdfminer.fontmetrics import FONT_METRICS
from pdfminer.glyphlist import glyphname2unicode
from pdfminer.latin_enc import ENCODING

OUT = Path(__file__).resolve().parent.parent / "rust" / "src" / "pdfread" / "data"


def _codepoints(text: str) -> str:
    return " ".join(f"{ord(c):X}" for c in text)


def _number(value: float) -> str:
    return repr(float(value)) if isinstance(value, float) else str(value)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "glyphlist.txt").write_text(
        "".join(f"{name} {_codepoints(text)}\n" for name, text in glyphname2unicode.items()), encoding="utf-8")
    (OUT / "encodings.txt").write_text(
        "".join(f"{name} {' '.join('-' if code is None else str(code) for code in codes)}\n"
                for name, *codes in ENCODING), encoding="utf-8")
    lines: list[str] = []
    for font, (descriptor, widths) in FONT_METRICS.items():
        lines.append(f"font {font}\t{descriptor.get('FontName', 'unknown')}\t{_number(descriptor.get('Descent') or 0)}"
                     f"\t{_number(descriptor.get('MissingWidth') or 0)}\n")
        lines += [f"{_codepoints(char)}\t{_number(width)}\n" for char, width in widths.items()]
    (OUT / "metrics.txt").write_text("".join(lines), encoding="utf-8")
    folder = Path(pdfminer.__file__).parent / "cmap"
    names = sorted(path.name.removesuffix(".json.gz") for path in folder.glob("*.json.gz"))
    (OUT / "cmaps.txt").write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
    print(f"tables written to {OUT} (pdfminer.six {pdfminer.__version__})")


if __name__ == "__main__":
    main()
