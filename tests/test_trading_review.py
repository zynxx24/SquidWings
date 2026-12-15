"""The LLM's reading of the user's own trades: the numbers are measured in code, the model only reads them."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from addons.trading import journal
from addons.trading.quant import llm_trader, tradereview

T0 = 1_800_000_000 // 900 * 900        # a multiple of M15, in server seconds
BAR = 300
ENTRY_BAR = 300                         # 300 M5 bars of history before the entry: enough for the M15 trend


def make_bars(n: int = 420, drift: float = 0.02, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    close = 2000 + np.cumsum(rng.normal(drift, 0.6, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0.1, 0.5, n)
    low = np.minimum(open_, close) - rng.uniform(0.1, 0.5, n)
    return np.column_stack([T0 + BAR * np.arange(n), open_, high, low, close, np.full(n, 100.0)])


def path_bars() -> np.ndarray:
    """After the entry bar the price runs up 6 points over 12 bars, then comes back down 4 points over 12 bars, then keeps falling."""
    bars = make_bars()
    entry = float(bars[ENTRY_BAR, 1])
    price = entry
    for k in range(ENTRY_BAR, len(bars)):
        step = 0.5 if k < ENTRY_BAR + 12 else -0.35 if k < ENTRY_BAR + 24 else -0.2
        bars[k, 1:5] = (price, price + max(step, 0) + 0.05, price + min(step, 0) - 0.05, price + step)
        price += step
    return bars


def buy_trade(bars: np.ndarray, hold_bars: int = 24, **extra) -> dict:
    entry = float(bars[ENTRY_BAR, 1])
    close_at = ENTRY_BAR + hold_bars
    return {"ticket": 101, "symbol": "XAUUSD", "side": "buy", "volume": 0.01, "open_price": entry, "open_time": float(bars[ENTRY_BAR, 0]),
            "close_price": float(bars[close_at - 1, 4]), "close_time": float(bars[close_at, 0]), "profit": -1.2, "sl": entry - 4.0,
            "tp": entry + 8.0, "reason": "", **extra}


# ── the measurements ─────────────────────────────────────────────────────────
def test_m5_bars_are_gathered_into_m15_bars():
    bars = make_bars(9)
    m15 = tradereview.aggregate(bars, 900)
    assert len(m15) == 3 and m15[0, 1] == bars[0, 1] and m15[0, 4] == bars[2, 4]
    assert m15[1, 2] == bars[3:6, 2].max() and m15[1, 3] == bars[3:6, 3].min()
    assert tradereview.aggregate(np.zeros((0, 6)), 900).shape == (0, 5)


def test_the_atr_is_read_before_the_entry_and_needs_history():
    bars = make_bars()
    atr = tradereview.atr_at(bars, float(bars[ENTRY_BAR, 0]))
    assert atr is not None and 0.3 < atr < 5
    assert tradereview.atr_at(bars, float(bars[20, 0])) is None


def test_facts_measure_the_best_the_worst_what_was_left_and_the_hour_after():
    bars = path_bars()
    trade = buy_trade(bars)
    f = tradereview.facts(trade, bars)
    atr = f["konteks_saat_buka"]["atr_m15"]
    assert f["arah"] == "buy" and f["durasi_menit"] == 24 * 5
    assert f["selama_posisi"]["puncak_untung_atr"] == pytest.approx(6.0 / atr, abs=0.35), "the run up was 6 points"
    assert f["hasil"]["gerak_poin"] == pytest.approx(6.0 - 4.2, abs=0.6) and f["hasil"]["dalam_R"] == pytest.approx(f["hasil"]["gerak_poin"] / 4.0, abs=0.01)
    assert f["selama_posisi"]["tersisa_dari_puncak_atr"] > 0 and f["selama_posisi"]["menit_ke_puncak_untung"] == pytest.approx(60, abs=10)
    assert f["satu_jam_setelah_tutup"]["gerak_searah_posisi_atr"] < 0, "the price kept falling after the close"
    assert f["tutup"]["cara"] == "manual" and f["buka"]["sesi"] in ("Asia", "London", "London-New York", "New York", "sepi")


def test_a_close_at_the_stop_or_the_target_is_recognised():
    bars = path_bars()
    trade = buy_trade(bars)
    atr = tradereview.facts(trade, bars)["konteks_saat_buka"]["atr_m15"]
    assert tradereview.facts({**trade, "sl": trade["close_price"] + 0.05 * atr}, bars)["tutup"]["cara"] == "kena SL"
    assert tradereview.facts({**trade, "tp": trade["close_price"] - 0.05 * atr}, bars)["tutup"]["cara"] == "kena TP"
    assert tradereview.facts({**trade, "sl": None, "tp": None}, bars)["hasil"]["dalam_R"] is None


def test_a_sell_is_measured_the_other_way_round():
    bars = path_bars()
    entry = float(bars[ENTRY_BAR + 12, 1])
    trade = {"ticket": 7, "symbol": "XAUUSD", "side": "sell", "volume": 0.01, "open_price": entry, "open_time": float(bars[ENTRY_BAR + 12, 0]),
             "close_price": float(bars[ENTRY_BAR + 35, 4]), "close_time": float(bars[ENTRY_BAR + 36, 0]), "profit": 2.0, "sl": None, "tp": None}
    f = tradereview.facts(trade, bars)
    assert f["hasil"]["gerak_poin"] > 0 and f["selama_posisi"]["puncak_untung_atr"] > 0, "price fell after a sell: it earned"


def test_a_trade_without_price_history_or_with_a_backwards_clock_has_no_facts():
    bars = path_bars()
    assert tradereview.facts({**buy_trade(bars), "open_time": float(bars[10, 0]), "close_time": float(bars[30, 0])}, bars) is None
    assert tradereview.facts({**buy_trade(bars), "close_time": float(bars[ENTRY_BAR, 0])}, bars) is None
    assert tradereview.facts(buy_trade(bars), bars[:0]) is None


def test_the_entry_context_says_whether_the_trade_went_with_the_trend():
    up = make_bars(drift=0.06)
    ctx = tradereview.entry_context(up, 1, float(up[ENTRY_BAR, 0]), 1.0)
    assert ctx["tren_m15"] == "naik" and ctx["searah_tren"] is True and 0 <= ctx["posisi_di_rentang_20bar"] <= 1
    against = tradereview.entry_context(up, -1, float(up[ENTRY_BAR, 0]), 1.0)
    assert against["searah_tren"] is False and against["jarak_ke_ema50_atr"] == -ctx["jarak_ke_ema50_atr"]
    assert tradereview.entry_context(up, 1, float(up[30, 0]), 1.0) == {}


# ── the model's words ────────────────────────────────────────────────────────
GOOD = {"alasan_masuk": "Dugaan: harga menembus rentang naik.", "mutu_masuk": "Cukup", "tutup_vs_buka": "Tutup 1,8 poin di atas buka.",
        "mutu_keluar": "lemah", "pelajaran": "Geser stop ke titik masuk setelah +1 ATR.", "keyakinan": "rendah"}


def test_the_answer_is_parsed_cut_to_size_and_graded_only_with_the_allowed_words():
    got = tradereview.parse_review("Berikut hasilnya:\n```json\n" + json.dumps(GOOD) + "\n```")
    assert got["mutu_masuk"] == "cukup" and got["mutu_keluar"] == "lemah" and got["keyakinan"] == "rendah"
    odd = tradereview.parse_review(json.dumps({**GOOD, "mutu_masuk": "luar biasa", "alasan_masuk": "x" * 2000}))
    assert odd["mutu_masuk"] == "tidak jelas" and len(odd["alasan_masuk"]) == 600
    for bad in ("", "bukan json", "{}", '{"alasan_masuk": "  "}', "[1, 2]", "{rusak"):
        assert tradereview.parse_review(bad) is None


class Trader:
    """A model that answers with ``text`` or is unavailable."""

    def __init__(self, text: str | None = None, available: bool = True) -> None:
        self.text, self.available, self.model, self.calls = text if text is not None else json.dumps(GOOD), available, "m", 0
        self.why_unavailable, self.last_error, self.closed = "model sedang tidak ada", "", False

    def ask_text(self, prompt: str, system: str) -> str | None:
        self.calls += 1
        self.prompt = prompt
        return self.text or None

    def close(self) -> None:
        self.closed = True


def test_a_trade_is_read_with_its_measurements_in_the_prompt_and_saved_with_both():
    bars = path_bars()
    trader = Trader()
    row = tradereview.review_trade(buy_trade(bars), trader, bars, now=5.0)
    assert row["state"] == "selesai" and row["review"]["mutu_keluar"] == "lemah" and row["facts"]["hasil"]["gerak_poin"] is not None
    assert "puncak_untung_atr" in trader.prompt and "tersisa_dari_puncak_atr" in trader.prompt
    assert "Alasan pengguna membuka posisi tidak kamu ketahui" in tradereview.SYSTEM, "the guess is said to be a guess"


def test_without_the_model_the_numbers_are_kept_and_the_reason_is_told():
    bars = path_bars()
    away = tradereview.review_trade(buy_trade(bars), Trader(available=False), bars)
    assert away["state"] == "menunggu model" and away["review"] is None and away["facts"] and "tidak ada" in away["note"]
    unreadable = tradereview.review_trade(buy_trade(bars), Trader(text="entah"), bars)
    assert unreadable["state"] == "menunggu model" and "tidak terbaca" in unreadable["note"]
    nodata = tradereview.review_trade({**buy_trade(bars), "open_time": float(bars[10, 0]), "close_time": float(bars[30, 0])}, Trader(), bars)
    assert nodata["state"] == "tanpa data harga" and nodata["facts"] is None


# ── following the user's positions and closes ────────────────────────────────
@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(tradereview, "FOLDER", tmp_path / "reviews")
    monkeypatch.setenv("TRADE_JOURNAL", str(tmp_path / "journal.jsonl"))
    monkeypatch.delenv("TRADING_REVIEW_MAX_PER_DAY", raising=False)
    bars = path_bars()
    monkeypatch.setattr(tradereview, "bars_of", lambda symbol: bars)
    return SimpleNamespace(bars=bars, path=tmp_path)


def position(bars: np.ndarray, ticket: int = 101, **extra) -> dict:
    trade = buy_trade(bars)
    return {"ticket": ticket, "symbol": "XAUUSD", "side": "buy", "volume": 0.01, "open_price": trade["open_price"], "price": trade["open_price"] + 1,
            "sl": trade["sl"], "tp": trade["tp"], "profit": 1.0, "time": int(trade["open_time"]), "comment": "", **extra}


def deal(bars: np.ndarray, ticket: int = 101, **extra) -> dict:
    trade = buy_trade(bars)
    return {"ticket": ticket, "symbol": "XAUUSD", "side": "buy", "volume": 0.01, "price": trade["close_price"], "profit": -1.2,
            "time": int(trade["close_time"]), "comment": "", **extra}


class Backend:
    def __init__(self, positions=(), deals=()) -> None:
        self.p, self.d = list(positions), list(deals)

    def positions(self):
        return self.p

    def history(self, days):
        return self.d


def test_an_open_position_is_noted_once_and_a_moved_stop_is_followed(desk):
    p = position(desk.bars)
    assert tradereview.observe([p], now=10.0) == [101]
    assert tradereview.observe([{**p, "sl": p["open_price"] - 1.0}], now=20.0) == []
    kept = json.loads((tradereview.FOLDER / "tracked.json").read_text(encoding="utf-8"))["101"]
    assert kept["open_price"] == p["open_price"] and kept["sl"] == p["open_price"] - 1.0 and kept["seen_at"] == 10.0


def test_the_auto_traders_positions_are_not_the_users(desk):
    journal.record({"event": "order", "ticket": 202, "source": "auto", "symbol": "XAUUSD", "side": "buy"})
    journal.record({"event": "order", "ticket": 303, "source": "manual", "reason": "breakout di atas 4630", "symbol": "XAUUSD"})
    seen = tradereview.observe([position(desk.bars, 202), position(desk.bars, 303), position(desk.bars, 404, comment="auto M15 trail"),
                                position(desk.bars, 505), position(desk.bars, "x")], now=1.0)
    assert seen == [303, 505]
    assert json.loads((tradereview.FOLDER / "tracked.json").read_text(encoding="utf-8"))["303"]["reason"] == "breakout di atas 4630"


def test_a_ticket_is_the_auto_traders_only_when_its_journal_says_so():
    orders = {1: {"source": "auto"}, 2: {"source": "manual", "reason": "x"}, 3: {}}
    assert tradereview.placed_by_auto(orders, 1)
    assert not tradereview.placed_by_auto(orders, 2) and not tradereview.placed_by_auto(orders, 3)
    assert not tradereview.placed_by_auto(orders, 99), "a ticket the journal never saw is the user's own"


def test_old_notes_are_dropped(desk):
    tradereview.observe([position(desk.bars)], now=0.0)
    tradereview.observe([], now=tradereview.KEEP_TRACKED_S + 10)
    assert json.loads((tradereview.FOLDER / "tracked.json").read_text(encoding="utf-8")) == {}


def test_a_close_is_read_once_after_its_opening_was_seen(desk):
    trader = Trader()
    made: list[int] = []
    make = lambda n: (made.append(n), trader)[1]   # noqa: E731
    backend = Backend([position(desk.bars)])
    first = tradereview.sweep(backend, make, now=100.0)
    assert first["opened"] == [101] and first["read"] == [] and not made, "still open: no model call"
    backend.p, backend.d = [], [deal(desk.bars)]
    second = tradereview.sweep(backend, make, now=200.0)
    assert second["read"] == [101] and made == [1] and trader.closed and trader.calls == 1
    again = tradereview.sweep(backend, make, now=300.0)
    assert again["read"] == [] and trader.calls == 1, "never read twice"
    saved = tradereview.listing()
    assert len(saved) == 1 and saved[0]["state"] == "selesai" and saved[0]["review"]["pelajaran"]


def test_a_close_whose_opening_was_never_seen_is_reported_not_guessed(desk):
    out = tradereview.sweep(Backend([], [deal(desk.bars, 909)]), lambda n: Trader(), now=1.0)
    assert out["unseen"] == [909] and out["read"] == [] and tradereview.listing() == []


def test_the_auto_traders_closes_are_left_out_even_when_the_broker_rewrote_the_comment(desk):
    journal.record({"event": "order", "ticket": 66, "source": "auto", "symbol": "XAUUSD", "side": "buy"})
    out = tradereview.sweep(Backend([], [deal(desk.bars, 66, comment="[sl 3999.0]")]), lambda n: Trader(), now=1.0)
    assert out["unseen"] == [] and out["read"] == []


def test_a_model_that_is_away_is_not_asked_again_at_once_and_the_row_is_not_repeated(desk):
    tradereview.observe([position(desk.bars)], now=0.0)
    backend = Backend([], [deal(desk.bars)])
    away = Trader(available=False)
    assert tradereview.sweep(backend, lambda n: away, now=100.0)["waiting"] == 1
    assert tradereview.sweep(backend, lambda n: away, now=200.0)["waiting"] == 0, "inside the retry spacing"
    assert tradereview.sweep(backend, lambda n: away, now=100.0 + tradereview.RETRY_S + 1)["waiting"] == 1
    lines = (tradereview.FOLDER / "reviews.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, "the same waiting state is kept once"
    back = Trader()
    assert tradereview.sweep(backend, lambda n: back, now=100.0 + 2 * tradereview.RETRY_S + 5)["read"] == [101]
    assert tradereview.listing()[0]["state"] == "selesai"


def test_the_daily_cap_stops_more_reads(desk, monkeypatch):
    monkeypatch.setenv("TRADING_REVIEW_MAX_PER_DAY", "1")
    tradereview.observe([position(desk.bars, 1), position(desk.bars, 2)], now=0.0)
    backend = Backend([], [deal(desk.bars, 1), deal(desk.bars, 2)])
    out = tradereview.sweep(backend, lambda n: Trader(), now=50.0)
    assert out["read"] == [1] and out["cap"] == 1
    assert tradereview.sweep(backend, lambda n: Trader(), now=60.0)["read"] == [], "the cap is reached"
    assert tradereview.sweep(backend, lambda n: Trader(), now=50.0 + 86400 + 1)["read"] == [2], "a new day"


def test_not_connected_is_told_not_crashed(desk):
    class Down:
        def positions(self):
            raise RuntimeError("EA belum terhubung")

    out = tradereview.sweep(Down(), lambda n: Trader(), now=1.0)
    assert out["ok"] is False and "belum terhubung" in out["reason"]


def test_an_open_position_can_be_read_on_request_without_being_saved(desk):
    row = tradereview.review_open(position(desk.bars, price=desk.bars[ENTRY_BAR + 10, 4]), Trader(), now=float(desk.bars[ENTRY_BAR + 10, 0]))
    assert row["open"] is True and row["state"] == "selesai" and row["facts"]["buka"]["harga"]
    assert tradereview.listing() == []


def test_the_summary_adds_up_the_grades_and_what_was_left_on_the_table(desk):
    tradereview.observe([position(desk.bars, 1), position(desk.bars, 2)], now=0.0)
    away, ok = Trader(available=False), Trader()
    tradereview.sweep(Backend([], [deal(desk.bars, 1)]), lambda n: ok, now=10.0)
    tradereview.sweep(Backend([], [deal(desk.bars, 2, profit=3.0)]), lambda n: away, now=20.0)
    s = tradereview.summary()
    assert s["trades"] == 2 and s["read"] == 1 and s["waiting"] == 1 and s["entry"] == {"cukup": 1} and s["exit"] == {"lemah": 1}
    assert s["avg_left_on_table_atr"] is not None and s["net"] == pytest.approx(1.8) and s["win_rate"] == 0.5


# ── the model call and the thread ────────────────────────────────────────────
def test_the_trader_gives_free_text_and_counts_like_a_decision(monkeypatch):
    monkeypatch.setattr(llm_trader.LLMTrader, "_ask", lambda self, prompt, system: ("halo", {}))
    t = llm_trader.LLMTrader(model="m", max_calls=2)
    assert t.ask_text("p", "s") == "halo" and t.calls == 1
    monkeypatch.setattr(llm_trader.LLMTrader, "_ask", lambda self, prompt, system: (_ for _ in ()).throw(TimeoutError("lama")))
    assert t.ask_text("p", "s") is None and t.failures == 1 and "lama" in t.last_error
    assert t.ask_text("p", "s") is None and t.available is False, "out of calls"
    assert llm_trader.LLMTrader(model="").ask_text("p", "s") is None


def test_the_reader_thread_is_off_by_the_switch_and_starts_once(desk, monkeypatch):
    monkeypatch.setenv("TRADING_REVIEW_AUTO", "off")
    assert tradereview.start(lambda: None, lambda n: Trader()) is False
    monkeypatch.setenv("TRADING_REVIEW_AUTO", "on")
    monkeypatch.setattr(tradereview, "POLL_S", 0.02)
    swept = []
    monkeypatch.setattr(tradereview, "sweep", lambda b, m, now=None, max_new=3: swept.append(1))
    assert tradereview.start(lambda: object(), lambda n: Trader()) is True
    assert tradereview.start(lambda: object(), lambda n: Trader()) is False
    deadline = time.time() + 5
    while not swept and time.time() < deadline:
        time.sleep(0.02)
    tradereview.stop()
    tradereview._thread.join(5)
    assert swept and not tradereview._thread.is_alive()
