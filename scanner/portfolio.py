"""Paper portfolio v2 — no real orders are ever placed.

Life of a trade
  1. End-of-day: a qualifying signal (config.ENTRY_SIGNALS, score ≥ MIN_SCORE_TO_TRADE, not rejected, regime allowed,
     sector / correlation / slot limits respected) becomes a PENDING order for the next session.
  2. Next session: filled at the open (+ slippage) if the open is ≤ entry × (1 + MAX_GAP_ABOVE_ENTRY) and above the stop;
     otherwise cancelled. Quantity = equity × risk% ÷ (fill − stop), capped by max position size and cash.
  3. Every run: if the day's low touches the stop the rest is sold at the stop (or at the open on a gap down).
     Otherwise each target touched sells its share (PARTIALS). After T1 the stop moves to breakeven, after T2 to T1.
  4. End-of-day: Darvas trailing stop, time stop after TIME_STOP_DAYS sessions, equity curve point.
A bar that touches both the stop and a target is treated as a stop (conservative).
"""
from __future__ import annotations

import math
import uuid

import numpy as np
import pandas as pd

from . import config as C
from .darvas import trail_stop
from .plan import order_costs


def new_book() -> dict:
    return {"version": 2, "capital": C.PAPER_CAPITAL, "cash": float(C.PAPER_CAPITAL), "open": [], "closed": [],
            "pending": [], "cancelled": [], "equity_curve": [], "realised": 0.0}


def migrate(old: dict) -> dict:
    """v1 trades.json → v2 book. v1 open trades are re-sized with the v2 risk rule at their entry price."""
    book = new_book()
    for t in old.get("open", []):
        qty = max(1, math.floor(C.PAPER_CAPITAL * C.RISK_PER_TRADE / max(t["entry"] - t["stop"], 0.01)))
        qty = min(qty, math.floor(C.PAPER_CAPITAL / C.MAX_POSITIONS / t["entry"]))
        pos = _position(t["symbol"], "Unclassified", "BREAKOUT(v1)", None, None, t["entry_date"],
                        t["entry"], qty, t["stop"], [round(t["entry"] * (1 + p), 2) for p in C.TARGETS],
                        "migrated from v1 paper book")
        book["open"].append(pos)
        book["cash"] -= qty * t["entry"] + pos["charges"]
    book["legacy_closed"] = old.get("closed", [])
    return book


def _position(sym, sector, signal, score, grade, date, price, qty, stop, targets, note):
    return {"id": uuid.uuid4().hex[:8], "symbol": sym, "sector": sector, "signal": signal, "score": score, "grade": grade,
            "entry_date": date, "entry": round(price, 2), "qty_initial": int(qty), "qty": int(qty),
            "stop": round(stop, 2), "initial_stop": round(stop, 2), "targets": targets, "targets_hit": [],
            "exits": [], "last_price": round(price, 2), "sessions": 0, "stop_moves": [], "notes": note,
            "charges": round(order_costs(price * qty, "buy"), 2),
            "entry_charges_remaining": round(order_costs(price * qty, "buy"), 2), "realised": 0.0}


def _sell(book, p, qty, price, date, reason):
    qty = min(qty, p["qty"])
    if qty <= 0:
        return
    px = price * (1 - C.COSTS["slippage_pct"])
    ch = order_costs(px * qty, "sell")
    remaining_qty = p["qty"]
    # Older saved books only have the original total buy charge. Estimate the
    # unallocated balance pro-rata from the shares still open.
    entry_remaining = float(p.get("entry_charges_remaining",
                                  p.get("charges", 0.0) * remaining_qty / max(1, p.get("qty_initial", remaining_qty))))
    entry_charge = entry_remaining if qty == remaining_qty else entry_remaining * qty / remaining_qty
    pnl = (px - p["entry"]) * qty - ch - entry_charge
    p["exits"].append({"date": date, "qty": int(qty), "price": round(px, 2), "reason": reason,
                       "sell_charges": round(ch, 2), "entry_charges": round(entry_charge, 2), "pnl": round(pnl, 2)})
    p["qty"] -= qty
    p["entry_charges_remaining"] = max(0.0, round(entry_remaining - entry_charge, 6))
    p["realised"] = round(p["realised"] + pnl, 2)
    book["cash"] += px * qty - ch
    book["realised"] = round(book["realised"] + pnl, 2)
    if p["qty"] == 0:
        p["entry_charges_remaining"] = 0.0
        p["exit_date"], p["exit_reason"] = date, reason
        p["exit_price"] = round(sum(e["price"] * e["qty"] for e in p["exits"]) / p["qty_initial"], 2)
        p["ret_pct"] = round(p["realised"] / (p["entry"] * p["qty_initial"]) * 100, 2)
        p["holding_days"] = p["sessions"]


