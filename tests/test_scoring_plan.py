import math

import numpy as np
import pandas as pd
import pytest

from scanner import config as C
from scanner import plan as P
from scanner import relstrength as RS
from scanner import regime as RG
from scanner.scoring import score
from scanner.signals import classify, prepare
from tests.conftest import bars, setup_series

CTX = {"rs_rank": 85, "rs_improving": True, "rs_n50_1m": 3.0}


def sig(final=1760, vol=4, ctx=CTX):
    df = setup_series(final=final, final_vol=vol)
    F = prepare(df)
    s = classify(F, len(F) - 1, ctx)
    s["plan"] = P.build(s, F, len(F) - 1)
    return s, F


def test_score_bounds_and_breakdown():
    s, _ = sig()
    r = score(s, "BULLISH")
    assert 0 <= r["score"] <= 100
    assert sum(c["points"] for c in r["components"].values()) == pytest.approx(r["score"], abs=0.6)
    assert set(r["components"]) == set(C.WEIGHTS)
    assert all(c["points"] <= c["max"] for c in r["components"].values())


def test_hard_rejection_overrides_score():
    s, _ = sig()
    s["rejections"] = ["insufficient liquidity"]
    r = score(s, "STRONG BULLISH")
    assert r["grade"] == "Avoid"


def test_weak_breakout_capped_and_bear_downgrade():
    s, _ = sig(final=1730, vol=1.1)
    assert score(s, "STRONG BULLISH")["grade"] in ("Watchlist", "Avoid")
    s2, _ = sig()
    bull, bear = score(s2, "STRONG BULLISH"), score(s2, "BEARISH")
    order = [g for _, g in C.GRADES]
    assert order.index(bear["grade"]) >= order.index(bull["grade"])


def test_weights_configurable():
    s, _ = sig()
    w = {k: 0 for k in C.WEIGHTS}
    w["volume"] = 100
    r = score(s, "BULLISH", w)
    assert r["components"]["volume"]["max"] == 100 and r["components"]["trend"]["points"] == 0


def test_delivery_missing_is_not_invented():
    s, _ = sig()
    r = score(s, "BULLISH")
    assert r["delivery_used"] is False and "N/A" in r["components"]["accumulation"]["basis"]
    s.update(delivery_pct=62.0, delivery_avg20=45.0)
    assert score(s, "BULLISH")["delivery_used"] is True


def test_position_size_formula():
    r = P.position_size(entry=100, stop=97, capital=1_000_000, risk_pct=0.01, max_exposure=1.0, max_positions=8)
    assert r["qty"] == min(math.floor(10000 / 3), math.floor(125000 / 100))
    assert r["limited_by"] == "max position size"
    r2 = P.position_size(entry=100, stop=90, capital=1_000_000, risk_pct=0.01, max_exposure=1.0, max_positions=8)
    assert r2["qty"] == 1000 and r2["risk_amount"] == 10000 and r2["limited_by"] == "risk"
    assert P.position_size(100, 101, 1e6, 0.01, 1, 8)["qty"] == 0


def test_stop_is_tighter_of_structure_and_atr():
    s, F = sig()
    pl = s["plan"]
    atr = s["atr14"]
    assert pl["stop"] == pytest.approx(max(s["box_bottom"], pl["entry"] - C.STOP_ATR_MULT * atr), abs=0.01)
    assert [t["price"] for t in pl["targets"]] == [round(pl["entry"] * (1 + x), 2) for x in C.TARGETS]
    assert pl["targets"][1]["rr"] == pytest.approx((pl["targets"][1]["price"] - pl["entry"]) / (pl["entry"] - pl["stop"]), abs=0.01)


def test_wide_stop_flagged():
    s, F = sig()
    s2 = dict(s, atr14=s["close"] * 0.2, box_bottom=s["close"] * 0.8)
    pl = P.build(s2, F, len(F) - 1)
    assert "too wide" in pl["problem"]


def test_costs_reasonable():
    rt = P.round_trip(1000, 1030, 100)
    # STT 0.1% each side + ~0.2% slippage + stamp/exchange/DP → net well below gross
    assert rt["gross"] == 3000
    assert 2300 < rt["net"] < 2800
    assert rt["charges"] > 200


def test_resistance_detected():
    c = np.r_[np.linspace(100, 150, 100), np.linspace(150, 120, 40), np.linspace(120, 140, 80)]
    F = prepare(bars(c, spread=0.0))
    res = P.nearest_resistance(F, len(F) - 1, 141)
    assert res == pytest.approx(150, rel=0.01)


def test_relative_strength():
    idx = pd.bdate_range(end="2026-12-09", periods=200)
    stock = pd.Series(np.linspace(100, 200, 200), index=idx)
    bench = pd.Series(np.linspace(100, 120, 200), index=idx)
    t = RS.relative_table(stock, {"n50": bench, "sector": None})
    exp = (200 / stock.iloc[-22] - 1 - (120 / bench.iloc[-22] - 1)) * 100
    assert t["rs_n50_1m"] == pytest.approx(exp, abs=0.01)
    assert t["rs_sector_1m"] is None
    mat = pd.DataFrame({"A": stock, "B": bench, "C": bench * 0.9 + 5})
    ranks = RS.rank_matrix(mat)
    assert ranks.iloc[-1]["A"] == 100


def test_regime_levels():
    idx = pd.bdate_range(end="2026-12-09", periods=300)
    up = pd.Series(np.linspace(100, 160, 300), index=idx)
    down = pd.Series(np.linspace(160, 100, 300), index=idx)
    good = {"pct_above_ema20": 75, "pct_above_ema50": 72, "pct_above_ema200": 70, "ad_ratio_10d": 1.5}
    bad = {"pct_above_ema20": 20, "pct_above_ema50": 22, "pct_above_ema200": 25, "ad_ratio_10d": 0.5}
    assert RG.classify(up, up, None, good)["level"] == "STRONG BULLISH"
    assert RG.classify(down, down, None, bad)["level"] == "STRONG BEARISH"
    r = RG.classify(up, None, None, {})
    assert "n500" in r["missing"]
