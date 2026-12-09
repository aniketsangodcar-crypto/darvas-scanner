"""Market regime: STRONG BULLISH / BULLISH / NEUTRAL / BEARISH / STRONG BEARISH.

Inputs (each scored −1…+1, weighted, scaled to −100…+100):
  Nifty 50 trend 20% · Nifty 500 trend 20% · % stocks > EMA20 10% · % > EMA50 15% · % > EMA200 15%
  10-day advance/decline ratio 10% · volatility (India VIX, else Nifty 50 realised vol) 10%
Missing inputs are dropped and the remaining weights re-normalised; the output lists what was used.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import ema

WEIGHTS = {"n50": 0.20, "n500": 0.20, "b20": 0.10, "b50": 0.15, "b200": 0.15, "ad": 0.10, "vol": 0.10}
LEVELS = [(50, "STRONG BULLISH"), (15, "BULLISH"), (-15, "NEUTRAL"), (-50, "BEARISH"), (-1e9, "STRONG BEARISH")]


def clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def index_trend(close: pd.Series) -> tuple[float, dict] | tuple[None, dict]:
    c = close.dropna()
    if len(c) < 210:
        return None, {}
    e50, e200 = ema(c, 50), ema(c, 200)
    last, a, b = float(c.iloc[-1]), float(e50.iloc[-1]), float(e200.iloc[-1])
    rising = float(e50.iloc[-1]) > float(e50.iloc[-11])
    if last > a > b and rising:
        s = 1.0
    elif last > b:
        s = 0.5 if last > a else 0.1
    elif last < a < b and not rising:
        s = -1.0
    else:
        s = -0.5
    return s, {"close": round(last, 2), "ema50": round(a, 2), "ema200": round(b, 2), "ema50_rising": rising}


def breadth(F_by_sym: dict[str, pd.DataFrame], liquid: set[str]) -> dict:
    """% of liquid stocks above each EMA on their last bar, and the advance/decline ratio (today, 10-day)."""
    a20 = a50 = a200 = n = 0
    adv = dec = 0
    adv10 = dec10 = 0
    for s in liquid:
        F = F_by_sym.get(s)
        if F is None or len(F) < 210:
            continue
        r = F.iloc[-1]
        if pd.isna(r["ema200"]):
            continue
        n += 1
        a20 += r["Close"] > r["ema20"]
        a50 += r["Close"] > r["ema50"]
        a200 += r["Close"] > r["ema200"]
        d = F["Close"].diff().tail(10)
        adv10 += int((d > 0).sum())
        dec10 += int((d < 0).sum())
        if d.iloc[-1] > 0:
            adv += 1
        elif d.iloc[-1] < 0:
            dec += 1
    if not n:
        return {}
    return {"stocks": n, "pct_above_ema20": round(a20 / n * 100, 1), "pct_above_ema50": round(a50 / n * 100, 1),
            "pct_above_ema200": round(a200 / n * 100, 1), "advancers": adv, "decliners": dec,
            "ad_ratio": round(adv / dec, 2) if dec else None, "ad_ratio_10d": round(adv10 / dec10, 2) if dec10 else None}


def volatility(vix: pd.Series | None, n50: pd.Series | None) -> tuple[float | None, dict]:
    if vix is not None and len(vix.dropna()):
        v = float(vix.dropna().iloc[-1])
        src = "India VIX"
    elif n50 is not None and len(n50.dropna()) > 21:
        v = float(n50.pct_change().tail(20).std() * np.sqrt(252) * 100)
        src = "Nifty 50 realised volatility (20-day, annualised) — VIX unavailable"
    else:
        return None, {}
    s = 0.5 if v < 13 else 0.0 if v < 18 else -0.5 if v < 24 else -1.0
    return s, {"value": round(v, 2), "source": src}


def classify(n50: pd.Series | None, n500: pd.Series | None, vix: pd.Series | None, br: dict) -> dict:
    comps, detail = {}, {}
    if n50 is not None:
        comps["n50"], detail["nifty50"] = index_trend(n50)
    if n500 is not None:
        comps["n500"], detail["nifty500"] = index_trend(n500)
    if br:
        comps["b20"] = clip((br["pct_above_ema20"] - 50) / 30)
        comps["b50"] = clip((br["pct_above_ema50"] - 50) / 30)
        comps["b200"] = clip((br["pct_above_ema200"] - 50) / 30)
        if br.get("ad_ratio_10d"):
            comps["ad"] = clip((br["ad_ratio_10d"] - 1) / 0.6)
        detail["breadth"] = br
    comps["vol"], detail["volatility"] = volatility(vix, n50)
    used = {k: v for k, v in comps.items() if v is not None}
    if not used:
        return {"level": "NEUTRAL", "score": 0, "components": {}, "detail": detail, "note": "no regime inputs available"}
    wsum = sum(WEIGHTS[k] for k in used)
    sc = sum(WEIGHTS[k] * v for k, v in used.items()) / wsum * 100
    level = next(name for cut, name in LEVELS if sc >= cut)
    return {"level": level, "score": round(sc, 1),
            "components": {k: {"value": round(v, 2), "weight": WEIGHTS[k]} for k, v in used.items()},
            "missing": [k for k in WEIGHTS if k not in used], "detail": detail}


def daily_series(n50: pd.Series, n500: pd.Series | None, pct50: pd.Series, pct200: pd.Series,
                 vix: pd.Series | None) -> pd.Series:
    """Vectorised regime level per day for the backtest (same inputs minus 10-day A/D and EMA20 breadth)."""
    def trend(c):
        e50, e200 = ema(c, 50), ema(c, 200)
        rising = e50 > e50.shift(10)
        s = pd.Series(-0.5, index=c.index)
        s[(c > e200) & (c <= e50)] = 0.1
        s[(c > e200) & (c > e50)] = 0.5
        s[(c > e50) & (e50 > e200) & rising] = 1.0
        s[(c < e50) & (e50 < e200) & ~rising] = -1.0
        return s.where(e200.notna())
    parts = {"n50": trend(n50)}
    if n500 is not None:
        parts["n500"] = trend(n500.reindex(n50.index).ffill())
    parts["b50"] = ((pct50 - 50) / 30).clip(-1, 1).reindex(n50.index)
    parts["b200"] = ((pct200 - 50) / 30).clip(-1, 1).reindex(n50.index)
    if vix is not None:
        v = vix.reindex(n50.index).ffill()
        parts["vol"] = pd.Series(np.select([v < 13, v < 18, v < 24], [0.5, 0.0, -0.5], -1.0), index=n50.index).where(v.notna())
    df = pd.DataFrame(parts)
    w = pd.Series({k: WEIGHTS[k] for k in df.columns})
    sc = (df * w).sum(axis=1) / df.notna().mul(w).sum(axis=1) * 100
    lv = pd.Series("NEUTRAL", index=sc.index)
    for cut, name in reversed(LEVELS):
        lv[sc >= cut] = name
    return lv.where(sc.notna(), "NEUTRAL")
