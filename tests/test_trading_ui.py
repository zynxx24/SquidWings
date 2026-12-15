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
SCRIPTS = ["chart.js", "panel-core.js", "panel-tabs.js", "panel-tables.js", "panel-ticket.js", "panel-sim.js", "panel-news.js", "panel-brain.js", "panel-candle.js", "panel-lab.js", "lab.js", "panel-levels.js", "panel-auto.js", "panel-council.js", "panel-share.js", "panel-recap.js", "trading.js"]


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


def test_every_data_tab_and_timeframe_has_a_handler_target():
    html = _source("index.html")
    assert set(re.findall(r'data-tab="(\w+)"', html)) == {"positions", "orders", "history", "recap"}
    assert set(re.findall(r'data-tf="(\w+)"', html)) == {"M1", "M5", "M15", "M30", "H1", "H4", "D1"}


def _panes_by_tab() -> tuple[dict[str, list[str]], dict[str, str]]:
    """The right column of the page as the browser builds it: which pane ids sit in which tab panel, and each tab's panel id."""
    from html.parser import HTMLParser

    class Walk(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.stack: list[tuple[str, dict[str, str | None]]] = []
            self.panes: dict[str, list[str]] = {}
            self.tab_panel: dict[str, str] = {}

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag in {"input", "meta", "link", "img", "br", "hr"}:
                return
            a = dict(attrs)
            if tag == "button" and a.get("role") == "tab":
                self.tab_panel[str(a.get("data-stab"))] = str(a.get("aria-controls"))
            if a.get("id") and "pane" in (a.get("class") or "").split() and tag in {"details", "section"}:
                owner = next((s[1].get("id") for s in reversed(self.stack) if s[1].get("role") == "tabpanel"), None)
                self.panes.setdefault(str(owner), []).append(str(a["id"]))
            self.stack.append((tag, a))

        def handle_endtag(self, tag: str) -> None:
            if tag in {"input", "meta", "link", "img", "br", "hr"}:
                return
            while self.stack:
                if self.stack.pop()[0] == tag:
                    break

    walk = Walk()
    walk.feed(_source("index.html"))
    return walk.panes, walk.tab_panel


def test_the_right_column_has_three_tabs_and_each_pane_sits_in_one_of_them():
    panes, tab_panel = _panes_by_tab()
    assert tab_panel == {"manual": "spane-manual", "learn": "spane-learn", "ai": "spane-ai"}
    assert panes == {
        "spane-manual": ["ticket-pane", "quant-pane", "checklist-pane", "news-pane", "backtest-pane", "account-pane"],
        "spane-learn": ["candle-pane", "rust-pane", "ens-pane", "train-pane"],
        "spane-ai": ["analyst-pane", "council-pane", "auto-pane", "sim-pane", "rev-pane"],
    }, "everything that learns is in Learning, everything an AI trades or plans with is in AI trade, the rest is Manual"


def test_the_tabs_are_wired_for_the_keyboard_and_screen_readers_and_start_on_manual():
    html = _source("index.html")
    assert re.search(r'role="tablist"[^>]*aria-label="[^"]+"', html)
    for name in ("manual", "learn", "ai"):
        tab = re.search(rf'<button[^>]*id="stab-{name}"[^>]*>', html).group(0)
        assert 'role="tab"' in tab and f'aria-controls="spane-{name}"' in tab and f'data-stab="{name}"' in tab
        panel = re.search(rf'<div[^>]*id="spane-{name}"[^>]*>', html).group(0)
        assert 'role="tabpanel"' in panel and f'aria-labelledby="stab-{name}"' in panel
        assert ("hidden" in panel) == (name != "manual"), name
        assert ('aria-selected="true"' in tab) == (name == "manual") and ('tabindex="-1"' in tab) == (name != "manual")
    assert not re.search(r'data-tab="(manual|learn|ai)"', html), "the bottom table tabs own data-tab"
    script = _source("panel-tabs.js")
    assert "stopPropagation" in script, "the arrow keys must not also pan the chart"
    for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
        assert key in script
    assert re.search(r"try \{[^}]*localStorage\.getItem", script) and re.search(r"try \{ localStorage\.setItem", script), "storage can be refused"


def test_a_filled_ticket_brings_the_manual_tab_forward_and_a_hidden_tab_polls_slowly():
    assert 'T.showTab("manual", { top: true })' in _source("panel-brain.js")
    assert 'T.showTab("manual", { top: true })' in _source("panel-candle.js")
    assert 'closest("[hidden]")' in _source("panel-lab.js"), "a pane in a tab that is out of sight counts as folded"
    levels = _source("panel-levels.js")
    assert 'const own = $("ck-tf")' in levels and "shared.dispatchEvent" in levels, "the levels follow the Analyst's timeframe from either tab"


def test_the_page_uses_the_same_design_tokens_and_theme_setting_as_the_chat():
    chat = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert "/static/css/tokens.css" in chat and "/static/css/tokens.css" in _source("index.html")
    assert 'THEME_KEY = "theme"' in _source("trading.js")
    assert "#" not in _source("trading.css").split("* { box-sizing", 1)[0].replace("/*", "").split("*/")[-1]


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
      step: C.niceStep(1, 5),
      latest: C.visibleRange(1000, 800, 8, 8),
      past: C.visibleRange(1000, 800, 8, -200),
      few: C.visibleRange(3, 800, 8, 8),
    }));
    """
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20, check=True)
    out = json.loads(done.stdout)
    assert out["m15"] == [{"t": 0, "o": 1, "h": 4, "l": 0, "c": 3.5, "v": 30}, {"t": 900, "o": 4, "h": 5, "l": 3, "c": 4.5, "v": 10}]
    assert out["ema"] == [10, 15]
    assert out["step"] == pytest.approx(0.2)
    assert out["latest"]["last"] == 999, "the newest bar must be on screen at the default view"
    assert out["past"]["last"] < 999 < 1000 and out["past"]["first"] >= 0
    assert out["few"] == {"first": 0, "last": 2}


# ── contrast: the colours the page really resolves, checked as the browser does (WCAG 2, 4.5:1 for small text) ─────────────────────
def _rgb(value: str) -> tuple[float, ...]:
    return tuple(int(value.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _mix(top: tuple[float, ...], bottom: tuple[float, ...], share: float) -> tuple[float, ...]:
    """color-mix(in srgb, top share%, bottom): the channels blend as they are written (gamma-encoded)."""
    return tuple(share * t + (1 - share) * b for t, b in zip(top, bottom, strict=True))


def _ratio(fg: tuple[float, ...], bg: tuple[float, ...]) -> float:
    def lum(c: tuple[float, ...]) -> float:
        r, g, b = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _theme(selector: str) -> dict[str, tuple[float, ...]]:
    """The hex tokens of one theme block of exchange.css."""
    css = _source("exchange.css")
    block = css.split(selector + " {", 1)[1].split("}", 1)[0]
    return {name: _rgb(value) for name, value in re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})\b", block)}


THEMES = {"dark": "body.page-trading", "light": ':root[data-theme="light"] body.page-trading'}


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_red_and_muted_text_hold_four_and_a_half_to_one_on_every_panel(theme):
    """The plain red reached only 4.48:1 on the cards and the grey 4.24:1 on the tinted quote side; the page uses ``--sell-text``
    (red mixed with the text colour, declared where the page's own tokens live) and a mixed grey there."""
    t = _theme(THEMES[theme])
    assert "--sell-text: color-mix(in srgb, var(--sell) 70%, var(--text))" in _source("exchange.css")
    sell_text, small = _mix(t["sell"], t["text"], 0.7), _mix(t["muted"], t["text"], 0.65)
    panels = {name: t[name] for name in ("bg", "surface", "surface-2")}
    tints = {"sell": _mix(t["sell"], t["surface-2"], 0.12), "buy": _mix(t["buy"], t["surface-2"], 0.12)}
    for name, bg in {**panels, "sell tint": tints["sell"]}.items():
        assert _ratio(sell_text, bg) >= 4.5, (theme, "red text on", name)
    for name, bg in {**panels, "buy tint": tints["buy"], "sell tint": tints["sell"]}.items():
        assert _ratio(t["muted"], bg) >= 4.5 or name.endswith("tint"), (theme, "muted text on", name)
        assert _ratio(small, bg) >= 4.5, (theme, "small label on", name)
    assert _ratio(t["muted"], t["faint"]) < 2, "faint and muted stay one grey"


def test_red_pills_and_tinted_plan_cards_use_the_text_safe_colours():
    """The browser check of the tabs found plain red on its own tint at 3.9 to 4.4:1, grey on the green or red plan card at 4.32:1
    and grey on the gold price row of the levels table at 4.15:1."""
    css = _source("trading.css")
    assert re.search(r"\.pill\.sellp \{[^}]*color: var\(--sell-text\)", css)
    for selector in (".ancard.buy .hint", ".ancard.sell .hint", ".ancard.buy .anodds", ".ancard.sell .anodds", "tr.ckprice td.cknames"):
        assert selector in css, selector


def test_the_light_theme_gold_and_ink_hold_four_and_a_half_to_one():
    t = _theme(THEMES["light"])
    tint = _mix(t["warn"], t["surface-2"], 0.16)              # the "selesai" pill: warn text on its own 16% tint
    assert _ratio(t["warn"], tint) >= 4.5 and _ratio(t["warn"], t["surface"]) >= 4.5
    assert _ratio(t["accent-ink"], t["accent"]) >= 4.5, "the brand mark and the gold buttons"
    assert _ratio(t["accent-ink"], t["accent-hover"]) >= 4.5
    assert _ratio(_rgb("#7A5900"), t["surface-2"]) >= 4.5, "the lab's darker gold text on its cards"
