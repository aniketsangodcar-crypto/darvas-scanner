"""Vectorised indicators. All functions take numpy/pandas series and return arrays aligned to the input;
value at index t uses only bars 0..t (no look-ahead)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(span=n, adjust=False, min_periods=n).mean()


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rvol(vol: pd.Series, n: int = 50) -> pd.Series:
    """Volume ÷ average of the previous n sessions (today excluded from its own baseline)."""
    base = vol.shift(1).rolling(n, min_periods=n).mean()
    return vol / base


def obv(df: pd.DataFrame) -> pd.Series:
    d = np.sign(df["Close"].diff()).fillna(0)
    return (d * df["Volume"]).cumsum()


def slope(y: pd.Series, n: int) -> pd.Series:
    """Least-squares slope over the last n points, normalised by the mean absolute level."""
    x = np.arange(n) - (n - 1) / 2
    denom = (x ** 2).sum()

    def f(w):
        return float((x * (w - w.mean())).sum() / denom)
    return y.rolling(n, min_periods=n).apply(f, raw=True)


def cmf(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """Chaikin Money Flow."""
    rng = (df["High"] - df["Low"]).replace(0, np.nan)
    mfm = ((df["Close"] - df["Low"]) - (df["High"] - df["Close"])) / rng
    mfv = mfm.fillna(0) * df["Volume"]
    return mfv.rolling(n, min_periods=n).sum() / df["Volume"].rolling(n, min_periods=n).sum()


def ret(close: pd.Series, n: int) -> pd.Series:
    return close / close.shift(n) - 1


def add_all(df: pd.DataFrame) -> pd.DataFrame:
    """Standard indicator set used by the live scan and the backtest (one implementation for both)."""
    out = df.copy()
    c = out["Close"]
    out["ema20"], out["ema50"], out["ema200"] = ema(c, 20), ema(c, 50), ema(c, 200)
    pc = c.shift(1)
    out["tr"] = pd.concat([out["High"] - out["Low"], (out["High"] - pc).abs(), (out["Low"] - pc).abs()], axis=1).max(axis=1)
    out["atr14"] = atr(out, 14)
    out["atr10"] = atr(out, 10)
    out["vol50"] = out["Volume"].shift(1).rolling(50, min_periods=50).mean()
    out["rvol"] = out["Volume"] / out["vol50"]
    out["turnover_cr"] = (c * out["Volume"]).shift(1).rolling(50, min_periods=50).mean() / 1e7
    out["hi52"] = out["High"].shift(1).rolling(250, min_periods=120).max()
    out["obv"] = obv(out)
    out["cmf20"] = cmf(out, 20)
    for k, n in (("r1w", 5), ("r1m", 21), ("r3m", 63), ("r6m", 126)):
        out[k] = ret(c, n)
    out["ret1"] = c.pct_change()
    return out


def bad_tick_mask(df: pd.DataFrame, max_move: float, window: int) -> bool:
    """True if any 1-day move in the last `window` bars exceeds max_move (possible bad data or
    an unadjusted corporate action). Such stocks are excluded rather than 'fixed'."""
    r = df["Close"].pct_change().tail(window).abs()
    return bool((r > max_move).any())
