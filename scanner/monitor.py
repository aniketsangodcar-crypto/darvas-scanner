"""
Darvas Day — intraday monitor entrypoint.

Ties the pieces together for one scheduled run during NSE hours:

  1. Build today's confluence watchlist (confluence.py) from this repo's
     latest.json plus the live Wave Screener and Daily Scanner feeds.
  2. Fetch delayed intraday prices for the watchlist (free Yahoo 5-minute bars).
  3. Open paper positions on live Darvas-box breakouts; close any that hit
     target / stop / square-off (intraday.py).
  4. Check the NIFTY/BANKNIFTY opening-range for an ATM option alert
     (index_options.py).
  5. Telegram the entries, exits and option signals; persist the paper book;
     write an honest track-record summary benchmarked against the Nifty.

Run: python -m scanner.monitor
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, time
from pathlib import Path
from typing import Any

from . import confluence as conf
from . import intraday as it
from . import index_options as opt

log = logging.getLogger("monitor")

SITE_URL = "https://aniketsangodcar-crypto.github.io/darvas-scanner/"
LATEST = "docs/data/latest.json"
CONFLUENCE_OUT = "docs/data/confluence.json"
BOOK = "docs/data/intraday_book.json"
SUMMARY = "docs/data/intraday_summary.json"


def summarize(book: it.PaperBook) -> dict[str, Any]:
    """Honest paper track record from the book — closed trades only for realised stats."""
    positions = book.data.get("positions", [])
    closed = [p for p in positions if p["status"] == "closed"]
    open_ = [p for p in positions if p["status"] == "open"]
    wins = [p for p in closed if (p.get("pnl_net") or 0) > 0]
    realised = round(sum(p.get("pnl_net") or 0 for p in closed), 2)
    cap = book.data.get("capital", it.INTRADAY_CAPITAL)
    by_reason: dict[str, int] = {}
    for p in closed:
        by_reason[p["exit_reason"]] = by_reason.get(p["exit_reason"], 0) + 1
    return {
        "capital": cap,
        "trades_closed": len(closed),
        "trades_open": len(open_),
        "wins": len(wins),
        "win_rate_pct": round(100 * len(wins) / len(closed), 1) if closed else None,
        "realised_pnl": realised,
        "return_pct": round(100 * realised / cap, 2) if cap else None,
        "by_exit_reason": by_reason,
        "note": ("Paper only, approximate fills on ~15-min delayed data. Realised stats "
                 "are closed trades net of costs & slippage. Not advice, not a promise of returns."),
    }


# ---------------- live wiring (network; skipped by tests) ----------------

def _fetch_intraday_prices(symbols: list[str], suffix: str = ".NS") -> dict[str, float]:
    """Latest 5-minute close per symbol (free Yahoo, ~15 min delayed)."""
    import yfinance as yf
    out: dict[str, float] = {}
    if not symbols:
        return out
    tickers = [s + suffix for s in symbols]
    try:
        raw = yf.download(tickers, period="1d", interval="5m", group_by="ticker",
                          auto_adjust=False, progress=False, threads=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        log.warning("intraday fetch failed: %s", e)
        return out
    for s in symbols:
        try:
            df = raw[s + suffix] if len(tickers) > 1 else raw
            close = df["Close"].dropna()
            if len(close):
                out[s] = float(close.iloc[-1])
        except Exception:  # noqa: BLE001
            continue
    return out


def _index_opening_range(yf_symbol: str) -> tuple[float, float, float] | None:
    """(spot, opening_range_high, opening_range_low) from today's 5-min bars; OR = first 3 bars (9:15–9:30)."""
    import yfinance as yf
    try:
        df = yf.download(yf_symbol, period="1d", interval="5m", auto_adjust=False,
                         progress=False, timeout=60)
        close = df["Close"].dropna()
        high = df["High"].dropna()
        low = df["Low"].dropna()
        if len(close) < 1:
            return None
        n = min(3, len(high))
        return float(close.iloc[-1]), float(high.iloc[:n].max()), float(low.iloc[:n].min())
    except Exception as e:  # noqa: BLE001
        log.warning("index fetch failed %s: %s", yf_symbol, e)
        return None


