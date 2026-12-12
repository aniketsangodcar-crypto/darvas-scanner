"""Regression test for the 2026-12-12 incident: an exact-date staleness check wrongly
excluded 2595/2615 symbols because per-symbol batch downloads landed one session behind
the separately-fetched index. `validate()` must honor config.STALE_DAYS as a tolerance,
not require an exact match."""
import pandas as pd

from scanner import config as C
from scanner import data as D


def _bars(n, last_date, start_price=100.0):
    idx = pd.bdate_range(end=last_date, periods=n)
    return pd.DataFrame({"Open": start_price, "High": start_price * 1.01, "Low": start_price * 0.99,
                         "Close": start_price, "Volume": 1_000_000}, index=idx)


def test_bar_exactly_on_session_is_usable():
    session = pd.Timestamp("2026-12-11")
    raw = {"A": _bars(C.MIN_BARS + 5, session)}
    good, excluded = D.validate(raw, session)
    assert "A" in good
    assert excluded["stale"]["count"] == 0


def test_bar_within_stale_days_tolerance_is_usable():
    # One session behind the index — the exact scenario that broke on 2026-12-12 when
    # per-symbol batches lagged the separately-downloaded index by a single day.
    session = pd.Timestamp("2026-12-11")
    lagged_last = session - pd.Timedelta(days=C.STALE_DAYS)
    raw = {"A": _bars(C.MIN_BARS + 5, lagged_last)}
    good, excluded = D.validate(raw, session)
    assert "A" in good
    assert excluded["stale"]["count"] == 0


def test_bar_beyond_stale_days_is_excluded():
    session = pd.Timestamp("2026-12-11")
    raw = {"A": _bars(C.MIN_BARS + 5, session - pd.Timedelta(days=C.STALE_DAYS + 5))}
    good, excluded = D.validate(raw, session)
    assert "A" not in good
    assert "A" in excluded["stale"]["examples"]


def test_bar_ahead_of_session_is_excluded():
    session = pd.Timestamp("2026-12-11")  # a Friday
    raw = {"A": _bars(C.MIN_BARS + 5, pd.Timestamp("2026-12-14"))}  # the following Monday
    good, excluded = D.validate(raw, session)
    assert "A" not in good
