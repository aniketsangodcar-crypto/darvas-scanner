"""Signal classification. `classify(F, t, ctx)` looks only at rows 0..t of the prepared frame F,
so the same function produces live signals (t = last bar) and historical signals in the backtest.

Signals
  PRE_BREAKOUT     tight, well-defined box, price 0–5% under resistance, volume contracting or range tightening,
                   trend and RS supportive
  BREAKOUT         close above yesterday's box top with all confirmations (volume, EMA trend, RS, liquidity, structure)
  WEAK_BREAKOUT    close above the top but one or more confirmations missing (listed in `reasons`)
  FAILED_BREAKOUT  broke out within the last BREAKOUT_LOOKBACK sessions and has closed back inside the box
  RETEST           broke out recently, pulled back to the old top and is holding above it
  CONTINUATION     broke out recently and is making new closing highs
  MOMENTUM         no box setup, but a strong aligned trend near 52-week highs with top-quintile RS
  IN_BOX           in a valid box but not (yet) meeting the pre-breakout tests — shown for context only
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import config as C
from .darvas import add_boxes
from .indicators import add_all


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    F = add_all(df.dropna(subset=["Close", "High", "Low"]))
    F = add_boxes(F)
    F["cum_tr"] = F["tr"].fillna(0).cumsum()
    F["cum_vol"] = F["Volume"].fillna(0).cumsum()
    return F


def _f(x):
    try:
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else x
    except (TypeError, ValueError):
        return None


def _box_extras(F: pd.DataFrame, t: int, top: float, start: int) -> dict:
    """Touches of the top, range tightening and volume contraction for the box running start..t."""
    start = int(start)
    seg = F.iloc[start:t + 1]
    near = (seg["High"] >= top * (1 - 0.015)).to_numpy()
    touches = int(near[0] + ((near[1:]) & (~near[:-1])).sum()) if len(near) else 0   # separate tests, not days
    n = t - start + 1
    ctr = F["cum_tr"].to_numpy()
    box_tr = (ctr[t] - (ctr[start - 1] if start > 0 else 0)) / max(n, 1)
    atr10 = _f(F["atr10"].iat[t])
    tightening = atr10 / box_tr if atr10 and box_tr > 0 else None
    # volume of the last 10 sessions vs the 50 sessions before them (so the box itself isn't its own baseline)
    v10 = float(F["Volume"].iloc[max(0, t - 9):t + 1].mean())
    base = F["Volume"].iloc[max(0, t - 59):max(0, t - 9)]
    contraction = 1 - v10 / float(base.mean()) if len(base) >= 30 and base.mean() > 0 else None
    return {"touches": touches, "tightening": tightening, "contraction": contraction}


def _up_down_vol(F: pd.DataFrame, t: int, n: int = 20) -> float | None:
    seg = F.iloc[max(0, t - n + 1):t + 1]
    d = seg["Close"].diff()
    up, dn = seg["Volume"][d > 0].sum(), seg["Volume"][d < 0].sum()
    return float(up / dn) if dn > 0 else None


def base_features(F: pd.DataFrame, t: int) -> dict:
    r = F.iloc[t]
    close = float(r["Close"])
    rng = float(r["High"] - r["Low"])
    e50_prev = _f(F["ema50"].iat[t - 10]) if t >= 10 else None
    obv_chg = None
    if t >= 20 and _f(F["vol50"].iat[t]):
        obv_chg = float(F["obv"].iat[t] - F["obv"].iat[t - 20]) / (float(F["vol50"].iat[t]) * 20)
    above50 = float((F["Close"].iloc[max(0, t - 49):t + 1] > F["ema50"].iloc[max(0, t - 49):t + 1]).mean())
    return {
        "date": str(F.index[t].date()),
        "open": round(float(r["Open"]), 2), "high": round(float(r["High"]), 2), "low": round(float(r["Low"]), 2),
        "close": round(close, 2), "volume": int(r["Volume"]) if not pd.isna(r["Volume"]) else 0,
        "change_pct": round((close / float(F["Close"].iat[t - 1]) - 1) * 100, 2) if t > 0 else None,
        "ema20": _f(r["ema20"]), "ema50": _f(r["ema50"]), "ema200": _f(r["ema200"]),
        "ema50_slope": (float(r["ema50"]) / e50_prev - 1) if e50_prev and _f(r["ema50"]) else None,
        "atr14": _f(r["atr14"]), "atr_pct": (_f(r["atr14"]) or 0) / close if close else None,
        "vol50": _f(r["vol50"]), "rvol": _f(r["rvol"]), "turnover_cr": _f(r["turnover_cr"]),
        "hi52": _f(r["hi52"]), "cmf20": _f(r["cmf20"]), "obv_chg20": obv_chg,
        "close_pos": (close - float(r["Low"])) / rng if rng > 0 else 0.5,
        "upper_wick": (float(r["High"]) - close) / rng if rng > 0 else 0.0,
        "days_above_ema50": above50, "ud_vol": _up_down_vol(F, t),
        "r1w": _f(r["r1w"]), "r1m": _f(r["r1m"]), "r3m": _f(r["r3m"]), "r6m": _f(r["r6m"]),
    }


def find_breakout(F: pd.DataFrame, t: int, lookback: int = C.BREAKOUT_LOOKBACK) -> int | None:
    """Most recent day b in [t-lookback, t] whose close cleared the previous day's box top."""
    ptop = F["pbox_top"].to_numpy()
    close = F["Close"].to_numpy()
    for d in range(t, max(t - lookback, 0) - 1, -1):
        if not np.isnan(ptop[d]) and close[d] > ptop[d] * (1 + C.BREAKOUT_BUFFER):
            return d
    return None


