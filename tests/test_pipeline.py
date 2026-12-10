import json

import numpy as np
import pandas as pd

from scanner import portfolio as PF
from scanner.run import _json_default, _scale_partial_volume, snapshot
from tests.conftest import bars, setup_series


def universe(n=40, seed=0):
    rng = np.random.default_rng(seed)
    raw = {}
    for i in range(n):
        drift = rng.normal(0.0008, 0.0006)
        c = 100 * np.exp(np.cumsum(rng.normal(drift, 0.015, 286)))
        raw[f"S{i:02d}"] = bars(c, vols=np.full(286, 5e5 + i * 1e4))
    raw["TRENT"] = setup_series(final=1760, final_vol=4)
    raw["PREB"] = setup_series(final=1690, final_vol=0.5, seed=4)
    return raw


def test_snapshot_end_to_end():
    raw = universe()
    n50 = bars(np.linspace(20000, 26000, 286))
    n500 = bars(np.linspace(18000, 24000, 286))
    smap = {"TRENT": "Consumer Services", "PREB": "Consumer Services", **{f"S{i:02d}": "Information Technology" for i in range(20)}}
    book = PF.new_book()
    snap = snapshot(raw, n50, n500, None, {}, smap, {}, pd.Timestamp("2026-12-09 16:05"), "eod", book, {})
    sigs = {s["symbol"]: s for s in snap["stocks"]}
    assert sigs["TRENT"]["signal"] == "BREAKOUT"
    assert sigs["PREB"]["signal"] == "PRE_BREAKOUT"
    assert snap["regime"]["level"] in ("STRONG BULLISH", "BULLISH", "NEUTRAL", "BEARISH", "STRONG BEARISH")
    assert snap["regime"]["detail"]["volatility"]["source"].startswith("Nifty 50 realised")   # VIX missing → labelled fallback
    assert any(r["sector"] == "Information Technology" for r in snap["sectors"])
    assert len(snap["leaderboard"]) > 10
    for s in snap["stocks"]:
        assert 0 <= s["score"] <= 100 and s["grade"] in ("Excellent", "Strong", "Watchlist", "Avoid")
        if s["rejections"]:
            assert s["grade"] == "Avoid"
    # JSON-serialisable (what the dashboard reads)
    json.dumps({k: v for k, v in snap.items() if k != "F_by"}, default=_json_default)
    assert book["equity_curve"][-1]["equity"] == book["capital"]



def test_partial_volume_scaling_accepts_fractional_estimates():
    frame = bars(np.linspace(100, 120, 5), vols=np.array([1000, 1100, 1200, 1300, 500], dtype="int64"))
    scaled = _scale_partial_volume(frame, 0.4)
    assert scaled["Volume"].dtype == "float64"
    assert scaled["Volume"].iloc[-1] == 1250.0
    assert frame["Volume"].iloc[-1] == 500  # original input remains unchanged
