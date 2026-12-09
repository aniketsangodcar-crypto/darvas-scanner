"""Trade planning: entry, stop, targets (2/3/4%) checked against resistance and volatility,
risk-based position size and Indian equity-delivery transaction costs."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import config as C


def order_costs(value: float, side: str, costs: dict | None = None) -> float:
    """Statutory + broker charges for one delivery order of `value` rupees (slippage excluded)."""
    k = costs or C.COSTS
    brokerage = min(value * k["brokerage_pct"], k["brokerage_cap"]) if k["brokerage_pct"] else 0.0
    exch = value * k["exchange_pct"]
    sebi = value * k["sebi_pct"]
    stt = value * k["stt_pct"]
    stamp = value * k["stamp_pct"] if side == "buy" else 0.0
    gst = (brokerage + exch + sebi) * k["gst_pct"]
    dp = k["dp_per_sell"] if side == "sell" else 0.0
    return brokerage + exch + sebi + stt + stamp + gst + dp


def round_trip(entry: float, exit_: float, qty: int, costs: dict | None = None) -> dict:
    """Net P&L of buying qty at entry and selling at exit, with slippage on both sides."""
    k = costs or C.COSTS
    buy_px = entry * (1 + k["slippage_pct"])
    sell_px = exit_ * (1 - k["slippage_pct"])
    buy_v, sell_v = buy_px * qty, sell_px * qty
    charges = order_costs(buy_v, "buy", k) + order_costs(sell_v, "sell", k)
    gross = (exit_ - entry) * qty
    net = sell_v - buy_v - charges
    return {"gross": round(gross, 2), "net": round(net, 2), "charges": round(charges, 2),
            "slippage": round((buy_px - entry + exit_ - sell_px) * qty, 2),
            "net_pct": round(net / (entry * qty) * 100, 2) if qty else None}


def nearest_resistance(F: pd.DataFrame, t: int, above: float, lookback: int = C.RESISTANCE_LOOKBACK) -> float | None:
    """Nearest swing high (a high not exceeded 3 bars either side) above `above`, from the last year."""
    h = F["High"].to_numpy()[max(0, t - lookback):t - 2]
    if len(h) < 7:
        return None
    best = None
    for i in range(3, len(h) - 3):
        v = h[i]
        if v > above and v >= h[i - 3:i + 4].max():
            best = v if best is None else min(best, v)
    return float(best) if best is not None else None


def position_size(entry: float, stop: float, capital: float, risk_pct: float, max_exposure: float,
                  max_positions: int, lot: int = C.LOT_SIZE) -> dict:
    per = entry - stop
    if per <= 0:
        return {"qty": 0, "capital_required": 0, "risk_amount": 0, "limited_by": "invalid stop"}
    risk_amt = capital * risk_pct
    q_risk = math.floor(risk_amt / per / lot) * lot
    cap_pos = capital * max_exposure / max_positions
    q_cap = math.floor(cap_pos / entry / lot) * lot
    qty = max(0, min(q_risk, q_cap))
    return {"qty": int(qty), "capital_required": round(qty * entry, 2), "risk_amount": round(qty * per, 2),
            "limited_by": "risk" if q_risk <= q_cap else "max position size"}


def build(s: dict, F: pd.DataFrame, t: int) -> dict | None:
    sig = s["signal"]
    if sig == "FAILED_BREAKOUT":
        return None
    close, atr = s["close"], s.get("atr14") or 0
    if sig in ("PRE_BREAKOUT", "IN_BOX", "MOMENTUM"):
        entry, entry_note = s["trigger"], "buy only if price trades above this level"
    else:
        entry, entry_note = close, "buy at the next session's open (approx. today's close)"
    if sig == "RETEST":
        structure, s_note = max(s["box_bottom"], s["box_top"] * 0.97), "3% below the old box top"
    elif sig == "MOMENTUM":
        structure, s_note = float(F["Low"].iloc[max(0, t - 9):t + 1].min()), "10-day low"
    else:
        structure, s_note = s["box_bottom"], "box floor"
    atr_stop = entry - C.STOP_ATR_MULT * atr if atr else structure
    stop = max(structure, atr_stop)
    basis = s_note if stop == structure else f"{C.STOP_ATR_MULT}× ATR below entry (tighter than the {s_note})"
    if stop >= entry:
        return {"valid": False, "problem": "stop at or above entry"}
    stop_pct = (entry - stop) / entry
    res = nearest_resistance(F, t, entry * 1.003)
    atr_pct = (atr / close) if close else 0
    targets = []
    for i, tp in enumerate(C.TARGETS, 1):
        px = round(entry * (1 + tp), 2)
        flags = []
        if res is not None and res < px:
            flags.append(f"resistance at ₹{res:,.2f} before this target")
        if atr_pct and tp > C.TARGET_ATR_MULT * atr_pct:
            flags.append(f"stretch: {tp*100:.0f}% is more than {C.TARGET_ATR_MULT:.0f}× the daily ATR ({atr_pct*100:.1f}%)")
        rt = round_trip(entry, px, 100)
        targets.append({"n": i, "pct": tp * 100, "price": px, "rr": round((px - entry) / (entry - stop), 2),
                        "net_pct": rt["net_pct"], "status": "clear" if not flags else "caution", "flags": flags})
    size = position_size(entry, stop, C.PAPER_CAPITAL, C.RISK_PER_TRADE, C.MAX_EXPOSURE, C.MAX_POSITIONS)
    out = {"valid": True, "entry": round(entry, 2), "entry_note": entry_note, "stop": round(stop, 2),
           "stop_pct": round(stop_pct * 100, 2), "stop_basis": basis, "risk_per_share": round(entry - stop, 2),
           "targets": targets, "resistance": round(res, 2) if res else None,
           "resistance_note": f"nearest overhead swing high ₹{res:,.2f}" if res else "no overhead swing high in the last year",
           "rr_t2": targets[1]["rr"], "atr_pct": round(atr_pct * 100, 2), "default_size": size,
           "loss_at_stop_net_pct": round_trip(entry, stop, 100)["net_pct"]}
    if stop_pct > C.MAX_STOP_PCT:
        out["problem"] = f"stop {stop_pct*100:.1f}% away — too wide for 2–4% targets (max {C.MAX_STOP_PCT*100:.0f}%)"
    return out
