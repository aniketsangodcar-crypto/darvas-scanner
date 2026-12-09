"""Darvas box engine (classic definition), vectorised so the live scan and the backtest share it.

Classic Darvas box ending at bar t:
  * TOP    = highest high of the last BOX_LOOKBACK bars, not exceeded or re-touched in the last BOX_CONFIRM bars
  * FLOOR  = lowest low since the top was made, not re-touched in the last BOX_CONFIRM bars
  * the box has lasted at least BOX_MIN_LEN bars (top day → t) and is no deeper than BOX_MAX_DEPTH
The box at t uses only bars ≤ t. A breakout on day t is judged against the box as of t-1.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from . import config as C


def box_arrays(high: np.ndarray, low: np.ndarray, lookback: int = C.BOX_LOOKBACK, confirm: int = C.BOX_CONFIRM,
               min_len: int = C.BOX_MIN_LEN, max_depth: float = C.BOX_MAX_DEPTH) -> dict[str, np.ndarray]:
    """For every bar t return the box ending at t (NaN where there is none)."""
    high = np.asarray(high, dtype=float)
    low = np.asarray(low, dtype=float)
    n, W = len(high), lookback
    out = {k: np.full(n, np.nan) for k in ("top", "bottom", "start", "length", "depth")}
    if n < W:
        return out
    H = sliding_window_view(high, W)            # row j = bars j .. j+W-1, box ends at t = j+W-1
    L = sliding_window_view(low, W)
    m = H.shape[0]
    rows = np.arange(m)
    bad = np.isnan(H).any(axis=1) | np.isnan(L).any(axis=1)
    Hs = np.where(np.isnan(H), -np.inf, H)
    it_first = Hs.argmax(axis=1)
    top = Hs[rows, it_first]
    it_last = W - 1 - Hs[:, ::-1].argmax(axis=1)
    cols = np.arange(W)[None, :]
    Lm = np.where((cols >= it_first[:, None]) & ~np.isnan(L), L, np.inf)
    bot = Lm.min(axis=1)
    ib_last = W - 1 - (Lm == bot[:, None])[:, ::-1].argmax(axis=1)
    length = W - it_first
    with np.errstate(divide="ignore", invalid="ignore"):
        depth = (top - bot) / top
    ok = (~bad & (it_last <= W - 1 - confirm) & (ib_last <= W - 1 - confirm)
          & (length >= min_len) & (depth <= max_depth) & (top > 0))
    t = rows + W - 1
    out["top"][t[ok]] = top[ok]
    out["bottom"][t[ok]] = bot[ok]
    out["start"][t[ok]] = (rows + it_first)[ok]
    out["length"][t[ok]] = length[ok]
    out["depth"][t[ok]] = depth[ok]
    return out


def box_at_reference(high, low, t, lookback=C.BOX_LOOKBACK, confirm=C.BOX_CONFIRM,
                     min_len=C.BOX_MIN_LEN, max_depth=C.BOX_MAX_DEPTH):
    """Plain-Python reference of the same definition, used by the tests to check box_arrays."""
    if t < lookback - 1:
        return None
    h = list(high[t - lookback + 1:t + 1])
    l = list(low[t - lookback + 1:t + 1])
    top = max(h)
    i_first = h.index(top)
    i_last = len(h) - 1 - h[::-1].index(top)
    if i_last > lookback - 1 - confirm:
        return None
    seg = l[i_first:]
    bot = min(seg)
    ib_last = i_first + len(seg) - 1 - seg[::-1].index(bot)
    if ib_last > lookback - 1 - confirm:
        return None
    length = lookback - i_first
    depth = (top - bot) / top
    if length < min_len or depth > max_depth:
        return None
    return {"top": top, "bottom": bot, "length": length, "depth": depth, "start": t - lookback + 1 + i_first}


def add_boxes(F: pd.DataFrame) -> pd.DataFrame:
    """Adds box_* (box ending today) and pbox_* (box as of yesterday, used to judge today's breakout)."""
    b = box_arrays(F["High"].to_numpy(), F["Low"].to_numpy())
    for k, v in b.items():
        F[f"box_{k}"] = v
        F[f"pbox_{k}"] = pd.Series(v, index=F.index).shift(1).to_numpy()
    return F


def trail_stop(df_since_entry: pd.DataFrame, current_stop: float,
               confirm: int = C.BOX_CONFIRM) -> tuple[float, dict | None]:
    """Classic Darvas trailing: once a new high made after entry has held `confirm` sessions and the
    lowest low after it has also held `confirm` sessions, the stop moves up to that low (never down)."""
    n = len(df_since_entry)
    if n < 2 * confirm + 1:
        return current_stop, None
    h = df_since_entry["High"].to_numpy(dtype=float)
    l = df_since_entry["Low"].to_numpy(dtype=float)
    it = n - 1 - int(np.argmax(h[::-1]))
    if it > n - 1 - confirm:
        return current_stop, None
    after = l[it + 1:]
    if len(after) == 0:
        return current_stop, None
    ib = it + 1 + (len(after) - 1 - int(np.argmax(after[::-1] == after.min())))
    if ib > n - 1 - confirm:
        return current_stop, None
    bottom = round(float(after.min()), 2)
    if bottom <= current_stop:
        return current_stop, None
    return bottom, {"top": round(float(h[it]), 2), "bottom": bottom,
                    "top_set": str(df_since_entry.index[it].date()), "bottom_set": str(df_since_entry.index[ib].date())}


def session_fraction(now_ist: pd.Timestamp, is_today_bar: bool) -> float:
    """Share of a normal day's volume traded by now (U-shaped NSE profile, see config.VOLUME_CURVE)."""
    if not is_today_bar:
        return 1.0
    m = now_ist.hour * 60 + now_ist.minute
    pts = [(h * 60 + mi, f) for (h, mi), f in C.VOLUME_CURVE]
    if m >= pts[-1][0]:
        return 1.0
    if m <= pts[0][0]:
        return 0.1
    for (m0, f0), (m1, f1) in zip(pts, pts[1:]):
        if m0 <= m <= m1:
            return max(0.1, f0 + (f1 - f0) * (m - m0) / (m1 - m0))
    return 1.0
