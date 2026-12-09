import numpy as np
import pandas as pd
import pytest

from scanner import config as C
from scanner.indicators import rvol
from scanner.signals import classify, prepare
from tests.conftest import bars, setup_series

CTX = {"rs_rank": 85, "rs_improving": True, "rs_n50_1m": 3.0}


def last(df, ctx=CTX):
    F = prepare(df)
    return classify(F, len(F) - 1, ctx)


def test_confirmed_breakout():
    s = last(setup_series(final=1760, final_vol=4))
    assert s["signal"] == "BREAKOUT", s["reasons"]
    assert s["box_top"] < 1760 and s["breakout_date"] == s["date"]
    assert not s["rejections"]


def test_weak_breakout_lists_missing_volume():
    s = last(setup_series(final=1730, final_vol=1.1))
    assert s["signal"] == "WEAK_BREAKOUT"
    assert any("volume" in r for r in s["reasons"])


def test_weak_breakout_when_rs_negative():
    s = last(setup_series(final=1730, final_vol=4), {**CTX, "rs_n50_1m": -2})
    assert s["signal"] == "WEAK_BREAKOUT"
    assert any("Nifty" in r for r in s["reasons"])


def test_chasing_breakout_is_rejected():
    s = last(setup_series(final=1850, final_vol=5))
    assert s["signal"] in ("BREAKOUT", "WEAK_BREAKOUT")
    assert any("chasing" in r for r in s["rejections"])


def test_failed_breakout():
    df = setup_series(final=1760, final_vol=4)
    tail = bars([1750, 1700, 1660], vols=[1e6] * 3, end=df.index[-1] + pd.offsets.BDay(3))
    s = last(pd.concat([df, tail]))
    assert s["signal"] == "FAILED_BREAKOUT"
    assert s["rejections"] == ["failed breakout"]


def test_retest_after_breakout():
    df = setup_series(final=1760, final_vol=4)
    top = 1700 * 1.008
    tail = bars([1745, 1730, 1722], vols=[8e5] * 3, end=df.index[-1] + pd.offsets.BDay(3), spread=0.004)
    s = last(pd.concat([df, tail]))
    assert s["signal"] == "RETEST", s
    assert s["low"] <= top * 1.02


def test_continuation_after_breakout():
    df = setup_series(final=1760, final_vol=4)
    tail = bars([1765, 1772, 1790], vols=[1.5e6] * 3, end=df.index[-1] + pd.offsets.BDay(3), spread=0.003)
    s = last(pd.concat([df, tail]))
    assert s["signal"] == "CONTINUATION"


def test_pre_breakout_requires_quality():
    df = setup_series(final=1690, final_vol=0.5)            # 1.4% under the top, quiet volume
    s = last(df)
    assert s["signal"] == "PRE_BREAKOUT", s.get("reasons")
    assert 0 <= -s["dist_to_top_pct"] <= 5
    weak = last(df, {**CTX, "rs_rank": 20})                  # same chart, poor RS → not pre-breakout
    assert weak["signal"] == "IN_BOX"
    assert any("RS rank" in r for r in weak["reasons"])


def test_sideways_without_trend_is_not_pre_breakout():
    rng = np.random.default_rng(3)
    c = 100 + rng.normal(0, 1.5, 320).cumsum() * 0.1     # flat, no uptrend
    s = last(bars(c))
    assert s is None or s["signal"] not in ("PRE_BREAKOUT", "BREAKOUT")


def test_no_lookahead():
    """Signals at day t must not change when later bars are added or altered."""
    df = setup_series(final=1760, final_vol=4)
    F1 = prepare(df)
    t = len(F1) - 1
    s1 = classify(F1, t, CTX)
    future = bars([1500, 1400, 2500, 900], end=df.index[-1] + pd.offsets.BDay(4))
    F2 = prepare(pd.concat([df, future]))
    s2 = classify(F2, t, CTX)
    for k in ("signal", "box_top", "box_bottom", "rvol", "ema20", "trigger"):
        assert s1[k] == s2[k], k


def test_rvol_definition():
    v = pd.Series([100.0] * 50 + [300.0])
    assert rvol(v, 50).iloc[-1] == pytest.approx(3.0)


def test_missing_data_and_short_history():
    df = setup_series(final=1760, final_vol=4)
    df.iloc[100:103, df.columns.get_loc("Close")] = np.nan     # gaps are dropped, not filled
    assert last(df) is not None
    assert last(df.tail(150)) is None                           # too little history → no signal
