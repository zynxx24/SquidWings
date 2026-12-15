"""Free market data: parsing, the allowed hosts, the monthly sync, the MT4 clock, the proxy history and the macro columns."""

from __future__ import annotations

import datetime as dt
import io
import json
import zipfile

import numpy as np
import pytest

from addons.trading.quant import freedata as fd

T0 = int(dt.datetime(2026, 1, 5, tzinfo=dt.UTC).timestamp())     # a Monday


def klines_csv(rows: list[tuple[float, float, float, float, float, float]], micro: bool = False) -> str:
    factor = 1_000_000 if micro else 1000
    return "".join(f"{int(t * factor)},{o},{h},{low},{c},{v},0,0,0,0,0,0\n" for t, o, h, low, c, v in rows)


def archive(text: str, name: str = "PAXGUSDT-5m-2026-01.csv") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(name, text)
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def data_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "ROOT", tmp_path / "free")
    monkeypatch.setattr(fd.m5store, "STORE", tmp_path / "m5store")
    monkeypatch.setattr(fd.time, "sleep", lambda s: None)


# ── what is read ───────────────────────────────────────────────────────────────
def test_binance_times_are_seconds_milliseconds_or_the_microseconds_of_2025_on():
    assert fd.epoch_seconds(1_767_225_600) == 1_767_225_600
    assert fd.epoch_seconds(1_767_225_600_000) == 1_767_225_600
    assert fd.epoch_seconds(1_767_225_600_000_000) == 1_767_225_600


def test_klines_drop_bad_rows_keep_one_candle_per_time_and_read_both_time_units():
    good = [(T0, 100, 101, 99, 100.5, 3), (T0 + 300, 100.5, 102, 100, 101, 2), (T0, 100, 101, 99, 100.7, 4)]
    rows = klines_csv(good, micro=True) + "oops,1,2,3\n" + klines_csv([(T0 + 600, 5, 4, 6, 5, 1)])   # high below low
    bars = fd.parse_klines_csv(rows)
    assert [b[0] for b in bars] == [T0, T0 + 300]
    assert bars[0][4] == 100.7, "a time written twice keeps its latest candle"
    assert fd.parse_klines_csv(klines_csv(good)) == fd.parse_klines_csv(klines_csv(good, micro=True))


def test_a_fetch_goes_only_to_the_listed_hosts_over_https():
    with pytest.raises(fd.FreeDataError, match="di luar daftar"):
        fd.http_get("https://example.com/data.csv")
    with pytest.raises(fd.FreeDataError, match="di luar daftar"):
        fd.http_get("http://data.binance.vision/data/x.zip")
    with pytest.raises(fd.FreeDataError, match="di luar daftar"):
        fd.http_get("https://data.binance.vision.evil.test/x")


def test_an_archive_is_read_and_a_missing_or_odd_one_is_said_plainly():
    bars = [(T0 + 300 * i, 100 + i, 101 + i, 99 + i, 100.5 + i, 1) for i in range(5)]
    got = fd.fetch_paxg_archive(2026, 1, lambda url: archive(klines_csv(bars, micro=True)))
    assert got is not None and len(got) == 5 and got[0][0] == T0
    assert fd.fetch_paxg_archive(2026, 1, lambda url: None) is None
    with pytest.raises(fd.FreeDataError, match="rusak"):
        fd.fetch_paxg_archive(2026, 1, lambda url: b"not a zip")
    two = io.BytesIO()
    with zipfile.ZipFile(two, "w") as z:
        z.writestr("a.csv", "1")
        z.writestr("b.csv", "2")
    with pytest.raises(fd.FreeDataError, match="satu CSV"):
        fd.fetch_paxg_archive(2026, 1, lambda url: two.getvalue())
    with pytest.raises(fd.FreeDataError, match="tidak berisi candle"):
        fd.fetch_paxg_archive(2026, 1, lambda url: archive("nothing,here\n"))


def test_a_month_name_that_is_not_a_month_never_becomes_a_path():
    with pytest.raises(fd.FreeDataError):
        fd._paxg_path("../../etc/passwd")
    with pytest.raises(fd.FreeDataError):
        fd.yahoo_path("../x")
    with pytest.raises(fd.FreeDataError):
        fd.proxy_path("../../x")


# ── the monthly sync ───────────────────────────────────────────────────────────
def month_bars(year: int, month: int, n: int = 30) -> list[tuple[float, float, float, float, float, float]]:
    start, _ = fd._month_bounds(year, month)
    return [(start + 300 * i, 100 + i, 101 + i, 99 + i, 100.5 + i, 1.0) for i in range(n)]