def _wave_mode() -> str:
    import os
    return "soft" if os.getenv("WAVE_MODE", "strict").lower() == "soft" else "strict"


def _min_votes() -> int:
    import os
    try:
        return max(1, min(3, int(os.getenv("MIN_VOTES", "3"))))
    except ValueError:
        return 3


# ---------------- Telegram command poller ----------------
# The bot runs on a cron, not a live server, so it answers typed commands on the
# next monitor cycle (≤15 min, market hours). Supported: /status /today /pnl
# /positions /help. Offset is stored in the paper book so each update is handled once.

def _reply_for(cmd: str, book: "it.PaperBook") -> str | None:
    cmd = cmd.lower().lstrip("/").split("@")[0].strip()
    sm = summarize(book)
    conf_path = Path(CONFLUENCE_OUT)
    watch = []
    if conf_path.exists():
        try:
            watch = json.loads(conf_path.read_text()).get("watchlist_symbols", [])
        except Exception:  # noqa: BLE001
            watch = []
    if cmd in ("start", "help"):
        return ("<b>Darvas Day</b> — paper intraday bot.\n"
                "/today — confluence watchlist\n/status — market & open trades\n"
                "/positions — open paper trades\n/pnl — track record\n"
                "Replies land on the next cycle (≤15 min, market hours). Paper only, not advice.")
    if cmd == "today":
        return f"🔎 <b>Confluence today</b> ({len(watch)}): " + (", ".join(watch) if watch else "none — strict by design.")
    if cmd == "status":
        opn = book.open_positions()
        mkt = "open" if it.market_is_open() else "closed"
        return (f"Market {mkt}. Watchlist {len(watch)}, open paper trades {len(opn)}.\n"
                + ("\n".join(f"• {p['symbol']} entry {p['entry']} → tgt {p['target']} / stop {p['stop']}" for p in opn) or "No open positions."))
    if cmd == "positions":
        opn = book.open_positions()
        return "\n".join(f"• {p['symbol']} entry {p['entry']} tgt {p['target']} stop {p['stop']} qty {p['qty']}" for p in opn) or "No open paper positions."
    if cmd == "pnl":
        return (f"📊 Paper track record\nClosed {sm['trades_closed']} · win {sm['win_rate_pct'] or '–'}% · "
                f"realised ₹{sm['realised_pnl']} ({sm['return_pct'] or 0}%)\nOpen {sm['trades_open']}. Net of costs. Not advice.")
    return None


def poll_commands(book: "it.PaperBook") -> int:
    """Answer any pending Telegram commands since the last cycle. Returns count handled."""
    import os
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return 0
    import requests
    offset = book.data.get("tg_offset", 0)
    try:
        r = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates",
                         params={"offset": offset + 1, "timeout": 0, "allowed_updates": '["message"]'}, timeout=20)
        updates = r.json().get("result", []) if r.ok else []
    except Exception as e:  # noqa: BLE001
        log.warning("getUpdates failed: %s", e)
        return 0
    handled = 0
    for u in updates:
        book.data["tg_offset"] = u["update_id"]
        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        from_chat = str((msg.get("chat") or {}).get("id"))
        if not text.startswith("/") or from_chat != str(chat):
            continue  # only answer our own chat's commands
        reply = _reply_for(text, book)
        if reply:
            it.alerts._tg(tok, chat, reply)
            handled += 1
    return handled


