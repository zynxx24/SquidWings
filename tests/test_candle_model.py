"""The candle model in the trading system: its scenarios, the paper simulation's limit orders at A and B, the LLM block."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

torch = pytest.importorskip("torch", reason="the trading add-on's model needs torch")

from addons.trading.quant import candle_lm, candle_view, papersim  # noqa: E402 - after the torch check
from addons.trading.quant.papersim import CANDLE, PaperSim  # noqa: E402 - after the torch check


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0 + 1200

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class Mt4Like:
    """M5 bars only, the price set by the test, and no order method at all."""

    def __init__(self, clock: Clock) -> None:
        self.clock, self.mid = clock, 100.0

    def tick(self, symbol: str) -> dict[str, Any]:
        return {"bid": self.mid - 0.05, "ask": self.mid + 0.05}

    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        return {"digits": 2}

    def rates(self, symbol: str, timeframe: str, count: int) -> list[dict[str, Any]]:
        if timeframe != "M5":
            raise RuntimeError("M5 only")
        end = int(self.clock.t) // 300 * 300
        return [{"t": end - i * 300, "o": 100.0 + (i % 7) * 0.3, "h": 101.0 + (i % 7) * 0.3, "l": 99.0 + (i % 7) * 0.3,
                 "c": 100.0 + ((i + 3) % 7) * 0.3, "v": 5} for i in range(count, 0, -1)]


def forecast(p_up: float, *, close: float = 100.0, atr: float = 1.0, t: float = 1_800_000_000.0) -> dict[str, Any]:
    """A made-up forecast: candle k's close band widens with k; the high and low bands sit around it."""
    q = [[[-0.3 * (k + 1) ** 0.5, 0.0, 0.3 * (k + 1) ** 0.5], [0.0, 0.4, 0.4 + 0.5 * (k + 1) ** 0.5],
          [-0.4 - 0.5 * (k + 1) ** 0.5, -0.4, 0.0]] for k in range(12)]
    return {"close": close, "atr_price": atr, "last_bar_time": t, "quantiles_atr": q, "exam": {"edge": False},
            "candles": [{"candle": k + 1, "p_up": p_up} for k in range(12)]}


def test_flat_model_gives_limit_orders_at_the_band_edges_and_a_leaning_one_adds_a_trend_entry():
    flat = candle_view.scenarios(forecast(0.5))
    kinds = {s["kind"]: s for s in flat}
    assert set(kinds) == {"reversal_buy", "reversal_sell"}
    buy, sell = kinds["reversal_buy"], kinds["reversal_sell"]
    assert buy["order"] == "limit" and buy["entry"] < 100 < sell["entry"]
    assert buy["stop"] < buy["entry"] < buy["target"] and sell["target"] < sell["entry"] < sell["stop"]
    assert buy["entry"] == pytest.approx(100 * np.exp(-(0.4 + 0.5 * 12 ** 0.5) / 100), abs=1e-3)   # the 10% low over the hour
    assert "lemah" in buy["strength"]
    banded = {s["kind"]: s for s in candle_view.scenarios({**forecast(0.6), "exam": {"edge": False, "band_edge": True}})}
    assert banded["reversal_buy"]["strength"] == "teruji" and banded["reversal_sell"]["strength"] == "teruji"
    assert "arah" in banded["trend"]["strength"], "a tested band says nothing about the direction"
    up = {s["kind"]: s for s in candle_view.scenarios(forecast(0.6), price=100.2)}
    assert up["trend"]["side"] == "buy" and up["trend"]["order"] == "market" and up["trend"]["entry"] == 100.2
    down = {s["kind"]: s for s in candle_view.scenarios(forecast(0.4))}
    assert down["trend"]["side"] == "sell" and down["trend"]["stop"] > 100 > down["trend"]["target"]


