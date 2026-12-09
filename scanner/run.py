"""Entry point: python -m scanner.run [--mode auto|intraday|eod]

Intraday runs  → live scan, alert on fresh breakouts and stops at risk (nothing is logged).
EOD run        → confirm breakouts on the close, open paper trades, trail stops, close trades.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import config as C
from .darvas import analyse, session_fraction, trail_stop

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"


def _load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return default


def _save(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, default=str))


def regime(idx: pd.DataFrame) -> dict:
    c = idx["Close"]
    last, d50, d200 = float(c.iloc[-1]), float(c.tail(50).mean()), float(c.tail(200).mean())
    ret63 = float(c.iloc[-1] / c.iloc[-64] - 1) if len(c) > 64 else 0.0
    state = "STRONG" if last > d50 > d200 else "OK" if last > d200 else "WEAK"
    return {"nifty": round(last, 2), "dma50": round(d50, 2), "dma200": round(d200, 2),
            "ret_3m_pct": round(ret63 * 100, 2), "state": state, "_ret63": ret63}


def process(data: dict[str, pd.DataFrame], idx: pd.DataFrame, now: pd.Timestamp, mode: str,
            trades: dict, alerted: dict) -> tuple[dict, dict, dict, list, list]:
    """Pure function: scan + trade book update. Returns (latest, trades, alerted, new_alerts, stop_events)."""
    today = now.date()
    session_date = idx.index[-1].date()
    is_today_bar = session_date == today
    eod = mode == "eod"
    reg = regime(idx)
    vol_frac = session_fraction(now, is_today_bar and not eod)

    results = []
    for sym, df in data.items():
        if df.index[-1].date() != session_date:  # stale / suspended
            continue
        try:
            r = analyse(sym, df, vol_frac, reg["_ret63"])
        except Exception as e:  # noqa: BLE001
            print(f"{sym}: {e}")
            continue
        if r:
            results.append(r)
    results.sort(key=lambda r: r["score"], reverse=True)

    breakouts = [r for r in results if r["status"] == "BREAKOUT"]
    low_vol = [r for r in results if r["status"] == "BREAKOUT_LOW_VOL"]
    near = [r for r in results if r["status"] == "NEAR"]
    in_box = [r for r in results if r["status"] == "IN_BOX"]

    # ---- alerts: each breakout emailed once per session ----
    key = str(session_date)
    seen = set(alerted.get(key, []))
    new_alerts = [r for r in breakouts if r["symbol"] not in seen]
    alerted = {key: sorted(seen | {r["symbol"] for r in new_alerts})}  # keep only today

    # ---- paper trades ----
    stop_events: list[dict] = []
    open_t = trades.get("open", [])
    closed_t = trades.get("closed", [])
    if C.TRACK_PAPER_TRADES:
        still_open = []
        for t in open_t:
            df = data.get(t["symbol"])
            if df is None or df.index[-1].date() != session_date:
                still_open.append(t)
                continue
            price = float(df["Close"].iloc[-1])
            t["last_price"] = round(price, 2)
            t["ret_pct"] = round((price / t["entry"] - 1) * 100, 2)
            t["high_since"] = round(max(t.get("high_since", t["entry"]), float(df["High"].iloc[-1])), 2)
            if eod:
                since = df[df.index > pd.Timestamp(t["entry_date"])].iloc[:-1]  # confirmed bars only
                new_stop, box = trail_stop(since, t["stop"])
                if box:
                    t.setdefault("stop_moves", []).append({"date": key, "stop": new_stop, "box": box})
                    t["stop"] = new_stop
                    stop_events.append({**t, "event": f"Stop raised to {new_stop}"})
                if price < t["stop"]:
                    t.update(exit=round(price, 2), exit_date=key, days=int(len(since) + 1))
                    closed_t.append(t)
                    stop_events.append({**t, "event": "STOP HIT — exited on close"})
                    continue
            elif price < t["stop"]:
                stop_events.append({**t, "event": "Below stop intraday — exit if it closes here"})
            still_open.append(t)
        open_t = still_open

        allow = not (C.BLOCK_ENTRIES_IN_WEAK_MARKET and reg["state"] == "WEAK")
        if eod and is_today_bar and allow:
            held = {t["symbol"] for t in open_t}
            for r in breakouts:
                if r["symbol"] in held or r["extended"]:
                    continue
                open_t.append({
                    "symbol": r["symbol"], "entry_date": key, "entry": r["price"],
                    "stop": r["stop"], "initial_stop": r["stop"], "box_top": r["box_top"],
                    "vol_ratio": r["vol_ratio"], "last_price": r["price"], "ret_pct": 0.0,
                    "high_since": r["price"], "stop_moves": [],
                })

    closed_t = closed_t[-500:]
    for t in closed_t:
        t["ret_pct"] = round((t["exit"] / t["entry"] - 1) * 100, 2)
    wins = [t for t in closed_t if t["ret_pct"] > 0]
    stats = {
        "open": len(open_t), "closed": len(closed_t),
        "win_rate_pct": round(len(wins) / len(closed_t) * 100, 1) if closed_t else None,
        "avg_ret_pct": round(sum(t["ret_pct"] for t in closed_t) / len(closed_t), 2) if closed_t else None,
        "avg_win_pct": round(sum(t["ret_pct"] for t in wins) / len(wins), 2) if wins else None,
        "avg_loss_pct": (round(sum(t["ret_pct"] for t in closed_t if t["ret_pct"] <= 0)
                         / max(1, len(closed_t) - len(wins)), 2) if len(closed_t) > len(wins) else None),
    }

    reg.pop("_ret63", None)
    latest = {
        "generated_ist": now.strftime("%Y-%m-%d %H:%M"),
        "session_date": key,
        "mode": "End of day (confirmed)" if eod else "Intraday (live, unconfirmed)",
        "market_open_today": is_today_bar,
        "regime": reg,
        "scanned": len(data),
        "counts": {"breakout": len(breakouts), "low_vol": len(low_vol), "near": len(near), "in_box": len(in_box)},
        "breakouts": breakouts[:C.MAX_ROWS],
        "low_vol": low_vol[:C.MAX_ROWS],
        "near": near[:C.MAX_ROWS],
        "in_box": in_box[:C.MAX_ROWS],
        "stats": stats,
    }
    return latest, {"open": open_t, "closed": closed_t}, alerted, new_alerts, stop_events


def write_charts(data: dict[str, pd.DataFrame], latest: dict, trades: dict, out_dir: Path, bars: int = 130) -> int:
    """One small JSON per listed stock (last ~6 months of daily candles) for the detail view.
    These are published with the site, not committed, so the repo history stays small."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json"):
        old.unlink()
    syms = {r["symbol"] for k in ("breakouts", "low_vol", "near", "in_box") for r in latest.get(k, [])}
    syms |= {t["symbol"] for t in trades.get("open", [])}
    syms |= {t["symbol"] for t in trades.get("closed", [])[-30:]}
    n = 0
    for s in sorted(syms):
        df = data.get(s)
        if df is None or df.empty:
            continue
        d = df.tail(bars)
        payload = {
            "d": [x.strftime("%Y-%m-%d") for x in d.index],
            **{k[0].lower(): [round(float(v), 2) for v in d[k]] for k in ("Open", "High", "Low", "Close")},
            "v": [int(v) if v == v else 0 for v in d["Volume"]],
        }
        (out_dir / f"{s}.json").write_text(json.dumps(payload, separators=(",", ":")))
        n += 1
    return n


