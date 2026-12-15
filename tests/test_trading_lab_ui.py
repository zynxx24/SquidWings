"""The lab panes' wiring on the trading page: the script finds every element it reaches, loads in the right order, and the
classes its panes and cards use are not already styled by another sheet (a clash once made the panes cover the whole window)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "addons" / "trading" / "web" / "static"
PANES = ("rust-pane", "ens-pane", "train-pane", "rev-pane")
MARKER = "/* ensemble, training lab and trade reviews */"


def page() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def sheets_other_than_trading() -> dict[str, str]:
    """The style sheets the page links besides trading.css, which owns the lab panes' own rules."""
    out: dict[str, str] = {}
    for href in re.findall(r'<link rel="stylesheet" href="([^"]+)"', page()):
        if href.endswith("/trading.css"):
            continue
        path = STATIC / Path(href).name if href.startswith("/static/trading/") else ROOT / "web" / href.lstrip("/")
        out[href] = path.read_text(encoding="utf-8")
    return out


def test_every_element_the_lab_script_reaches_is_on_the_page():
    script = (STATIC / "panel-lab.js").read_text(encoding="utf-8")
    wanted = set(re.findall(r'\$\("([\w-]+)"\)', script))
    present = set(re.findall(r'\bid="([\w-]+)"', page()))
    assert len(wanted) > 20 and wanted <= present, sorted(wanted - present)
    assert len(re.findall(r'\bid="([\w-]+)"', page())) == len(present), "an id is used twice on the page"


def test_the_lab_script_loads_after_the_core_and_before_the_page_script():
    order = re.findall(r'<script src="/static/trading/([\w.-]+)"', page())
    assert order.index("panel-core.js") < order.index("panel-lab.js") < order.index("trading.js")


def test_the_three_panes_exist_with_their_summaries_and_are_not_styled_by_a_foreign_sheet():
    html = page()
    classes: set[str] = set()
    for pane in PANES:
        found = re.search(rf'<details class="([^"]+)" id="{pane}"', html)
        assert found, pane
        classes |= set(found.group(1).split()) - {"pane"}
        assert re.search(rf'id="{pane}"[^>]*>\s*<summary>', html), f"{pane} has no summary to open it with the keyboard"
    foreign = sheets_other_than_trading()
    assert foreign and classes
    for href, css in foreign.items():
        clash = {name for name in classes if re.search(rf"\.{re.escape(name)}(?![\w-])", css)}
        assert not clash, f"{href} already styles {sorted(clash)}"


def test_the_classes_the_lab_stylesheet_block_defines_are_free_elsewhere():
    css = (STATIC / "trading.css").read_text(encoding="utf-8")
    assert MARKER in css
    mine = set(re.findall(r"\.([a-z][\w-]*)", css.split(MARKER, 1)[1])) - {"pane", "hint", "pill", "neg", "pos", "anstat", "simrank"}
    assert {"labstep", "labreview", "labopen", "rustcurve", "rusttab", "featbar", "ratiobox"} <= mine
    for href, sheet in sheets_other_than_trading().items():
        clash = {name for name in mine if re.search(rf"\.{re.escape(name)}(?![\w-])", sheet)}
        assert not clash, f"{href} already styles {sorted(clash)}"


def test_the_auto_trade_select_offers_the_ensemble_and_the_script_names_it():
    assert 'value="ensemble"' in page()
    assert re.search(r"ensemble:\s*\"", (STATIC / "panel-auto.js").read_text(encoding="utf-8"))


def test_the_auto_trade_select_offers_the_rust_model_and_the_script_names_it():
    assert 'value="rust"' in page()
    assert re.search(r"rust:\s*\"", (STATIC / "panel-auto.js").read_text(encoding="utf-8"))


def test_the_auto_trade_form_offers_rust_with_the_llm_and_the_loss_limit_per_ten_trades():
    html, script = page(), (STATIC / "panel-auto.js").read_text(encoding="utf-8")
    assert 'value="rust_llm"' in html and re.search(r"rust_llm:\s*\"", script)
    assert 'id="auto-lost10"' in html and 'id="auto-lost10" type="number" min="0" max="9"' in html
    assert "max_losses_of_10" in script and '"auto-lost10"' in script
    assert "r.recent" in script and "r.max_losses_of_10" in script, "the run's last ten trades are shown against the limit"


def test_the_rust_pane_shows_the_ratio_what_the_model_expected_and_the_candle_state():
    script = (STATIC / "panel-lab.js").read_text(encoding="utf-8")
    for field in ("win_lower", "blocks10_ok", "blocks10", "worst10", "loss_streak", "p_mean", "calibration", "ratio", "model.candle", "pmin"):
        assert field in script, field
    assert "ratioBox(rep, es, model)" in script and "calibrationTable(cal)" in script


def test_the_rust_pane_shows_the_search_that_never_stops_and_can_pause_it():
    html, script = page(), (STATIC / "panel-lab.js").read_text(encoding="utf-8")
    assert 'id="rust-always"' in html and 'id="rust-always-toggle"' in html
    for field in ("r.always", "r.explore", "e.winners", "e.t_bar", "e.trials", "e.next_at", "a.env_off", "x.stayed", "x.kept", "x.trusted"):
        assert field in script, field
    assert "/api/quant/rust/always" in script and "showRustAlways(r)" in script and "toggleAlways" in script
    assert "!r.always" in script and "belum memuat belajar terus" in script, "an older server is told to restart, not shown a dead switch"


def test_the_rust_pane_asks_the_api_for_what_the_server_sends():
    script = (STATIC / "panel-lab.js").read_text(encoding="utf-8")
    assert "/api/quant/rust?" in script and "/api/quant/rust/train" in script
    for field in ("forward_total", "forward_segments", "take_if_trusted", "threshold_atr", "top_features", "always_sell_sum_r", "random_sum_r"):
        assert field in script, field
    assert "r.forward_error" in script and "v.failed" in script, "a failed scoring and a failed view are shown, not hidden"
