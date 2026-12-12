"""Tests for scanner/index_options.py."""
from scanner.index_options import atm_strike, index_breakout, option_alert_text


def test_atm_strike_rounding():
    assert atm_strike(24987, 50) == 25000
    assert atm_strike(24960, 50) == 24950
    assert atm_strike(52040, 100) == 52000


def test_ce_on_upside_break():
    sig = index_breakout("NIFTY", spot=25010, or_high=25000, or_low=24900,
                         market_confluence_positive=True)
    assert sig and sig.direction == "CE" and sig.strike == 25000 and sig.lot == 75


def test_pe_on_downside_break():
    sig = index_breakout("BANKNIFTY", spot=51800, or_high=52200, or_low=51900,
                         market_confluence_positive=True)
    assert sig and sig.direction == "PE" and sig.strike == 51800


def test_no_signal_inside_range():
    assert index_breakout("NIFTY", 24950, 25000, 24900, True) is None


def test_no_signal_when_confluence_negative():
    assert index_breakout("NIFTY", 25010, 25000, 24900, False) is None


def test_unknown_index():
    assert index_breakout("SENSEX", 80000, 79000, 78000, True) is None


def test_alert_text_mentions_paper():
    sig = index_breakout("NIFTY", 25010, 25000, 24900, True)
    txt = option_alert_text(sig)
    assert "paper" in txt.lower() and "NIFTY 25000 CE" in txt
