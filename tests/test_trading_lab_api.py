"""The lab's API: what it returns, what needs the token, and that nothing leaves as NaN."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from addons.trading.quant import (
    autotrade,
    autotrain,
    ensemble,
    freedata,
    memory,
    pipeline,
    rollback,
    rust_trader,
    tradereview,
)
from addons.trading.quant import brain as brain_mod
from addons.trading.quant.memory import PLANS
from addons.trading.web import lab_api, quant_api
from web.server import app

LOCAL = ("127.0.0.1", 50000)
OUTSIDE = ("203.0.113.9", 50000)
LAB = FastAPI()                       # the lab's routes alone: the main web's own PIN gate would answer first for an outside client
LAB.include_router(lab_api.router)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "FOLDER", tmp_path / "brain")
    monkeypatch.setattr(rollback, "WEIGHTS", tmp_path / "weights")
    monkeypatch.setattr(tradereview, "FOLDER", tmp_path / "reviews")
    monkeypatch.setattr(pipeline, "FOLDER", tmp_path / "pipeline")
    monkeypatch.setattr(autotrain, "FOLDER", tmp_path / "auto")
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(freedata, "ROOT", tmp_path / "free")
    monkeypatch.setenv("TRADE_JOURNAL", str(tmp_path / "journal.jsonl"))
    monkeypatch.setattr(lab_api, "_backend_or_none", lambda: None)
    return TestClient(app, client=LOCAL)


def test_non_finite_numbers_leave_as_null():
    got = lab_api.clean({"a": float("nan"), "b": [1.0, float("inf"), {"c": -float("inf")}], "d": (2, float("nan")), "e": "x", "f": None})
    assert got == {"a": None, "b": [1.0, None, {"c": None}], "d": [2, None], "e": "x", "f": None}


def test_the_ensemble_view_reads_without_a_token_and_nan_becomes_null(client, monkeypatch):
    seen: dict[str, Any] = {}

    def analyse(symbol, timeframe, backend=None, **kw):
        seen.update(symbol=symbol, timeframe=timeframe)
        return {"ok": True, "p_up": float("nan"), "side": None, "abstain": True, "reason": "netral", "voters": []}

    monkeypatch.setattr(ensemble, "analyse", analyse)
    r = client.get("/api/quant/ensemble", params={"symbol": "XAUUSD", "timeframe": "M15"})
    assert r.status_code == 200 and seen == {"symbol": "XAUUSD", "timeframe": "M15"}
    body = r.json()
    assert body["view"]["p_up"] is None and body["view"]["reason"] == "netral" and body["state"]["fitted_at"] is None
    assert TestClient(LAB, client=OUTSIDE).get("/api/quant/ensemble", params={"symbol": "XAUUSD"}).status_code == 200, "looking needs no token"
    assert client.get("/api/quant/ensemble", params={"symbol": "XAUUSD", "timeframe": "D1"}).status_code == 422
    assert client.get("/api/quant/ensemble", params={"symbol": "../x"}).status_code == 422


def test_a_failing_ensemble_is_an_answer_not_a_500(client, monkeypatch):
    monkeypatch.setattr(ensemble, "analyse", lambda *a, **k: (_ for _ in ()).throw(ValueError("memori kosong")))
    body = client.get("/api/quant/ensemble", params={"symbol": "XAUUSD"}).json()
    assert body["view"]["ok"] is False and body["view"]["abstain"] is True and "memori kosong" in body["view"]["reason"]


def test_work_that_trains_needs_the_token_from_outside_this_computer(client, monkeypatch):
    monkeypatch.setattr(ensemble, "refresh_in_background", lambda *a, **k: True)
    outside = TestClient(LAB, client=OUTSIDE)
    for path, body in (("/api/quant/ensemble/refresh", {"symbol": "XAUUSD", "timeframe": "H1"}), ("/api/quant/pipeline/run", {}),
                       ("/api/quant/pipeline/stop", None), ("/api/quant/free/sync", None), ("/api/quant/reviews/run", None),
                       ("/api/quant/reviews/open", {"ticket": 1}), ("/api/quant/rust/train", {"symbol": "XAUUSD", "timeframe": "M15"}),
                       ("/api/quant/rust/always", {"on": False})):
        assert outside.post(path, json=body).status_code in (401, 403), path
    assert client.post("/api/quant/ensemble/refresh", json={"symbol": "XAUUSD", "timeframe": "H1"}).json() == {"started": True}


def test_the_procedure_starts_with_checked_options_and_a_busy_one_is_a_conflict(client, monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(pipeline, "start", lambda preset, symbol, **kw: calls.append((preset, symbol, kw)) or {"started": True})
    r = client.post("/api/quant/pipeline/run", json={"preset": "penuh", "symbol": "XAUUSD", "proxy_bars": 100000, "gpt_size": "fast", "gpt_hours": 1.5})
    assert r.status_code == 200 and calls == [("penuh", "XAUUSD", {"proxy_bars": 100000, "gpt_size": "fast", "gpt_hours": 1.5})]
    for bad in ({"preset": "raksasa"}, {"gpt_size": "gigantic"}, {"gpt_hours": 0}, {"proxy_bars": -1}, {"nama": 1}):
        assert client.post("/api/quant/pipeline/run", json=bad).status_code == 422, bad
    monkeypatch.setattr(pipeline, "start", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("prosedur latih sudah jalan")))
    assert client.post("/api/quant/pipeline/run", json={}).status_code == 409
    monkeypatch.setattr(pipeline, "start", lambda *a, **k: (_ for _ in ()).throw(ValueError("opsi tidak dikenal")))
    assert client.post("/api/quant/pipeline/run", json={}).status_code == 422
    assert client.post("/api/quant/pipeline/stop").json()["stop_requested"] is True
    pipeline._stop.clear()


def test_the_training_card_gathers_the_trainer_the_procedure_the_data_and_the_weights(client):
    r = client.get("/api/quant/training", params={"symbol": "XAUUSD", "timeframe": "H1"})
    assert r.status_code == 200
    body = r.json()
    assert body["auto"]["enabled"] is False and body["pipeline"]["running"] is False and body["weights"] == []
    assert set(body["presets"]) == {"cepat", "penuh"} and body["presets"]["cepat"]["steps"][0]["name"] == "data"
    assert body["free"]["last_sync"] is None and "proxy" in body["free"]["data"] and body["brain"]["ready"] is False
    assert "weights" not in client.get("/api/quant/training").json()


def test_a_manual_free_data_sync_runs_in_the_background_and_not_twice(client, monkeypatch):
    done, release = threading.Event(), threading.Event()
    monkeypatch.setattr(freedata, "sync", lambda *a, **k: (done.set(), release.wait(5))[0])
    assert client.post("/api/quant/free/sync").json() == {"started": True}
    assert done.wait(5)
    again = client.post("/api/quant/free/sync").json()
    assert again["started"] is False and "sedang jalan" in again["reason"]
    release.set()
    deadline = time.time() + 5
    while lab_api._free_lock.locked() and time.time() < deadline:
        time.sleep(0.02)
    assert client.post("/api/quant/free/sync").json() == {"started": True}
    time.sleep(0.2)


def saved_review(ticket: int, profit: float, state: str = "selesai") -> None:
    review = ({"alasan_masuk": "dugaan", "mutu_masuk": "baik", "tutup_vs_buka": "x", "mutu_keluar": "cukup", "pelajaran": "y", "keyakinan": "rendah"}
              if state == "selesai" else None)
    facts = {"selama_posisi": {"tersisa_dari_puncak_atr": float("nan") if ticket == 2 else 0.8}, "konteks_saat_buka": {"searah_tren": True}}
    tradereview._save({"ticket": ticket, "symbol": "XAUUSD", "side": "buy", "profit": profit, "created_at": time.time() + ticket,
                       "facts": facts, "review": review, "state": state})


def test_the_reviews_are_listed_newest_first_with_their_summary(client):
    assert client.get("/api/quant/reviews").json()["reviews"] == []
    saved_review(1, 5.0)
    saved_review(2, -3.0)
    saved_review(3, 1.0, state="menunggu model")
    body = client.get("/api/quant/reviews", params={"limit": 2}).json()
    assert [r["ticket"] for r in body["reviews"]] == [3, 2] and body["summary"]["trades"] == 3 and body["summary"]["read"] == 2
    assert body["reviews"][1]["facts"]["selama_posisi"]["tersisa_dari_puncak_atr"] is None, "NaN left as null"
    assert body["max_per_day"] == tradereview.max_per_day() and client.get("/api/quant/reviews", params={"limit": 0}).status_code == 422


class Backend:
    def __init__(self, positions=(), deals=()) -> None:
        self.p, self.d = list(positions), list(deals)

    def positions(self):
        return self.p

    def history(self, days):
        return self.d


class Trader:
    available, model, why_unavailable, last_error = True, "m", "", ""

    def __init__(self) -> None:
        self.asked = 0

    def ask_text(self, prompt, system):
        self.asked += 1
        return None

    def close(self) -> None:
        return None


def test_reading_now_goes_through_the_backend_and_a_missing_model_is_a_waiting_state(client, monkeypatch):
    monkeypatch.setattr(lab_api, "_backend", lambda: Backend())
    monkeypatch.setattr(lab_api, "_trader", lambda *a, **k: (_ for _ in ()).throw(HTTPException(422, "Model LLM belum dipilih")))
    out = client.post("/api/quant/reviews/run").json()
    assert out["ok"] is True and out["read"] == []
    away = lab_api.review_trader(2)
    assert away.available is False and "belum dipilih" in away.why_unavailable and away.ask_text("p", "s") is None and away.close() is None


def test_an_open_position_is_read_on_request_and_an_unknown_ticket_is_not_found(client, monkeypatch):
    monkeypatch.setattr(lab_api, "_backend", lambda: Backend([{"ticket": 9, "symbol": "XAUUSD", "side": "buy"}]))
    monkeypatch.setattr(lab_api, "_trader", lambda *a, **k: Trader())
    seen = {}
    monkeypatch.setattr(tradereview, "review_open", lambda position, trader: seen.update(ticket=position["ticket"]) or {"ticket": 9, "state": "selesai", "open": True})
    assert client.post("/api/quant/reviews/open", json={"ticket": 9}).json()["open"] is True and seen == {"ticket": 9}
    assert client.post("/api/quant/reviews/open", json={"ticket": 10}).status_code == 404
    assert client.post("/api/quant/reviews/open", json={"ticket": -1}).status_code == 422


# ── the ensemble as an auto trade mode ───────────────────────────────────────
class FakeBrain:
    folder = None
    ready = True

    def __init__(self) -> None:
        best = {"plan": 0, "name": "buy SL1/TP2", "side": "buy", "stop_atr": 1.0, "target_atr": 2.0, "edge_atr": 0.4}
        self.view = {"ok": True, "take": False, "best": best, "best_buy": best, "best_sell": best, "plans": [best], "atr": 1.0,
                     "hold_bars": 4, "exam": {"passed": True}, "timeframe": "H1"}

    def analyse(self, backend, **kw):
        return dict(self.view)

    def maybe_train(self, backend):
        return False

    def needs_training(self, rows=None):
        return False


class Account:
    name = "fake"

    def account(self):
        return {"equity": 1000.0, "live": False}


@pytest.mark.parametrize(("answer", "side", "word"), [
    ({"ok": True, "side": "sell", "p_up": 0.3, "active": 5}, -1, "peluang naik 30%"),
    ({"ok": True, "side": None, "p_up": 0.5, "active": 1, "reason": "hanya 1 suara aktif"}, 0, "menahan diri: hanya 1 suara"),
])
def test_the_ensemble_mode_takes_its_side_with_the_reference_stop_and_target(answer, side, word, monkeypatch, tmp_path):
    monkeypatch.setattr(ensemble, "analyse", lambda *a, **k: answer)
    monkeypatch.setattr(memory, "record_context", lambda *a, **k: None)
    auto = autotrade.AutoTrader(Account(), "XAUUSD", "H1", brain=FakeBrain(), mode="ensemble", folder=tmp_path)
    decision = auto._decide(1999.9, 2000.1, 1_800_000_000.0)
    assert decision["side"] == side and decision["source"] == "ensemble" and word in decision["why"]
    assert (decision["stop_atr"], decision["target_atr"]) == memory.REFERENCE, "the brain's own plan is not used for the side's levels"
    assert PLANS


def test_the_ensemble_mode_survives_the_ensemble_failing_and_needs_no_llm(monkeypatch, tmp_path):
    monkeypatch.setattr(ensemble, "analyse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bobot rusak")))
    monkeypatch.setattr(memory, "record_context", lambda *a, **k: None)
    auto = autotrade.AutoTrader(Account(), "XAUUSD", "H1", brain=FakeBrain(), mode="ensemble", folder=tmp_path)
    decision = auto._decide(1999.9, 2000.1, 1_800_000_000.0)
    assert decision["side"] == 0 and "bobot rusak" in decision["why"]
    with pytest.raises(ValueError, match="needs an LLM"):
        autotrade.AutoTrader(Account(), "XAUUSD", "H1", brain=FakeBrain(), mode="llm", folder=tmp_path)
    assert "ensemble" in autotrade.MODES


# ── the candle model's score as a voter, and the background fit ──────────────
def test_the_candle_models_score_becomes_a_voter_named_for_the_model():
    boost = {"ok": True, "size": "boost", "candles": [{"candle": k, "p_up": p} for k, p in ((1, 0.9), (6, 0.7), (12, 0.6))]}
    got = ensemble.candle_votes(boost)
    assert list(got) == ["candle_boost"] and got["candle_boost"] == pytest.approx(2 * ((0.7 + 0.6) / 2 - 0.5))
    assert list(ensemble.candle_votes({**boost, "size": "fast"})) == ["candle_lm"]
    for none in (None, {}, {"ok": False}, {"ok": True, "candles": []}, {"ok": True, "candles": [{"candle": 1, "p_up": 0.9}]}):
        assert ensemble.candle_votes(none) == {}
    extreme = {"ok": True, "size": "boost", "candles": [{"candle": 6, "p_up": 5.0}, {"candle": 12, "p_up": 5.0}]}
    assert ensemble.candle_votes(extreme)["candle_boost"] == 1.0


def wait_until(check, seconds: float = 5.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_a_background_fit_runs_once_at_a_time_and_a_failure_frees_the_slot(monkeypatch):
    started, gate = threading.Event(), threading.Event()

    def slow(ds, symbol, timeframe):
        started.set()
        gate.wait(5)

    monkeypatch.setattr(ensemble, "refresh", slow)
    assert ensemble.refresh_later(object(), "XAUUSD", "H1") is True
    assert started.wait(5) and ensemble.is_refreshing("XAUUSD", "H1") and not ensemble.is_refreshing("XAUUSD", "H4")
    assert ensemble.refresh_later(object(), "XAUUSD", "H1") is False, "one fit at a time per symbol and timeframe"
    gate.set()
    assert wait_until(lambda: not ensemble.is_refreshing("XAUUSD", "H1"))

    def broken(ds, symbol, timeframe):
        raise RuntimeError("bobot rusak")

    monkeypatch.setattr(ensemble, "refresh", broken)
    assert ensemble.refresh_later(object(), "XAUUSD", "H1") is True
    assert wait_until(lambda: not ensemble.is_refreshing("XAUUSD", "H1")), "a failing fit must free its slot"
    assert ensemble.refresh_later(object(), "XAUUSD", "H1") is True
    assert wait_until(lambda: not ensemble.is_refreshing("XAUUSD", "H1"))


def test_refreshing_in_the_background_builds_the_memory_from_the_brain_first(monkeypatch):
    seen: dict[str, Any] = {}
    done = threading.Event()

    class Stub:
        def dataset(self, backend, stale_ok=False):
            seen.update(backend=backend, stale_ok=stale_ok)
            return "DS"

    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe, folder=None: Stub())
    monkeypatch.setattr(ensemble, "refresh", lambda ds, symbol, timeframe: (seen.update(ds=ds, key=(symbol, timeframe)), done.set()))
    assert ensemble.refresh_in_background("XAUUSD", "M30", "BACKEND") is True
    assert done.wait(5)
    assert seen == {"backend": "BACKEND", "stale_ok": True, "ds": "DS", "key": ("XAUUSD", "M30")}
    assert wait_until(lambda: not ensemble.is_refreshing("XAUUSD", "M30"))


def test_the_api_starts_the_ensemble_as_an_auto_trade_mode_without_a_language_model(client, monkeypatch):
    from tests.test_autotrade import Broker, Clock
    from tests.test_autotrade import FakeBrain as BrainStub

    broker = Broker(Clock())
    monkeypatch.setattr(quant_api, "_backend", lambda: broker)
    monkeypatch.setattr(quant_api, "_view_backend", lambda: broker)
    monkeypatch.setattr(quant_api.brain_mod, "get_brain", lambda symbol, timeframe, folder=None: BrainStub())

    class Thread:
        def __init__(self, target: Any, **kw: Any) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(quant_api.threading, "Thread", Thread)
    monkeypatch.setattr(quant_api, "_auto", None)
    r = client.post("/api/quant/auto/start", json={"symbol": "XAUUSD", "timeframe": "H1", "mode": "ensemble", "lots": 0.01})
    assert r.status_code == 200 and r.json()["mode"] == "ensemble" and not broker.sent
    assert client.post("/api/quant/auto/stop").status_code == 200
    monkeypatch.setattr(quant_api, "_auto", None)
    assert client.post("/api/quant/auto/start", json={"symbol": "XAUUSD", "mode": "ouija"}).status_code == 422


# ── hostile input ────────────────────────────────────────────────────────────
HOSTILE_SYMBOLS = ["", "x" * 33, "../../etc/passwd", "a/b", "a\\b", "XAU USD", "XAUUSD;ls", "XAU\x00USD", "XAUUSD\n", "\uff38\uff21\uff35",
                   "%2e%2e%2f", "<script>alert(1)</script>", "'; DROP TABLE x;--"]
HOSTILE_TIMEFRAMES = ["H2", "h1", "H1;--", "", "M5", "D1", "H1 ", "H1\n", "H1/../H4"]


@pytest.fixture
def untouched(monkeypatch):
    """Every entry point that reads or starts work, replaced by a spy: a refused request must leave the list empty."""
    touched: list[str] = []
    for owner, name in ((ensemble, "analyse"), (ensemble, "refresh_in_background"), (ensemble, "load_state"), (rollback, "saved_weights"),
                        (brain_mod, "get_brain"), (pipeline, "start"), (tradereview, "listing"), (rust_trader, "status"), (rust_trader, "live"),
                        (rust_trader, "train_in_background")):
        monkeypatch.setattr(owner, name, lambda *a, _name=name, **k: touched.append(_name))
    return touched


@pytest.mark.parametrize("symbol", HOSTILE_SYMBOLS)
def test_a_hostile_symbol_is_refused_before_anything_is_read_or_started(client, untouched, symbol):
    assert client.get("/api/quant/ensemble", params={"symbol": symbol}).status_code == 422
    assert client.get("/api/quant/training", params={"symbol": symbol}).status_code == 422
    assert client.post("/api/quant/ensemble/refresh", json={"symbol": symbol, "timeframe": "H1"}).status_code == 422
    assert client.post("/api/quant/pipeline/run", json={"symbol": symbol}).status_code == 422
    assert client.get("/api/quant/rust", params={"symbol": symbol}).status_code == 422
    assert client.post("/api/quant/rust/train", json={"symbol": symbol, "timeframe": "M15"}).status_code == 422
    assert untouched == [], "validation answers before any work is done"


@pytest.mark.parametrize("timeframe", HOSTILE_TIMEFRAMES)
def test_a_timeframe_that_is_not_offered_is_refused_before_anything_is_read_or_started(client, untouched, timeframe):
    assert client.get("/api/quant/ensemble", params={"symbol": "XAUUSD", "timeframe": timeframe}).status_code == 422
    assert client.get("/api/quant/training", params={"symbol": "XAUUSD", "timeframe": timeframe}).status_code == 422
    assert client.post("/api/quant/ensemble/refresh", json={"symbol": "XAUUSD", "timeframe": timeframe}).status_code == 422
    assert client.get("/api/quant/rust", params={"symbol": "XAUUSD", "timeframe": timeframe}).status_code == 422
    assert client.post("/api/quant/rust/train", json={"symbol": "XAUUSD", "timeframe": timeframe}).status_code == 422
    assert untouched == []


@pytest.mark.parametrize("limit", ["0", "201", "-5", "x", "1e3", "9" * 30, ""])
def test_the_review_list_has_a_ceiling_a_client_cannot_lift(client, untouched, limit):
    assert client.get("/api/quant/reviews", params={"limit": limit}).status_code == 422
    assert untouched == []


@pytest.mark.parametrize("body", [[], "text", None, 7, {"ticket": "1; DROP"}, {"ticket": 1.5}, {"ticket": None}, {"ticket": 1, "extra": 1}, {}])
def test_a_body_of_the_wrong_shape_never_reaches_the_backend(client, monkeypatch, body):
    def forbidden():
        raise AssertionError("the backend must not be asked")

    monkeypatch.setattr(lab_api, "_backend", forbidden)
    assert client.post("/api/quant/reviews/open", json=body).status_code == 422
    assert client.post("/api/quant/reviews/open", content=b"{not json", headers={"content-type": "application/json"}).status_code == 422


def test_dots_alone_pass_the_pattern_but_cannot_leave_the_data_folder(client, tmp_path, monkeypatch):
    """``.`` and ``..`` are allowed characters; every path built from a symbol has a prefix and a suffix, so none is a parent folder."""
    monkeypatch.setattr(ensemble, "refresh_in_background", lambda symbol, timeframe, backend: True)
    for symbol in ("..", ".", "...", "-", "_"):
        assert client.get("/api/quant/training", params={"symbol": symbol}).status_code == 200, symbol
        assert client.get("/api/quant/ensemble", params={"symbol": symbol}).status_code == 200, symbol
        assert client.post("/api/quant/ensemble/refresh", json={"symbol": symbol, "timeframe": "H1"}).status_code == 200, symbol
        for path in (rust_trader.folder(symbol, "H1"), ensemble.state_path(symbol, "H1"), ensemble.ledger_path(symbol, "H1"), rollback.store_dir(symbol, "H1"),
                     memory._context_path(symbol, "H1")):
            assert path.resolve().is_relative_to(tmp_path.resolve()), (symbol, path)
            assert path.name not in ("", ".", ".."), (symbol, path)
    assert not [p for p in tmp_path.parent.glob("*") if p.name in ("ensemble", "weights-..-H1.json")], "nothing lands beside the data folder"


# ── the Rust learner ────────────────────────────────────────────────────────
def test_the_rust_view_reads_without_a_token_and_nan_becomes_null(client, monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(rust_trader, "status", lambda symbol, timeframe, backend=None: {
        "model": {"rows": 5}, "trusted": False, "report": {"x": float("nan")}, "forward_total": {"sum_r": float("inf")},
        "forward_error": {"at": 5.0, "text": "RuntimeError: x"}})
    monkeypatch.setattr(rust_trader, "live", lambda *a, **k: seen.append("live") or {"ok": True, "best": {"edge_atr": float("-inf")}})
    body = TestClient(LAB, client=OUTSIDE).get("/api/quant/rust", params={"symbol": "XAUUSD", "timeframe": "M15"}).json()
    assert body["report"]["x"] is None and body["forward_total"]["sum_r"] is None and body["view"]["best"]["edge_atr"] is None
    assert body["forward_error"] == {"at": 5.0, "text": "RuntimeError: x"}, "a failed scoring reaches the page"
    monkeypatch.setattr(rust_trader, "status", lambda symbol, timeframe, backend=None: {"model": None, "trusted": False})
    seen.clear()
    assert client.get("/api/quant/rust", params={"symbol": "XAUUSD"}).json()["view"] is None and seen == [], "no model: nothing to look at"


def test_learning_now_starts_in_the_background_with_checked_options(client, monkeypatch):
    calls: list[tuple[str, str, str]] = []

    def start(symbol: str, timeframe: str, backend: Any = None, *, mode: str = "auto") -> bool:
        calls.append((symbol, timeframe, mode))
        return len(calls) == 1

    monkeypatch.setattr(rust_trader, "train_in_background", start)
    assert client.post("/api/quant/rust/train", json={"symbol": "XAUUSD", "timeframe": "H1", "mode": "search"}).json() == {"started": True}
    assert client.post("/api/quant/rust/train", json={"symbol": "XAUUSD"}).json() == {"started": False}, "one already going"
    assert calls == [("XAUUSD", "H1", "search"), ("XAUUSD", "M15", "auto")]
    client.post("/api/quant/rust/train", json={"symbol": "XAUUSD", "timeframe": "H1", "mode": "explore"})
    assert calls[-1] == ("XAUUSD", "H1", "explore"), "a round of the wide search can be asked for by hand"
    for bad in ({"symbol": "XAUUSD", "mode": "besar"}, {"symbol": "XAUUSD", "timeframe": "D1"}, {"symbol": "XAUUSD", "extra": 1}, {}, []):
        assert client.post("/api/quant/rust/train", json=bad).status_code == 422, bad
    assert len(calls) == 3


def test_the_search_that_never_stops_can_be_paused_from_the_panel_with_a_checked_body(client, monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(rust_trader, "set_always", lambda on: calls.append(on) or {"on": on, "paused": not on})
    assert client.post("/api/quant/rust/always", json={"on": False}).json() == {"on": False, "paused": True}
    assert client.post("/api/quant/rust/always", json={"on": True}).json()["on"] is True
    assert calls == [False, True]
    for bad in ({}, {"on": "maybe"}, {"on": True, "extra": 1}, [], None):
        assert client.post("/api/quant/rust/always", json=bad).status_code == 422, bad
    assert calls == [False, True]


def test_the_pause_reaches_the_learner_and_is_kept_in_its_folder(client, monkeypatch):
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "on")
    assert client.post("/api/quant/rust/always", json={"on": False}).json()["paused"] is True
    assert rust_trader.always() is False and (rust_trader.FOLDER / "always.json").exists()
    assert client.post("/api/quant/rust/always", json={"on": True}).json()["on"] is True and rust_trader.always() is True


def rust_answer(**over: Any) -> dict[str, Any]:
    best = {"plan": 5, "name": "sell SL1.5/TP2", "side": "sell", "stop_atr": 1.5, "target_atr": 2.0, "edge_atr": 0.4}
    return {"ok": True, "best": best, "take": True, "take_if_trusted": True, "trusted": True, "threshold_atr": 0.25, "why": "lulus", **over}


@pytest.mark.parametrize(("answer", "side", "word"), [
    (rust_answer(), -1, "Rust sell SL1.5/TP2 edge +0.40"),
    (rust_answer(best={"name": "buy SL1/TP3", "side": "buy", "stop_atr": 1.0, "target_atr": 3.0, "edge_atr": 0.9}), 1, "Rust buy SL1/TP3"),
    (rust_answer(take=False, take_if_trusted=False), 0, "menahan diri"),
    (rust_answer(take=False, trusted=False, why="ujian rugi -2.1 R"), 0, "belum lulus ujian (ujian rugi -2.1 R)"),
    ({"ok": False, "reason": "model Rust belum dilatih"}, 0, "model Rust: model Rust belum dilatih"),
])
def test_the_rust_mode_takes_the_plan_the_model_picked_only_once_it_passed(answer, side, word, monkeypatch, tmp_path):
    monkeypatch.setattr(autotrade.rust_trader, "analyse", lambda *a, **k: answer)
    monkeypatch.setattr(memory, "record_context", lambda *a, **k: None)
    auto = autotrade.AutoTrader(Account(), "XAUUSD", "H1", brain=FakeBrain(), mode="rust", folder=tmp_path)
    decision = auto._decide(1999.9, 2000.1, 1_800_000_000.0)
    assert decision["side"] == side and decision["source"] == "rust" and word in decision["why"]
    if side:
        assert (decision["stop_atr"], decision["target_atr"]) == (answer["best"]["stop_atr"], answer["best"]["target_atr"])


def test_a_rust_order_is_sized_by_the_atr_the_rust_view_brings_and_reads_the_bar_that_just_closed(monkeypatch, tmp_path):
    from addons.trading import journal
    from tests.test_autotrade import Broker, Clock

    monkeypatch.setattr(journal, "path", lambda: tmp_path / "journal.jsonl")
    asked: dict[str, Any] = {}

    def analyse(symbol: str, timeframe: str, backend: Any = None, brain: Any = None, **kw: Any) -> dict[str, Any]:
        asked.update(kw)
        return rust_answer(atr=3.0)

    monkeypatch.setattr(autotrade.rust_trader, "analyse", analyse)
    clock = Clock()
    broker = Broker(clock)
    brain = FakeBrain()
    brain.analyse = lambda backend, **kw: {"ok": False, "reason": "otak belum dilatih"}   # no numpy brain, so no ATR from it
    auto = autotrade.AutoTrader(broker, "XAUUSD", "H1", brain=brain, mode="rust", clock=clock, sleep=clock.sleep, folder=tmp_path)
    auto.state, auto.started_at = "running", clock.t
    auto._cycle()
    assert [o["side"] for o in broker.sent] == ["sell"], [r for r in auto.log if r.get("type") == "skip"]
    assert broker.sent[0]["sl"] == pytest.approx(1999.9 + 1.5 * 3.0, abs=0.01), "stop = entry + 1.5 x the ATR the model carried"
    assert asked["fresh"] is True and asked["spread"] == pytest.approx(0.2) and asked["now"] == clock.t


def test_the_rust_mode_survives_the_model_failing_and_needs_no_language_model_and_no_trained_brain(monkeypatch, tmp_path):
    monkeypatch.setattr(autotrade.rust_trader, "analyse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("berkas rusak")))
    monkeypatch.setattr(memory, "record_context", lambda *a, **k: None)
    brain = FakeBrain()
    brain.view = {"ok": False, "reason": "otak belum dilatih"}
    auto = autotrade.AutoTrader(Account(), "XAUUSD", "H1", brain=brain, mode="rust", folder=tmp_path)
    decision = auto._decide(1999.9, 2000.1, 1_800_000_000.0)
    assert decision["side"] == 0 and "berkas rusak" in decision["why"]
    assert "rust" in autotrade.MODES


def test_the_api_starts_the_rust_mode_only_with_a_model_that_passed_its_exam(client, monkeypatch):
    from tests.test_autotrade import Broker, Clock
    from tests.test_autotrade import FakeBrain as BrainStub

    broker = Broker(Clock())
    monkeypatch.setattr(quant_api, "_backend", lambda: broker)
    monkeypatch.setattr(quant_api, "_view_backend", lambda: broker)
    monkeypatch.setattr(quant_api.brain_mod, "get_brain", lambda symbol, timeframe, folder=None: BrainStub())
    asked: list[tuple[Any, ...]] = []
    monkeypatch.setattr(quant_api.rust_trader, "train_in_background", lambda *a, **k: asked.append(a) or True)

    class Thread:
        def __init__(self, target: Any, **kw: Any) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(quant_api.threading, "Thread", Thread)
    monkeypatch.setattr(quant_api, "_auto", None)
    body = {"symbol": "XAUUSD", "timeframe": "M15", "mode": "rust", "lots": 0.01}
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 409 and "belum dilatih" in r.json()["detail"] and len(asked) == 1, "no model: learning starts and the run does not"
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {"model": {"rows": 9}, "trusted": False, "why": "ujian rugi -2.1 R"})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 409 and "belum lulus ujian (ujian rugi -2.1 R)" in r.json()["detail"] and len(asked) == 1
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {"model": {"rows": 9}, "trusted": True, "why": "lulus"})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 200 and r.json()["mode"] == "rust" and not broker.sent
    assert client.post("/api/quant/auto/stop").status_code == 200


# ── the loss limit per ten trades and the Rust-and-LLM mode, through the API ──────────────────────────
@pytest.fixture
def auto_api(client, monkeypatch):
    """The auto-trade start route with a fake broker, a stub brain and no thread: what it passes on to the run is what a test reads."""
    from tests.test_autotrade import Broker, Clock
    from tests.test_autotrade import FakeBrain as BrainStub

    broker = Broker(Clock())
    brain = BrainStub()
    made: dict[str, Any] = {"trained": [], "traders": []}
    monkeypatch.setattr(quant_api, "_backend", lambda: broker)
    monkeypatch.setattr(quant_api, "_view_backend", lambda: broker)
    monkeypatch.setattr(quant_api.brain_mod, "get_brain", lambda symbol, timeframe, folder=None: brain)
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {"model": {"rows": 9}, "trusted": True, "why": "lulus"})
    monkeypatch.setattr(quant_api.rust_trader, "train_in_background", lambda *a, **k: made["trained"].append(a) or True)

    class StubLlm:
        model, cost_usd = "fake/llm", 0.0

        def decide(self, context: dict[str, Any], system: str | None = None) -> dict[str, Any] | None:
            return None

        def report(self) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(quant_api, "_trader", lambda model, calls, tag: made["traders"].append((model, calls, tag)) or StubLlm())

    class Thread:
        def __init__(self, target: Any, **kw: Any) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(quant_api.threading, "Thread", Thread)
    monkeypatch.setattr(quant_api, "_auto", None)
    made["brain"], made["broker"] = brain, broker
    yield made
    client.post("/api/quant/auto/stop")


def test_the_loss_limit_per_ten_trades_is_checked_and_handed_to_the_run(client, auto_api):
    base = {"symbol": "XAUUSD", "timeframe": "H1", "mode": "brain"}
    for bad in (10, -1, 2.5, "tiga"):
        assert client.post("/api/quant/auto/start", json={**base, "max_losses_of_10": bad}).status_code == 422, bad
    r = client.post("/api/quant/auto/start", json=base)
    assert r.status_code == 200 and r.json()["max_losses_of_10"] == autotrade.DEFAULT_MAX_LOSSES == 3 and r.json()["recent"]["trades"] == 0
    client.post("/api/quant/auto/stop")
    r = client.post("/api/quant/auto/start", json={**base, "max_losses_of_10": 0})
    assert r.status_code == 200 and r.json()["max_losses_of_10"] == 0, "0 switches the limit off"
    client.post("/api/quant/auto/stop")
    r = client.post("/api/quant/auto/start", json={**base, "max_losses_of_10": 2})
    assert r.status_code == 200 and r.json()["max_losses_of_10"] == 2


def test_the_rust_llm_mode_needs_a_proven_rust_model_and_a_trained_brain_and_gets_a_language_model(client, auto_api, monkeypatch):
    body = {"symbol": "XAUUSD", "timeframe": "M15", "mode": "rust_llm", "llm_model": "fake/llm"}
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {"model": {"rows": 9}, "trusted": False, "why": "ujian rugi"})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 409 and "belum lulus ujian" in r.json()["detail"] and not auto_api["traders"]
    monkeypatch.setattr(quant_api.rust_trader, "read_status", lambda symbol, timeframe: {"model": {"rows": 9}, "trusted": True, "why": "lulus"})
    brain = auto_api["brain"]
    brain.ready = False
    brain.needs_training = lambda rows=None: True                       # type: ignore[method-assign]
    brain.train_in_background = lambda backend: auto_api["trained"].append("brain")   # type: ignore[attr-defined]
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 409 and "Otak XAUUSD M15 belum dilatih" in r.json()["detail"] and auto_api["trained"] == ["brain"]
    assert not auto_api["traders"], "no language model is paid for before the run can start"
    brain.ready = True
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 200 and r.json()["mode"] == "rust_llm" and auto_api["traders"] == [("fake/llm", None, "trading-auto")]
    assert not auto_api["broker"].sent


def test_the_plain_rust_mode_needs_no_trained_brain(client, auto_api):
    auto_api["brain"].ready = False
    r = client.post("/api/quant/auto/start", json={"symbol": "XAUUSD", "timeframe": "M15", "mode": "rust"})
    assert r.status_code == 200 and r.json()["mode"] == "rust" and not auto_api["traders"]


# ── the council of twelve analysts ───────────────────────────────────────────────────────────────────
def test_the_council_card_reads_freely_and_every_action_needs_the_token(client, monkeypatch, tmp_path):
    from addons.trading.quant import council

    monkeypatch.setattr(council, "FOLDER", tmp_path / "council")
    body = client.get("/api/quant/council", params={"symbol": "XAUUSD", "timeframe": "H1"}).json()
    assert [s["key"] for s in body["seats"]] == list(council.SEAT_KEYS) and len(body["seats"]) == 13
    assert body["seats"][-1] == {"key": "claude", "label": "Claude"}, "twelve lens seats and Claude"
    assert body["last"] is None and body["record"]["gate"]["passed"] is False and body["calls_today"] == 0
    assert TestClient(LAB, client=OUTSIDE).get("/api/quant/council", params={"symbol": "XAUUSD"}).status_code == 200
    outside = TestClient(LAB, client=OUTSIDE)
    for path, payload in (("/api/quant/council/run", {"symbol": "XAUUSD", "timeframe": "H1"}),
                          ("/api/quant/council/config", {"enabled": False})):
        assert outside.post(path, json=payload).status_code in (401, 403), path
    for bad in ({"timeframe": "D1"}, {"max_calls_day": 5}, {"symbol": "../x"}, {"nama": 1}):
        assert client.post("/api/quant/council/config", json=bad).status_code == 422, bad
    assert client.post("/api/quant/council/config", json={"enabled": True}).status_code == 422, "no symbol yet"
    on = client.post("/api/quant/council/config", json={"enabled": True, "symbol": "XAUUSD", "timeframe": "M30"}).json()
    assert on == {"enabled": True, "symbol": "XAUUSD", "timeframe": "M30", "max_calls_day": 360, "claude": True}
    assert client.post("/api/quant/council/config", json={"claude": False}).json()["claude"] is False, "Claude's seat can be emptied"
    assert client.post("/api/quant/council/config", json={"claude": "kadang"}).status_code == 422
    assert client.get("/api/quant/council").json()["claude"]["on"] is False
    assert client.get("/api/quant/council").json()["timeframe"] == "M30", "the card opens on the watched timeframe"
    monkeypatch.setattr(lab_api, "_backend", lambda: object())
    monkeypatch.setattr(council, "ask_now", lambda *a, **k: (_ for _ in ()).throw(council.CouncilError("Bar ini sudah diputuskan dewan.")))
    r = client.post("/api/quant/council/run", json={"symbol": "XAUUSD", "timeframe": "H1"})
    assert r.status_code == 409 and r.json()["detail"] == "Bar ini sudah diputuskan dewan."


def test_the_auto_trade_starts_in_council_mode_only_past_the_gate(client, monkeypatch):
    from addons.trading.quant import council
    from tests.test_autotrade import Broker, Clock
    from tests.test_autotrade import FakeBrain as BrainStub

    broker = Broker(Clock())
    monkeypatch.setattr(quant_api, "_backend", lambda: broker)
    monkeypatch.setattr(quant_api, "_view_backend", lambda: broker)
    untrained = BrainStub()
    untrained.ready = False
    monkeypatch.setattr(quant_api.brain_mod, "get_brain", lambda symbol, timeframe, folder=None: untrained)

    class Thread:
        def __init__(self, target: Any, **kw: Any) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(quant_api.threading, "Thread", Thread)
    monkeypatch.setattr(quant_api, "_auto", None)
    body = {"symbol": "XAUUSD", "timeframe": "H1", "mode": "dewan", "lots": 0.01}
    monkeypatch.setattr(council, "gate", lambda symbol, timeframe, folder=None: {"passed": False, "why": "baru 3 dari 10 transaksi simulasi selesai"})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 409 and "belum lolos 10/3: baru 3 dari 10" in r.json()["detail"]
    monkeypatch.setattr(council, "gate", lambda symbol, timeframe, folder=None: {"passed": True, "why": "lolos"})
    r = client.post("/api/quant/auto/start", json=body)
    assert r.status_code == 200 and r.json()["mode"] == "dewan", "the council does not need the numpy brain trained"
    assert quant_api._auto is not None and quant_api._auto.council_trader is quant_api.council_trader
    assert client.post("/api/quant/auto/stop").status_code == 200


def test_a_council_seat_may_think_longer_than_the_simulation_allows(monkeypatch):
    from addons.trading.quant import council, llm_trader

    monkeypatch.setattr(llm_trader, "served_models_sync", lambda force=False: {"models": ["vky/thinker"], "groups": []})
    monkeypatch.setattr(llm_trader, "load_config", lambda path=None: {**llm_trader.DEFAULTS, "model": "vky/thinker", "timeout_s": 25.0})
    seat = quant_api.council_trader(1)
    assert seat.model == "vky/thinker" and seat.max_calls == 1
    assert seat.timeout_s == council.SEAT_TIMEOUT_S, "a thinking model took 21 to 101 s; 25 s left eleven of twelve seats silent"
    assert quant_api._trader(None, 1).timeout_s == 25.0, "the per-bar simulation keeps its own limit"