def make_sim(monkeypatch: pytest.MonkeyPatch, fc: dict[str, Any]) -> tuple[PaperSim, Clock, Mt4Like]:
    clock = Clock()
    feed = Mt4Like(clock)

    def fake_view(symbol: str, bars: Any = None, *, price: float | None = None) -> dict[str, Any]:
        return {"ok": True, **fc, "scenarios": candle_view.scenarios(fc, price)}

    monkeypatch.setattr(candle_view, "view", fake_view)
    sim = PaperSim(feed, "XAUUSD", timeframe="H1", hold_bars=4, max_minutes=24 * 60, clock=clock, sleep=clock.sleep,
                   seed=1, candle=True)
    return sim, clock, feed


def test_the_simulation_waits_at_a_and_b_fills_one_and_cancels_the_other(monkeypatch):
    sim, clock, feed = make_sim(monkeypatch, forecast(0.5, t=1_800_000_000.0 + 1200))
    assert CANDLE in sim.candidates
    sim.step()
    assert sim.cycles == 1 and len(sim.pending) == 2 and not any(p.rule == CANDLE for p in sim.open)
    buy = next(p for p in sim.pending if p.side > 0)
    report = sim.report()
    assert {o["side"] for o in report["pending"]} == {"buy", "sell"} and report["candle"]["ok"]
    feed.mid = buy.entry + 1.0                       # not there yet
    clock.t += 5
    sim.step()
    assert len(sim.pending) == 2
    feed.mid = buy.entry - 0.1                       # the ask comes down to A
    clock.t += 5
    sim.step()
    position = next(p for p in sim.open if p.rule == CANDLE)
    assert position.side == 1 and position.entry == pytest.approx(feed.mid + 0.05)
    assert position.stop == buy.stop and position.target == buy.target and position.risk
    assert not sim.pending, "the sell at B was cancelled when A filled"
    feed.mid = buy.target + 0.2                      # up to the target
    clock.t += 5
    sim.step()
    trade = next(t for t in sim.trades if t["rule"] == CANDLE)
    assert trade["exit_reason"] == "target" and trade["win"] and trade["r"] > 1


def test_orders_expire_and_a_trend_scenario_enters_at_market(monkeypatch):
    sim, clock, feed = make_sim(monkeypatch, forecast(0.5, t=1_800_000_000.0 + 1200))
    sim.step()
    assert len(sim.pending) == 2
    clock.t = sim.pending[0].expires + 1
    sim.step()
    assert not sim.pending and not any(p.rule == CANDLE for p in sim.open)

    sim2, _, feed2 = make_sim(monkeypatch, forecast(0.62, t=1_800_000_000.0 + 1200))
    sim2.step()
    position = next(p for p in sim2.open if p.rule == CANDLE)
    assert position.side == 1 and position.entry == pytest.approx(feed2.mid + 0.05) and not sim2.pending
    assert position.stop < position.entry < position.target


def test_the_candle_rule_needs_the_intraday_style():
    with pytest.raises(ValueError):
        PaperSim(object(), "XAUUSD", candle=True)
    assert papersim.LABELS[CANDLE]


def test_the_llm_block_reads_the_exam_path_band_and_scenarios():
    fc = {**forecast(0.5), "ok": True,
          "candles": [{"candle": k + 1, "close": 100.0, "close_p10_p90": [99.0, 101.0], "p_up": 0.5, "low_p10": 98.0 - k,
                       "high_p90": 102.0 + k} for k in range(12)],
          "exam": {"score": 0.998, "edge": False},
          "exam_per_candle": [{"candle": k + 1, "closeness": 60.0, "closeness_no_brain": 59.9, "direction_hit": 50.0,
                               "direction_majority": 52.0, "band_80_hit": 79.0} for k in range(12)]}
    fc["scenarios"] = candle_view.scenarios(fc)
    block = candle_view.compact(fc)
    assert block["exam"]["edge"] is False and block["exam"]["candle_1"]["band_80_hit"] == 79.0
    assert [p["candle"] for p in block["path"]] == [1, 3, 6, 12]
    assert block["band_hour"] == {"low_10": 87.0, "high_90": 113.0}
    assert {s["kind"] for s in block["scenarios"]} == {"reversal_buy", "reversal_sell"}
    assert candle_view.compact({"ok": False}) is None


