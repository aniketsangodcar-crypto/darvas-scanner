"""Alerts: Telegram first (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID secrets), email kept (SMTP_* secrets).
Each alert has a stable key so it is sent once, even though the scanner runs four times a day."""
from __future__ import annotations

import html
import logging
import os
from datetime import date, timedelta

import requests

from . import config as C
from . import notify

log = logging.getLogger("darvas.alerts")
ICON = {"PRE_BREAKOUT": "🟡", "BREAKOUT": "🟢", "FAILED_BREAKOUT": "🔴", "STOP": "⛔", "TARGET": "🎯", "MOMENTUM": "🚀"}
LABEL = {"PRE_BREAKOUT": "Pre-breakout", "BREAKOUT": "Breakout confirmed", "FAILED_BREAKOUT": "Failed breakout",
         "STOP": "Stop-loss hit (paper)", "TARGET": "Target reached (paper)", "MOMENTUM": "Momentum continuation"}


def _key(a: dict) -> str:
    t, s = a["type"], a["symbol"]
    if t == "PRE_BREAKOUT":
        return f"{t}:{s}:{a.get('box_start')}"
    if t in ("BREAKOUT", "FAILED_BREAKOUT"):
        return f"{t}:{s}:{a.get('breakout_date')}"
    if t == "MOMENTUM":
        return f"{t}:{s}:{date.fromisoformat(a['date']).isocalendar()[1]}"
    if t == "TARGET":
        return f"{t}:{a['id']}:{a['target']}"
    return f"{t}:{a.get('id', s)}"


def collect(stocks: list[dict], events: list[dict], memory: dict, session_date: str, live: bool) -> tuple[list[dict], dict]:
    out, counts = [], {}
    recent_bo = {k.split(":")[1] for k in memory if k.startswith(("BREAKOUT:", "PRE_BREAKOUT:"))}
    for s in sorted(stocks, key=lambda x: -x["score"]):
        t = s["signal"]
        if t == "FAILED_BREAKOUT" and s["symbol"] not in recent_bo:
            continue
        if t not in C.ALERT_TYPES or s["grade"] == "Avoid" and t != "FAILED_BREAKOUT":
            continue
        if s["score"] < C.ALERT_MIN_SCORE.get(t, 0):
            continue
        if counts.get(t, 0) >= C.ALERT_MAX_PER_TYPE:
            continue
        a = {"type": t, **s, "live": live}
        k = _key(a)
        if k in memory:
            continue
        memory[k] = session_date
        counts[t] = counts.get(t, 0) + 1
        out.append(a)
    for e in events:
        if e["type"] in ("STOP", "TARGET"):
            k = _key(e)
            if k not in memory:
                memory[k] = session_date
                out.append(e)
    cutoff = str(date.fromisoformat(session_date) - timedelta(days=C.ALERT_MEMORY_DAYS))
    memory = {k: v for k, v in memory.items() if v >= cutoff}
    return out, memory


def _fmt(v):
    return f"₹{v:,.2f}" if isinstance(v, (int, float)) else "–"


def line(a: dict, url: str) -> str:
    t = a["type"]
    head = f"{ICON.get(t, '')} <b>{LABEL.get(t, t)}</b> · <b>{html.escape(a['symbol'])}</b>"
    if t in ("STOP", "TARGET"):
        last = a["exits"][-1] if a.get("exits") else {}
        return (f"{head}\n{last.get('reason', '')} at {_fmt(last.get('price'))} · qty {last.get('qty')} · "
                f"P&L {_fmt(last.get('pnl'))}\nEntry {_fmt(a['entry'])} · stop now {_fmt(a['stop'])}")
    pl = a.get("plan") or {}
    tg = " / ".join(_fmt(x["price"]) for x in pl.get("targets", []))
    live = " (live, confirms at close)" if a.get("live") and t == "BREAKOUT" else ""
    return (f"{head}{live}\nScore {a['score']} ({a['grade']}) · price {_fmt(a['close'])}\n"
            f"Entry {_fmt(pl.get('entry'))} · stop {_fmt(pl.get('stop'))} · targets {tg}\n"
            f"<a href=\"{url}#/stock/{a['symbol']}\">Open chart</a>")


def send(alerts: list[dict], site_url: str) -> dict:
    status = {"telegram": "not configured", "email": "not configured", "count": len(alerts)}
    if not alerts:
        return status
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        text, ok = "", True
        for a in alerts:
            piece = line(a, site_url) + "\n\n"
            if len(text) + len(piece) > 3800:
                ok &= _tg(tok, chat, text)
                text = ""
            text += piece
        if text:
            ok &= _tg(tok, chat, text)
        status["telegram"] = "sent" if ok else "failed"
    cols = [("type", "Signal"), ("symbol", "Stock"), ("score", "Score"), ("grade", "Grade"), ("close", "Price"),
            ("entry", "Entry"), ("stop", "Stop"), ("t1", "T1"), ("t2", "T2"), ("t3", "T3")]
    rows = []
    for a in alerts:
        pl = a.get("plan") or {}
        tg = [x["price"] for x in pl.get("targets", [])] + [None] * 3
        rows.append({"type": LABEL.get(a["type"], a["type"]), "symbol": a["symbol"], "score": a.get("score", ""),
                     "grade": a.get("grade", ""), "close": a.get("close", a.get("last_price")),
                     "entry": pl.get("entry", a.get("entry")), "stop": pl.get("stop", a.get("stop")),
                     "t1": tg[0], "t2": tg[1], "t3": tg[2]})
    if os.getenv("SMTP_USER"):
        notify.send(f"Darvas: {len(alerts)} alert(s)", [("Alerts", rows, cols)], footer=f"Dashboard: {site_url} · Paper signals only, not advice.")
        status["email"] = "attempted"
    return status


def _tg(tok: str, chat: str, text: str) -> bool:
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=20)
        return r.ok
    except Exception as e:  # noqa: BLE001
        log.warning("telegram failed: %s", e)
        return False
