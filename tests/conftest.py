import numpy as np
import pandas as pd
import pytest


def bars(closes, vols=None, spread=0.008, end="2026-12-09", opens=None):
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]] if opens is None else np.asarray(opens, float)
    h = np.maximum(o, c) * (1 + spread)
    l = np.minimum(o, c) * (1 - spread)
    v = np.full(len(c), 1_000_000.0) if vols is None else np.asarray(vols, float)
    idx = pd.bdate_range(end=end, periods=len(c))
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v}, index=idx)


def setup_series(final=None, final_vol=9.0, box_vol=0.6, seed=1, n_up=240, n_box=45):
    """Uptrend, then a tight box (quiet volume), then an optional final bar."""
    rng = np.random.default_rng(seed)
    up = np.linspace(800, 1700, n_up) * (1 + rng.normal(0, 0.003, n_up))
    up[-1] = 1700
    box = 1660 + 30 * np.sin(np.linspace(0, 5 * np.pi, n_box)) + rng.normal(0, 4, n_box)
    closes = np.r_[up, box]
    vols = np.r_[np.full(n_up, 1e6), np.full(n_box, 1e6 * box_vol)]
    if final is not None:
        closes = np.r_[closes, final]
        vols = np.r_[vols, 1e6 * final_vol]
    return bars(closes, vols)


@pytest.fixture
def mk():
    return bars


@pytest.fixture
def setup():
    return setup_series
