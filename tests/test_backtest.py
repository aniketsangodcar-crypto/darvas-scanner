import numpy as np
import pandas as pd
import pytest

from scanner import backtest as BT
from scanner import config as C
from tests.conftest import bars, setup_series


def market(seed=0, n=30, length=700):
    rng = np.random.default_rng(seed)
    raw = {}
    for i in range(n):
        c = 100 * np.exp(np.cumsum(rng.normal(0.0007, 0.016, length)))
        raw[f"S{i:02d}"] = bars(c, vols=np.full(length, 6e5))
    # one deliberate Darvas breakout that then runs 5% (should hit all targets)
    s = setup_series(final=1760, final_vol=5)
    run = bars(np.r_[[1770, 1790, 1810, 1835, 1850, 1860]], vols=np.full(6, 2e6), end=s.index[-1] + pd.offsets.BDay(6))
    full = pd.concat([s, run])
    pad = length - len(full)
    early = bars(np.linspace(600, 800, pad), end=full.index[0] - pd.offsets.BDay(1))
    raw["WIN"] = pd.concat([early, full])
    n50 = bars(np.linspace(15000, 26000, length), end=raw["WIN"].index[-1])
    for k in list(raw):
        raw[k].index = n50.index
    return raw, n50


def test_backtest_runs_and_metrics_consistent():
    raw, n50 = market()
    with BT.override(MIN_SCORE_TO_TRADE=0):
        ev, F_by, regime, cal = BT.build_signals(raw, n50, n50, None, {})
        res = BT.simulate(ev, F_by, cal, cal[C.MIN_BARS], cal[-1])
    m = BT.metrics(res, n50["Close"])
    assert m["trades"] == m.get("winning", 0) + m.get("losing", 0)
    assert any(t["symbol"] == "WIN" for t in res["trades"])
    win = [t for t in res["trades"] if t["symbol"] == "WIN"][0]
    assert win["pnl"] > 0
    assert "benchmark" in m and m["max_drawdown_pct"] <= 0


def test_entry_is_next_open_not_signal_close():
    raw, n50 = market()
    with BT.override(MIN_SCORE_TO_TRADE=0):
        ev, F_by, regime, cal = BT.build_signals(raw, n50, n50, None, {})
        res = BT.simulate(ev, F_by, cal, cal[C.MIN_BARS], cal[-1])
    win = [t for t in res["trades"] if t["symbol"] == "WIN"][0]
    sig_day = ev[ev["symbol"] == "WIN"]["date"].min()
    assert pd.Timestamp(win["entry_date"]) > sig_day
    F = F_by["WIN"]
    nxt = F.index[F.index.get_loc(sig_day) + 1]
    assert win["entry"] == pytest.approx(F.loc[nxt, "Open"] * (1 + C.COSTS["slippage_pct"]), rel=1e-6)


def test_signals_do_not_change_with_future_data():
    raw, n50 = market()
    ev1, *_ = BT.build_signals(raw, n50, n50, None, {})
    cut = n50.index[-40]
    raw2 = {k: v.copy() for k, v in raw.items()}
    for v in raw2.values():
        v.loc[v.index > cut, ["Open", "High", "Low", "Close"]] *= 0.5     # rewrite the future
    ev2, *_ = BT.build_signals(raw2, n50, n50, None, {})
    a = ev1[ev1["date"] <= cut][["date", "symbol", "signal"]].reset_index(drop=True)
    b = ev2[ev2["date"] <= cut][["date", "symbol", "signal"]].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)


def test_stop_beats_target_on_same_bar():
    idx = pd.bdate_range(end="2026-12-09", periods=3)
    F = {"X": pd.DataFrame({"Open": [100, 100, 100], "High": [101, 101, 110], "Low": [99, 99, 90], "Close": [100, 100, 95],
                            "Volume": 1e6, "ret1": [0, 0, -0.05]}, index=idx)}
    ev = pd.DataFrame([{"date": idx[0], "symbol": "X", "t": 0, "signal": "BREAKOUT", "only_vol": False, "rvol": 3, "score": 90,
                        "grade": "Excellent", "rejected": False, "regime": "BULLISH", "sector": "Unclassified",
                        "box_bottom": 97, "box_top": 99, "close": 100, "atr14": 2}])
    res = BT.simulate(ev, F, idx, idx[0], idx[-1])
    t = res["trades"][0]
    assert t["exit_reason"] == "stop-loss" and t["pnl"] < 0


def test_streaks():
    assert BT._streaks([True, True, False, False, False, True]) == (2, 3)