def test_predict_works_on_bars_from_any_source():
    rng = np.random.default_rng(0)
    n = 1200                                            # enough for training, check and exam windows
    close = 2000 * np.exp(np.cumsum(rng.normal(0, 0.001, n)))
    t = 1_700_000_000 + np.arange(n) * 300.0
    bars = np.stack([t, close, close * 1.001, close * 0.999, close, np.full(n, 10.0)], axis=1)
    bars[1:, 1] = close[:-1]
    cfg = candle_lm.make_config("fast")
    data = candle_lm.Dataset(bars, cfg)
    model = candle_lm.CandleGPT(cfg, data.stats).eval()
    out = candle_lm.predict(model, {"instrument": "TEST", "epoch": 0, "config": {}}, bars)
    assert len(out["candles"]) == 12 and len(out["quantiles_atr"]) == 12
    first = out["candles"][0]
    assert first["close_p10_p90"][0] <= first["close"] <= first["close_p10_p90"][1]
    with pytest.raises(ValueError):
        candle_lm.predict(model, {}, bars[:100])
    with torch.no_grad():                               # an untrained model sits exactly on its starting guesses
        start = torch.from_numpy(data.base[-cfg.ctx:]).unsqueeze(0)
        q = model(torch.from_numpy(data.x[-cfg.ctx:]).unsqueeze(0), start)[0, -1]
    assert torch.allclose(q[:, 1], torch.tensor(data.stats["median"], dtype=torch.float32))
    assert torch.allclose(q, start[0, -1]), "without the Rust model the start is the guess without a brain"


def test_the_exam_scores_every_exam_bar_once_up_to_the_newest():
    rng = np.random.default_rng(3)
    cfg = candle_lm.make_config("fast")
    for n in (2000, 2017, 2040):                        # exam lengths that are and are not whole half windows
        close = 2000 + np.cumsum(rng.normal(0, 1, n))
        o = np.r_[close[0], close[:-1]]
        bars = np.column_stack([np.arange(n) * 300.0, o, np.maximum(o, close) + 1, np.minimum(o, close) - 1, close, np.ones(n)])
        data = candle_lm.Dataset(bars, cfg)
        scored = np.concatenate([np.concatenate([np.arange(f, s + cfg.ctx) for s, f in zip(starts, first, strict=True)])
                                 for starts, first in data.val_windows()])
        assert sorted(scored.tolist()) == list(range(data.val_start, n)), n
        with torch.no_grad():
            exam = candle_lm.evaluate(candle_lm.CandleGPT(cfg, data.stats), data)
        assert exam["exam_bars"] == int(data.valid[data.val_start:, 0].sum())
        assert exam["score"] == pytest.approx(1.0) and exam["band_score"] == pytest.approx(1.0) and exam["loss"] == pytest.approx(1.0)
        checked = np.concatenate([np.concatenate([np.arange(f, s + cfg.ctx) for s, f in zip(starts, first, strict=True)])
                                  for starts, first in data.check_windows()])
        assert sorted(checked.tolist()) == list(range(data.check_start, data.val_start)), n
        assert data.train_end + cfg.ctx == data.check_start and data.val_start - data.check_start == n - data.val_start
        with torch.no_grad():
            check = candle_lm.evaluate(candle_lm.CandleGPT(cfg, data.stats), data, "check")
        assert check["exam_bars"] == int(data.valid[data.check_start:data.val_start - 1, 0].sum()), \
            "a check target never reaches into the exam"