def test_a_finished_month_is_fetched_once_and_a_missing_one_is_not_asked_for_every_time(monkeypatch):
    now = dt.datetime(2020, 11, 20, tzinfo=dt.UTC).timestamp()
    asked: list[str] = []

    def getter(url: str) -> bytes | None:
        asked.append(url)
        if "2020-09" in url:
            return None                                              # no archive for September
        if "klines?" in url:
            return b"[]"                                             # the API has nothing for it either
        y, m = int(url.split("5m-")[1][:4]), int(url.split("5m-")[1][5:7])
        start, end = fd._month_bounds(y, m)
        return archive(klines_csv([(end - 300 * (30 - i), 1, 2, 1, 1.5, 1) for i in range(30)], micro=True))

    state: dict = {}
    first = fd.sync_paxg(getter, now, 10**12, state)
    assert first["fetched_months"] == 2 and "2020-09" in state["missing"], first                 # Aug, Oct (Nov is the open month)
    again = fd.sync_paxg(getter, now, 10**12, state)
    archives = [u for u in asked if "zip" in u]
    assert len(archives) == 3, "August, September and October once each: nothing is fetched twice"
    assert again["fetched_months"] == 0 and again["kept_months"] == 4, again                     # nothing new anywhere
    assert [p.stem for p in sorted(fd.paxg_dir().glob("*.csv"))][:2] == ["2020-08", "2020-10"]


def test_the_open_month_is_topped_up_from_the_api_and_the_deadline_stops_the_sync():
    now = dt.datetime(2026, 12, 3, 12, tzinfo=dt.UTC).timestamp()
    start, _ = fd._month_bounds(2026, 12)

    def getter(url: str) -> bytes | None:
        if "zip" in url:
            return None
        ms = int(url.split("startTime=")[1])
        rows = [[int(ms + 300_000 * i), "1", "2", "1", "1.5", "1"] for i in range(3) if ms / 1000 + 300 * i < now]
        return json.dumps(rows).encode()

    state: dict = {"missing": {month_name: now for month_name in
                               [fd.month_name(y, m) for y, m in fd.months_between(fd.PAXG_START, (2026, 11))]}}
    done = fd.sync_paxg(getter, now, 10**12, state)
    assert done["fetched_months"] == 1
    december = fd.read_bars(fd._paxg_path("2026-12"))
    assert december and december[0][0] == start
    late = fd.sync_paxg(getter, now, -1.0, {})
    assert late["errors"] and "batas waktu" in late["errors"][0]


# ── the other sources ──────────────────────────────────────────────────────────
def test_yahoo_days_without_a_close_are_skipped_and_a_bad_answer_is_an_error():
    day = 1_767_225_600
    payload = {"chart": {"result": [{"timestamp": [day + 50_000, day + 86_400 + 50_000, day + 2 * 86_400],
                                     "indicators": {"quote": [{"open": [1.0, None, 3.0], "high": [2.0, None, 4.0],
                                                               "low": [0.5, None, 2.5], "close": [1.5, None, 3.5],
                                                               "volume": [10, None, None]}]}}]}}
    bars = fd.parse_yahoo(json.dumps(payload).encode())
    assert [b[0] for b in bars] == [day, day + 2 * 86_400]
    assert bars[1][5] == 0.0
    with pytest.raises(fd.FreeDataError):
        fd.parse_yahoo(b'{"chart": {"result": null}}')


def yahoo_answer(days: list[int], granularity: str = "1d") -> bytes:
    closes = [100.0 + i for i in range(len(days))]
    return json.dumps({"chart": {"result": [{"meta": {"dataGranularity": granularity}, "timestamp": days,
                                             "indicators": {"quote": [{"open": closes, "high": closes, "low": closes,
                                                                       "close": closes, "volume": [0] * len(days)}]}}]}}).encode()


def test_yahoo_bars_that_are_not_daily_are_refused():
    # Yahoo answers range=max with quarter (or month) bars; stored as days they made "the dollar's 5-day change" +6 %
    with pytest.raises(fd.FreeDataError, match="3mo"):
        fd.parse_yahoo(yahoo_answer([T0, T0 + 91 * 86400], granularity="3mo"))
    assert len(fd.parse_yahoo(yahoo_answer([T0, T0 + 86400]))) == 2


