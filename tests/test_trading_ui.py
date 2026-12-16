"""The trading page's own code. Offline. The chart logic runs in Node when Node is installed."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "addons" / "trading" / "web" / "static"
SCRIPTS = ["chart.js", "panel-core.js", "panel-results.js", "panel-details.js", "trading.js"]


def _source(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_every_script_is_loaded_in_dependency_order():
    html = _source("index.html")
    found = re.findall(r'src="/static/trading/([\w-]+\.js)"', html)
    assert found == SCRIPTS


def test_every_element_the_scripts_use_exists_on_the_page():
    ids = set(re.findall(r'id="([\w-]+)"', _source("index.html")))
    used = {name for script in SCRIPTS for name in re.findall(r'\$\("([\w-]+)"\)', _source(script))}
    assert used - ids == set()


def test_the_page_has_one_button_and_nothing_that_sends_an_order():
    html, code = _source("index.html"), "".join(_source(s) for s in SCRIPTS)
    assert 'id="run"' in html and set(re.findall(r"/api/quant/ai/[\w$]+", code)) == {"/api/quant/ai/status", "/api/quant/ai/trade", "/api/quant/ai/rules", "/api/quant/ai/$"}
    for gone in ("/api/mt5/order", "/api/mt5/preview", "/api/mt5/confirm", "/api/mt5/close"):
        assert gone not in code, gone
    served = {p.name for p in STATIC.iterdir()}
    assert served == {*SCRIPTS, "index.html", "trading.css"}, "a file the page does not load is dead"


def test_the_page_uses_the_chats_tokens_and_theme_setting():
    html = _source("index.html")
    assert "/static/css/tokens.css" in html and 'THEME_KEY = "theme"' in _source("trading.js")
    from addons.trading.quant import ai_trading

    views = re.findall(r'data-view="(\w+)"', html.split('id="views"')[1])
    assert views == list(ai_trading.FRAMES) and all(v in _source("chart.js") for v in views)


def test_every_cause_and_question_the_server_sends_has_a_name_on_the_page():
    from addons.trading.quant import trade_teacher

    core, results = _source("panel-core.js"), _source("panel-results.js")
    for cause in trade_teacher.CAUSES:
        assert re.search(rf"\b{cause}:", core), cause
    assert f'"{trade_teacher.OUTSIDE}":' in core
    for question in trade_teacher.QUESTIONS:
        assert f'["{question}",' in results, question


def test_the_redraw_queue_really_draws():
    """Regression: a search-and-replace once made the queue call itself, so no chart ever appeared."""
    body = _source("chart.js").split("schedule() {", 1)[1].split("\n    }", 1)[0]
    assert "this.draw()" in body and "this.schedule()" not in body


def test_server_text_never_reaches_the_page_as_html():
    for script in SCRIPTS:
        assert "innerHTML" not in _source(script), script


def test_rates_endpoint_allows_the_bars_the_panel_asks_for():
    wanted = int(re.search(r"MT4_BARS = (\d+)", _source("trading.js")).group(1))
    allowed = int(re.search(r"count: int = Query\(200, ge=10, le=(\d+)\)", (STATIC.parent / "mt5_api.py").read_text(encoding="utf-8")).group(1))
    assert wanted <= allowed


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_chart_math_in_node():
    chart_path = json.dumps(str(STATIC / "chart.js"))
    script = f"const C = require({chart_path});" + """
    const m5 = [0, 300, 600, 900].map((t, i) => ({ t, o: i + 1, h: i + 2, l: i, c: i + 1.5, v: 10 }));
    const ema = C.ema([{ c: 10 }, { c: 20 }], 3);
    console.log(JSON.stringify({
      m15: C.aggregate(m5, 900),
      ema,
      week: C.aggregate([{ t: 4 * 86400, o: 1, h: 2, l: 1, c: 2 }, { t: 8 * 86400, o: 2, h: 3, l: 2, c: 3 }, { t: 11 * 86400, o: 3, h: 4, l: 3, c: 4 }], 604800).map((b) => b.t),
      step: C.niceStep(1, 5),
      latest: C.visibleRange(1000, 800, 8, 8),
      past: C.visibleRange(1000, 800, 8, -200),
      few: C.visibleRange(3, 800, 8, 8),
    }));
    """
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20, check=True)
    out = json.loads(done.stdout)
    assert out["m15"] == [{"t": 0, "o": 1, "h": 4, "l": 0, "c": 3.5, "v": 30}, {"t": 900, "o": 4, "h": 5, "l": 3, "c": 4.5, "v": 10}]
    assert out["week"] == [4 * 86400, 11 * 86400], "a week starts on Monday, as the server's weekly bars do"
    assert out["ema"] == [10, 15]
    assert out["step"] == pytest.approx(0.2)
    assert out["latest"]["last"] == 999, "the newest bar must be on screen at the default view"
    assert out["past"]["last"] < 999 < 1000 and out["past"]["first"] >= 0
    assert out["few"] == {"first": 0, "last": 2}


# ── contrast: the colours the page really resolves, checked as the browser does (WCAG 2, 4.5:1 for small text) ─────────────────────
def _rgb(value: str) -> tuple[float, ...]:
    return tuple(int(value.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _ratio(fg: tuple[float, ...], bg: tuple[float, ...]) -> float:
    def lum(c: tuple[float, ...]) -> float:
        r, g, b = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _theme(selector: str) -> dict[str, tuple[float, ...]]:
    """The hex tokens of one theme block of trading.css."""
    block = _source("trading.css").split(selector + " {", 1)[1].split("}", 1)[0]
    return {name: _rgb(value) for name, value in re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})\b", block)}


THEMES = {"dark": "\nbody.page-trading", "light": '\n:root[data-theme="light"] body.page-trading'}


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_every_text_colour_holds_four_and_a_half_to_one(theme):
    t = _theme(THEMES[theme])
    for ink in ("text", "muted", "buy", "bad"):
        for ground in ("surface", "surface-2"):
            assert _ratio(t[ink], t[ground]) >= 4.5, (theme, ink, ground)
    for ink, ground in (("accent-ink", "accent"), ("accent-ink", "accent-hover"), ("sell-ink", "sell"), ("buy-ink", "buy"), ("text", "surface-3")):
        assert _ratio(t[ink], t[ground]) >= 4.5, (theme, ink, ground)
