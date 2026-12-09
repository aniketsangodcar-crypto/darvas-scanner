import numpy as np
import pandas as pd
import pytest

from scanner import config as C
from scanner.darvas import box_arrays, box_at_reference, session_fraction, trail_stop
from tests.conftest import bars


@pytest.mark.parametrize("seed", range(6))
def test_vectorised_box_matches_reference(seed):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, 400)))
    df = bars(c)
    b = box_arrays(df["High"].to_numpy(), df["Low"].to_numpy())
    found = 0
    for t in range(len(df)):
        ref = box_at_reference(df["High"].to_numpy(), df["Low"].to_numpy(), t)
        if ref is None:
            assert np.isnan(b["top"][t])
        else:
            found += 1
            assert b["top"][t] == pytest.approx(ref["top"])
            assert b["bottom"][t] == pytest.approx(ref["bottom"])
            assert b["length"][t] == ref["length"]
            assert b["start"][t] == ref["start"]
    assert found > 0


def test_box_is_classic_floor_after_top(setup):
    df = setup()
    b = box_arrays(df["High"].to_numpy(), df["Low"].to_numpy())
    t = len(df) - 1
    assert not np.isnan(b["top"][t])
    start = int(b["start"][t])
    # floor is the lowest low from the top day onward, not including the run-up before it
    assert b["bottom"][t] == pytest.approx(df["Low"].iloc[start:].min())
    assert b["depth"][t] < 0.08


def test_new_high_today_means_no_box(setup):
    df = setup(final=1800)
    b = box_arrays(df["High"].to_numpy(), df["Low"].to_numpy())
    assert np.isnan(b["top"][-1])


def test_box_needs_three_day_hold():
    base = np.r_[np.linspace(50, 100, 100), [99, 98, 97, 96, 95]]
    held = bars(np.r_[base, [96.5, 97, 97.5, 97]], spread=0.0)       # floor 95 set 4 bars ago, untouched since
    b = box_arrays(held["High"].to_numpy(), held["Low"].to_numpy())
    assert b["bottom"][-1] == pytest.approx(95)
    fresh = bars(np.r_[base, [96.5, 97]], spread=0.0)                # floor set only 2 bars ago (low of 96.5 bar opens at 95)
    b2 = box_arrays(fresh["High"].to_numpy(), fresh["Low"].to_numpy())
    assert np.isnan(b2["top"][-1])


def test_trail_stop_raises_only():
    c = np.r_[np.linspace(100, 120, 8), [119, 118, 117, 118, 119, 118, 117.5, 118.5]]
    df = bars(c, spread=0.0)
    ns, box = trail_stop(df, 100.0)
    assert box and ns > 100
    ns2, box2 = trail_stop(df, 200.0)
    assert ns2 == 200.0 and box2 is None


def test_volume_curve_is_u_shaped():
    t = pd.Timestamp("2026-12-09 09:45")
    assert session_fraction(t, True) > (30 / 375)          # more than linear in the morning
    assert session_fraction(pd.Timestamp("2026-12-09 16:00"), True) == 1.0
    assert session_fraction(t, False) == 1.0
