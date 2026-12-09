"""Offline test: simulated stocks run through the full process() pipeline.
Run:  python -m tests.test_synthetic
"""
import numpy as np
import pandas as pd

from scanner.run import process

rng = np.random.default_rng(7)
days = pd.bdate_range(end="2026-12-09", periods=260)


def bars(closes, vol, spread=0.008):
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + spread)
    l = np.minimum(o, c) * (1 - spread)
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": vol}, index=days[-len(c):])


def trent_like(breakout_mult=1.08, vol_mult=9):
    up = np.linspace(800, 1700, 200) * (1 + rng.normal(0, 0.004, 200))
    box = 1690 + 70 * np.sin(np.linspace(0, 6 * np.pi, 59)) + rng.normal(0, 8, 59)
    last = [1760 * breakout_mult]
    vol = np.r_[np.full(259, 1_000_000.0), 1_000_000 * vol_mult]
    return bars(np.r_[up, box, last], vol)


data = {
    "TRENTX": trent_like(),                         # clean breakout, 9x volume
    "LOWVOL": trent_like(1.03, vol_mult=1.2),       # breaks out but no volume
    "NEARX": trent_like(0.985, vol_mult=1.0),       # just under the box top
    "TRENDY": bars(np.linspace(500, 900, 260), np.full(260, 2e6)),   # steady rise, no box
    "DOWNX": bars(np.linspace(900, 500, 260), np.full(260, 2e6)),    # downtrend
    "PENNY": bars(np.linspace(5, 9, 260), np.full(260, 1e8)),        # below min price
}
idx = bars(np.linspace(20000, 24000, 260) * (1 + rng.normal(0, 0.003, 260)), np.full(260, 1.0))

# 1) Intraday run at 12:00 — partial volume projected, nothing logged
now = pd.Timestamp("2026-12-09 12:00")
frac = 165 / 375  # share of session done at 12:00 → live volume is only this much of the day
intra = {}
for s, df in data.items():
    df = df.copy()
    df.iloc[-1, df.columns.get_loc("Volume")] *= frac
    intra[s] = df
latest, trades, alerted, alerts, ev = process(intra, idx, now, "intraday", {"open": [], "closed": []}, {})
print("INTRADAY counts:", latest["counts"], "| alerts:", [a["symbol"] for a in alerts], "| trades:", len(trades["open"]))
for k in ("breakouts", "low_vol", "near"):
    for r in latest[k]:
        print(f"  {k:9s} {r['symbol']:7s} price {r['price']:>8} top {r['box_top']:>8} bot {r['box_bottom']:>8} "
              f"days {r['box_days']} depth {r['box_depth_pct']}% vol× {r['vol_ratio']} ext {r['extended']}")
assert {r["symbol"] for r in latest["breakouts"]} == {"TRENTX"}
assert {r["symbol"] for r in latest["low_vol"]} == {"LOWVOL"}
assert {r["symbol"] for r in latest["near"]} == {"NEARX"}
assert not trades["open"]

# 2) Second intraday run — same breakout must not re-alert
_, _, alerted, alerts2, _ = process(data, idx, pd.Timestamp("2026-12-09 14:15"), "intraday", trades, alerted)
assert alerts2 == [], "duplicate alert"

# 3) EOD run — confirms and opens a paper trade (volume not projected now, so 9x stays 9x)
latest, trades, alerted, alerts3, ev = process(data, idx, pd.Timestamp("2026-12-09 16:00"), "eod", trades, alerted)
print("EOD open trades:", [(t["symbol"], t["entry"], t["stop"]) for t in trades["open"]])
assert [t["symbol"] for t in trades["open"]] == ["TRENTX"]

# 4) Next days: price runs up, forms a new box (stop should rise), then falls through the stop
t0 = data["TRENTX"]
run = np.r_[np.linspace(1900, 2150, 8), 2120 + 30 * np.sin(np.linspace(0, 4 * np.pi, 14)), [2040, 1900]]
future_days = pd.bdate_range(start=days[-1] + pd.offsets.BDay(1), periods=len(run))
ext = pd.DataFrame({"Open": run, "High": run * 1.008, "Low": run * 0.992, "Close": run,
                    "Volume": 1e6}, index=future_days)
full = pd.concat([t0, ext])
idx_full = pd.concat([idx, bars(np.full(len(run), 24000.0), np.full(len(run), 1.0)).set_axis(future_days)])
for i in range(1, len(run) + 1):
    d = {"TRENTX": full.iloc[: len(t0) + i]}
    ix = idx_full.iloc[: len(idx) + i]
    now = pd.Timestamp(f"{ix.index[-1].date()} 16:00")
    latest, trades, alerted, _, ev = process(d, ix, now, "eod", trades, alerted)
    for e in ev:
        print(f"  {ix.index[-1].date()} {e['symbol']}: {e['event']} (price {e['last_price']})")
print("Closed:", [(t["symbol"], t["entry"], t["exit"], t["ret_pct"], [m["stop"] for m in t["stop_moves"]])
                  for t in trades["closed"]])
print("Stats:", latest["stats"])
assert trades["closed"] and trades["closed"][0]["stop_moves"], "stop should have trailed then hit"
print("\nALL TESTS PASSED")