def test_a_yahoo_file_of_quarter_bars_is_fetched_again_day_by_day():
    quarters = [(T0 - 91 * 86400 * k, 90.0, 91.0, 89.0, 90.0, 0.0) for k in range(20, 0, -1)]
    fd.write_bars(fd.yahoo_path("dxy"), quarters)
    days = [T0 + 86400 * i for i in range(30)]
    asked: list[str] = []

    def getter(url: str) -> bytes:
        asked.append(url)
        return yahoo_answer(days)

    fd.sync_yahoo(getter, now=T0 + 30 * 86400, deadline=float("inf"))
    stored = fd.read_bars(fd.yahoo_path("dxy"))
    assert [b[0] for b in stored] == days                    # the quarter rows are gone, not merged with the days
    assert all("range=max" not in u and "period1=" in u and "interval=1d" in u for u in asked)
    first = int(asked[0].split("period1=")[1].split("&")[0])
    assert first <= dt.datetime(2000, 1, 3, tzinfo=dt.UTC).timestamp()


def test_a_daily_yahoo_file_asks_only_for_the_days_since_its_end():
    days = [T0 + 86400 * i for i in range(40)]
    fd.write_bars(fd.yahoo_path("dxy"), [(t, 1.0, 1.0, 1.0, 1.0, 0.0) for t in days])
    asked: list[str] = []

    def getter(url: str) -> bytes:
        asked.append(url)
        return yahoo_answer([days[-1], days[-1] + 86400])

    fd.sync_yahoo(getter, now=days[-1] + 2 * 86400, deadline=float("inf"))
    first = int(asked[0].split("period1=")[1].split("&")[0])
    assert days[-1] - 15 * 86400 <= first < days[-1]          # a short overlap, never the whole history again
    assert len(fd.read_bars(fd.yahoo_path("dxy"))) == 41


def test_a_cot_report_is_used_only_from_the_friday_it_came_out():
    raw = json.dumps([
        {"report_date_as_yyyy_mm_dd": "2026-12-08T00:00:00.000", "open_interest_all": "352525",
         "m_money_positions_long_all": "124338", "m_money_positions_short_all": "25487",
         "prod_merc_positions_long": "12946", "prod_merc_positions_short": "12425"},
        {"report_date_as_yyyy_mm_dd": "2026-12-01T00:00:00.000", "open_interest_all": "0"},
        {"report_date_as_yyyy_mm_dd": "bad"}]).encode()
    rows = fd.parse_cot(raw)
    assert len(rows) == 1
    tuesday = dt.datetime(2026, 12, 8, tzinfo=dt.UTC)
    assert rows[0]["known_at"] - rows[0]["date"] == 3 * 86400 + 21 * 3600
    assert dt.datetime.fromtimestamp(rows[0]["known_at"], dt.UTC).weekday() == 4 and tuesday.weekday() == 1


