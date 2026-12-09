"""Transparent 100-point Darvas Quality Score.

Each factor is scored 0–1 from clearly defined inputs, multiplied by its weight (config.WEIGHTS) and summed.
Hard rejections and signal-type caps are applied AFTER the score, so a high score can never rescue an
illiquid stock, a failed breakout, a chased entry or an over-wide stop.
"""
from __future__ import annotations

import math

from . import config as C


def clip(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _avg(vals):
    v = [x for x in vals if x is not None]
    return sum(v) / len(v) if v else 0.0


BOX_SIGNALS = {"PRE_BREAKOUT", "BREAKOUT", "WEAK_BREAKOUT", "RETEST", "CONTINUATION", "FAILED_BREAKOUT", "IN_BOX"}
VOLUME_SURGE_SIGNALS = {"BREAKOUT", "WEAK_BREAKOUT", "CONTINUATION", "MOMENTUM", "FAILED_BREAKOUT"}
CAPS = {"WEAK_BREAKOUT": "Watchlist", "IN_BOX": "Watchlist", "FAILED_BREAKOUT": "Avoid"}


def darvas_quality(s: dict) -> tuple[float, str]:
    if s["signal"] in BOX_SIGNALS and s.get("box_top"):
        depth = (s.get("box_depth_pct") or 15) / 100
        hi52 = s.get("hi52") or s["box_top"]
        parts = [
            clip(((s.get("box_days") or 0) - 10) / 30),               # 40+ sessions = full marks
            clip((0.15 - depth) / 0.10),                               # ≤ 5% deep = full marks
            min(s.get("touches") or 0, 3) / 3,                         # resistance tested 3+ times
            clip((1.0 - s["tightening"]) / 0.4) if s.get("tightening") is not None else None,
            clip((s["box_top"] / hi52 - 0.85) / 0.12),                 # box top at the 52-week high
        ]
        if s["signal"] in ("BREAKOUT", "WEAK_BREAKOUT"):
            parts.append(clip(s.get("close_pos", 0.5)))                # closed near the day's high
        return _avg(parts), "box depth, length, resistance tests, tightening, proximity to 52-week high"
    hi52 = s.get("hi52") or s["close"]
    pull = 1 - clip(abs(s["close"] / (s.get("ema20") or s["close"]) - 1.01) / 0.06)
    return _avg([clip((s["close"] / hi52 - 0.90) / 0.10), pull, s.get("days_above_ema50", 0)]), \
        "trend structure: proximity to high, distance from EMA20, consistency above EMA50"


def volume_score(s: dict) -> tuple[float, str]:
    if s["signal"] in VOLUME_SURGE_SIGNALS:
        return clip(((s.get("rvol") or 0) - 1) / 2), "relative volume (3× = full marks)"
    con = s.get("contraction")
    udr = s.get("ud_vol")
    return _avg([clip(con / 0.4) if con is not None else None,
                 clip((udr - 0.8) / 0.8) if udr is not None else None]), \
        "volume contraction in the box and up-day vs down-day volume"


def trend_score(s: dict) -> tuple[float, str]:
    c, e20, e50, e200 = s["close"], s["ema20"], s["ema50"], s["ema200"]
    pts = 4 * (c > e20) + 4 * (e20 > e50) + 4 * (e50 > e200) + 3 * ((s.get("ema50_slope") or 0) > 0)
    return pts / 15, "close>EMA20, EMA20>EMA50, EMA50>EMA200, rising EMA50"


def rs_score(s: dict) -> tuple[float, str]:
    return clip((s.get("rs_rank") or 0) / 100) * 0.8 + 0.2 * bool(s.get("rs_improving")), \
        "RS rank percentile vs all liquid NSE stocks, plus improvement over the last month"


def accumulation_score(s: dict) -> tuple[float, str, bool]:
    parts = [
        clip(((s.get("cmf20") or 0) + 0.05) / 0.25) if s.get("cmf20") is not None else None,
        clip(((s.get("obv_chg20") or 0) + 0.1) / 0.5) if s.get("obv_chg20") is not None else None,
    ]
    dlv = s.get("delivery_pct")
    dlv_avg = s.get("delivery_avg20")
    has_dlv = dlv is not None and dlv_avg is not None
    if has_dlv:
        parts.append(clip(0.5 + (dlv - dlv_avg) / 20) * 0.5 + clip(dlv / 70) * 0.5)
    note = "CMF20, OBV trend" + (", delivery % vs 20-day average" if has_dlv else " (delivery N/A — scored on CMF and OBV only)")
    return _avg(parts), note, has_dlv


def liquidity_score(s: dict) -> tuple[float, str]:
    t = s.get("turnover_cr") or 0
    if t <= 0:
        return 0.0, "turnover"
    return 0.2 + 0.8 * clip(math.log(max(t, C.MIN_TURNOVER_CR) / C.MIN_TURNOVER_CR) / math.log(25)), \
        "50-day average traded value (₹50 Cr+/day = full marks)"


def regime_score(regime: str) -> tuple[float, str]:
    return C.REGIME_POINTS.get(regime, 2.5) / 5, f"market regime: {regime}"


def grade_for(total: float) -> str:
    for cut, name in C.GRADES:
        if total >= cut:
            return name
    return "Avoid"


ORDER = [g for _, g in C.GRADES]  # Excellent, Strong, Watchlist, Avoid


def score(s: dict, regime: str, weights: dict | None = None) -> dict:
    w = weights or C.WEIGHTS
    d, d_note = darvas_quality(s)
    v, v_note = volume_score(s)
    tr, tr_note = trend_score(s)
    r, r_note = rs_score(s)
    a, a_note, has_dlv = accumulation_score(s)
    lq, lq_note = liquidity_score(s)
    rg, rg_note = regime_score(regime)
    raw = {"darvas": (d, d_note), "volume": (v, v_note), "trend": (tr, tr_note), "rs": (r, r_note),
           "accumulation": (a, a_note), "liquidity": (lq, lq_note), "regime": (rg, rg_note)}
    parts = {k: {"points": round(val * w[k], 1), "max": w[k], "basis": note} for k, (val, note) in raw.items()}
    total = round(sum(p["points"] for p in parts.values()) * 100 / sum(w.values()), 1)
    grade = grade_for(total)
    notes = []
    if regime in C.DOWNGRADE_IN and grade != "Avoid":
        grade = ORDER[min(ORDER.index(grade) + 1, len(ORDER) - 1)]
        notes.append(f"grade lowered one level: {regime} market")
    cap = CAPS.get(s["signal"])
    if cap and ORDER.index(grade) < ORDER.index(cap):
        grade = cap
        notes.append(f"{s['signal'].replace('_', ' ').lower()} is capped at {cap}")
    if s.get("rejections"):
        grade = "Avoid"
        notes.append("hard rejection: " + "; ".join(s["rejections"]))
    return {"score": total, "grade": grade, "components": parts, "grade_notes": notes, "delivery_used": has_dlv}