def main() -> None:
    from . import data as D
    from . import notify

    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="auto", choices=["auto", "intraday", "eod"])
    a = ap.parse_args()

    now = pd.Timestamp(datetime.now(IST)).tz_localize(None)
    mode = a.mode
    if mode == "auto":
        mode = "eod" if (now.hour, now.minute) >= C.EOD_AFTER else "intraday"

    idx = D.index_bars()
    if idx.index[-1].date() != now.date():
        print(f"No session today ({now.date()}); last session {idx.index[-1].date()}. Market closed — exiting.")
        status = _load(OUT / "latest.json", {})
        status["note"] = f"Market closed on {now.date()} — showing last session."
        _save(OUT / "latest.json", status)
        return

    symbols = D.load_universe(OUT / "universe.csv")
    data = D.download(symbols)
    print(f"Got data for {len(data)} / {len(symbols)} symbols. Mode: {mode}")

    trades = _load(OUT / "trades.json", {"open": [], "closed": []})
    alerted = _load(OUT / "alerted.json", {})
    latest, trades, alerted, new_alerts, stop_events = process(data, idx, now, mode, trades, alerted)

    _save(OUT / "latest.json", latest)
    _save(OUT / "trades.json", trades)
    _save(OUT / "alerted.json", alerted)
    print(f"Chart files written: {write_charts(data, latest, trades, OUT / 'charts')}")
    if mode == "eod":
        hist = _load(OUT / "history.json", [])
        hist = [h for h in hist if h["date"] != latest["session_date"]]
        hist.append({"date": latest["session_date"], "regime": latest["regime"]["state"],
                     "breakouts": [{k: r[k] for k in ("symbol", "price", "box_top", "box_bottom", "vol_ratio", "score")}
                                   for r in latest["breakouts"]]})
        _save(OUT / "history.json", hist[-120:])

    print(f"Breakouts: {latest['counts']['breakout']} | Near: {latest['counts']['near']} | "
          f"New alerts: {len(new_alerts)} | Trade events: {len(stop_events)}")

    if new_alerts or stop_events:
        cols_b = [("symbol", "Stock"), ("price", "Price"), ("box_top", "Box top"), ("box_bottom", "Stop (box low)"),
                  ("risk_pct", "Risk %"), ("vol_ratio", "Vol ×"), ("box_days", "Box days"), ("score", "Score")]
        cols_t = [("symbol", "Stock"), ("event", "Event"), ("entry", "Entry"), ("last_price", "Price"),
                  ("stop", "Stop"), ("ret_pct", "Return %")]
        tag = "EOD" if mode == "eod" else now.strftime("%H:%M")
        notify.send(
            f"Darvas {tag}: {len(new_alerts)} breakout(s), {len(stop_events)} trade update(s)",
            [("New box breakouts", new_alerts, cols_b), ("Paper trade updates", stop_events, cols_t)],
            footer=f"{latest['mode']} · Nifty regime {latest['regime']['state']} · Paper signals only, not advice.",
        )


if __name__ == "__main__":
    main()