TREASURY_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">
<entry><content type="application/xml"><m:properties>
<d:NEW_DATE m:type="Edm.DateTime">2026-01-02T00:00:00</d:NEW_DATE><d:TC_5YEAR>1.46</d:TC_5YEAR><d:TC_10YEAR>1.94</d:TC_10YEAR>
</m:properties></content></entry>
<entry><content type="application/xml"><m:properties>
<d:NEW_DATE m:type="Edm.DateTime">2026-01-05T00:00:00</d:NEW_DATE><d:TC_10YEAR>oops</d:TC_10YEAR>
</m:properties></content></entry></feed>"""


def test_treasury_xml_gives_each_day_its_real_yield_and_skips_what_is_not_a_number():
    rows = fd.parse_treasury(TREASURY_XML, "daily_treasury_real_yield_curve")
    first = dt.datetime(2026, 1, 2, tzinfo=dt.UTC).timestamp()
    assert rows[first] == {"real5": 1.46, "real10": 1.94}
    assert list(rows[first + 3 * 86400]) == []
    with pytest.raises(fd.FreeDataError):
        fd.parse_treasury(b"<broken", "daily_treasury_real_yield_curve")


# ── the MT4 clock ──────────────────────────────────────────────────────────────
def test_the_server_clock_follows_new_york_daylight_time_or_athens_depending_on_the_rule():
    def at(y, m, d):
        return dt.datetime(y, m, d, 12, tzinfo=dt.UTC).timestamp()

    assert fd.server_offset(at(2026, 1, 20), "us") == 7200
    assert fd.server_offset(at(2026, 7, 20), "us") == 10800
    assert fd.server_offset(at(2026, 3, 15), "us") == 10800, "New York is on daylight time from 8 March"
    assert fd.server_offset(at(2026, 3, 15), "eu") == 7200, "Athens only from 29 March"
    assert fd.server_offset(at(2026, 7, 20), "utc") == 0
    with pytest.raises(ValueError):
        fd.server_offset(0, "mars")


def walk(n: int, seed: int, start: float = 2000.0) -> np.ndarray:
    return start * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, 0.0004, n)))


def synthetic(days: int = 60, rule: str = "us", noise: float = 0.0001, seed: int = 1, unrelated: bool = False):
    """The same price path as the MT4 chart (on the server clock, Monday to Friday) and as PAXG (UTC, every day)."""
    first = int(dt.datetime(2025, 11, 3, tzinfo=dt.UTC).timestamp())
    grid = [first + 300 * i for i in range(days * 288)]
    path = walk(len(grid), seed)
    other = walk(len(grid), seed + 99) if unrelated else path
    jitter = np.random.default_rng(seed + 1).normal(0, noise, len(grid))
    paxg = [(t, float(p), float(p) * 1.0004, float(p) * 0.9996, float(p) * (1 + j), 1.0) for t, p, j in zip(grid, other, jitter, strict=True)]
    real = []
    for t, p in zip(grid, path, strict=True):
        wd = dt.datetime.fromtimestamp(t, dt.UTC).weekday()
        if wd < 5:
            real.append((t + fd.server_offset(t, rule), float(p) * 1.001, float(p) * 1.0014, float(p) * 0.9996, float(p) * 1.001, 5.0))
    return real, paxg


def test_the_clock_rule_that_follows_the_chart_wins_with_a_sharp_peak():
    real, paxg = synthetic(rule="us")
    found = fd.align(real, paxg)
    assert found["ok"], found
    assert found["corr"] > 0.9 and found["peak_margin"] > 0.5
    assert found["rule"] in ("us", "eu", "fixed2", "fixed3"), "in a stretch with one season these rules coincide"
    assert found["moved"] and all(v < found["corr"] for v in found["moved"].values())


def test_a_price_that_does_not_follow_the_chart_is_refused():
    real, paxg = synthetic(unrelated=True)
    found = fd.align(real, paxg)
    assert not found["ok"] and "tidak cukup mengikuti" in found["reason"]
    assert not fd.align(real[:100], paxg)["ok"]


def test_the_proxy_history_is_older_than_the_chart_inside_its_hours_and_on_its_price_level():
    real, paxg = synthetic(days=80)
    cut = real[len(real) // 2][0]
    chart = [b for b in real if b[0] >= cut]                       # the chart starts later than PAXG does
    report = fd.build_proxy("XAUUSD", real=chart, paxg=paxg)
    assert report["ok"], report
    proxy = fd.load_proxy("XAUUSD")
    assert proxy and proxy[-1][0] < chart[0][0]
    assert report["scale"] == pytest.approx(1.001, abs=0.0005)
    slots = fd.market_slots(chart)
    seen = {(dt.datetime.fromtimestamp(b[0], dt.UTC).weekday(), dt.datetime.fromtimestamp(b[0], dt.UTC).hour * 60
             + dt.datetime.fromtimestamp(b[0], dt.UTC).minute) for b in proxy}
    assert seen <= slots, "the proxy has bars only in the weekly hours the chart has bars"
    assert not any(wd == 6 for wd, _ in seen) and all(m < 120 for wd, m in seen if wd == 5), "no weekend hours"
    bridge = chart[0][4] / proxy[-1][4]
    assert 0.99 < bridge < 1.01, "the proxy ends where the chart begins"
    assert fd.proxy_info("XAUUSD")["ok"]


def test_a_proxy_that_does_not_fit_is_not_kept_and_the_old_file_goes():
    real, paxg = synthetic(days=80)
    fd.build_proxy("XAUUSD", real=real[len(real) // 2:], paxg=paxg)
    assert fd.proxy_path("XAUUSD").exists()
    bad_real, bad_paxg = synthetic(days=80, unrelated=True)
    report = fd.build_proxy("XAUUSD", real=bad_real[len(bad_real) // 2:], paxg=bad_paxg)
    assert not report["ok"] and not fd.proxy_path("XAUUSD").exists()
    assert fd.load_proxy("XAUUSD") == []


# ── the macro columns ──────────────────────────────────────────────────────────
def write_series(days: int = 120):
    start = int(dt.datetime(2026, 1, 1, tzinfo=dt.UTC).timestamp())
    fd.write_bars(fd.yahoo_path("dxy"), [(start + 86400 * i, 100 + i * 0.1, 101 + i * 0.1, 99 + i * 0.1, 100 + i * 0.1, 0.0)
                                         for i in range(days)])
    rates = {float(start + 86400 * i): {"real10": 1.0 + 0.01 * i, "nom10": 4.0 + 0.01 * i} for i in range(days)}
    fd.rates_path().write_text("".join(f"{d:.10g},,{v['real10']:.10g},,{v['nom10']:.10g}\n" for d, v in sorted(rates.items())), encoding="utf-8")
    return start


def test_the_macro_columns_use_only_what_was_public_at_that_moment():
    start = write_series()
    times = np.array([start + 86400 * 50 + 3600.0, start + 86400 * 71 + 3600.0])      # day 71 is the first moment day 70 is public
    now = fd.Macro().columns(times)
    assert now["mc_ry10_d5"][0] == pytest.approx(0.05, abs=1e-6)
    assert now["mc_dxy_r5"][0] > 0
    assert np.isnan(now["mc_vix_z"]).all() and np.isnan(now["mc_cot_net"]).all(), "series that are absent stay unknown"

    rates = fd.read_rates()
    day = float(start + 86400 * 70)
    rates[day]["real10"] = 9.0                                      # a later day changes: earlier columns must not move
    fd.rates_path().write_text("".join(f"{d:.10g},,{v['real10']:.10g},,{v['nom10']:.10g}\n" for d, v in sorted(rates.items())), encoding="utf-8")
    after = fd.Macro().columns(times)
    assert after["mc_ry10_d5"][0] == now["mc_ry10_d5"][0], "a value from the future never reaches an earlier moment"
    assert after["mc_ry10_d5"][1] != now["mc_ry10_d5"][1]


def test_a_series_that_stopped_is_not_read_as_now():
    start = write_series(days=30)
    far = np.array([start + 86400 * 200.0])
    assert np.isnan(fd.Macro().columns(far)["mc_dxy_r5"]).all()


# ── the whole sync ─────────────────────────────────────────────────────────────
def test_times_and_values_survive_a_write_and_read_without_losing_digits():
    t = 1_773_273_600
    fd.write_bars(fd.yahoo_path("dxy"), [(t, 100.12345, 101.5, 99.25, 100.987654, 123456.0)])
    assert fd.read_bars(fd.yahoo_path("dxy")) == [(t, 100.12345, 101.5, 99.25, 100.987654, 123456.0)]
    day = float(t)
    rows = [{"date": day, "known_at": day + fd.COT_KNOWN_AFTER_S, "mm_long": 1_234_567.0, "mm_short": 2.0, "oi": 3_000_001.0,
             "prod_long": 4.0, "prod_short": 5.0}]
    raw = json.dumps([{"report_date_as_yyyy_mm_dd": "2026-03-12T00:00:00.000", "open_interest_all": "3000001",
                       "m_money_positions_long_all": "1234567", "m_money_positions_short_all": "2",
                       "prod_merc_positions_long": "4", "prod_merc_positions_short": "5"}]).encode()
    fd.sync_cot(lambda url: raw)
    fd.sync_cot(lambda url: raw)                                    # a second sync must not duplicate the week
    stored = fd.read_cot()
    assert len(stored) == 1 and stored[0]["date"] == day and stored[0]["mm_long"] == rows[0]["mm_long"]
    assert stored[0]["known_at"] == rows[0]["known_at"]


def test_one_source_failing_does_not_stop_the_others_and_the_state_is_kept():
    now = dt.datetime(2020, 9, 3, tzinfo=dt.UTC).timestamp()

    def getter(url: str) -> bytes | None:
        if "yahoo" in url:
            raise fd.FreeDataError("yahoo: HTTP 429")
        if "cftc" in url:
            return json.dumps([{"report_date_as_yyyy_mm_dd": "2026-12-08T00:00:00.000", "open_interest_all": "10",
                                "m_money_positions_long_all": "5", "m_money_positions_short_all": "1"}]).encode()
        if "treasury" in url:
            return TREASURY_XML
        if "zip" in url:
            return archive(klines_csv([(T0 + 300 * i, 1, 2, 1, 1.5, 1) for i in range(5)], micro=True))
        return b"[]"

    report = fd.sync(getter=getter, now=now, proxy=False, deadline_s=60)
    assert report["yahoo"]["ok"] is False and "429" in report["yahoo"]["errors"][0]
    assert report["cot"]["ok"] and report["rates"]["ok"] and report["paxg"]["fetched_months"] >= 1
    state = fd.status()
    assert state["sources"]["yahoo"]["ok"] is False and state["sources"]["cot"]["ok"] is True
    assert state["data"]["cot"]["rows"] == 1
    with pytest.raises(ValueError):
        fd.sync(["nope"], getter=getter)


def test_the_collector_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("TRADING_FREE_DATA", "off")
    assert fd.start_collector() is False