def test_the_exam_also_scores_the_starting_guesses_on_the_same_windows():
    rng = np.random.default_rng(5)
    cfg = candle_lm.make_config("fast")
    n = 2000
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    o = np.r_[close[0], close[:-1]]
    bars = np.column_stack([np.arange(n) * 300.0, o, np.maximum(o, close) + 1, np.minimum(o, close) - 1, close, np.ones(n)])
    plain = candle_lm.Dataset(bars, cfg)
    t = cfg.horizon * 3
    start = np.broadcast_to(np.stack([plain.stats["q10"], plain.stats["median"], plain.stats["q90"]], -1), (n, t, 3)).copy()
    start[:, :, 1] += rng.normal(0, 0.3, (n, t))          # a starting model that guesses differently from no brain
    data = candle_lm.Dataset(bars, cfg, plain.stats, start.astype(np.float32))
    model = candle_lm.CandleGPT(cfg, data.stats)
    with torch.no_grad():
        fresh = candle_lm.evaluate(model, data)
        assert fresh["start_loss"] == pytest.approx(fresh["loss"]), "an untrained network gives the starting guesses"
        assert fresh["start_loss"] != pytest.approx(1.0)
        model.head.bias.fill_(0.05)
        moved = candle_lm.evaluate(model, data)
    assert moved["start_loss"] == fresh["start_loss"] and moved["loss"] != fresh["loss"]
    assert candle_lm.evaluate(candle_lm.CandleGPT(cfg, plain.stats), plain)["start_loss"] == pytest.approx(1.0), \
        "without a starting model the start is no brain"


def test_the_network_starts_on_any_given_guesses_and_keeps_them_in_order():
    cfg = candle_lm.make_config("fast")
    t = cfg.horizon * 3
    stats = {"median": [0.0] * t, "scale": [1.0] * t, "q10": [-1.0] * t, "q90": [1.0] * t}
    model = candle_lm.CandleGPT(cfg, stats).eval()
    start = torch.randn(2, 8, t, 3).sort(-1).values
    with torch.no_grad():
        assert torch.equal(model(torch.randn(2, 8, candle_lm.N_FEATURES), start), start)
        model.head.bias.fill_(3.0)                        # a big push still never lets 10% pass 50% or 50% pass 90%
        q = model(torch.randn(2, 8, candle_lm.N_FEATURES), start)
    assert bool((q[..., 0] <= q[..., 1]).all() and (q[..., 1] <= q[..., 2]).all())


def test_mirroring_flips_the_starting_guesses_with_the_targets():
    horizon = 2
    x = torch.zeros(1, 1, candle_lm.N_FEATURES)
    y = torch.tensor([[[1.0, 2.0, -0.5, 1.5, 3.0, -1.0]]])                     # close, high, low of candles 1 and 2
    start = torch.tensor([[[[-1.0, 0.1, 1.0], [0.2, 0.8, 2.0], [-2.0, -0.7, -0.1],
                            [-1.5, 0.2, 1.4], [0.3, 1.1, 2.5], [-2.6, -1.0, -0.2]]]])
    _, ym, sm = candle_lm.mirror(x, y, start, horizon)
    assert ym.tolist() == [[[-1.0, 0.5, -2.0, -1.5, 1.0, -3.0]]]               # high becomes minus the low
    assert sm[0, 0, 0].tolist() == pytest.approx([-1.0, -0.1, 1.0])           # the close's 10% is minus its 90%
    assert sm[0, 0, 1].tolist() == pytest.approx([0.1, 0.7, 2.0])             # the new high comes from minus the low
    assert sm[0, 0, 2].tolist() == pytest.approx([-2.0, -0.8, -0.2])


# ── lab: settings, control, live changes ─────────────────────────────────────
def test_lab_settings_are_checked_and_round_trip(tmp_path):
    import pytest

    from addons.trading.quant import candle_lm

    clean = candle_lm.clean_settings({"lr": "0.002", "batch": 32, "compile": None, "hours": 0, "d_model": 256, "heads": 8}, "base")
    assert clean == {"lr": 0.002, "batch": 32, "compile": None, "hours": 0.0, "d_model": 256, "heads": 8}
    with pytest.raises(ValueError):
        candle_lm.clean_settings({"lr": 5}, "base")                       # outside its limits
    with pytest.raises(ValueError):
        candle_lm.clean_settings({"nope": 1}, "base")                     # unknown key
    with pytest.raises(ValueError):
        candle_lm.clean_settings({"d_model": 200, "heads": 6}, "base")    # 200 / 6 is not whole
    candle_lm.write_settings(tmp_path, clean)
    values, mtime = candle_lm.read_settings(tmp_path)
    assert values == clean and mtime > 0
    assert candle_lm.read_settings(tmp_path / "none") == ({}, 0.0)