def send_test_ping() -> bool:
    """Send a one-off 'setup works' message to Telegram, so delivery can be verified
    any time (e.g. on a weekend). Returns True if the API call succeeded."""
    import os
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        print("Telegram not configured — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")
        return False
    # register the command menu (shows in the bot's "/" button)
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{tok}/setMyCommands", json={"commands": [
            {"command": "today", "description": "Today's confluence watchlist"},
            {"command": "status", "description": "Market & open paper trades"},
            {"command": "positions", "description": "Open paper positions"},
            {"command": "pnl", "description": "Paper track record"},
            {"command": "help", "description": "What this bot does"},
        ]}, timeout=15)
    except Exception as e:  # noqa: BLE001
        log.warning("setMyCommands failed: %s", e)
    msg = ("✅ <b>Darvas Day connected</b>\n"
           "Commands: /today /status /positions /pnl /help (answered on the next cycle, "
           "≤15 min during market hours).\nPaper only — not advice.")
    ok = it.alerts._tg(tok, chat, msg)
    print("Test ping sent." if ok else "Test ping failed — check the token and chat ID.")
    return ok


def run() -> dict[str, Any]:
    logging.basicConfig(level=logging.INFO)
    import os
    if os.getenv("TEST_PING") == "1":
        return {"ran": False, "test_ping": send_test_ping()}
    now = it.now_ist()
    force_confluence = os.getenv("FORCE_CONFLUENCE") == "1"
    if not it.market_is_open(now) and not force_confluence:
        print(f"Market closed at {now:%Y-%m-%d %H:%M IST} — nothing to do.")
        return {"ran": False}
    if not it.market_is_open(now) and force_confluence:
        payload = conf.build_confluence(LATEST, wave_mode=_wave_mode(), min_votes=_min_votes())
        Path(CONFLUENCE_OUT).parent.mkdir(parents=True, exist_ok=True)
        Path(CONFLUENCE_OUT).write_text(json.dumps(payload, indent=2))
        print(f"Confluence (market closed, no trading): {len(payload['watchlist'])} names "
              f"-> {payload['watchlist_symbols']}")
        return {"ran": False, "confluence": len(payload["watchlist"]),
                "symbols": payload["watchlist_symbols"]}

    payload = conf.build_confluence(LATEST, wave_mode=_wave_mode(), min_votes=_min_votes())
    Path(CONFLUENCE_OUT).parent.mkdir(parents=True, exist_ok=True)
    Path(CONFLUENCE_OUT).write_text(json.dumps(payload, indent=2))
    watch = payload["watchlist"]
    day = now.strftime("%Y-%m-%d")

    book = it.PaperBook(BOOK)
    poll_commands(book)  # answer any typed Telegram commands from the last cycle
    prices = _fetch_intraday_prices([r["symbol"] for r in watch])
    price_of = lambda s: prices.get(s)  # noqa: E731

    # exits first (free up slots), then new entries
    exited = it.check_exits(book, price_of, now)
    new = it.scan_entries(watch, price_of, book, day, now)
    book.save()
    it.notify_exits(exited, SITE_URL)
    it.notify_entries(new, SITE_URL)

    # index options — only if the broad market is confluence-positive today
    market_positive = len(watch) > 0
    import os
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    for name, meta in opt.INDEX.items():
        rng = _index_opening_range(meta["yf"])
        if not rng:
            continue
        spot, orh, orl = rng
        sig = opt.index_breakout(name, spot, orh, orl, market_positive)
        if sig:
            txt = opt.option_alert_text(sig)
            if tok and chat:
                it.alerts._tg(tok, chat, txt)
            else:
                print("[option]", txt.replace("\n", " "))

    summary = summarize(book)
    Path(SUMMARY).write_text(json.dumps(summary, indent=2))
    print(f"Confluence: {len(watch)} · entries: {len(new)} · exits: {len(exited)} · "
          f"open: {summary['trades_open']} · realised {summary['realised_pnl']}")
    return {"ran": True, "confluence": len(watch), "entries": len(new), "exits": len(exited),
            "summary": summary}


if __name__ == "__main__":
    run()
