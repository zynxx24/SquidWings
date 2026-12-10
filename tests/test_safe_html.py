"""Model and file text is shown as HTML: it may format, never restyle the app, add forms or borrow its classes
(web/static/js/safe-html.js, run in headless Chrome)."""

from __future__ import annotations

import html as markup
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "web" / "static" / "js"
CHROME = next((p for n in ("google-chrome", "chromium", "chromium-browser") if (p := shutil.which(n))), None)

HOSTILE = (
    "<style>body{display:none}</style><form action='/api/x'><input name='pin'><button>Masuk</button></form>"
    "<div id='composer' class='tw-fixed tw-inset-0' style='position:fixed'>teks</div>"
    "<ul><li><input type='checkbox' checked> selesai</li></ul><pre><code class='language-python'>x = 1</code></pre>"
    "<a href='https://example.com'>tautan</a><iframe src='https://example.com'></iframe>"
)


@pytest.mark.skipif(CHROME is None, reason="needs Chrome")
def test_hostile_html_keeps_only_formatting(tmp_path: Path) -> None:
    page = tmp_path / "t.html"
    page.write_text(
        f'<meta charset="utf-8"><body><pre id="out"></pre><script src="{(STATIC / "purify.min.js").as_uri()}"></script>'
        f'<script src="{(STATIC / "safe-html.js").as_uri()}"></script>'
        f"<script>document.getElementById('out').textContent = window.sqClean({json.dumps(HOSTILE).replace('<', chr(92) + 'u003c')});"
        "</script>", encoding="utf-8")
    done = subprocess.run([str(CHROME), "--headless=new", "--no-sandbox", f"--user-data-dir={tmp_path / 'chrome'}",
                           "--allow-file-access-from-files", "--virtual-time-budget=2000", "--dump-dom", page.as_uri()],
                          capture_output=True, text=True, timeout=90, check=False)
    found = re.search(r'<pre id="out">(.*?)</pre>', done.stdout, re.DOTALL)
    assert found, done.stderr[-500:]
    clean = markup.unescape(found.group(1))
    for gone in ("<style", "display:none", "<form", "<button", 'name="pin"', "<iframe", 'id="composer"', "tw-fixed",
                 "style=", "autofocus"):
        assert gone not in clean, f"{gone} survived: {clean}"
    assert 'type="checkbox"' in clean and "disabled" in clean
    assert 'class="language-python"' in clean
    assert 'target="_blank"' in clean and "teks" in clean