def equity(book, prices: dict[str, float]) -> float:
    return book["cash"] + sum(p["qty"] * prices.get(p["symbol"], p["last_price"]) for p in book["open"])


def _corr(a: pd.DataFrame, b: pd.DataFrame, n: int = 60) -> float | None:
    x = pd.concat([a["Close"].pct_change(), b["Close"].pct_change()], axis=1).dropna().tail(n)
    if len(x) < 30:
        return None
    return float(x.iloc[:, 0].corr(x.iloc[:, 1]))


def process(book: dict, F_by: dict[str, pd.DataFrame], session_date: str, eod: bool,
            candidates: list[dict], regime: str) -> list[dict]:
    """Updates the book in place; returns events (fills, cancels, stops, targets, exits) for alerts."""
    ev = []
    today = pd.Timestamp(session_date)

    # 1. fill or cancel pending orders created on an earlier session
    still = []
    for o in book["pending"]:
        F = F_by.get(o["symbol"])
        if pd.Timestamp(o["created"]) >= today or F is None or F.index[-1] != today:
            still.append(o)
            continue
        op = float(F["Open"].iloc[-1])
        if op > o["entry"] * (1 + C.MAX_GAP_ABOVE_ENTRY) or op <= o["stop"]:
            o.update(status="cancelled", cancel_date=session_date,
                     reason=f"opened at ₹{op:,.2f}, outside the fill range (≤ ₹{o['entry']*(1+C.MAX_GAP_ABOVE_ENTRY):,.2f} and above the stop)")
            book["cancelled"] = (book.get("cancelled", []) + [o])[-100:]
            ev.append({"type": "CANCELLED", **o})
            continue
        fill = op * (1 + C.COSTS["slippage_pct"])
        eq = equity(book, {})
        per = fill - o["stop"]
        qty = math.floor(eq * C.RISK_PER_TRADE / per) if per > 0 else 0
        qty = min(qty, math.floor(eq * C.MAX_EXPOSURE / C.MAX_POSITIONS / fill), math.floor(book["cash"] / fill))
        if qty <= 0:
            o.update(status="cancelled", cancel_date=session_date, reason="no cash or size too small")
            book["cancelled"] = (book.get("cancelled", []) + [o])[-100:]
            continue
        p = _position(o["symbol"], o["sector"], o["signal"], o["score"], o["grade"], session_date, fill, qty,
                      o["stop"], [round(fill * (1 + x), 2) for x in C.TARGETS], o["notes"])
        book["cash"] -= fill * qty + p["charges"]
        book["open"].append(p)
        ev.append({"type": "FILLED", **p})
    book["pending"] = still

    # 2. manage open positions on today's bar
    keep = []
    for p in book["open"]:
        F = F_by.get(p["symbol"])
        if F is None or F.index[-1] != today:
            keep.append(p)
            continue
        bar = F.iloc[-1]
        o_, h, l, c = (float(bar[k]) for k in ("Open", "High", "Low", "Close"))
        p["last_price"] = round(c, 2)
        if l <= p["stop"]:
            px = o_ if o_ < p["stop"] else p["stop"]
            _sell(book, p, p["qty"], px, session_date, "stop-loss" if p["stop"] <= p["entry"] else "trailing stop")
            ev.append({"type": "STOP", **p})
        else:
            for i, tp in enumerate(p["targets"]):
                if i in p["targets_hit"] or h < tp:
                    continue
                qty = p["qty"] if i == len(p["targets"]) - 1 else math.floor(p["qty_initial"] * C.PARTIALS[i])
                _sell(book, p, max(1, qty), tp, session_date, f"target {i+1} ({C.TARGETS[i]*100:.0f}%)")
                p["targets_hit"].append(i)
                ev.append({"type": "TARGET", "target": i + 1, **p})
                if i == 0:
                    p["stop"] = max(p["stop"], p["entry"])
                elif i == 1:
                    p["stop"] = max(p["stop"], p["targets"][0])
                if p["qty"] == 0:
                    break
        if p["qty"] > 0 and eod:
            if pd.Timestamp(p["entry_date"]) < today:
                p["sessions"] += 1
            since = F[F.index >= pd.Timestamp(p["entry_date"])].iloc[:-1]
            ns, box = trail_stop(since, p["stop"])
            if box and ns < c:
                p["stop_moves"].append({"date": session_date, "stop": ns})
                p["stop"] = ns
            if p["sessions"] >= C.TIME_STOP_DAYS:
                _sell(book, p, p["qty"], c, session_date, f"time stop ({C.TIME_STOP_DAYS} sessions)")
                ev.append({"type": "TIME_EXIT", **p})
        if p["qty"] > 0:
            keep.append(p)
        else:
            book["closed"].append(p)
    book["open"] = keep
    book["closed"] = book["closed"][-1000:]

    # 3. new pending orders (end of day only)
    if eod and C.TRACK_PAPER_TRADES and regime not in C.BLOCK_ENTRIES_IN:
        held = {p["symbol"] for p in book["open"]} | {o["symbol"] for o in book["pending"]}
        slots = C.MAX_POSITIONS - len(book["open"]) - len(book["pending"])
        sec_count: dict[str, int] = {}
        for p in book["open"] + book["pending"]:
            sec_count[p["sector"]] = sec_count.get(p["sector"], 0) + 1
        for s in sorted(candidates, key=lambda s: -s["score"]):
            if slots <= 0:
                break
            pl = s.get("plan") or {}
            if (s["signal"] not in C.ENTRY_SIGNALS or s["grade"] == "Avoid" or s["score"] < C.MIN_SCORE_TO_TRADE
                    or not pl.get("valid") or pl.get("problem") or s["symbol"] in held):
                continue
            sec = s.get("sector") or "Unclassified"
            if sec != "Unclassified" and sec_count.get(sec, 0) >= C.MAX_PER_SECTOR:
                continue
            corrs = [(p["symbol"], _corr(F_by[s["symbol"]], F_by[p["symbol"]])) for p in book["open"] if p["symbol"] in F_by]
            hi = [x for x in corrs if x[1] is not None and x[1] > C.MAX_CORRELATION]
            if hi:
                continue
            book["pending"].append({"symbol": s["symbol"], "sector": sec, "signal": s["signal"], "score": s["score"],
                                    "grade": s["grade"], "created": session_date, "entry": pl["entry"], "stop": pl["stop"],
                                    "notes": f"{s['signal']} · score {s['score']} ({s['grade']}) · " + "; ".join(s.get("reasons", [])[:2])})
            held.add(s["symbol"])
            sec_count[sec] = sec_count.get(sec, 0) + 1
            slots -= 1
            ev.append({"type": "PENDING", "symbol": s["symbol"], "entry": pl["entry"], "stop": pl["stop"], "score": s["score"]})

    # 4. equity curve & risk monitors
    prices = {p["symbol"]: p["last_price"] for p in book["open"]}
    eq = equity(book, prices)
    if eod:
        curve = [x for x in book["equity_curve"] if x["date"] != session_date]
        peak = max([x["equity"] for x in curve] + [book["capital"], eq])
        curve.append({"date": session_date, "equity": round(eq, 2), "cash": round(book["cash"], 2),
                      "invested": round(eq - book["cash"], 2), "drawdown_pct": round((eq / peak - 1) * 100, 2)})
        book["equity_curve"] = curve[-1500:]
    risk_open = sum(max(0.0, (p["last_price"] - p["stop"]) * p["qty"]) for p in book["open"])
    secs: dict[str, float] = {}
    for p in book["open"]:
        secs[p["sector"]] = secs.get(p["sector"], 0) + p["qty"] * p["last_price"]
    pairs = []
    syms = [p["symbol"] for p in book["open"] if p["symbol"] in F_by]
    for i in range(len(syms)):
        for j in range(i + 1, len(syms)):
            cc = _corr(F_by[syms[i]], F_by[syms[j]])
            if cc is not None:
                pairs.append({"a": syms[i], "b": syms[j], "corr": round(cc, 2)})
    closed = book["closed"]
    wins = [p for p in closed if p.get("realised", 0) > 0]
    book["summary"] = {
        "equity": round(eq, 2), "cash": round(book["cash"], 2), "invested": round(eq - book["cash"], 2),
        "exposure_pct": round((eq - book["cash"]) / eq * 100, 1) if eq else 0,
        "unrealised": round(sum((p["last_price"] - p["entry"]) * p["qty"] for p in book["open"]), 2),
        "realised": book["realised"], "return_pct": round((eq / book["capital"] - 1) * 100, 2),
        "open_risk": round(risk_open, 2), "open_risk_pct": round(risk_open / eq * 100, 2) if eq else 0,
        "sector_exposure": {k: round(v / eq * 100, 1) for k, v in secs.items()} if eq else {},
        "max_pair_correlation": max(pairs, key=lambda x: x["corr"]) if pairs else None,
        "closed": len(closed), "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "avg_ret_pct": round(float(np.mean([p["ret_pct"] for p in closed])), 2) if closed else None,
        "max_drawdown_pct": min([x["drawdown_pct"] for x in book["equity_curve"]], default=0.0),
    }
    return ev
