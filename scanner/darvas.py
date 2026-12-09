"""Darvas box detection and breakout classification. Pure pandas/numpy, no network."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config as C


def find_box(bars: pd.DataFrame, min_len: int, max_len: int, max_depth: float,
             confirm: int = C.BOX_CONFIRM) -> dict | None:
    """Find the longest tight box ending at the last bar of `bars`.

    A box is a window where:
      * (highest high - lowest low) / highest high <= max_depth
      * the highest high was set at least `confirm` bars before the window end
        (so the top has held for `confirm` sessions — Darvas' 3-day rule)
      * the lowest low was likewise set at least `confirm` bars before the end
    """
    n = len(bars)
    if n < min_len:
        return None
    h = bars["High"].to_numpy(dtype=float)
    l = bars["Low"].to_numpy(dtype=float)
    for L in range(min(max_len, n), min_len - 1, -1):
        wh, wl = h[-L:], l[-L:]
        if np.isnan(wh).any() or np.isnan(wl).any():
            continue
        top, bot = wh.max(), wl.min()
        if top <= 0:
            continue
        depth = (top - bot) / top
        if depth > max_depth:
            continue
        it = int(np.argmax(wh))           # first occurrence of the top
        it_last = L - 1 - int(np.argmax(wh[::-1]))  # last bar touching the top
        ib_last = L - 1 - int(np.argmax(wl[::-1]))
        if it_last > L - 1 - confirm or ib_last > L - 1 - confirm:
            continue
        return {
            "top": round(float(top), 2),
            "bottom": round(float(bot), 2),
            "depth": round(float(depth), 4),
            "length": int(L),
            "start": str(bars.index[-L].date()),
            "end": str(bars.index[-1].date()),
            "top_set": str(bars.index[-L + it].date()),
        }
    return None


def session_fraction(now_ist: pd.Timestamp, is_today_bar: bool) -> float:
    """Share of the trading session elapsed — used to project partial intraday volume."""
    if not is_today_bar:
        return 1.0
    o = now_ist.replace(hour=C.MARKET_OPEN[0], minute=C.MARKET_OPEN[1], second=0, microsecond=0)
    c = now_ist.replace(hour=C.MARKET_CLOSE[0], minute=C.MARKET_CLOSE[1], second=0, microsecond=0)
    if now_ist >= c:
        return 1.0
    frac = (now_ist - o).total_seconds() / (c - o).total_seconds()
    return float(min(max(frac, 0.15), 1.0))  # floor stops early-morning volume blowing up


def analyse(symbol: str, df: pd.DataFrame, vol_frac: float, index_ret_63: float | None) -> dict | None:
    """Classify one stock. `df` is daily OHLCV with the last row = today (possibly partial)."""
    df = df.dropna(subset=["Close", "High", "Low"])
    if len(df) < 210:
        return None
    today, hist = df.iloc[-1], df.iloc[:-1]
    price = float(today["Close"])
    if price < C.MIN_PRICE:
        return None

    vol50 = float(hist["Volume"].tail(50).mean())
    turnover_cr = float((hist["Close"] * hist["Volume"]).tail(50).mean()) / 1e7
    if turnover_cr < C.MIN_TURNOVER_CR or vol50 <= 0:
        return None

    closes = df["Close"]
    dma50 = float(closes.tail(50).mean())
    dma200 = float(closes.tail(200).mean())
    hi52 = float(hist["High"].tail(250).max())
    trend_ok = True
    if C.REQUIRE_ABOVE_200DMA and price < dma200:
        trend_ok = False
    if C.REQUIRE_50_ABOVE_200 and dma50 < dma200:
        trend_ok = False

    box = find_box(hist, C.BOX_MIN_LEN, C.BOX_MAX_LEN, C.BOX_MAX_DEPTH)
    if box is None:
        return None
    near_high = box["top"] >= C.NEAR_52W_HIGH * hi52
    if not (trend_ok and near_high):
        return None

    vol_ratio = float(today["Volume"]) / vol_frac / vol50 if vol_frac > 0 else 0.0
    trigger = box["top"] * (1 + C.BREAKOUT_BUFFER)
    dist = price / box["top"] - 1  # + above top, - below

    if price > trigger:
        status = "BREAKOUT" if vol_ratio >= C.MIN_VOLUME_RATIO else "BREAKOUT_LOW_VOL"
    elif dist >= -C.NEAR_BREAKOUT:
        status = "NEAR"
    elif price >= box["bottom"]:
        status = "IN_BOX"
    else:
        return None  # broke down out of the box

    ret63 = float(closes.iloc[-1] / closes.iloc[-64] - 1) if len(closes) > 64 else 0.0
    rs = ret63 - (index_ret_63 or 0.0)

    # Score: volume surge, tightness, duration, relative strength
    score = (
        min(vol_ratio, 10) * 4
        + (1 - box["depth"] / C.BOX_MAX_DEPTH) * 20
        + min(box["length"], 60) / 60 * 15
        + max(min(rs, 0.5), -0.5) * 40
    )
    risk = (price - box["bottom"]) / price if price > 0 else None
    height = box["top"] - box["bottom"]
    target = round(box["top"] + height, 2)          # measured move: box height added to the top
    entry_ref = max(price, trigger)                 # where a buy would happen
    rr = (target - entry_ref) / (entry_ref - box["bottom"]) if entry_ref > box["bottom"] else None

    return {
        "symbol": symbol,
        "status": status,
        "price": round(price, 2),
        "change_pct": round((price / float(hist["Close"].iloc[-1]) - 1) * 100, 2),
        "box_top": box["top"],
        "box_bottom": box["bottom"],
        "box_depth_pct": round(box["depth"] * 100, 1),
        "box_days": box["length"],
        "box_start": box["start"],
        "dist_to_top_pct": round(dist * 100, 2),
        "extended": bool(dist > C.MAX_EXTENSION),
        "vol_ratio": round(vol_ratio, 2),
        "stop": box["bottom"],
        "risk_pct": round(risk * 100, 1) if risk is not None else None,
        "turnover_cr": round(turnover_cr, 1),
        "hi52": round(hi52, 2),
        "rs_3m_pct": round(rs * 100, 1),
        "score": round(score, 1),
        "trigger": round(trigger, 2),
        "target": target,
        "rr": round(rr, 2) if rr is not None else None,
        "vol_avg50": int(vol50),
        "vol_today": int(today["Volume"]),
        "vol_projected": int(float(today["Volume"]) / vol_frac) if vol_frac > 0 else 0,
        "vol_needed": int(C.MIN_VOLUME_RATIO * vol50),
        "box_end": box["end"],
    }


def trail_stop(df_since_entry: pd.DataFrame, current_stop: float,
               confirm: int = C.BOX_CONFIRM) -> tuple[float, dict | None]:
    """Classic Darvas trailing: after entry the stock makes a new high (box top) that holds
    for `confirm` sessions; the lowest low AFTER that top, once it too has held for `confirm`
    sessions, is the new box bottom. The stop moves up to it (never down)."""
    n = len(df_since_entry)
    if n < 2 * confirm + 1:
        return current_stop, None
    h = df_since_entry["High"].to_numpy(dtype=float)
    l = df_since_entry["Low"].to_numpy(dtype=float)
    it = n - 1 - int(np.argmax(h[::-1]))          # last bar at the highest high
    if it > n - 1 - confirm:
        return current_stop, None                  # top not yet confirmed
    after = l[it + 1:]
    ib = it + 1 + (len(after) - 1 - int(np.argmax(after[::-1] == after.min())))  # last bar at the low
    if ib > n - 1 - confirm:
        return current_stop, None                  # bottom not yet confirmed
    bottom = round(float(after.min()), 2)
    if bottom <= current_stop:
        return current_stop, None
    box = {"top": round(float(h[it]), 2), "bottom": bottom,
           "top_set": str(df_since_entry.index[it].date()), "bottom_set": str(df_since_entry.index[ib].date())}
    return bottom, box
