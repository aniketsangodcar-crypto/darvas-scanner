"""
Darvas Day — index options leg (NIFTY / BANKNIFTY), paper/alert only.

Applies the same confluence-day + intraday-breakout idea to the index itself:
if the index breaks above its own opening-range / recent intraday high while
the broad market is confluence-positive, it alerts an ATM option *buy* with a
same-day exit. It never prices or places the option — it names the strike and
leaves execution and premium to the user in their broker app. Honest by
design: free data is delayed, so this is a directional nudge, not a fill.
"""
from __future__ import annotations

from dataclasses import dataclass

INDEX = {
    "NIFTY": {"yf": "^NSEI", "strike_step": 50, "lot": 75},
    "BANKNIFTY": {"yf": "^NSEBANK", "strike_step": 100, "lot": 35},
}


def atm_strike(spot: float, step: int) -> int:
    return int(round(spot / step) * step)


@dataclass
class IndexSignal:
    index: str
    direction: str          # "CE" (bullish) or "PE" (bearish)
    spot: float
    strike: int
    lot: int
    opening_range_high: float
    opening_range_low: float


def index_breakout(
    name: str,
    spot: float,
    or_high: float,
    or_low: float,
    market_confluence_positive: bool,
) -> IndexSignal | None:
    """CE on an upside break of the opening range, PE on a downside break.
    Only when the broad-market confluence is positive (some names qualified today)."""
    if name not in INDEX or not market_confluence_positive:
        return None
    meta = INDEX[name]
    if spot > or_high:
        direction = "CE"
    elif spot < or_low:
        direction = "PE"
    else:
        return None
    return IndexSignal(
        index=name, direction=direction, spot=round(spot, 2),
        strike=atm_strike(spot, meta["strike_step"]), lot=meta["lot"],
        opening_range_high=round(or_high, 2), opening_range_low=round(or_low, 2),
    )


def option_alert_text(sig: IndexSignal) -> str:
    return (f"⚡ <b>{sig.index} {sig.strike} {sig.direction}</b> (paper, intraday)\n"
            f"Spot {sig.spot} broke the opening range "
            f"({sig.opening_range_low}–{sig.opening_range_high}).\n"
            f"Buy 1 lot ({sig.lot}) ATM {sig.direction}. Exit same day — square-off by 15:15.\n"
            f"Alert only: pick the exact strike/premium in your broker app. Not advice.")
