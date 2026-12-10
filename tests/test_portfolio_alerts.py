import numpy as np
import pandas as pd
import pytest

from scanner import alerts as AL
from scanner import analyst as AN
from scanner import config as C
from scanner import data as D
from scanner import portfolio as PF
from scanner.signals import prepare
from tests.conftest import bars


def frame(rows, end="2026-12-09"):
    """rows: list of (open, high, low, close)."""
    idx = pd.bdate_range(end=end, periods=len(rows))
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=idx)
    df["Volume"] = 1e6
    return prepare(df)


def base_rows(n=230, px=100.0):
    return [(px, px * 1.005, px * 0.995, px)] * n


def cand(entry=100.0, stop=97.0, score=80):
    return {"symbol": "AAA", "signal": "BREAKOUT", "score": score, "grade": "Strong", "sector": "IT",
            "reasons": ["test"], "plan": {"valid": True, "entry": entry, "stop": stop}}


def test_pending_fill_targets_breakeven_and_stop():
    book = PF.new_book()
    d0 = base_rows()
    F = {"AAA": frame(d0)}
    PF.process(book, F, str(F["AAA"].index[-1].date()), True, [cand()], "BULLISH")
    assert len(book["pending"]) == 1 and not book["open"]
    # next day: opens at 100.5 → filled; high 102.6 hits T1 (2%) only
    d1 = d0 + [(100.5, 102.9, 100.0, 102.0)]
    F = {"AAA": frame(d1, end=(F["AAA"].index[-1] + pd.offsets.BDay(1)))}
    ev = PF.process(book, F, str(F["AAA"].index[-1].date()), True, [], "BULLISH")
    types = [e["type"] for e in ev]
    assert "FILLED" in types and "TARGET" in types
    p = book["open"][0]
    assert p["qty"] < p["qty_initial"] and p["stop"] >= p["entry"]           # breakeven after T1
    # next day: falls through breakeven → rest stopped out, trade still profitable-ish
    d2 = d1 + [(101.0, 101.2, 99.0, 99.5)]
    F = {"AAA": frame(d2, end=(F["AAA"].index[-1] + pd.offsets.BDay(1)))}
    ev = PF.process(book, F, str(F["AAA"].index[-1].date()), True, [], "BULLISH")
    assert not book["open"] and book["closed"][0]["exit_reason"] in ("trailing stop", "stop-loss")
    assert len(book["equity_curve"]) == 3


def test_partial_exits_allocate_entry_charges_pro_rata():
    book = PF.new_book()
    p = PF._position("AAA", "IT", "BREAKOUT", 80, "Strong", "2026-12-01",
                     100.0, 10, 95.0, [102.0, 103.0, 104.0], "test")
    book["open"].append(p)
    original_buy_charges = p["charges"]

    PF._sell(book, p, 4, 102.0, "2026-12-02", "target 1")
    first = p["exits"][0]
    assert first["entry_charges"] == pytest.approx(original_buy_charges * 0.4, abs=0.01)
    assert p["entry_charges_remaining"] == pytest.approx(original_buy_charges * 0.6, abs=0.01)
    assert p["realised"] == pytest.approx(first["pnl"], abs=0.01)
    assert book["realised"] == pytest.approx(first["pnl"], abs=0.01)

    PF._sell(book, p, 6, 103.0, "2026-12-03", "final exit")
    assert p["qty"] == 0
    assert p["entry_charges_remaining"] == 0
    assert p["realised"] == pytest.approx(sum(x["pnl"] for x in p["exits"]), abs=0.01)
    assert book["realised"] == pytest.approx(p["realised"], abs=0.01)
    assert sum(x["entry_charges"] for x in p["exits"]) == pytest.approx(original_buy_charges, abs=0.01)


def test_gap_up_cancels_order():
    book = PF.new_book()
    d0 = base_rows()
    F = {"AAA": frame(d0)}
    PF.process(book, F, str(F["AAA"].index[-1].date()), True, [cand()], "BULLISH")
    d1 = d0 + [(110.0, 111, 109, 110)]
    F = {"AAA": frame(d1, end=(F["AAA"].index[-1] + pd.offsets.BDay(1)))}
    ev = PF.process(book, F, str(F["AAA"].index[-1].date()), True, [], "BULLISH")
    assert [e["type"] for e in ev] == ["CANCELLED"] and not book["open"]


def test_risk_based_quantity_and_limits():
    book = PF.new_book()
    d0 = base_rows()
    F = {"AAA": frame(d0)}
    PF.process(book, F, str(F["AAA"].index[-1].date()), True, [cand(stop=90)], "STRONG BEARISH")
    assert not book["pending"]                                      # entries blocked in a strong bear market
    PF.process(book, F, str(F["AAA"].index[-1].date()), True, [cand(score=60)], "BULLISH")
    assert not book["pending"]                                      # below minimum score


def test_migrate_v1():
    old = {"open": [{"symbol": "X", "entry_date": "2026-12-01", "entry": 100, "stop": 95}], "closed": []}
    b = PF.migrate(old)
    assert b["open"][0]["qty"] > 0 and b["cash"] < C.PAPER_CAPITAL


def test_alert_dedup():
    s = {"symbol": "AAA", "signal": "BREAKOUT", "score": 80, "grade": "Strong", "breakout_date": "2026-12-09",
         "close": 101, "plan": {"entry": 101, "stop": 98, "targets": []}}
    mem = {}
    a1, mem = AL.collect([s], [], mem, "2026-12-09", True)
    a2, mem = AL.collect([s], [], mem, "2026-12-09", False)
    assert len(a1) == 1 and a2 == []
    f = dict(s, signal="FAILED_BREAKOUT", grade="Avoid")
    a3, mem = AL.collect([f], [], mem, "2026-12-10", False)
    assert len(a3) == 1                                             # failure of an alerted breakout is reported
    a4, _ = AL.collect([dict(f, symbol="ZZZ")], [], {}, "2026-12-10", False)
    assert a4 == []                                                 # never-alerted failure is not spam


def test_analyst_rejects_invented_numbers():
    allowed = AN._numbers({"price": 1234.5, "stop": 1200})
    assert AN._grounded("Price 1,234.50 with stop 1200.", allowed)
    assert not AN._grounded("Price 1234.5, P/E of 37.2.", allowed)


def test_validate_excludes_bad_data():
    good = bars(np.linspace(100, 150, 300))
    split = bars(np.r_[np.linspace(100, 150, 200), np.linspace(75, 80, 100)])   # unadjusted 1:2 split
    stale = bars(np.linspace(100, 150, 300), end="2026-12-01")
    short = bars(np.linspace(100, 150, 100))
    ok, why = D.validate({"G": good, "S": split, "T": stale, "H": short}, good.index[-1])
    assert list(ok) == ["G"]
    assert why["bad_tick"]["count"] == 1 and why["stale"]["count"] == 1 and why["short_history"]["count"] == 1