def test_lab_control_is_taken_once(tmp_path):
    import pytest

    from addons.trading.quant import candle_lm

    candle_lm.send_control(tmp_path, "reset_lr")
    assert candle_lm._take_control(tmp_path) == "reset_lr"
    assert candle_lm._take_control(tmp_path) is None
    with pytest.raises(ValueError):
        candle_lm.send_control(tmp_path, "rm -rf")


def test_live_settings_reach_the_running_model():
    from torch import nn
    from torch.optim.swa_utils import AveragedModel

    from addons.trading.quant import candle_lm

    cfg = candle_lm.make_config("fast")
    t = cfg.horizon * 3
    stats = {"median": [0.0] * t, "scale": [1.0] * t, "q10": [-1.0] * t, "q90": [1.0] * t}
    model = candle_lm.CandleGPT(cfg, stats)
    ema = AveragedModel(model, avg_fn=candle_lm._ema_fn(cfg.ema_decay))
    changed = candle_lm._apply_live(cfg, model, ema, {"lr": 0.0005, "dropout": 0.3, "batch": 16, "ema_decay": 0.995, "ctx": 999})
    assert cfg.lr == 0.0005 and cfg.batch == 16 and cfg.ctx != 999      # the shape never changes while running
    assert len(changed) == 4
    assert all(m.p == 0.3 for m in model.modules() if isinstance(m, nn.Dropout))
    assert all(b.p == 0.3 for b in model.blocks)
    assert candle_lm._apply_live(cfg, model, ema, {"lr": 0.0005}) == []


