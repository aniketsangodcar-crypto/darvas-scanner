"""
Darvas Day — intraday entry/exit engine (paper only).

Runs on a schedule during NSE hours. For each stock on today's *confluence*
watchlist (see confluence.py), it watches for a live Darvas-box breakout and,
when one triggers, opens a paper position with the box-based stop and a single
profit target. It then tracks open positions and closes each one the moment it
hits target, hits stop, or reaches the hard same-day square-off time — never
held overnight. Every action fires a Telegram alert and is logged to a paper
book so a real, honest track record builds up over time.

Honesty notes, by design:
- Free Yahoo intraday data is delayed ~15 minutes, and this runs on a cron
  (not tick-by-tick). So fills are *approximate* — a real fill would differ.
  Every alert says "paper".
- "Hit my target and close" → one target, full exit. No scaling out, no
  trailing, no swing/overnight hold. This matches the stated intent.
- Nothing here places a real order. It only alerts and logs.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, time, timezone, timedelta
from pathlib import Path
from typing import Any, Callable

from . import config as C
from . import alerts
from . import plan as plan_mod

log = logging.getLogger("intraday")

IST = timezone(timedelta(hours=5, minutes=30))

# Same-day discipline
SQUARE_OFF = time(15, 15)          # hard exit; no overnight hold
ENTRY_CUTOFF = time(14, 45)        # no new entries this late — not enough runway to a target
TARGET_PCT = 0.02                  # single profit target: +2% (first Darvas target)
MAX_STOP_PCT = 0.06                # never risk more than 6% on one name (matches scanner cap)
INTRADAY_CAPITAL = 1_000_000       # paper book size, no top-ups
RISK_PER_TRADE = 0.01              # 1% of capital at risk per trade
MAX_OPEN = 5                       # at most this many concurrent paper positions


def now_ist() -> datetime:
    return datetime.now(IST)


def market_is_open(dt: datetime | None = None) -> bool:
    dt = dt or now_ist()
    if dt.weekday() >= 5:  # Sat/Sun
        return False
    o = time(*C.MARKET_OPEN)
    c = time(*C.MARKET_CLOSE)
    return o <= dt.time() <= c


@dataclass
class Position:
    symbol: str
    kind: str                      # "equity" or "option"
    entry: float
    stop: float
    target: float
    qty: int
    entry_time: str
    box_top: float | None = None
    status: str = "open"           # open | closed
    exit: float | None = None
    exit_time: str | None = None
    exit_reason: str | None = None
    pnl_net: float | None = None
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


class PaperBook:
    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict[str, Any] = {"capital": INTRADAY_CAPITAL, "positions": [], "sent": {}}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except Exception as e:  # noqa: BLE001
                log.warning("paper book unreadable, starting fresh: %s", e)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2))

    def open_positions(self) -> list[dict]:
        return [p for p in self.data["positions"] if p["status"] == "open"]

    def has_open(self, symbol: str) -> bool:
        return any(p["symbol"] == symbol and p["status"] == "open" for p in self.data["positions"])

    def traded_today(self, symbol: str, day: str) -> bool:
        # one shot per symbol per day — no re-entering the same name after an exit
        return any(p["symbol"] == symbol and p["entry_time"].startswith(day) for p in self.data["positions"])


def _target_and_stop(entry: float, box_top: float | None, plan_stop: float | None) -> tuple[float, float]:
    target = round(entry * (1 + TARGET_PCT), 2)
    # Stop: use the plan's box-based stop if it's within the max-risk cap, else cap at MAX_STOP_PCT.
    floor_stop = round(entry * (1 - MAX_STOP_PCT), 2)
    if plan_stop and plan_stop < entry and (entry - plan_stop) / entry <= MAX_STOP_PCT:
        stop = round(plan_stop, 2)
    else:
        stop = floor_stop
    return target, stop


def scan_entries(
    watchlist_rows: list[dict],
    price_of: Callable[[str], float | None],
    book: PaperBook,
    day: str,
    now: datetime,
) -> list[Position]:
    """Open a paper position for any confluence name whose live price has cleared its box top."""
    new: list[Position] = []
    if now.time() >= ENTRY_CUTOFF:
        return new
    for row in watchlist_rows:
        sym = row["symbol"]
        if book.has_open(sym) or book.traded_today(sym, day):
            continue
        if len(book.open_positions()) + len(new) >= MAX_OPEN:
            break
        d = (row.get("darvas") or {}).get("detail") or {}
        box_top = d.get("box_top")
        pl = d.get("plan") or {}
        trigger = pl.get("entry") or box_top
        if not trigger:
            continue
        px = price_of(sym)
        if px is None or px <= trigger:
            continue  # not broken out yet
        entry = round(px, 2)
        target, stop = _target_and_stop(entry, box_top, pl.get("stop"))
        if stop >= entry:
            continue
        sizing = plan_mod.position_size(entry, stop, INTRADAY_CAPITAL, RISK_PER_TRADE,
                                        C.MAX_EXPOSURE, MAX_OPEN, lot=1)
        if sizing["qty"] <= 0:
            continue
        pos = Position(symbol=sym, kind="equity", entry=entry, stop=stop, target=target,
                       qty=int(sizing["qty"]), entry_time=now.isoformat(timespec="seconds"),
                       box_top=box_top, detail={"trigger": trigger, "sizing": sizing})
        book.data["positions"].append(pos.to_dict())
        new.append(pos)
    return new


def check_exits(
    book: PaperBook,
    price_of: Callable[[str], float | None],
    now: datetime,
) -> list[dict]:
    """Close any open paper position that hit target, hit stop, or reached square-off."""
    exited: list[dict] = []
    force = now.time() >= SQUARE_OFF
    for p in book.data["positions"]:
        if p["status"] != "open":
            continue
        px = price_of(p["symbol"])
        reason = px_exit = None
        if px is not None and px >= p["target"]:
            reason, px_exit = "target", p["target"]
        elif px is not None and px <= p["stop"]:
            reason, px_exit = "stop", p["stop"]
        elif force:
            reason, px_exit = "square-off", (px if px is not None else p["entry"])
        if not reason:
            continue
        rt = plan_mod.round_trip(p["entry"], px_exit, p["qty"])
        p["status"] = "closed"
        p["exit"] = round(px_exit, 2)
        p["exit_time"] = now.isoformat(timespec="seconds")
        p["exit_reason"] = reason
        p["pnl_net"] = rt["net"]
        exited.append(p)
    return exited


# ---------- Telegram formatting (reuses alerts._tg) ----------

def _fmt(v) -> str:
    return f"₹{v:,.2f}" if isinstance(v, (int, float)) else "–"


def _entry_msg(p: Position, site_url: str) -> str:
    return (f"🟢 <b>BUY (paper, intraday)</b> · <b>{p.symbol}</b>\n"
            f"Entry {_fmt(p.entry)} · stop {_fmt(p.stop)} · target {_fmt(p.target)} (+2%)\n"
            f"Qty {p.qty} · risk {_fmt(round((p.entry - p.stop) * p.qty, 0))}\n"
            f"Box breakout. Square-off by 15:15 if neither hit. Paper only — approx. fill on delayed data.")


def _exit_msg(p: dict, site_url: str) -> str:
    icon = {"target": "🎯", "stop": "⛔", "square-off": "⌛"}.get(p["exit_reason"], "•")
    return (f"{icon} <b>CLOSE (paper)</b> · <b>{p['symbol']}</b> — {p['exit_reason']}\n"
            f"Exit {_fmt(p['exit'])} vs entry {_fmt(p['entry'])} · qty {p['qty']}\n"
            f"Net P&amp;L {_fmt(p['pnl_net'])} (after costs & slippage)")


def notify_entries(new: list[Position], site_url: str) -> None:
    if not new:
        return
    import os
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        for p in new:
            print(f"[paper entry] {p.symbol} {p.entry}->{p.target} stop {p.stop}")
        return
    for p in new:
        alerts._tg(tok, chat, _entry_msg(p, site_url))


def notify_exits(exited: list[dict], site_url: str) -> None:
    if not exited:
        return
    import os
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        for p in exited:
            print(f"[paper exit] {p['symbol']} {p['exit_reason']} net {p['pnl_net']}")
        return
    for p in exited:
        alerts._tg(tok, chat, _exit_msg(p, site_url))
