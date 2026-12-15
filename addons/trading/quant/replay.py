"""Trading a model's calls over rows of the memory the way a live run would: one position at a time.

``memory`` already knows what every plan did after every bar (target, stop or end of hold, in ATR, after the spread).
A replay walks the rows in time order; while flat it takes a call when the model makes one, then stays in that trade
for the hold (the next call can only come after it), and adds up what the plan really did. No row is looked at twice and
nothing from after a row decides that row.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def run_sequence(take: np.ndarray, plan: np.ndarray, res: np.ndarray, hold: int) -> dict[str, Any]:
    """Trade ``plan[i]`` at every row where ``take[i]`` is true and the previous trade is over.

    ``res`` is (rows, plans): the result of each plan in ATR after the spread. Returns the trades' count, total and average
    result (ATR), win rate, profit factor, the deepest drop of the running total, and the t-statistic of the average."""
    n = len(take)
    results: list[float] = []
    entered: list[int] = []
    i = 0
    while i < n:
        if take[i]:
            results.append(float(res[i, int(plan[i])]))
            entered.append(i)
            i += max(1, hold)
        else:
            i += 1
    return summarise(np.array(results, dtype=float), entered)


def summarise(r: np.ndarray, rows: list[int] | None = None) -> dict[str, Any]:
    n = len(r)
    if n == 0:
        return {"trades": 0, "sum_r": 0.0, "avg_r": 0.0, "win_rate": None, "profit_factor": None, "max_drawdown_r": 0.0,
                "t_stat": None, "rows": []}
    total = float(r.sum())
    wins, losses = float(r[r > 0].sum()), float(-r[r < 0].sum())
    curve = np.cumsum(r)
    drawdown = float((np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:] - curve).max())
    se = float(r.std(ddof=1)) / math.sqrt(n) if n > 1 else 0.0
    return {"trades": n, "sum_r": round(total, 4), "avg_r": round(total / n, 4), "win_rate": round(float((r > 0).mean()), 3),
            "profit_factor": round(wins / losses, 3) if losses > 0 else None, "max_drawdown_r": round(drawdown, 3),
            "t_stat": round(total / n / se, 3) if se > 0 else None, "rows": rows or []}


def forward_return(close: np.ndarray, atr: np.ndarray, hold: int) -> np.ndarray:
    """The move from each row's close to the close ``hold`` rows later, in ATR; NaN where that future has not happened."""
    n = len(close)
    out = np.full(n, np.nan)
    if n > hold:
        out[:n - hold] = (close[hold:] - close[:n - hold]) / np.maximum(atr[:n - hold], 1e-12)
    return out


__all__ = ["run_sequence", "summarise", "forward_return"]
