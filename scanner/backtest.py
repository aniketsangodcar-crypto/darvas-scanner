"""Backtesting engine for the Darvas swing strategy.

No look-ahead:
  * signals use `signals.classify(F, t)` — the same function as the live scan — which reads rows ≤ t only
  * RS ranks, liquidity and the market regime on day t use data ≤ t
  * orders created at the close of day t fill at the OPEN of day t+1 (never at the signal close)
  * a bar that touches both the stop and a target counts as a stop
Costs: config.COSTS (STT, exchange, SEBI, stamp duty, GST, DP charge) + slippage on every fill.
Known biases (reported in the output): today's NSE universe (no delisted stocks → survivorship bias),
today's Nifty 500 sector membership, Yahoo split-adjusted prices (dividends not adjusted).
Parameters are fixed in config.py; the sensitivity grid shows robustness — nothing is optimised.
"""
from __future__ import annotations

import logging
import math
import os
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager

import numpy as np
import pandas as pd

from . import config as C
from . import plan as P
from . import regime as RG
from . import relstrength as RS
from .darvas import trail_stop
from .plan import order_costs
from .scoring import score
from .signals import classify, prepare

log = logging.getLogger("darvas.backtest")

# Module-level slots for the fork-based worker pool (see `_pool_run`): set once in the
# parent before the pool forks, so children share them via copy-on-write instead of each
# task re-pickling the full event table / per-symbol arrays over the IPC pipe.
_EV, _F_BY, _CAL = None, None, None


