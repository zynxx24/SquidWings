"""Free market data without a key or an account, kept on disk for the models.

Every source below answers without a key from this network (checked 2026-12-13). Nothing here goes through a
workaround: a source the network blocks (Dukascopy by DNS, Stooq behind a JavaScript check, FRED timing out) is left out.

* ``paxg``: Binance Vision's PAXG/USDT M5 candles, 2020-08 on. PAXG is a token for one troy ounce of gold and trades
  round the clock, so it follows spot gold closely and is the only free source with years of M5 candles. It is a
  proxy, not XAUUSD: its candles are shifted to the MT4 server clock, cut to the hours the MT4 chart has bars, and
  put on the MT4 price level (``build_proxy``), and only for the time before the first MT4 bar.
* ``yahoo``: daily candles of the dollar index, the 10-year yield, the VIX, gold and silver futures, oil and the S&P 500.
* ``cot``: CFTC Commitments of Traders for gold futures, weekly. A report is used only from the Friday it came out.
* ``rates``: the US Treasury's daily real-yield and nominal curves. The 10-year real yield is the slowest and
  strongest driver of gold.

Files live in ``addons/trading/data/free/`` (``TRADING_FREE_DIR`` moves them). A fetch only ever goes to the hosts in
``HOSTS`` over https, without redirects, with a timeout and a size cap; a month or a symbol that does not match its
pattern is never turned into a path.

    .venv/bin/python -m addons.trading.quant.freedata sync       # fetch what is missing (a first run takes about two minutes)
    .venv/bin/python -m addons.trading.quant.freedata status     # what is on disk and how old it is
    .venv/bin/python -m addons.trading.quant.freedata proxy      # shift PAXG to the MT4 clock and write the proxy history
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import functools
import io
import json
import math
import os
import re
import threading
import time
import zipfile
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse
from zoneinfo import ZoneInfo

import numpy as np
from defusedxml import ElementTree

from addons.trading.quant import m5store

Bar = tuple[int, float, float, float, float, float]      # t (UTC seconds), open, high, low, close, volume
Getter = Callable[[str], bytes | None]

ROOT = Path(os.getenv("TRADING_FREE_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "free")
HOSTS = frozenset({"data.binance.vision", "data-api.binance.vision", "query1.finance.yahoo.com",
                   "publicreporting.cftc.gov", "home.treasury.gov"})
USER_AGENT = "Mozilla/5.0 (compatible; trading-panel/1.0)"
TIMEOUT_S = 25.0
MAX_BYTES = 60_000_000          # a response above this is refused
MAX_UNZIPPED = 80_000_000       # so is an archive that unpacks to more than this
RETRIES = 2
M5 = 300

PAXG_START = (2020, 8)         # the first month Binance Vision has PAXGUSDT 5m
PAXG_ARCHIVE = "https://data.binance.vision/data/spot/monthly/klines/PAXGUSDT/5m/PAXGUSDT-5m-{y:04d}-{m:02d}.zip"
PAXG_RECENT = "https://data-api.binance.vision/api/v3/klines?symbol=PAXGUSDT&interval=5m&limit=1000&startTime={ms}"
ARCHIVE_LAG_S = 5 * 86400       # a finished month may take days to reach the archive: its newest days come from the API
RETRY_MISSING_S = 7 * 86400     # a month with no archive is asked for again after this

# Dates, never range=max: for that range Yahoo sends quarter (VIX: month) bars whatever the interval says.
YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&period1={start}&period2={end}"
             "&includePrePost=false")
YAHOO_FIRST_DAY = 946_684_800   # 2000-01-01: the whole history a series starts with
YAHOO_OVERLAP_S = 10 * 86400    # a sync asks again for the days before the last one it has (late corrections)
YAHOO_DAILY_GAP_S = 4 * 86400   # a file whose rows lie further apart than this (median) does not hold daily bars
YAHOO_SERIES = {"dxy": "DX-Y.NYB", "us10y": "^TNX", "vix": "^VIX", "gold_fut": "GC=F", "silver": "SI=F", "oil": "CL=F",
                "spx": "^GSPC"}
COT_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
COT_GOLD = "088691"             # CFTC contract market code: gold, COMEX
COT_KNOWN_AFTER_S = 3 * 86400 + 21 * 3600     # the Tuesday report is public on Friday at 15:30 New York time
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
                "?data={kind}&field_tdr_date_value={year}")
TREASURY_FIRST_YEAR = 2018
YAHOO_LAG_S = 2 * 86400         # a daily bar is stamped at the open of its session, which may be the evening before: usable two days on
RATES_LAG_S = 86400             # a Treasury rate is published after the close of its day
SOURCES = ("paxg", "yahoo", "cot", "rates")
MIN_CORR = 0.30                 # the PAXG candles must follow the MT4 chart at least this closely to be used
MIN_MARGIN = 0.05               # ... and beat the same clock moved by an hour or two by this much
MAX_SCALE_GAP = 0.05            # the price level of PAXG and the MT4 chart may differ by this much at most
CLOCK_RULES = ("us", "eu", "fixed2", "fixed3", "utc")

_lock = threading.Lock()
_MONTH = re.compile(r"^\d{4}-\d{2}$")
_NAME = re.compile(r"^[a-z0-9_]{1,24}$")
_NY, _ATHENS = ZoneInfo("America/New_York"), ZoneInfo("Europe/Athens")


class FreeDataError(RuntimeError):
    """A source could not be read; the message says which and why."""


# ── fetching ──────────────────────────────────────────────────────────────────
def http_get(url: str, *, timeout: float = TIMEOUT_S, max_bytes: int = MAX_BYTES) -> bytes | None:
    """The body of an https URL on an allowed host, None when the server says 404, FreeDataError otherwise.

    No redirect is followed (the endpoints are known), the body is cut off at ``max_bytes``, and a timeout or a 5xx or
    429 answer is tried again after a short wait."""
    import httpx

    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS:
        raise FreeDataError(f"alamat di luar daftar sumber gratis: {parts.hostname}")
    last = "tidak ada jawaban"
    for attempt in range(RETRIES + 1):
        if attempt:
            time.sleep(0.6 * attempt)
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client, \
                    client.stream("GET", url) as response:
                if response.status_code == 404:
                    return None
                if response.status_code in (429, 500, 502, 503, 504):
                    last = f"HTTP {response.status_code}"
                    continue
                if response.status_code != 200:
                    raise FreeDataError(f"{parts.hostname}: HTTP {response.status_code}")
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise FreeDataError(f"{parts.hostname}: jawaban lebih dari {max_bytes // 1_000_000} MB")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError as exc:
            last = f"{type(exc).__name__}"
    raise FreeDataError(f"{parts.hostname}: {last}")


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _stamp(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%d %H:%M")


# ── PAXG, M5 ──────────────────────────────────────────────────────────────────
def epoch_seconds(raw: float) -> float:
    """A Binance time as seconds: seconds, milliseconds, or the microseconds its spot archives use from 2025 on."""
    value = float(raw)
    if value > 1e14:
        return value / 1e6
    if value > 1e11:
        return value / 1e3
    return value


def parse_klines(rows: Iterable[Sequence[Any]]) -> list[Bar]:
    """Candles from Binance kline rows (open time, o, h, l, c, volume, ...), oldest first, one per time, bad rows dropped."""
    found: dict[int, Bar] = {}
    for row in rows:
        try:
            t = int(epoch_seconds(row[0]))
            o, h, low, c, v = (float(x) for x in row[1:6])
        except (TypeError, ValueError, IndexError):
            continue
        if t > 0 and min(o, h, low, c) > 0 and h >= low and all(math.isfinite(x) for x in (o, h, low, c, v)):
            found[t - t % M5] = (t - t % M5, o, h, low, c, max(0.0, v))
    return [found[t] for t in sorted(found)]


def parse_klines_csv(text: str) -> list[Bar]:
    return parse_klines(line.split(",") for line in text.splitlines() if line and line[0].isdigit())


def month_name(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _month_bounds(year: int, month: int) -> tuple[float, float]:
    start = dt.datetime(year, month, 1, tzinfo=dt.UTC)
    end = dt.datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=dt.UTC)
    return start.timestamp(), end.timestamp()


def paxg_dir() -> Path:
    return ROOT / "paxg"


def _paxg_path(name: str) -> Path:
    if not _MONTH.match(name):
        raise FreeDataError(f"bulan tidak valid: {name}")
    return paxg_dir() / f"{name}.csv"


def read_bars(path: Path) -> list[Bar]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return parse_klines(line.split(",") for line in text.splitlines())


def write_bars(path: Path, bars: Iterable[Bar]) -> None:
    _atomic(path, "".join(f"{t},{o:.10g},{h:.10g},{low:.10g},{c:.10g},{v:.10g}\n" for t, o, h, low, c, v in bars))


def fetch_paxg_archive(year: int, month: int, getter: Getter) -> list[Bar] | None:
    """One finished month from the archive; None when there is none (404)."""
    raw = getter(PAXG_ARCHIVE.format(y=year, m=month))
    if raw is None:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [i for i in archive.infolist() if i.filename.lower().endswith(".csv")]
            if len(names) != 1 or names[0].file_size > MAX_UNZIPPED:
                raise FreeDataError(f"arsip {month_name(year, month)} tidak berisi satu CSV yang wajar")
            with archive.open(names[0]) as member:
                text = member.read(MAX_UNZIPPED + 1).decode("utf-8", "replace")
    except zipfile.BadZipFile as exc:
        raise FreeDataError(f"arsip {month_name(year, month)} rusak") from exc
    bars = parse_klines_csv(text)
    if not bars:
        raise FreeDataError(f"arsip {month_name(year, month)} tidak berisi candle")
    return bars


def fetch_paxg_recent(since: float, getter: Getter, now: float, until: float = float("inf"), limit_pages: int = 40) -> list[Bar]:
    """Candles from the API from ``since`` up to ``until``, 1000 a page."""
    found: list[Bar] = []
    cursor = int(since) * 1000
    for _ in range(limit_pages):
        raw = getter(PAXG_RECENT.format(ms=cursor))
        if raw is None:
            break
        try:
            rows = json.loads(raw)
        except ValueError as exc:
            raise FreeDataError("jawaban Binance bukan JSON") from exc
        page = parse_klines(rows) if isinstance(rows, list) else []
        if not page or page[0][0] >= until:
            break
        found.extend(b for b in page if b[0] < until)
        cursor = (page[-1][0] + M5) * 1000
        if len(rows) < 1000 or page[-1][0] >= now - M5 or page[-1][0] >= until:
            break
    return found


def months_between(first: tuple[int, int], last: tuple[int, int]) -> list[tuple[int, int]]:
    out, (y, m) = [], first
    while (y, m) <= last:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def sync_paxg(getter: Getter, now: float, deadline: float, state: dict[str, Any]) -> dict[str, Any]:
    """Every month from 2020-08 to now on disk. A finished month is fetched once; the open month is topped up."""
    today = dt.datetime.fromtimestamp(now, dt.UTC)
    missing: dict[str, float] = {k: float(v) for k, v in (state.get("missing") or {}).items()}
    fetched, errors, skipped = 0, [], 0
    for year, month in months_between(PAXG_START, (today.year, today.month)):
        if time.monotonic() > deadline:
            errors.append("batas waktu sinkron habis; sisanya di sinkron berikutnya")
            break
        name = month_name(year, month)
        path = _paxg_path(name)
        start, end = _month_bounds(year, month)
        finished = end <= now
        have = read_bars(path)
        if finished and have and have[-1][0] >= end - ARCHIVE_LAG_S - M5:
            skipped += 1
            continue
        if finished and now - missing.get(name, 0.0) < RETRY_MISSING_S:
            skipped += 1
            continue
        try:
            bars = fetch_paxg_archive(year, month, getter) if finished else None
            if bars is None:                       # the open month, or one the archive does not have (yet): the API
                since = have[-1][0] + M5 if have else start
                recent = fetch_paxg_recent(since, getter, now, until=end) if since < end else []
                merged = {b[0]: b for b in [*have, *recent] if start <= b[0] < end}
                if len(merged) == len(have):       # nothing new: leave the file alone
                    if finished and not have:
                        missing[name] = now
                    skipped += 1
                    continue
                bars = [merged[t] for t in sorted(merged)]
            write_bars(path, bars)
            missing.pop(name, None)
            fetched += 1
        except FreeDataError as exc:
            errors.append(f"{name}: {exc}")
    state["missing"] = missing
    return {"fetched_months": fetched, "kept_months": skipped, "errors": errors[:8]}


def load_paxg(since: float = 0.0) -> list[Bar]:
    """Every PAXG candle on disk (UTC), oldest first."""
    out: list[Bar] = []
    for path in sorted(paxg_dir().glob("*.csv")) if paxg_dir().is_dir() else []:
        if _MONTH.match(path.stem):
            out.extend(b for b in read_bars(path) if b[0] >= since)
    return out


# ── Yahoo, daily ──────────────────────────────────────────────────────────────
def parse_yahoo(raw: bytes) -> list[Bar]:
    """Daily candles from a Yahoo chart answer; days without a close are skipped. Bars of another size are refused."""
    try:
        result = json.loads(raw)["chart"]["result"][0]
        times = result["timestamp"]
        quote_ = result["indicators"]["quote"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise FreeDataError("jawaban Yahoo tidak bisa dibaca") from exc
    granularity = (result.get("meta") or {}).get("dataGranularity", "1d")
    if granularity != "1d":
        raise FreeDataError(f"Yahoo mengirim batang {granularity}, bukan harian")
    found: dict[int, Bar] = {}
    for k, t in enumerate(times):
        try:
            c = quote_["close"][k]
            if c is None:
                continue
            o, h, low, v = (quote_[name][k] for name in ("open", "high", "low", "volume"))
            o, h, low = (c if x is None else x for x in (o, h, low))
            day = int(t) - int(t) % 86400
            found[day] = (day, float(o), float(h), float(low), float(c), float(v or 0.0))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return [found[t] for t in sorted(found)]


def yahoo_path(name: str) -> Path:
    if not _NAME.match(name):
        raise FreeDataError(f"nama seri tidak valid: {name}")
    return ROOT / "yahoo" / f"{name}-1d.csv"


def daily_rows(bars: Sequence[Bar]) -> bool:
    """Whether stored rows are daily bars. Files written before the dates fix hold quarter or month bars."""
    if len(bars) < 3:
        return True
    return float(np.median(np.diff([b[0] for b in bars]))) <= YAHOO_DAILY_GAP_S


def sync_yahoo(getter: Getter, now: float, deadline: float) -> dict[str, Any]:
    fetched, errors = [], []
    for name, symbol in YAHOO_SERIES.items():
        if time.monotonic() > deadline:
            errors.append("batas waktu sinkron habis")
            break
        path = yahoo_path(name)
        have = read_bars(path)
        if not daily_rows(have):
            have = []                   # coarse rows would be read as days: the series starts over, day by day
        start = int(have[-1][0] - YAHOO_OVERLAP_S) if have else YAHOO_FIRST_DAY
        try:
            raw = getter(YAHOO_URL.format(symbol=quote(symbol, safe=""), start=start, end=int(now) + 86400))
            if raw is None:
                errors.append(f"{name}: tidak ditemukan")
                continue
            merged = {b[0]: b for b in [*have, *parse_yahoo(raw)]}
            write_bars(path, (merged[t] for t in sorted(merged)))
            fetched.append(name)
        except FreeDataError as exc:
            errors.append(f"{name}: {exc}")
    return {"series": fetched, "errors": errors[:8]}


# ── CFTC Commitments of Traders, weekly ───────────────────────────────────────
def parse_cot(raw: bytes) -> list[dict[str, float]]:
    """Gold positioning rows: when the report became public, managed-money longs and shorts, open interest."""
    try:
        rows = json.loads(raw)
    except ValueError as exc:
        raise FreeDataError("jawaban CFTC bukan JSON") from exc
    out: dict[float, dict[str, float]] = {}
    for row in rows if isinstance(rows, list) else []:
        try:
            day = dt.datetime.strptime(str(row["report_date_as_yyyy_mm_dd"])[:10], "%Y-%m-%d").replace(tzinfo=dt.UTC)
            item = {"date": day.timestamp(), "known_at": day.timestamp() + COT_KNOWN_AFTER_S,
                    "mm_long": float(row["m_money_positions_long_all"]), "mm_short": float(row["m_money_positions_short_all"]),
                    "oi": float(row["open_interest_all"]),
                    "prod_long": float(row.get("prod_merc_positions_long", 0)), "prod_short": float(row.get("prod_merc_positions_short", 0))}
        except (KeyError, ValueError, TypeError):
            continue
        if item["oi"] > 0:
            out[item["date"]] = item
    return [out[k] for k in sorted(out)]


COT_FIELDS = ("date", "known_at", "mm_long", "mm_short", "oi", "prod_long", "prod_short")


def cot_path() -> Path:
    return ROOT / "cot-gold.csv"


def read_cot() -> list[dict[str, float]]:
    try:
        lines = cot_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        with contextlib.suppress(ValueError):
            out.append(dict(zip(COT_FIELDS, (float(x) for x in line.split(",")), strict=True)))
    return out


def sync_cot(getter: Getter) -> dict[str, Any]:
    query = urlencode({"$select": "report_date_as_yyyy_mm_dd,open_interest_all,m_money_positions_long_all,"
                                  "m_money_positions_short_all,prod_merc_positions_long,prod_merc_positions_short",
                       "$where": f"cftc_contract_market_code='{COT_GOLD}'", "$order": "report_date_as_yyyy_mm_dd DESC",
                       "$limit": "700"}, quote_via=quote)
    raw = getter(f"{COT_URL}?{query}")
    if raw is None:
        raise FreeDataError("CFTC: tidak ditemukan")
    rows = parse_cot(raw)
    if not rows:
        raise FreeDataError("CFTC: tidak ada baris emas")
    merged = {r["date"]: r for r in [*read_cot(), *rows]}
    _atomic(cot_path(), "".join(",".join(f"{merged[d][k]:.10g}" for k in COT_FIELDS) + "\n" for d in sorted(merged)))
    return {"rows": len(merged)}


# ── US Treasury yields, daily ─────────────────────────────────────────────────
TREASURY_TAGS = {"daily_treasury_real_yield_curve": {"TC_10YEAR": "real10", "TC_5YEAR": "real5"},
                 "daily_treasury_yield_curve": {"BC_10YEAR": "nom10", "BC_2YEAR": "nom2"}}
RATE_FIELDS = ("real5", "real10", "nom2", "nom10")


def parse_treasury(raw: bytes, kind: str) -> dict[float, dict[str, float]]:
    """{day: {field: percent}} from one Treasury XML year."""
    wanted = TREASURY_TAGS[kind]
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise FreeDataError("jawaban Treasury bukan XML") from exc
    out: dict[float, dict[str, float]] = {}
    for properties in root.iter():
        if properties.tag.rpartition("}")[2] != "properties":
            continue
        values = {child.tag.rpartition("}")[2]: (child.text or "").strip() for child in properties}
        try:
            day = dt.datetime.strptime(values["NEW_DATE"][:10], "%Y-%m-%d").replace(tzinfo=dt.UTC).timestamp()
        except (KeyError, ValueError):
            continue
        row = out.setdefault(day, {})
        for tag, name in wanted.items():
            with contextlib.suppress(KeyError, ValueError):
                row[name] = float(values[tag])
    return out


def rates_path() -> Path:
    return ROOT / "rates.csv"


def read_rates() -> dict[float, dict[str, float]]:
    try:
        lines = rates_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    out: dict[float, dict[str, float]] = {}
    for line in lines:
        parts = line.split(",")
        if len(parts) == 1 + len(RATE_FIELDS):
            with contextlib.suppress(ValueError):
                out[float(parts[0])] = {k: float(v) for k, v in zip(RATE_FIELDS, parts[1:], strict=True) if v != ""}
    return out


def sync_rates(getter: Getter, now: float, deadline: float) -> dict[str, Any]:
    have = read_rates()
    this_year = dt.datetime.fromtimestamp(now, dt.UTC).year
    first = TREASURY_FIRST_YEAR if len(have) < 200 else this_year - 1
    errors = []
    for year in range(first, this_year + 1):
        for kind in TREASURY_TAGS:
            if time.monotonic() > deadline:
                errors.append("batas waktu sinkron habis")
                break
            try:
                raw = getter(TREASURY_URL.format(kind=kind, year=year))
                if raw is None:
                    continue
                for day, fields in parse_treasury(raw, kind).items():
                    have.setdefault(day, {}).update(fields)
            except FreeDataError as exc:
                errors.append(f"{kind} {year}: {exc}")
    if not have:
        raise FreeDataError("Treasury: tidak ada data" + (f" ({errors[0]})" if errors else ""))
    _atomic(rates_path(), "".join(f"{d:.10g}," + ",".join(f"{have[d][k]:.10g}" if k in have[d] else "" for k in RATE_FIELDS) + "\n"
                                  for d in sorted(have)))
    return {"days": len(have), "errors": errors[:8]}


# ── the proxy history: PAXG on the MT4 clock ──────────────────────────────────
@functools.lru_cache(maxsize=200_000)
def _offset_for_hour(hour: int, rule: str) -> int:
    d = dt.datetime.fromtimestamp(hour * 3600, dt.UTC)
    if rule == "us":                 # the clock most brokers call server time: UTC+2, UTC+3 while New York is on daylight time
        return 7200 + (3600 if d.astimezone(_NY).dst() else 0)
    if rule == "eu":
        offset = d.astimezone(_ATHENS).utcoffset()
        return int(offset.total_seconds()) if offset is not None else 7200
    return {"fixed2": 7200, "fixed3": 10800, "utc": 0}[rule]


def server_offset(ts: float, rule: str) -> int:
    """Seconds the MT4 server clock is ahead of UTC at ``ts`` under ``rule``."""
    if rule not in CLOCK_RULES:
        raise ValueError(f"aturan jam: {', '.join(CLOCK_RULES)}")
    return _offset_for_hour(int(ts // 3600), rule)


def to_server_time(bars: Sequence[Bar], rule: str) -> list[Bar]:
    return [(b[0] + server_offset(b[0], rule), *b[1:]) for b in bars]


def _returns(bars: Sequence[Bar]) -> dict[int, float]:
    out: dict[int, float] = {}
    for prev, cur in zip(bars, bars[1:], strict=False):
        if cur[0] - prev[0] == M5 and prev[4] > 0 and cur[4] > 0:
            out[cur[0]] = math.log(cur[4] / prev[4])
    return out


def _clock_corr(real_ret: dict[int, float], paxg: Sequence[Bar], rule: str, extra: int, low: float, high: float) -> tuple[float, int]:
    """Correlation of PAXG's M5 returns, moved to the MT4 clock by ``rule`` and then ``extra`` seconds, with the chart's."""
    window = [p for p in paxg if low - 6 * 3600 <= p[0] <= high + 6 * 3600]
    shifted = [(b[0] + extra, *b[1:]) for b in to_server_time(window, rule)]
    proxy_ret = _returns([b for b in shifted if low <= b[0] <= high])
    common = sorted(real_ret.keys() & proxy_ret.keys())
    if len(common) < 1000:
        return 0.0, len(common)
    a = np.array([real_ret[t] for t in common])
    b = np.array([proxy_ret[t] for t in common])
    return (float(np.corrcoef(a, b)[0, 1]) if a.std() > 0 and b.std() > 0 else 0.0), len(common)


def align(real: Sequence[Bar], paxg: Sequence[Bar]) -> dict[str, Any]:
    """Which server clock rule makes PAXG's M5 returns follow the MT4 chart's, and how sharp that fit is.

    The rules differ on only a few weeks a year, so two of them may fit almost equally; that is harmless. What matters
    is that the best fit stands out from the same rule moved by one or two hours (``peak_margin``)."""
    if len(real) < 2000 or not paxg:
        return {"ok": False, "reason": "terlalu sedikit bar untuk menyejajarkan jam PAXG dengan grafik MT4"}
    low, high = real[0][0] - 86400, real[-1][0] + 86400
    real_ret = _returns(real)
    scores: dict[str, float] = {}
    common_n = 0
    for rule in CLOCK_RULES:
        scores[rule], common_n = _clock_corr(real_ret, paxg, rule, 0, low, high)
    best = max(CLOCK_RULES, key=lambda r: (round(scores[r], 4), -CLOCK_RULES.index(r)))
    moved = {f"{best}{shift // 3600:+d}h": _clock_corr(real_ret, paxg, best, shift, low, high)[0]
             for shift in (-7200, -3600, 3600, 7200)}
    margin = scores[best] - max(moved.values())
    ok = scores[best] >= MIN_CORR and margin >= MIN_MARGIN
    reason = "" if ok else (f"PAXG tidak cukup mengikuti grafik MT4 (korelasi return M5 {scores[best]:.2f}, perlu {MIN_CORR:.2f}; "
                            f"puncak lebih tinggi {margin:.2f} dari jam yang digeser, perlu {MIN_MARGIN:.2f})")
    return {"ok": ok, "rule": best, "corr": round(scores[best], 4), "peak_margin": round(margin, 4),
            "scores": {r: round(c, 4) for r, c in scores.items()}, "moved": {k: round(v, 4) for k, v in moved.items()},
            "common_returns": common_n, "reason": reason}


def market_slots(real: Sequence[Bar], share: float = 0.3) -> set[tuple[int, int]]:
    """(weekday, minute of the day) slots, on the MT4 clock, that have a bar in at least ``share`` of the weeks."""
    weeks = {int(b[0] // (7 * 86400)) for b in real} or {0}
    seen: dict[tuple[int, int], set[int]] = {}
    for t, *_ in real:
        d = dt.datetime.fromtimestamp(t, dt.UTC)
        seen.setdefault((d.weekday(), d.hour * 60 + d.minute), set()).add(int(t // (7 * 86400)))
    return {slot for slot, wk in seen.items() if len(wk) >= share * len(weeks)}


def overlap_scale(real: Sequence[Bar], shifted: Sequence[Bar]) -> float:
    """The median of MT4 close over PAXG close on the bars both have: the price level to bring PAXG to."""
    closes = {b[0]: b[4] for b in shifted}
    ratios = [r[4] / closes[r[0]] for r in real if r[0] in closes and closes[r[0]] > 0]
    return float(np.median(ratios)) if len(ratios) >= 500 else float("nan")


def proxy_path(instrument: str) -> Path:
    if not _NAME.match(instrument.lower()):
        raise FreeDataError(f"nama instrumen tidak valid: {instrument}")
    return ROOT / "proxy" / f"{instrument.upper()}.csv"


def build_proxy(instrument: str = "XAUUSD", *, real: Sequence[Bar] | None = None, paxg: Sequence[Bar] | None = None) -> dict[str, Any]:
    """Write PAXG as extra M5 history older than the instrument's first MT4 bar: on the MT4 clock, in the hours the MT4
    chart has bars, at the MT4 price level. Refuses (and removes an old file) when PAXG does not follow the chart."""
    instrument = m5store.instrument(instrument)
    real = real if real is not None else [(int(t), o, h, low, c, v) for t, o, h, low, c, v in m5store.load(instrument)]
    paxg = paxg if paxg is not None else load_paxg()
    path = proxy_path(instrument)
    report: dict[str, Any] = {"instrument": instrument, "path": str(path)}
    found = align(real, paxg)
    report["alignment"] = found
    if not found["ok"]:
        path.unlink(missing_ok=True)
        return {**report, "ok": False, "reason": found["reason"], "bars": 0}
    shifted = to_server_time(paxg, found["rule"])
    scale = overlap_scale(real, shifted)
    if not math.isfinite(scale) or abs(scale - 1) > MAX_SCALE_GAP:
        path.unlink(missing_ok=True)
        return {**report, "ok": False, "bars": 0, "scale": None,
                "reason": f"harga PAXG dan grafik MT4 berbeda lebih dari {MAX_SCALE_GAP:.0%} (rasio {scale:.3f})"}
    slots = market_slots(real)
    first_real = real[0][0]
    keep = []
    for t, o, h, low, c, v in shifted:
        if t >= first_real:
            continue
        d = dt.datetime.fromtimestamp(t, dt.UTC)
        if (d.weekday(), d.hour * 60 + d.minute) in slots:
            keep.append((t, o * scale, h * scale, low * scale, c * scale, v))
    if not keep:
        path.unlink(missing_ok=True)
        return {**report, "ok": False, "bars": 0, "reason": "tidak ada candle PAXG yang lebih tua dari grafik MT4"}
    write_bars(path, keep)
    out = {**report, "ok": True, "bars": len(keep), "scale": round(scale, 5), "first": _stamp(keep[0][0]), "last": _stamp(keep[-1][0]),
           "years": round((keep[-1][0] - keep[0][0]) / (365.25 * 86400), 2), "slots": len(slots), "built_at": time.time()}
    _atomic(ROOT / "proxy" / f"{instrument}.json", json.dumps(out, indent=1))
    return out


def load_proxy(instrument: str = "XAUUSD") -> list[Bar]:
    """The proxy history of an instrument (MT4 clock, MT4 price level), oldest first; empty when there is none."""
    return read_bars(proxy_path(m5store.instrument(instrument)))


def proxy_info(instrument: str = "XAUUSD") -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        return dict(json.loads((ROOT / "proxy" / f"{m5store.instrument(instrument)}.json").read_text(encoding="utf-8")))
    return {"ok": False, "bars": 0, "reason": "belum dibangun"}


# ── macro features for the models ─────────────────────────────────────────────
class Macro:
    """The daily series on disk as causal columns: what was known at each moment, never the day that is still open."""

    NAMES = ("mc_ry10_d5", "mc_ry10_d20", "mc_be10_d5", "mc_dxy_r5", "mc_dxy_r20", "mc_vix_z", "mc_spx_r5", "mc_cot_net",
             "mc_cot_d4")

    def __init__(self) -> None:
        self.series: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        rates = read_rates()
        days = np.array(sorted(rates))
        for field in ("real10", "nom10"):
            keep = [d for d in days if field in rates[d]]
            if keep:
                self.series[field] = (np.array(keep) + RATES_LAG_S, np.array([rates[d][field] for d in keep]))
        for name in ("dxy", "vix", "spx"):
            bars = read_bars(yahoo_path(name))
            if bars:
                self.series[name] = (np.array([b[0] for b in bars], dtype=float) + YAHOO_LAG_S, np.array([b[4] for b in bars]))
        if "real10" in self.series and "nom10" in self.series:
            common, ia, ib = np.intersect1d(self.series["real10"][0], self.series["nom10"][0], return_indices=True)
            if len(common) > 5:
                self.series["be10"] = (common, self.series["nom10"][1][ib] - self.series["real10"][1][ia])
        cot = read_cot()
        if cot:
            net = np.array([(r["mm_long"] - r["mm_short"]) / r["oi"] for r in cot])
            self.series["cot"] = (np.array([r["known_at"] for r in cot]), net)

    @property
    def ready(self) -> bool:
        return bool(self.series)

    @staticmethod
    def _change(values: np.ndarray, k: int, ratio: bool) -> np.ndarray:
        out = np.full(len(values), np.nan)
        if len(values) > k:
            out[k:] = np.log(values[k:] / values[:-k]) * 100 if ratio else values[k:] - values[:-k]
        return out

    def _at(self, name: str, column: np.ndarray, t: np.ndarray) -> np.ndarray:
        usable = self.series[name][0]
        idx = np.searchsorted(usable, t, side="right") - 1
        out = np.where(idx >= 0, column[np.clip(idx, 0, len(column) - 1)], np.nan)
        stale = (t - usable[np.clip(idx, 0, len(usable) - 1)]) > 10 * 86400       # a series that stopped is not "now"
        return np.where(stale, np.nan, out)

    def columns(self, t: np.ndarray) -> dict[str, np.ndarray]:
        """The macro columns at each time in ``t`` (UTC seconds); NaN where the series has nothing recent yet."""
        t = np.asarray(t, dtype=float)
        out = {name: np.full(len(t), np.nan) for name in self.NAMES}
        s = self.series
        if "real10" in s:
            out["mc_ry10_d5"] = self._at("real10", self._change(s["real10"][1], 5, False), t)
            out["mc_ry10_d20"] = self._at("real10", self._change(s["real10"][1], 20, False), t)
        if "be10" in s:
            out["mc_be10_d5"] = self._at("be10", self._change(s["be10"][1], 5, False), t)
        if "dxy" in s:
            out["mc_dxy_r5"] = self._at("dxy", self._change(s["dxy"][1], 5, True), t)
            out["mc_dxy_r20"] = self._at("dxy", self._change(s["dxy"][1], 20, True), t)
        if "vix" in s:
            v = s["vix"][1]
            z = np.full(len(v), np.nan)
            for i in range(60, len(v)):
                w = v[max(0, i - 250):i]
                z[i] = (v[i] - w.mean()) / w.std() if w.std() > 0 else 0.0
            out["mc_vix_z"] = self._at("vix", z, t)
        if "spx" in s:
            out["mc_spx_r5"] = self._at("spx", self._change(s["spx"][1], 5, True), t)
        if "cot" in s:
            net = s["cot"][1]
            rank = np.full(len(net), np.nan)
            for i in range(20, len(net)):
                w = net[max(0, i - 156):i + 1]
                rank[i] = (w < net[i]).mean() * 2 - 1
            out["mc_cot_net"] = self._at("cot", rank, t)
            out["mc_cot_d4"] = self._at("cot", self._change(net, 4, False) * 10, t)
        for name, col in out.items():
            out[name] = np.clip(col, -6, 6)
        return out


_macro_cache: dict[str, Any] = {"stamp": None, "macro": None}


def macro() -> Macro:
    """The macro series, read again only when a file changed."""
    paths = [rates_path(), cot_path(), *(yahoo_path(n) for n in ("dxy", "vix", "spx"))]
    stamp = tuple((p.stat().st_mtime_ns if p.exists() else 0) for p in paths)
    with _lock:
        if _macro_cache["stamp"] != stamp or _macro_cache["macro"] is None:
            _macro_cache["macro"], _macro_cache["stamp"] = Macro(), stamp
        found: Macro = _macro_cache["macro"]
        return found


def clock_rule(instrument: str = "XAUUSD") -> str:
    """The server clock rule found when the proxy was built; a fixed UTC+2 until one was found."""
    rule = (proxy_info(instrument).get("alignment") or {}).get("rule")
    return rule if rule in CLOCK_RULES else "fixed2"


def server_to_utc(times: np.ndarray, rule: str) -> np.ndarray:
    """UTC seconds for MT4 server-clock seconds under ``rule`` (two passes settle a DST edge)."""
    t = np.asarray(times, dtype=float)
    guess = t - np.array([server_offset(x, rule) for x in t])
    return np.asarray(t - np.array([server_offset(x, rule) for x in guess]), dtype=float)


def uses_macro(symbol: str) -> bool:
    """Gold and silver follow real yields, the dollar and positioning; other symbols do not get these columns."""
    if os.getenv("TRADING_MACRO", "on").strip().lower() in ("off", "0", "false", "no"):
        return False
    return m5store.instrument(symbol).startswith(("XAU", "XAG"))


def macro_columns(server_times: np.ndarray, instrument: str = "XAUUSD") -> dict[str, np.ndarray]:
    """The ``mc_`` columns at MT4 server-clock moments; empty when no macro series is on disk."""
    found = macro()
    if not found.ready:
        return {}
    return found.columns(server_to_utc(server_times, clock_rule(instrument)))


# ── the whole sync ────────────────────────────────────────────────────────────
def _state_path() -> Path:
    return ROOT / "status.json"


def read_state() -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def sync(only: Iterable[str] | None = None, *, getter: Getter | None = None, deadline_s: float = 600.0,
         now: float | None = None, proxy: bool = True, instrument: str = "XAUUSD") -> dict[str, Any]:
    """Fetch what is missing from each source, then rebuild the proxy history. One failing source never stops the others."""
    wanted = tuple(only) if only else SOURCES
    unknown = [s for s in wanted if s not in SOURCES]
    if unknown:
        raise ValueError(f"sumber tidak dikenal: {', '.join(unknown)}")
    get = getter or http_get
    at = time.time() if now is None else now
    deadline = time.monotonic() + deadline_s
    with _lock:
        state = read_state()
        report: dict[str, Any] = {}
        for name in wanted:
            started = time.time()
            try:
                if name == "paxg":
                    report[name] = sync_paxg(get, at, deadline, state.setdefault("paxg", {}))
                elif name == "yahoo":
                    report[name] = sync_yahoo(get, at, deadline)
                elif name == "cot":
                    report[name] = sync_cot(get)
                else:
                    report[name] = sync_rates(get, at, deadline)
                report[name]["ok"] = not report[name].get("errors")
            except FreeDataError as exc:
                report[name] = {"ok": False, "errors": [str(exc)]}
            report[name]["seconds"] = round(time.time() - started, 1)
            state.setdefault("sources", {})[name] = {"at": at, "ok": report[name]["ok"], "errors": report[name].get("errors", [])}
    if proxy and "paxg" in wanted:
        try:
            report["proxy"] = build_proxy(instrument)
        except (FreeDataError, OSError, ValueError) as exc:
            report["proxy"] = {"ok": False, "reason": str(exc)}
    with _lock:
        state["last_sync"] = at
        state["summary"] = describe()
        _atomic(_state_path(), json.dumps(state, indent=1))
    return report


def _span(bars: Sequence[Bar]) -> dict[str, Any]:
    if not bars:
        return {"rows": 0, "first": None, "last": None, "age_h": None}
    return {"rows": len(bars), "first": _stamp(bars[0][0]), "last": _stamp(bars[-1][0]),
            "age_h": round((time.time() - bars[-1][0]) / 3600, 1)}


def describe() -> dict[str, Any]:
    """What is on disk per source: rows, first and last time, and the age of the newest row."""
    paxg = load_paxg()
    out: dict[str, Any] = {"paxg": _span(paxg), "yahoo": {}, "proxy": proxy_info()}
    for name in YAHOO_SERIES:
        out["yahoo"][name] = _span(read_bars(yahoo_path(name)))
    cot = read_cot()
    out["cot"] = {"rows": len(cot), "last": _stamp(cot[-1]["date"]) if cot else None,
                  "age_h": round((time.time() - cot[-1]["known_at"]) / 3600, 1) if cot else None}
    rates = read_rates()
    out["rates"] = {"rows": len(rates), "last": _stamp(max(rates)) if rates else None,
                    "age_h": round((time.time() - max(rates)) / 3600, 1) if rates else None}
    return out


def status() -> dict[str, Any]:
    """The saved summary of the last sync, plus how each source did."""
    state = read_state()
    return {"root": str(ROOT), "last_sync": state.get("last_sync"), "sources": state.get("sources", {}),
            "data": state.get("summary") or describe(), "hosts": sorted(HOSTS),
            "switch": "TRADING_FREE_DATA=off menghentikan pengambilan otomatis; sinkron manual tetap jalan"}


# ── the background collector ──────────────────────────────────────────────────
COLLECT_EVERY_S = 6 * 3600
_collector: threading.Thread | None = None


def collector_enabled() -> bool:
    return os.getenv("TRADING_FREE_DATA", "on").strip().lower() not in ("off", "0", "false", "no")


def start_collector(every_s: float = COLLECT_EVERY_S, first_after_s: float = 90.0) -> bool:
    """A daemon thread that syncs now and then, low priority, never twice at once. False when switched off or running."""
    global _collector
    if not collector_enabled() or (_collector is not None and _collector.is_alive()):
        return False

    def loop() -> None:
        from brain.utils.platform_compat import lower_own_priority

        time.sleep(first_after_s)
        while True:
            with contextlib.suppress(Exception):
                lower_own_priority(19)
                sync(deadline_s=900.0)
            time.sleep(every_s)

    _collector = threading.Thread(target=loop, name="free-data-collector", daemon=True)
    _collector.start()
    return True


def main() -> None:
    ap = argparse.ArgumentParser(prog="freedata", description="Data pasar gratis tanpa key")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--only", default="", help="paxg,yahoo,cot,rates (kosong = semua)")
    s.add_argument("--deadline", type=float, default=600.0, help="detik")
    s.add_argument("--no-proxy", action="store_true")
    sub.add_parser("status")
    p = sub.add_parser("proxy")
    p.add_argument("--instrument", default="XAUUSD")
    a = ap.parse_args()
    if a.cmd == "sync":
        only = [x for x in a.only.split(",") if x] or None
        print(json.dumps(sync(only, deadline_s=a.deadline, proxy=not a.no_proxy), indent=1, ensure_ascii=False))
    elif a.cmd == "status":
        print(json.dumps(status(), indent=1, ensure_ascii=False))
    else:
        print(json.dumps(build_proxy(a.instrument), indent=1, ensure_ascii=False))


__all__ = ["sync", "status", "describe", "build_proxy", "load_proxy", "proxy_info", "load_paxg", "macro", "Macro", "align",
           "macro_columns", "clock_rule", "server_to_utc", "uses_macro",
           "start_collector", "collector_enabled", "parse_klines", "parse_yahoo", "parse_cot", "parse_treasury", "http_get",
           "FreeDataError", "SOURCES", "HOSTS", "server_offset", "to_server_time", "epoch_seconds"]

if __name__ == "__main__":
    main()
