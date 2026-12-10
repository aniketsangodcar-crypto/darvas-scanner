"""Entry point: python -m scanner.run [--mode auto|intraday|eod]

Intraday runs  → live scan on the partial day bar; alerts; paper stops/targets that have actually traded.
EOD run        → signals on the closing price, new paper orders for the next open, trailing/time stops,
                 equity curve, history, AI summaries.
`snapshot()` is pure (no network) so the whole pipeline is tested offline.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import config as C
from . import plan as P
from . import portfolio as PF
from . import regime as RG
from . import relstrength as RS
from . import scoring as SC
from . import sectors as SE
from .darvas import session_fraction
from .signals import classify, prepare

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
SITE = os.getenv("SITE_URL", "https://aniketsangodcar-crypto.github.io/darvas-scanner/")
log = logging.getLogger("darvas")

ROW_KEYS = ["symbol", "signal", "score", "grade", "close", "change_pct", "sector", "sector_strength", "box_top",
            "box_bottom", "box_days", "box_depth_pct", "dist_to_top_pct", "trigger", "rvol", "contraction",
            "tightening", "touches", "rs_rank", "rs_improving", "turnover_cr", "delivery_pct", "breakout_date",
            "failed_date", "extension_pct"]


def _load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return default


def _save(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(",", ":"), default=_json_default))


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return str(o)


def _clean_num(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, float):
            out[k] = None if (np.isnan(v) or np.isinf(v)) else round(v, 4)
        else:
            out[k] = v
    return out


def _scale_partial_volume(df: pd.DataFrame, frac: float) -> pd.DataFrame:
    """Estimate full-session volume without assigning a float into an integer column."""
    out = df.copy()
    if out.empty or "Volume" not in out.columns or frac <= 0:
        return out
    out["Volume"] = pd.to_numeric(out["Volume"], errors="coerce").astype("float64")
    out.loc[out.index[-1], "Volume"] = float(out["Volume"].iloc[-1]) / frac
    return out


def snapshot(raw: dict[str, pd.DataFrame], n50: pd.DataFrame, n500: pd.DataFrame | None, vix: pd.DataFrame | None,
             sector_idx: dict[str, pd.DataFrame], smap: dict[str, str], delivery: dict, now: pd.Timestamp,
             mode: str, book: dict, memory: dict) -> dict:
    session = n50.index[-1]
    session_s = str(session.date())
    eod = mode == "eod"
    live = (session.date() == now.date()) and not eod
    frac = session_fraction(now, live)

    # ---- prepare usable stocks (scale today's partial volume to a full-day estimate) ----
    F_by: dict[str, pd.DataFrame] = {}
    for s, df in raw.items():
        if live and frac < 1:
            df = _scale_partial_volume(df, frac)
        F_by[s] = prepare(df)
    liquid = {s for s, F in F_by.items()
              if F["Close"].iat[-1] >= C.MIN_PRICE and (F["turnover_cr"].iat[-1] or 0) >= C.MIN_TURNOVER_CR}

    # ---- relative strength ranks (today and 21 sessions ago) ----
    close_mat = pd.DataFrame({s: F_by[s]["Close"] for s in F_by}).sort_index().tail(170)
    turn_mat = pd.DataFrame({s: F_by[s]["turnover_cr"] for s in F_by}).reindex(close_mat.index)
    liquid_mat = (turn_mat >= C.MIN_TURNOVER_CR) & (close_mat >= C.MIN_PRICE)
    ranks = RS.rank_matrix(close_mat, liquid_mat)
    rank_now = ranks.iloc[-1].dropna().to_dict()
    rank_prev = ranks.iloc[-22].dropna().to_dict() if len(ranks) > 22 else {}

    # ---- regime ----
    br = RG.breadth(F_by, liquid)
    reg = RG.classify(n50["Close"], n500["Close"] if n500 is not None else None,
                      vix["Close"] if vix is not None else None, br)
    regime = reg["level"]

    # ---- sectors ----
    idx_closes = {tk: df["Close"] for tk, df in sector_idx.items() if df is not None}
    sec_rows, sec_series = SE.table(smap, {s: F_by[s]["Close"] for s in liquid}, idx_closes,
                                    n500["Close"] if n500 is not None else None, rank_now)
    sec_strength = {r["sector"]: r["strength"] for r in sec_rows}

    # ---- classify, score, plan ----
    benches_base = {"n50": n50["Close"], "n500": n500["Close"] if n500 is not None else None}
    stocks = []
    for s in sorted(liquid):
        F = F_by[s]
        t = len(F) - 1
        rs_tab = RS.relative_table(F["Close"], {**benches_base, "sector": sec_series.get(smap.get(s))})
        ctx = {"rs_rank": rank_now.get(s, 0), "rs_improving": rank_now.get(s, 0) > rank_prev.get(s, 100) + 5,
               "rs_n50_1m": rs_tab.get("rs_n50_1m")}
        sig = classify(F, t, ctx)
        if not sig:
            continue
        sig["symbol"] = s
        sig["sector"] = smap.get(s, "Unclassified")
        sig["sector_strength"] = sec_strength.get(sig["sector"], "n/a")
        sig.update(rs_tab)
        sig.update(delivery.get(s, {}))
        sig["plan"] = P.build(sig, F, t)
        if sig["plan"] and sig["plan"].get("problem") and sig["signal"] in ("BREAKOUT", "RETEST", "CONTINUATION", "PRE_BREAKOUT", "MOMENTUM"):
            sig["rejections"].append(sig["plan"]["problem"])
        sig.update(SC.score(sig, regime))
        stocks.append(_clean_num(sig))
    stocks.sort(key=lambda x: -x["score"])

    # ---- RS leaderboard ----
    board = []
    for s in sorted(rank_now, key=lambda x: -rank_now[x])[:60]:
        F = F_by[s]
        rs_tab = RS.relative_table(F["Close"], {**benches_base, "sector": sec_series.get(smap.get(s))})
        board.append({"symbol": s, "rs_rank": round(rank_now[s], 1), "rs_rank_prev": round(rank_prev.get(s, np.nan), 1)
                      if s in rank_prev else None, "sector": smap.get(s, "Unclassified"),
                      "close": round(float(F["Close"].iat[-1]), 2), **rs_tab})

    # ---- paper portfolio ----
    events = PF.process(book, F_by, session_s, eod, stocks, regime) if C.TRACK_PAPER_TRADES else []

    return {"session": session_s, "live": live, "volume_fraction": round(frac, 3), "regime": reg, "breadth": br,
            "sectors": sec_rows, "stocks": stocks, "leaderboard": board, "events": events, "F_by": F_by,
            "liquid": len(liquid), "prepared": len(F_by)}


def write_charts(F_by, symbols, out_dir: Path, bars: int = 130) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json"):
        old.unlink()
    n = 0
    for s in sorted(symbols):
        F = F_by.get(s)
        if F is None:
            continue
        d = F.tail(bars)
        payload = {"d": [x.strftime("%Y-%m-%d") for x in d.index],
                   **{k[0].lower(): [round(float(v), 2) for v in d[k]] for k in ("Open", "High", "Low", "Close")},
                   "v": [int(v) if v == v else 0 for v in d["Volume"]],
                   "e20": [round(float(v), 2) if v == v else None for v in d["ema20"]],
                   "e50": [round(float(v), 2) if v == v else None for v in d["ema50"]]}
        (out_dir / f"{s}.json").write_text(json.dumps(payload, separators=(",", ":")))
        n += 1
    return n


def main() -> None:
    from . import alerts as AL
    from . import analyst as AN
    from . import data as D
    from . import delivery as DL

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="auto", choices=["auto", "intraday", "eod"])
    a = ap.parse_args()
    now = pd.Timestamp(datetime.now(IST)).tz_localize(None)
    mode = a.mode if a.mode != "auto" else ("eod" if (now.hour, now.minute) >= C.EOD_AFTER else "intraday")

    n50 = D.index_bars()
    refresh_only = n50.index[-1].date() != now.date()
    if refresh_only:
        # Market closed today: rebuild the site from the last session (so a new backtest or code change is
        # published) without touching the paper book, alert memory or history.
        log.info("No session today (%s); refreshing from last session %s (read-only).", now.date(), n50.index[-1].date())
        mode = "eod"
    session = n50.index[-1]
    n500 = D.series(C.INDEX_N500)
    vix = D.series(C.INDEX_VIX)
    sec_idx = {tk: D.series(tk) for tk in set(SE.tickers().values())}
    smap = SE.load_map(OUT / "sector_map.csv")
    symbols, uni_src = D.load_universe(OUT / "universe.csv")
    raw, dl_stats = D.download(symbols)
    good, excluded = D.validate(raw, session)
    trade_days = list(reversed(n50.index[-21:]))
    delivery, dlv_status = DL.fetch(trade_days)

    book = _load(OUT / "portfolio.json", None)
    if book is None:
        legacy = _load(OUT / "trades.json", None)
        book = PF.migrate(legacy) if legacy else PF.new_book()
    memory = _load(OUT / "alerted.json", {})
    if any(not isinstance(v, str) for v in memory.values()):
        memory = {}   # v1 format

    import copy
    work_book = copy.deepcopy(book) if refresh_only else book
    snap = snapshot(good, n50, n500, vix, sec_idx, smap, delivery, now, mode, work_book, memory)
    if refresh_only:
        snap["events"] = []
    stocks = snap["stocks"]

    if refresh_only:
        alerts, alert_status = [], {"telegram": "skipped (market closed)", "email": "skipped (market closed)", "count": 0}
    else:
        alerts, memory = AL.collect(stocks, snap["events"], memory, snap["session"], snap["live"])
        alert_status = AL.send(alerts, SITE)

    research = _load(OUT / "research.json", {"summaries": {}})
    if mode == "eod":
        short = [s for s in stocks if s["grade"] in ("Excellent", "Strong", "Watchlist")
                 and s["signal"] in ("PRE_BREAKOUT", "BREAKOUT", "RETEST", "CONTINUATION", "MOMENTUM")]
        research = AN.summarise(short, snap["regime"]["level"], use_ai=True)
        research["date"] = snap["session"]
    else:
        live_short = [s for s in stocks if s["symbol"] not in research.get("summaries", {})][:40]
        for s in live_short:
            research.setdefault("summaries", {})[s["symbol"]] = AN.template(s, snap["regime"]["level"])

    counts = {}
    for s in stocks:
        counts[s["signal"]] = counts.get(s["signal"], 0) + 1
    latest = {
        "version": 2, "generated_ist": now.strftime("%Y-%m-%d %H:%M"), "session_date": snap["session"],
        "mode": "End of day (confirmed)" if mode == "eod" else "Intraday (live, unconfirmed)",
        "volume_fraction": snap["volume_fraction"], "regime": snap["regime"], "counts": counts,
        "stocks": stocks[:C.MAX_ROWS], "leaderboard": snap["leaderboard"], "sectors": snap["sectors"],
        "failed_recent": [{k: s.get(k) for k in ("symbol", "breakout_date", "failed_date", "close", "box_top", "sector")}
                          for s in stocks if s["signal"] == "FAILED_BREAKOUT"][:20],
        "health": {"universe": len(symbols), "universe_source": uni_src, "downloaded": dl_stats, "usable": len(good),
                   "excluded": excluded, "liquid": snap["liquid"], "delivery": dlv_status,
                   "indices": {"nifty50": True, "nifty500": n500 is not None, "india_vix": vix is not None,
                               "sector_indices_loaded": sorted(k for k, v in sec_idx.items() if v is not None),
                               "sector_indices_missing": sorted(k for k, v in sec_idx.items() if v is None)},
                   "sector_map": {"stocks": len(smap), "source": "NSE Nifty 500 list" if smap else "unavailable"},
                   "price_source": "Yahoo Finance via yfinance (split-adjusted, not dividend-adjusted; ~15 min delayed intraday)",
                   "alerts": alert_status, "ai": research.get("ai")},
        "config": {"min_rvol": C.MIN_RVOL, "targets": C.TARGETS, "max_stop_pct": C.MAX_STOP_PCT, "weights": C.WEIGHTS,
                   "capital": C.PAPER_CAPITAL, "risk_per_trade": C.RISK_PER_TRADE, "max_positions": C.MAX_POSITIONS,
                   "max_exposure": C.MAX_EXPOSURE, "costs": C.COSTS, "time_stop_days": C.TIME_STOP_DAYS},
    }
    if refresh_only:
        latest["note"] = f"Market closed on {now.date()} — showing the last session ({snap['session']})."
        latest["generated_ist"] = now.strftime("%Y-%m-%d %H:%M")
    _save(OUT / "latest.json", latest)
    _save(OUT / "research.json", research)
    if not refresh_only:
        _save(OUT / "portfolio.json", book)
        _save(OUT / "alerted.json", memory)
    if mode == "eod" and not refresh_only:
        hist = [h for h in _load(OUT / "history.json", []) if h.get("date") != snap["session"]]
        hist.append({"date": snap["session"], "regime": snap["regime"]["level"], "counts": counts,
                     "breakouts": [{k: s.get(k) for k in ("symbol", "close", "box_top", "rvol", "score", "grade")}
                                   for s in stocks if s["signal"] == "BREAKOUT"],
                     "failed": [s["symbol"] for s in stocks if s["signal"] == "FAILED_BREAKOUT"]})
        _save(OUT / "history.json", hist[-250:])
    chart_syms = ({s["symbol"] for s in latest["stocks"]} | {b["symbol"] for b in snap["leaderboard"]}
                  | {p["symbol"] for p in book["open"]} | {p["symbol"] for p in book["closed"][-40:]}
                  | {o["symbol"] for o in book["pending"]})
    log.info("charts written: %d", write_charts(snap["F_by"], chart_syms, OUT / "charts"))
    log.info("session %s | regime %s | %s | alerts %s", snap["session"], snap["regime"]["level"], counts, alert_status)


if __name__ == "__main__":
    main()
