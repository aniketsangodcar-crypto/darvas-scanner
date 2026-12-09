"""python -m scanner.backtest_run — downloads 5 years of data and writes docs/data/backtest.json."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import backtest as BT
from . import config as C
from . import data as D
from . import sectors as SE
from .run import OUT, _json_default

log = logging.getLogger("darvas.backtest")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    t0 = time.time()
    n50 = D.series(C.INDEX_N50, C.BACKTEST_HISTORY)
    n500 = D.series(C.INDEX_N500, C.BACKTEST_HISTORY)
    vix = D.series(C.INDEX_VIX, C.BACKTEST_HISTORY)
    symbols, src = D.load_universe(OUT / "universe.csv")
    raw, stats = D.download(symbols, period=C.BACKTEST_HISTORY)
    raw = {s: df for s, df in raw.items() if len(df) >= C.MIN_BARS}
    smap = SE.load_map(OUT / "sector_map.csv")
    log.info("data ready: %d symbols in %.0fs", len(raw), time.time() - t0)
    res = BT.run_all(raw, n50, n500, vix, smap)
    res.update({
        "generated_ist": datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M"),
        "runtime_s": round(time.time() - t0),
        "data": {"universe_source": src, "symbols_with_history": len(raw), "download": stats,
                 "prices": "Yahoo Finance daily (split-adjusted, not dividend-adjusted)",
                 "history_start": str(n50.index[0].date()), "history_end": str(n50.index[-1].date())},
        "rules": {"signals": ["BREAKOUT", "RETEST"], "entry": "next session's open after a signal close",
                  "stop": f"tighter of box floor and {C.STOP_ATR_MULT}×ATR14 below entry; skip if wider than {C.MAX_STOP_PCT*100:.0f}%",
                  "targets": [f"{x*100:.0f}%" for x in C.TARGETS], "partials": "one third at each target",
                  "trailing": "breakeven after T1, T1 after T2, Darvas box-floor trail", "time_stop": f"{C.TIME_STOP_DAYS} sessions",
                  "sizing": f"{C.RISK_PER_TRADE*100:.1f}% of equity at risk, max {C.MAX_POSITIONS} positions, max {C.MAX_PER_SECTOR} per sector",
                  "min_score": C.MIN_SCORE_TO_TRADE, "min_rvol": C.MIN_RVOL, "costs": C.COSTS,
                  "same_day_stop_and_target": "treated as a stop (conservative)"},
        "biases": [
            "Survivorship bias: the universe is today's NSE list; companies delisted in the last 5 years are missing, which flatters results.",
            "Sector membership is today's Nifty 500 classification, applied to the past.",
            "Prices are split-adjusted but not dividend-adjusted; dividend gaps can trigger stops slightly early.",
            "Fills assume the opening price plus slippage is achievable; very illiquid opens may differ.",
            "Delivery % is not available historically, so the accumulation factor uses CMF and OBV only.",
        ],
    })
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "backtest.json").write_text(json.dumps(res, separators=(",", ":"), default=_json_default))
    p = res["periods"]
    for k, v in p.items():
        log.info("%s: trades %s win %s%% PF %s CAGR %s%% DD %s%% | bench %s", k, v.get("trades"), v.get("win_rate_pct"),
                 v.get("profit_factor"), v.get("cagr_pct"), v.get("max_drawdown_pct"), v.get("benchmark"))


if __name__ == "__main__":
    main()
