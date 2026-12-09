"""Relative strength (relative PERFORMANCE vs benchmarks — not the RSI oscillator).

rs_<bench>_<period> = stock return − benchmark return over the period, in percentage points.
RS rank = percentile (0–100) of a weighted return composite among all liquid NSE stocks on that day:
    0.2 × 1-week + 0.2 × 1-month + 0.4 × 3-month + 0.2 × 6-month
"""
from __future__ import annotations

import numpy as np
import pandas as pd

PERIODS = {"1w": 5, "1m": 21, "3m": 63, "6m": 126}
COMPOSITE = {"1w": 0.2, "1m": 0.2, "3m": 0.4, "6m": 0.2}


def composite(close: pd.DataFrame) -> pd.DataFrame:
    """close: dates × symbols. Returns the weighted return composite for every day."""
    out = None
    for k, n in PERIODS.items():
        r = close / close.shift(n) - 1
        out = r * COMPOSITE[k] if out is None else out + r * COMPOSITE[k]
    return out


def rank_matrix(close: pd.DataFrame, liquid: pd.DataFrame | None = None) -> pd.DataFrame:
    """Percentile rank (0–100) per day across liquid symbols; NaN where not liquid or not enough history."""
    comp = composite(close)
    if liquid is not None:
        comp = comp.where(liquid.reindex_like(comp).fillna(False).astype(bool))
    return comp.rank(axis=1, pct=True) * 100


def period_return(series: pd.Series, n: int) -> float | None:
    s = series.dropna()
    if len(s) <= n:
        return None
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1)


def relative_table(stock: pd.Series, benches: dict[str, pd.Series | None]) -> dict:
    """{'rs_n50_1m': pp, ...} using aligned closes up to the same last date. None when a benchmark is missing."""
    out = {}
    for p, n in PERIODS.items():
        sr = period_return(stock, n)
        out[f"ret_{p}"] = round(sr * 100, 2) if sr is not None else None
        for name, b in benches.items():
            if b is None or sr is None:
                out[f"rs_{name}_{p}"] = None
                continue
            b = b.loc[:stock.dropna().index[-1]]
            br = period_return(b, n)
            out[f"rs_{name}_{p}"] = round((sr - br) * 100, 2) if br is not None else None
    return out