@contextmanager
def override(**kw):
    old = {k: getattr(C, k) for k in kw}
    for k, v in kw.items():
        setattr(C, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(C, k, v)


# ---------------------------------------------------------------- signals
def build_signals(raw: dict[str, pd.DataFrame], n50: pd.DataFrame, n500: pd.DataFrame | None,
                  vix: pd.DataFrame | None, smap: dict[str, str]) -> tuple[pd.DataFrame, dict, pd.Series, pd.DatetimeIndex]:
    cal = n50.index
    F_by = {}
    for s, df in raw.items():
        df = df[df.index.isin(cal)]
        if len(df) >= C.MIN_BARS:
            F_by[s] = prepare(df)
    close = pd.DataFrame({s: F["Close"] for s, F in F_by.items()}).reindex(cal)
    turn = pd.DataFrame({s: F["turnover_cr"] for s, F in F_by.items()}).reindex(cal)
    liquid = (turn >= C.MIN_TURNOVER_CR) & (close >= C.MIN_PRICE)
    ranks = RS.rank_matrix(close, liquid)
    e50 = pd.DataFrame({s: F["ema50"] for s, F in F_by.items()}).reindex(cal)
    e200 = pd.DataFrame({s: F["ema200"] for s, F in F_by.items()}).reindex(cal)
    valid = liquid & e200.notna()
    pct50 = ((close > e50) & valid).sum(axis=1) / valid.sum(axis=1).replace(0, np.nan) * 100
    pct200 = ((close > e200) & valid).sum(axis=1) / valid.sum(axis=1).replace(0, np.nan) * 100
    regime = RG.daily_series(n50["Close"], n500["Close"] if n500 is not None else None, pct50, pct200,
                             vix["Close"] if vix is not None else None)
    n50_r1m = n50["Close"] / n50["Close"].shift(21) - 1

    rows = []
    for s, F in F_by.items():
        ptop = F["pbox_top"].to_numpy()
        c = F["Close"].to_numpy()
        lo = F["Low"].to_numpy()
        bo = ~np.isnan(ptop) & (c > ptop * (1 + C.BREAKOUT_BUFFER))
        last_top = pd.Series(np.where(bo, ptop, np.nan), index=F.index).ffill(limit=C.BREAKOUT_LOOKBACK).to_numpy()
        retest = ~np.isnan(last_top) & (lo <= last_top * (1 + C.RETEST_ZONE)) & (c >= last_top) & ~bo
        cand = np.where(bo | retest)[0]
        jumps = np.abs(F["ret1"].to_numpy()) > C.MAX_ONE_DAY_MOVE
        liq_s = liquid[s].reindex(F.index).fillna(False).to_numpy()
        rk = ranks[s].reindex(F.index)
        rk_prev = rk.shift(21)
        for t in cand:
            if t < C.MIN_BARS or t >= len(F) - 1 or not liq_s[t]:
                continue
            if jumps[max(0, t - C.BOX_LOOKBACK):t + 1].any():
                continue
            day = F.index[t]
            r_now = rk.iat[t] if not np.isnan(rk.iat[t]) else 0
            ctx = {"rs_rank": r_now, "rs_improving": r_now > (rk_prev.iat[t] if not np.isnan(rk_prev.iat[t]) else 100) + 5,
                   "rs_n50_1m": (F["r1m"].iat[t] - n50_r1m.get(day, np.nan)) * 100 if not np.isnan(F["r1m"].iat[t]) else None}
            sig = classify(F, t, ctx)
            if not sig or sig["signal"] not in ("BREAKOUT", "WEAK_BREAKOUT", "RETEST"):
                continue
            reg = regime.get(day, "NEUTRAL")
            sc = score(sig, reg)
            only_volume_missing = sig["signal"] == "WEAK_BREAKOUT" and all("volume" in r for r in sig["reasons"])
            rows.append({"date": day, "symbol": s, "t": t, "signal": sig["signal"], "only_vol": only_volume_missing,
                         "rvol": sig.get("rvol") or 0, "score": sc["score"], "grade": sc["grade"],
                         "rejected": bool(sig["rejections"]), "regime": reg, "sector": smap.get(s, "Unclassified"),
                         "box_bottom": sig.get("box_bottom"), "box_top": sig.get("box_top"), "close": sig["close"],
                         "atr14": sig.get("atr14")})
    ev = pd.DataFrame(rows)
    return ev, F_by, regime, cal


# ---------------------------------------------------------------- simulation
def _plan(e, stop_mult):
    entry = e["close"]
    structure = max(e["box_bottom"], e["box_top"] * 0.97) if e["signal"] == "RETEST" else e["box_bottom"]
    stop = max(structure, entry - stop_mult * e["atr14"]) if e["atr14"] else structure
    return entry, stop


def simulate(ev: pd.DataFrame, F_by: dict, cal: pd.DatetimeIndex, start, end, min_rvol=None, stop_mult=None,
             min_score=None, skip_regimes=None) -> dict:
    min_rvol = C.MIN_RVOL if min_rvol is None else min_rvol
    stop_mult = C.STOP_ATR_MULT if stop_mult is None else stop_mult
    min_score = C.MIN_SCORE_TO_TRADE if min_score is None else min_score
    skip_regimes = C.BLOCK_ENTRIES_IN if skip_regimes is None else skip_regimes
    days = cal[(cal >= start) & (cal <= end)]
    if ev.empty or len(days) < 2:
        return {"trades": [], "equity": []}
    e = ev[(ev["date"] >= days[0]) & (ev["date"] <= days[-1])].copy()
    ok_sig = (e["signal"].isin(["BREAKOUT", "RETEST"]) | e["only_vol"]) & (e["rvol"] >= min_rvol) | (e["signal"] == "RETEST")
    e = e[ok_sig & ~e["rejected"] & (e["score"] >= min_score) & ~e["regime"].isin(skip_regimes)]
    by_day = {d: g.sort_values("score", ascending=False) for d, g in e.groupby("date")}
    arr = {s: (F.index, F["Open"].to_numpy(), F["High"].to_numpy(), F["Low"].to_numpy(), F["Close"].to_numpy(),
               F["ret1"].to_numpy()) for s, F in F_by.items()}
    pos_ix = {s: {d: i for i, d in enumerate(a[0])} for s, a in arr.items()}
    cash, cap = float(C.PAPER_CAPITAL), float(C.PAPER_CAPITAL)
    open_, pending, trades, curve = [], [], [], []
    slip = C.COSTS["slippage_pct"]

    def sell(p, qty, px, day, reason):
        nonlocal cash
        qty = min(qty, p["qty"])
        if qty <= 0:
            return
        fill = px * (1 - slip)
        ch = order_costs(fill * qty, "sell")
        p["pnl"] += (fill - p["entry"]) * qty - ch
        p["qty"] -= qty
        cash += fill * qty - ch
        if p["qty"] == 0:
            p["pnl"] -= p["buy_charges"]
            trades.append({"symbol": p["symbol"], "signal": p["signal"], "entry_date": str(p["entry_date"].date()),
                           "exit_date": str(day.date()), "entry": round(p["entry"], 2), "qty": p["qty0"],
                           "pnl": round(p["pnl"], 2), "ret_pct": round(p["pnl"] / (p["entry"] * p["qty0"]) * 100, 2),
                           "days": p["days"], "exit_reason": reason, "score": p["score"], "regime": p["regime"],
                           "anomaly": reason.startswith("data anomaly")})

    for di, day in enumerate(days):
        # fills at today's open
        for o in pending:
            ix = pos_ix[o["symbol"]].get(day)
            if ix is None:
                continue
            op = arr[o["symbol"]][1][ix]
            if op > o["entry"] * (1 + C.MAX_GAP_ABOVE_ENTRY) or op <= o["stop"]:
                continue
            fill = op * (1 + slip)
            eq = cash + sum(p["qty"] * p["last"] for p in open_)
            per = fill - o["stop"]
            qty = min(math.floor(eq * C.RISK_PER_TRADE / per), math.floor(eq * C.MAX_EXPOSURE / C.MAX_POSITIONS / fill),
                      math.floor(cash / fill)) if per > 0 else 0
            if qty <= 0:
                continue
            bc = order_costs(fill * qty, "buy")
            cash -= fill * qty + bc
            open_.append({**o, "entry": fill, "entry_date": day, "qty": qty, "qty0": qty, "buy_charges": bc, "pnl": 0.0,
                          "targets": [fill * (1 + x) for x in C.TARGETS], "hit": [], "days": 0, "last": fill})
        pending = []
        # manage positions
        still = []
        for p in open_:
            s = p["symbol"]
            ix = pos_ix[s].get(day)
            if ix is None:
                still.append(p)
                continue
            _, O, H, L, Cl, R = arr[s]
            if abs(R[ix]) > C.MAX_ONE_DAY_MOVE and day != p["entry_date"]:
                sell(p, p["qty"], Cl[ix - 1], day, "data anomaly (>35% one-day move) — exited at prior close")
                continue
            if L[ix] <= p["stop"]:
                sell(p, p["qty"], O[ix] if O[ix] < p["stop"] else p["stop"], day,
                     "stop-loss" if p["stop"] < p["entry"] else "trailing stop")
                continue
            for i, tp in enumerate(p["targets"]):
                if i in p["hit"] or H[ix] < tp:
                    continue
                q = p["qty"] if i == len(p["targets"]) - 1 else max(1, math.floor(p["qty0"] * C.PARTIALS[i]))
                sell(p, q, tp, day, f"target {i+1}")
                p["hit"].append(i)
                p["stop"] = max(p["stop"], p["entry"]) if i == 0 else max(p["stop"], p["targets"][0]) if i == 1 else p["stop"]
                if p["qty"] == 0:
                    break
            if p["qty"] == 0:
                continue
            p["last"] = Cl[ix]
            if day > p["entry_date"]:
                p["days"] += 1
            e0 = pos_ix[s][p["entry_date"]]
            if ix - e0 >= 2 * C.BOX_CONFIRM + 1:
                F = F_by[s]
                ns, box = trail_stop(F.iloc[e0:ix], p["stop"])
                if box and ns < Cl[ix]:
                    p["stop"] = ns
            if p["days"] >= C.TIME_STOP_DAYS:
                sell(p, p["qty"], Cl[ix], day, f"time stop ({C.TIME_STOP_DAYS} sessions)")
                continue
            still.append(p)
        open_ = still
        eq = cash + sum(p["qty"] * p["last"] for p in open_)
        curve.append((day, eq))
        # new orders for tomorrow
        if day in by_day and di < len(days) - 1:
            held = {p["symbol"] for p in open_}
            slots = C.MAX_POSITIONS - len(open_)
            secs = {}
            for p in open_:
                secs[p["sector"]] = secs.get(p["sector"], 0) + 1
            for _, r in by_day[day].iterrows():
                if slots <= 0:
                    break
                if r["symbol"] in held:
                    continue
                if r["sector"] != "Unclassified" and secs.get(r["sector"], 0) >= C.MAX_PER_SECTOR:
                    continue
                entry, stop = _plan(r, stop_mult)
                if stop >= entry or (entry - stop) / entry > C.MAX_STOP_PCT:
                    continue
                pending.append({"symbol": r["symbol"], "signal": r["signal"], "entry": entry, "stop": stop,
                                "score": r["score"], "regime": r["regime"], "sector": r["sector"]})
                held.add(r["symbol"])
                secs[r["sector"]] = secs.get(r["sector"], 0) + 1
                slots -= 1
    last = days[-1]
    for p in list(open_):
        ix = pos_ix[p["symbol"]].get(last)
        px = arr[p["symbol"]][4][ix] if ix is not None else p["last"]
        sell(p, p["qty"], px, last, "end of test")
    return {"trades": trades, "equity": curve, "capital": cap}


# ---------------------------------------------------------------- metrics
def _streaks(wins: list[bool]) -> tuple[int, int]:
    bw = bl = cw = cl = 0
    for w in wins:
        cw, cl = (cw + 1, 0) if w else (0, cl + 1)
        bw, bl = max(bw, cw), max(bl, cl)
    return bw, bl


def metrics(res: dict, bench: pd.Series | None) -> dict:
    tr = [t for t in res["trades"] if not t["anomaly"]]
    eq = pd.Series({d: v for d, v in res["equity"]}) if res["equity"] else pd.Series(dtype=float)
    out = {"trades": len(tr), "excluded_anomalies": len(res["trades"]) - len(tr)}
    if len(eq) > 1:
        yrs = (eq.index[-1] - eq.index[0]).days / 365.25
        dd = eq / eq.cummax() - 1
        out.update(start=str(eq.index[0].date()), end=str(eq.index[-1].date()),
                   total_return_pct=round((eq.iloc[-1] / eq.iloc[0] - 1) * 100, 2),
                   cagr_pct=round(((eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1) * 100, 2) if yrs > 0.2 else None,
                   max_drawdown_pct=round(dd.min() * 100, 2))
        m = eq.resample("ME").last()
        mret = m.pct_change()
        mret.iloc[0] = m.iloc[0] / eq.iloc[0] - 1
        out["monthly"] = [{"month": d.strftime("%Y-%m"), "ret_pct": round(v * 100, 2)} for d, v in mret.items()]
        wk = eq.resample("W-FRI").last()
        out["equity"] = [{"date": str(d.date()), "equity": round(v, 0)} for d, v in wk.items()]
        if bench is not None:
            b = bench.loc[eq.index[0]:eq.index[-1]].dropna()
            if len(b) > 1:
                bdd = b / b.cummax() - 1
                out["benchmark"] = {"name": "Nifty 500 buy & hold (price index, no dividends)",
                                    "total_return_pct": round((b.iloc[-1] / b.iloc[0] - 1) * 100, 2),
                                    "cagr_pct": round(((b.iloc[-1] / b.iloc[0]) ** (1 / yrs) - 1) * 100, 2) if yrs > 0.2 else None,
                                    "max_drawdown_pct": round(bdd.min() * 100, 2)}
                bw = (b / b.iloc[0] * eq.iloc[0]).resample("W-FRI").last()
                out["benchmark_equity"] = [{"date": str(d.date()), "equity": round(v, 0)} for d, v in bw.items()]
    if tr:
        pnl = np.array([t["pnl"] for t in tr])
        rets = np.array([t["ret_pct"] for t in tr])
        wins, losses = rets[pnl > 0], rets[pnl <= 0]
        gw, gl = pnl[pnl > 0].sum(), -pnl[pnl <= 0].sum()
        bw, bl = _streaks([p > 0 for p in pnl])
        reasons = pd.Series([t["exit_reason"].split(" (")[0] for t in tr]).value_counts().to_dict()
        out.update(winning=int((pnl > 0).sum()), losing=int((pnl <= 0).sum()),
                   win_rate_pct=round((pnl > 0).mean() * 100, 1),
                   avg_win_pct=round(float(wins.mean()), 2) if len(wins) else None,
                   avg_loss_pct=round(float(losses.mean()), 2) if len(losses) else None,
                   profit_factor=round(gw / gl, 2) if gl > 0 else None,
                   expectancy_pct=round(float(rets.mean()), 3), expectancy_rs=round(float(pnl.mean()), 0),
                   avg_holding_days=round(float(np.mean([t["days"] for t in tr])), 1),
                   max_consecutive_wins=bw, max_consecutive_losses=bl, exit_reasons=reasons)
    return out


def yearly(res: dict) -> list[dict]:
    eq = pd.Series({d: v for d, v in res["equity"]})
    if eq.empty:
        return []
    out = []
    tr = pd.DataFrame([t for t in res["trades"] if not t["anomaly"]])
    for y, g in eq.groupby(eq.index.year):
        prev = eq[eq.index.year < y]
        base = prev.iloc[-1] if len(prev) else g.iloc[0]
        t = tr[tr["entry_date"].str.startswith(str(y))] if len(tr) else tr
        out.append({"year": int(y), "ret_pct": round((g.iloc[-1] / base - 1) * 100, 2),
                    "max_drawdown_pct": round(((g / g.cummax()) - 1).min() * 100, 2), "trades": int(len(t)),
                    "win_rate_pct": round(float((t["pnl"] > 0).mean() * 100), 1) if len(t) else None,
                    "expectancy_pct": round(float(t["ret_pct"].mean()), 2) if len(t) else None})
    return out


def _sim_task(kw: dict) -> dict:
    """Worker body for the fork pool: reads ev/F_by/cal from module globals (inherited via
    copy-on-write fork, not re-sent), runs one independent simulate(), returns its trades/equity."""
    return simulate(_EV, _F_BY, _CAL, kw["start"], kw["end"], min_rvol=kw.get("min_rvol"),
                    stop_mult=kw.get("stop_mult"), min_score=kw.get("min_score"), skip_regimes=kw.get("skip_regimes"))


def _pool_run(tasks: list[dict], ev: pd.DataFrame, F_by: dict, cal: pd.DatetimeIndex) -> list[dict]:
    """Run independent `simulate()` calls in parallel across CPU cores via `fork` (Linux only —
    this is CI/server-side code, never the live scan). Each `simulate()` call only reads ev/F_by/cal
    and is otherwise independent, so results are identical to running them one at a time; this just
    uses the machine's other cores instead of leaving them idle. Falls back to a plain sequential
    loop if forking isn't available (e.g. a non-Linux dev machine) or there's only one core."""
    global _EV, _F_BY, _CAL
    n = os.cpu_count() or 1
    if n < 2 or len(tasks) < 2 or os.name != "posix":
        return [simulate(ev, F_by, cal, t["start"], t["end"], min_rvol=t.get("min_rvol"), stop_mult=t.get("stop_mult"),
                         min_score=t.get("min_score"), skip_regimes=t.get("skip_regimes")) for t in tasks]
    _EV, _F_BY, _CAL = ev, F_by, cal
    try:
        import multiprocessing as mp
        ctx = mp.get_context("fork")
        with ProcessPoolExecutor(max_workers=min(n, len(tasks)), mp_context=ctx) as ex:
            return list(ex.map(_sim_task, tasks))
    except Exception as e:  # noqa: BLE001 — any pool failure falls back to sequential, never fatal
        log.warning("parallel backtest pool failed (%s) — falling back to sequential", e)
        return [simulate(ev, F_by, cal, t["start"], t["end"], min_rvol=t.get("min_rvol"), stop_mult=t.get("stop_mult"),
                         min_score=t.get("min_score"), skip_regimes=t.get("skip_regimes")) for t in tasks]
    finally:
        _EV, _F_BY, _CAL = None, None, None


def advanced_metrics(res: dict) -> dict | None:
    """Sharpe/Sortino/Calmar/VaR/Omega from the equity curve via quantstats — purely additive,
    reads the already-computed equity curve and never touches simulate()'s order/sizing logic."""
    eq = pd.Series({d: v for d, v in res["equity"]}) if res.get("equity") else pd.Series(dtype=float)
    if len(eq) < 10:
        return None
    try:
        import quantstats as qs
        r = eq.pct_change().dropna()
        if r.std() == 0 or len(r) < 10:
            return None
        return {"sharpe": round(float(qs.stats.sharpe(r)), 2), "sortino": round(float(qs.stats.sortino(r)), 2),
                "calmar": round(float(qs.stats.calmar(r)), 2), "omega": round(float(qs.stats.omega(r)), 2),
                "var_95_pct": round(float(qs.stats.var(r)) * 100, 2), "ulcer_index": round(float(qs.stats.ulcer_index(eq)), 2)}
    except Exception as e:  # noqa: BLE001 — never let an optional metric break the run
        log.warning("quantstats metrics skipped: %s", e)
        return None


def run_all(raw, n50, n500, vix, smap, periods=(1, 3, 5)) -> dict:
    ev, F_by, regime, cal = build_signals(raw, n50, n500, vix, smap)
    end = cal[-1]
    first_ok = cal[min(len(cal) - 1, C.MIN_BARS)]
    bench = n500["Close"] if n500 is not None else n50["Close"]
    out = {"periods": {}, "events": int(len(ev)), "symbols": len(F_by)}
    kept = [y for y in periods if (start := max(end - pd.DateOffset(years=y), first_ok)) < end - pd.DateOffset(months=6)]
    starts = {y: max(end - pd.DateOffset(years=y), first_ok) for y in kept}
    results = _pool_run([{"start": starts[y], "end": end} for y in kept], ev, F_by, cal)
    for y, res in zip(kept, results):
        m = metrics(res, bench)
        m["requested_years"] = y
        m["full_history"] = bool(end - pd.DateOffset(years=y) >= first_ok)
        adv = advanced_metrics(res)
        if adv:
            m["advanced"] = adv
        if y == max(periods) or y == periods[-1]:
            m["recent_trades"] = res["trades"][-150:]
            out["yearly"] = yearly(res)
        out["periods"][f"{y}y"] = m
    longest = max([k for k in out["periods"]], key=lambda k: int(k[:-1]), default=None)
    if longest:
        start = pd.Timestamp(out["periods"][longest]["start"])
        combos = [(rv, sm) for rv in (1.5, 2.0, 2.5) for sm in (1.0, 1.2, 1.5)]
        tasks = [{"start": start, "end": end, "min_rvol": rv, "stop_mult": sm} for rv, sm in combos]
        tasks.append({"start": start, "end": end, "skip_regimes": ["BEARISH", "STRONG BEARISH"]})
        grid_results = _pool_run(tasks, ev, F_by, cal)
        *grid_res, filt_res = grid_results
        grid = []
        for (rv, sm), res in zip(combos, grid_res):
            m = metrics(res, None)
            grid.append({"min_rvol": rv, "stop_atr": sm, "trades": m["trades"], "win_rate_pct": m.get("win_rate_pct"),
                         "profit_factor": m.get("profit_factor"), "cagr_pct": m.get("cagr_pct"),
                         "max_drawdown_pct": m.get("max_drawdown_pct"), "default": rv == C.MIN_RVOL and sm == C.STOP_ATR_MULT})
        out["sensitivity"] = grid
        filt = metrics(filt_res, bench)
        out["regime_filter"] = {k: filt.get(k) for k in ("trades", "win_rate_pct", "profit_factor", "cagr_pct", "max_drawdown_pct")}
        reg_ev = ev[ev["date"] >= start].groupby("regime").size().to_dict() if len(ev) else {}
        out["signals_by_regime"] = reg_ev
    return out