def classify(F: pd.DataFrame, t: int, ctx: dict) -> dict | None:
    """ctx: rs_rank (0-100), rs_improving (bool), rs_n50_1m (float|None), regime (str).
    Returns None when the stock fits no signal."""
    if t < C.MIN_BARS - 1:
        return None
    feat = base_features(F, t)
    close, ema20, ema50, ema200 = feat["close"], feat["ema20"], feat["ema50"], feat["ema200"]
    if None in (ema20, ema50, ema200):
        return None
    rs_rank = ctx.get("rs_rank") or 0
    trend_up = close > ema50 > ema200
    ema_confirm = close > ema20 > ema50
    out = {**feat, "rs_rank": rs_rank, "rs_improving": bool(ctx.get("rs_improving")), "reasons": [], "rejections": []}

    b = find_breakout(F, t)
    if b is not None:
        top, bot = float(F["pbox_top"].iat[b]), float(F["pbox_bottom"].iat[b])
        start, length, depth = F["pbox_start"].iat[b], F["pbox_length"].iat[b], F["pbox_depth"].iat[b]
        out.update(box_top=round(top, 2), box_bottom=round(bot, 2), box_days=int(length),
                   box_depth_pct=round(float(depth) * 100, 1), box_start=str(F.index[int(start)].date()),
                   box_end=str(F.index[b - 1].date()), breakout_date=str(F.index[b].date()),
                   trigger=round(top * (1 + C.BREAKOUT_BUFFER), 2))
        out.update(_box_extras(F, b - 1, top, start))
        if b == t:
            missing = []
            if feat["rvol"] is None or feat["rvol"] < C.MIN_RVOL:
                missing.append(f"volume {feat['rvol'] or 0:.1f}× (needs {C.MIN_RVOL:.0f}×)")
            if C.REQUIRE_EMA_TREND and not ema_confirm:
                missing.append("EMA trend not aligned (close > EMA20 > EMA50)")
            if C.REQUIRE_POSITIVE_RS and (ctx.get("rs_n50_1m") is None or ctx["rs_n50_1m"] <= 0):
                missing.append("1-month return not ahead of Nifty 50")
            if feat["upper_wick"] > C.MAX_UPPER_WICK:
                missing.append("weak close (long upper wick)")
            ext = close / top - 1
            out["extension_pct"] = round(ext * 100, 2)
            if ext > C.MAX_EXTENSION:
                out["rejections"].append(f"{ext*100:.1f}% above the box top on breakout day — chasing")
            out["signal"] = "BREAKOUT" if not missing else "WEAK_BREAKOUT"
            out["reasons"] = missing or ["closed above box top with volume, trend and RS confirmation"]
            return out
        after = F["Close"].iloc[b + 1:t + 1]
        if close < top * (1 - C.FAIL_BUFFER):
            fail_day = after[after < top * (1 - C.FAIL_BUFFER)].index[0]
            out.update(signal="FAILED_BREAKOUT", failed_date=str(fail_day.date()),
                       reasons=[f"broke out {out['breakout_date']}, closed back inside the box on {fail_day.date()}"])
            out["rejections"].append("failed breakout")
            return out
        if t - b >= 2 and feat["low"] <= top * (1 + C.RETEST_ZONE) and close >= top:
            out.update(signal="RETEST", reasons=["pulled back to the old box top and held above it"])
            out["contraction"] = 1 - float(F["Volume"].iloc[b + 1:t + 1].mean()) / feat["vol50"] if feat["vol50"] else None
            return out
        prior_max = float(F["Close"].iloc[b:t].max())
        if close >= prior_max and close <= top * 1.10:
            out.update(signal="CONTINUATION", reasons=["new closing high since the breakout"])
            return out
        # holding above the box without a fresh trigger: fall through to the momentum check

    else:
        use = "box" if not np.isnan(F["box_top"].iat[t]) else ("pbox" if not np.isnan(F["pbox_top"].iat[t]) else None)
        if use:
            top, bot = float(F[f"{use}_top"].iat[t]), float(F[f"{use}_bottom"].iat[t])
            start = F[f"{use}_start"].iat[t]
            dist = (top - close) / top * 100
            if dist >= -C.BREAKOUT_BUFFER * 100 and close >= bot:
                out.update(box_top=round(top, 2), box_bottom=round(bot, 2), box_days=int(F[f"{use}_length"].iat[t]),
                           box_depth_pct=round(float(F[f"{use}_depth"].iat[t]) * 100, 1),
                           box_start=str(F.index[int(start)].date()), box_end=feat["date"],
                           dist_to_top_pct=round(-dist, 2), trigger=round(top * (1 + C.BREAKOUT_BUFFER), 2))
                ex = _box_extras(F, t, top, start)
                out.update(ex)
                checks = {
                    "within 0–5% of resistance": C.PRE_DIST_MIN - C.BREAKOUT_BUFFER * 100 <= dist <= C.PRE_DIST_MAX,
                    "uptrend (close > EMA50 > EMA200)": trend_up,
                    f"RS rank ≥ {C.PRE_MIN_RS_RANK}": rs_rank >= C.PRE_MIN_RS_RANK,
                    "volume contracting or range tightening":
                        (ex["contraction"] is not None and ex["contraction"] >= C.PRE_MIN_CONTRACTION)
                        or (ex["tightening"] is not None and ex["tightening"] <= C.PRE_MAX_TIGHTENING),
                    "resistance tested at least twice": ex["touches"] >= 2,
                }
                if all(checks.values()):
                    out.update(signal="PRE_BREAKOUT", reasons=list(checks))
                    return out
                if trend_up:
                    out.update(signal="IN_BOX", reasons=[f"not yet: {k}" for k, v in checks.items() if not v])
                    return out

    # momentum
    hi52 = feat["hi52"]
    if hi52 and close > ema20 > ema50 > ema200 and rs_rank >= C.MOM_MIN_RS_RANK and close >= hi52 * (1 - C.MOM_MAX_FROM_HIGH):
        out.update(signal="MOMENTUM", trigger=round(feat["high"] * (1 + C.BREAKOUT_BUFFER), 2),
                   dist_from_high_pct=round((close / hi52 - 1) * 100, 2),
                   reasons=["aligned EMAs", f"RS rank {rs_rank:.0f}", "near 52-week high"])
        if close > ema20 * (1 + C.MOM_MAX_ABOVE_EMA20):
            out["rejections"].append(f"{(close/ema20-1)*100:.1f}% above EMA20 — extended, wait for a pullback")
        return out
    return None
