"""Records the live quotes the EA sends, because MT4 keeps no second-level history.

Prices inside the minute cannot be had later: every quote goes into one CSV per symbol and day under addons/trading/data/ticks,
from the day recording starts. ``MT4_RECORD_TICKS=0`` stops it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# TRADING_TICKS_DIR moves the quotes; the saved bars live beside them in "bars"
TICK_DIR = Path(os.getenv("TRADING_TICKS_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "ticks")


def _safe(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", symbol)[:32]


def append(symbol: str, seen: float, bid: float, ask: float, folder: Path | None = None) -> None:
    root = folder or TICK_DIR
    root.mkdir(parents=True, exist_ok=True)
    day = int(seen // 86400)
    with open(root / f"{_safe(symbol)}-{day}.csv", "a", encoding="utf-8") as out:
        out.write(f"{seen:.3f},{bid},{ask}\n")


def append_bars(symbol: str, timeframe: str, bars: list[dict[str, float]], folder: Path | None = None) -> None:
    """Keep closed bars on disk, so a server restart does not need the EA to send them again."""
    root = (folder or TICK_DIR.parent / "bars")
    root.mkdir(parents=True, exist_ok=True)
    with open(root / f"{_safe(symbol)}-{timeframe}.csv", "a", encoding="utf-8") as out:
        out.writelines(f"{b['t']},{b['o']},{b['h']},{b['l']},{b['c']},{b['v']}\n" for b in bars)


def load_saved_bars(folder: Path | None = None) -> dict[tuple[str, str], list[dict[str, float]]]:
    """Every saved series, oldest bar first. A bar written twice keeps its latest values."""
    root = (folder or TICK_DIR.parent / "bars")
    series: dict[tuple[str, str], list[dict[str, float]]] = {}
    for path in sorted(root.glob("*.csv")) if root.is_dir() else []:
        symbol, _, timeframe = path.stem.rpartition("-")
        rows: dict[float, dict[str, float]] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split(",")
            if len(parts) == 6:      # a shorter line was cut off by a crash
                t, o, h, low, c, v = (float(part) for part in parts)
                rows[t] = {"t": int(t), "o": o, "h": h, "l": low, "c": c, "v": int(v)}
        series[(symbol, timeframe)] = [rows[t] for t in sorted(rows)]
    return series


def load_saved_series(symbol: str, timeframe: str, folder: Path | None = None) -> list[dict[str, float]]:
    """One saved series (such as every M5 bar the EA ever sent for a symbol), oldest first."""
    path = (folder or TICK_DIR.parent / "bars") / f"{_safe(symbol)}-{timeframe}.csv"
    rows: dict[float, dict[str, float]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) == 6:
            try:
                t, o, h, low, c, v = (float(part) for part in parts)
            except ValueError:
                continue
            rows[t] = {"t": t, "o": o, "h": h, "l": low, "c": c, "v": v}
    return [rows[t] for t in sorted(rows)]


__all__ = ["append", "append_bars", "load_saved_bars", "load_saved_series", "TICK_DIR"]
