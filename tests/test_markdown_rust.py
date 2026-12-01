"""brain/utils/markdown_compact.py rendered by the Rust worker gives the same Markdown as markdown-it.
Skipped where Rust is not installed and the binary was never built."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from brain.utils import markdown_compact, rust_worker

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not rust_worker.binary_path().exists(), reason="Rust is not installed here"
)

ROOT = Path(__file__).resolve().parents[1]

SAMPLES = [
    "# Judul\nParagraf *miring* dan **tebal**, `kode`, ``dua `tik` ``, ~~coret~~.\n\n---\n\nAkhir.",
    "Teks a*b*c dan __garis__ _bawah_.\nBaris lunak  \nbaris keras\\\nlagi.",
    "[label](https://contoh.id/a b?utm_source=x&id=7&q=kopi+susu#bagian) dan <https://contoh.id>"
    " dan <tim@contoh.id> dan [sama](sama) dan [x](javascript:alert(1)).",
    "![logo](https://img.shields.io/badge/x.svg) ![foto *kopi*](https://contoh.id/k.png) ![lokal](gambar/a.png)",
    "[![alt](https://contoh.id/a.png)](https://contoh.id/halaman?fbclid=1)",
    "<!-- catatan -->\n<div align=\"center\"><img src=\"a.png\" alt=\"Logo\"></div>\n\n<p></p>\n\nList<String> tetap.",
    "- satu\n- dua\n  - dua a\n  - dua b\n- tiga\n\n0. nol\n1. satu\n\n7. tujuh\n8. delapan\n",
    "1. longgar\n\n   lanjutan paragraf\n\n2. kedua\n\n   ```py\n   print(1)\n   ```\n",
    "> kutipan\n> - butir\n>\n> ```\n> kode\n> ```\n\n    indent kode\n    baris dua\n",
    "| A | B |\n|:--|--:|\n| 1 | 2 \\| 3 |\n| 4 |\n\nSetelah tabel.",
    "~~~~sh  extra info\nls -la\n~~~~\n\nSetext\n======\n\nDua\n---\n",
    "Entitas &amp; &copy; &#x41; dan \\*bukan miring\\*.\n\n* bintang\n+ plus\n",
]


@pytest.fixture(scope="module", autouse=True)
def built() -> Any:
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    yield
    rust_worker.stop()


def _python(text: str) -> str:
    return markdown_compact._render(markdown_compact._parser.parse(text))


@pytest.mark.parametrize("text", SAMPLES)
def test_rust_renders_like_markdown_it(text: str) -> None:
    assert rust_worker.markdown(text) == _python(text)


def test_repository_documents_render_the_same() -> None:
    files = sorted(ROOT.glob("docs/*.md")) + sorted(ROOT.glob("*/README.md")) + sorted(ROOT.glob("skills/builtin/*/SKILL.md"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        match = markdown_compact._FRONT_MATTER_RE.match(text)
        body = text[len(match.group(0)) if match else 0:]
        assert rust_worker.markdown(body) == _python(body), path


def test_compact_markdown_uses_rust_for_big_documents_and_python_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    text = (ROOT / "docs" / "CHANGELOG.md").read_text(encoding="utf-8")
    via_rust = markdown_compact.compact_markdown(text)
    monkeypatch.setenv("SQUIDWINGS_RUST_WORKER", "off")
    assert markdown_compact.compact_markdown(text) == via_rust