def test_lab_status_and_history_read_a_run(tmp_path, monkeypatch):
    import json

    from addons.trading.quant import candle_lm, candle_view

    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.setattr(candle_view, "trainer_runs", lambda: [])
    folder = candle_lm.run_dir("XAUUSD", "fast")
    folder.mkdir(parents=True)
    rows = [{"epoch": i, "score": 1 - i / 1000, "train_ratio": 1.0, "lr": 1e-3, "seconds": 2.0, "best": i % 50 == 0} for i in range(1, 1201)]
    (folder / "log.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (folder / "status.json").write_text(json.dumps({"epoch": 1200, "best_score": 0.8, "running": False}))
    hist = candle_view.lab_history("XAUUSD", "fast", points=100)
    assert hist["total"] == 1200 and len(hist["rows"]) <= 130
    assert all(r["epoch"] in {x["epoch"] for x in hist["rows"]} for r in rows if r["best"])
    assert hist["rows"][-1]["epoch"] == 1200
    st = candle_view.lab_status("XAUUSD", "fast")
    assert st["size"] == "fast" and st["running"] is False and st["epoch"] == 1200
    assert "lr" in st["keys"]["live"] and "ctx" in st["keys"]["fresh"]
    assert st["versus"] is None and st["train_bars"] is None, "nothing measured: nothing claimed"
    (folder / "status.json").write_text(json.dumps({
        "epoch": 1200, "best_score": 0.8, "running": False, "base": "boost", "params": 12_441_324, "bars": 63689,
        "config": {"ctx": 128, "val_fraction": 0.1}, "best_exam": {"loss": 0.98868, "start_loss": 0.98849}}))
    st = candle_view.lab_status("XAUUSD", "fast")
    assert st["versus"] == {"loss": 0.98868, "start_loss": 0.98849, "start": "Rust", "ahead": False}
    assert st["train_bars"] == 50581, "the trainer's own split: latih 50581 bar"
    assert st["params"] / st["train_bars"] > st["crowded"], "12.4M parameters on 50k bars is flagged"
    fast = next(x for x in st["sizes"] if x["size"] == "fast")
    assert fast["versus"]["ahead"] is False and fast["train_bars"] == 50581
    saved = candle_view.save_settings("XAUUSD", "fast", {"lr": 0.002, "ctx": 64})
    assert saved["now"] == [] and "lr" in saved["next_start"] and saved["fresh_only"] == ["ctx"]


def test_a_short_run_takes_saved_settings(tmp_path, monkeypatch):
    """Two epochs on made-up bars: settings.json shapes a fresh run, a request left from before is dropped."""
    import json

    import numpy as np

    from addons.trading.quant import candle_lm

    rng = np.random.default_rng(1)
    n = 3000
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    o = np.concatenate([[close[0]], close[:-1]])
    hi, lo = np.maximum(o, close) + rng.random(n), np.minimum(o, close) - rng.random(n)
    bars = np.column_stack([np.arange(n) * 300.0, o, hi, lo, close, np.ones(n)])
    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.setattr(candle_lm, "_load_bars", lambda name, sync: (bars, {}))
    monkeypatch.setattr(candle_lm, "_go_light", lambda threads: 2)
    monkeypatch.setattr(candle_lm, "_rust_start", lambda name, folder, threads: False)   # no Rust model: the brainless start
    folder = candle_lm.run_dir("XAUUSD", "fast")
    candle_lm.write_settings(folder, {"lr": 0.0007, "batch": 16, "ctx": 64, "d_model": 64, "layers": 1, "heads": 2})
    candle_lm.send_control(folder, "reset_lr")          # left over from before: dropped at start
    candle_lm.train("XAUUSD", "fast", epochs=2, fresh=True, compile_model=False)
    st = json.loads((folder / "status.json").read_text())
    assert st["epoch"] == 2 and st["running"] is False
    assert st["config"]["lr"] == 0.0007 and st["config"]["ctx"] == 64 and st["config"]["batch"] == 16
    assert not (folder / "control.json").exists()
    assert (folder / "best.pt").exists() and st["base"] == "none"
    assert st["best_check"] <= 1.0, "the best is never worse on the check bars than where the run started (no brain here)"
    assert len((folder / "log.jsonl").read_text().splitlines()) == 2
    import torch

    more = np.vstack([bars, bars[-300:] + [[300.0 * 300, 0, 0, 0, 0, 0]]])   # the data grew: the windows move
    monkeypatch.setattr(candle_lm, "_load_bars", lambda name, sync: (more, {}))
    candle_lm.train("XAUUSD", "fast", epochs=1, compile_model=False)
    best = torch.load(folder / "best.pt", weights_only=False)
    assert best["bars"] == len(more) and "start_loss" in best["exam"], \
        "a resumed run writes the exam of the current windows into best.pt, even before it finds a better version"


def test_a_run_that_gets_stuck_starts_again_from_its_best_instead_of_waiting_for_new_bars(tmp_path, monkeypatch):
    """No new bars (a closed market) and no better exam: every second epoch halves the rate below its floor, and the
    run goes on from its best at the full rate instead of stopping."""
    import json

    rng = np.random.default_rng(2)
    n = 3000
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    o = np.r_[close[0], close[:-1]]
    bars = np.column_stack([np.arange(n) * 300.0, o, np.maximum(o, close) + 1, np.minimum(o, close) - 1, close, np.ones(n)])
    real = candle_lm.evaluate
    monkeypatch.setattr(candle_lm, "evaluate", lambda model, data, part="exam": {**real(model, data, part), "loss": 1.0})
    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.setattr(candle_lm, "_load_bars", lambda name, sync: (bars, {}))
    monkeypatch.setattr(candle_lm, "_go_light", lambda threads: 2)
    monkeypatch.setattr(candle_lm, "_rust_start", lambda name, folder, threads: False)
    folder = candle_lm.run_dir("XAUUSD", "fast")
    candle_lm.write_settings(folder, {"batch": 16, "ctx": 64, "d_model": 64, "layers": 1, "heads": 2, "patience": 1,
                                      "min_lr_scale": 0.5})
    candle_lm.train("XAUUSD", "fast", epochs=4, fresh=True, compile_model=False)
    st = json.loads((folder / "status.json").read_text())
    rows = [json.loads(line) for line in (folder / "log.jsonl").read_text().splitlines()]
    assert st["epoch"] == 4 and len(rows) == 4 and st["restarts"] == 2 and st["lr_scale"] == 1.0
    assert "waiting" not in st


def test_the_best_version_is_chosen_on_the_check_bars_and_never_one_learnt_by_heart(tmp_path, monkeypatch):
    """The exam never chooses (here it would take anything); the check does, and a version whose check error is more
    than MAX_GAP above its training error is not kept, however low its check loss."""
    import json

    rng = np.random.default_rng(4)
    n = 3000
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    o = np.r_[close[0], close[:-1]]
    bars = np.column_stack([np.arange(n) * 300.0, o, np.maximum(o, close) + 1, np.minimum(o, close) - 1, close, np.ones(n)])
    real, checks = candle_lm.evaluate, {"n": 0}

    def scored(model, data, part="exam"):
        out = real(model, data, part)
        if part == "exam":
            return {**out, "loss": 0.5}
        checks["n"] += 1                                # 1 = the start, then one per epoch, each lower than the last
        return {**out, "loss": 1.0 - 0.01 * checks["n"], "score": 9.0 if checks["n"] == 3 else 0.0}

    monkeypatch.setattr(candle_lm, "evaluate", scored)
    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.setattr(candle_lm, "_load_bars", lambda name, sync: (bars, {}))
    monkeypatch.setattr(candle_lm, "_go_light", lambda threads: 2)
    monkeypatch.setattr(candle_lm, "_rust_start", lambda name, folder, threads: False)
    folder = candle_lm.run_dir("XAUUSD", "fast")
    candle_lm.write_settings(folder, {"batch": 16, "ctx": 64, "d_model": 64, "layers": 1, "heads": 2})
    candle_lm.train("XAUUSD", "fast", epochs=3, fresh=True, compile_model=False)
    rows = [json.loads(line) for line in (folder / "log.jsonl").read_text().splitlines()]
    assert [r["best"] for r in rows] == [True, False, True]
    assert rows[1]["gap"] > candle_lm.MAX_GAP >= rows[0]["gap"]
    st = json.loads((folder / "status.json").read_text())
    assert st["best_at"]["epoch"] == 3 and st["best_check"] == pytest.approx(0.96) and st["best_loss"] == 0.5


def test_a_long_run_keeps_its_epoch_log_small_with_every_recent_and_best_epoch(tmp_path):
    import json

    from addons.trading.quant import candle_lm

    path = tmp_path / "log.jsonl"
    bests = set(range(0, 20000, 97))
    with open(path, "w", encoding="utf-8") as f:
        for epoch in range(1, 20001):
            row = {"epoch": epoch, "loss": 0.98, "best": epoch in bests, "pad": "x" * 600}
            if epoch in bests:
                row["per_candle"] = [{"candle": 1}]
            f.write(json.dumps(row) + "\n")
        f.write('{"epoch": 20001, "lo')                            # a line cut off by a crash
    big = path.stat().st_size
    assert candle_lm.trim_epoch_log(path, max_bytes=3_000_000, recent=1500, older=750)
    rows = [json.loads(line) for line in path.read_text().splitlines()[:-1]]
    epochs = [r["epoch"] for r in rows]
    assert path.stat().st_size < 3_000_000 < big and epochs == sorted(epochs)
    assert epochs[-1499:] == list(range(18502, 20001)), "the last epochs stay whole"
    assert {b for b in bests if b} <= set(epochs), "every best epoch is kept (fewer than 750 of them here)"
    assert sum("per_candle" in r for r in rows) == 20, "only the last bests keep their per-candle detail"
    assert not candle_lm.trim_epoch_log(path, max_bytes=3_000_000), "small enough: left alone"
    assert path.read_text().splitlines()[-1] == '{"epoch": 20001, "lo', "the newest line is never touched"


def test_the_trainers_text_log_is_cut_in_place_and_keeps_taking_lines(tmp_path):
    from addons.trading.quant import candle_lm

    path = tmp_path / "candle_lm.log"
    with open(path, "a", encoding="utf-8") as out:                 # how the lab starts the trainer
        for i in range(60000):
            out.write(f"[candle_lm] epoch {i} | latih ...\n")
        assert candle_lm.trim_text_log(out, path, max_bytes=500_000, keep=100_000)
        out.write("[candle_lm] epoch next\n")
        out.flush()
        assert not candle_lm.trim_text_log(out, path, max_bytes=500_000, keep=100_000)
    lines = path.read_text().splitlines()
    assert path.stat().st_size <= 100_100 and lines[0].startswith("[candle_lm] epoch ")
    assert lines[-2] == "[candle_lm] epoch 59999 | latih ..." and lines[-1] == "[candle_lm] epoch next"
    other = tmp_path / "other.log"
    other.write_text("x" * 600_000)
    with open(path, "a", encoding="utf-8") as out:
        assert not candle_lm.trim_text_log(out, other, max_bytes=500_000), "only the file this process writes to"


def test_training_news_tells_only_what_changes_which_model_is_served():
    from addons.trading.quant import candle_lm

    news = candle_lm.News("Training GPT base (XAUUSD)", "Rust", {"loss": 0.9890, "start_loss": 0.9885})
    assert news.best(10, {"loss": 0.9889, "start_loss": 0.9885}) is None, "still behind Rust: nothing to tell"
    ahead = news.best(20, {"loss": 0.98791, "start_loss": 0.98849})
    assert ahead and "mengalahkan Rust" in ahead and "98,791%" in ahead and "98,849%" in ahead
    assert news.best(21, {"loss": 0.98790, "start_loss": 0.98849}) is None, "0.001 points is not news"
    assert "makin baik" in (news.best(30, {"loss": 0.98740, "start_loss": 0.98849}) or "")
    behind = news.best(40, {"loss": 0.98868, "start_loss": 0.98849})
    assert behind and "kalah" in behind and "Panel kembali" in behind
    end = news.end(1103, "dihentikan", 40, {"loss": 0.98868, "start_loss": 0.98849})
    assert end.startswith("Training GPT base (XAUUSD) berhenti di epoch 1103 (dihentikan).") and "epoch 40" in end
    assert "—" not in ahead + behind + end


def test_a_run_says_on_telegram_when_it_stops(tmp_path, monkeypatch):
    import numpy as np

    from addons.trading.quant import candle_lm

    told: list[str] = []
    monkeypatch.setattr(candle_lm, "tell", told.append)
    rng = np.random.default_rng(2)
    n = 3000
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    o = np.concatenate([[close[0]], close[:-1]])
    bars = np.column_stack([np.arange(n) * 300.0, o, np.maximum(o, close) + 1, np.minimum(o, close) - 1, close, np.ones(n)])
    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.setattr(candle_lm, "_load_bars", lambda name, sync: (bars, {}))
    monkeypatch.setattr(candle_lm, "_go_light", lambda threads: 2)
    monkeypatch.setattr(candle_lm, "_rust_start", lambda name, folder, threads: False)
    candle_lm.write_settings(candle_lm.run_dir("XAUUSD", "fast"), {"batch": 16, "ctx": 64, "d_model": 64, "layers": 1, "heads": 2})
    candle_lm.train("XAUUSD", "fast", epochs=1, fresh=True, compile_model=False)
    assert told and told[-1].startswith("Training GPT fast (XAUUSD) berhenti di epoch 1 (jumlah epoch tercapai)")
    assert "tanpa otak" in told[-1], "a run without the Rust model is set against no brain"


def test_the_trainer_stays_quiet_when_switched_off(monkeypatch):
    from addons.trading.quant import candle_lm

    def boom(*a, **k):
        raise AssertionError("must not send")

    import brain.agent.team_outputs as outputs
    monkeypatch.setattr(outputs, "send_telegram", boom)
    monkeypatch.setenv("CANDLE_TELEGRAM", "0")
    candle_lm.tell("x")
    monkeypatch.setenv("CANDLE_TELEGRAM", "1")
    candle_lm.tell("x")                                  # a failing send is printed, never raised
