"""
Darvas Day — simple daily AI watch layer.

Takes the confluence watchlist (strict: Darvas + NSE/Daily Scanner + Wave all
agree) and, once a day, pulls recent news on each name and asks an AI to keep
it honest: is there anything in the news that should take this name OFF the
list today? The AI can only flag/annotate — it never adds a name the three
screeners didn't already agree on.

Output per name: a one-line read, a KEEP / WATCH / EXIT verdict, and the
headlines it saw. No key? It still lists the names with their headlines and a
neutral verdict — the news layer works without AI.

Keyless news via Google News RSS. AI via Gemini free tier (GEMINI_API_KEY).
"""
from __future__ import annotations

import email.utils
import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

UA = {"User-Agent": "darvas-day/1.0"}
GEMINI_MODELS = ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash"]
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"

PROMPT = """You are a sceptical Indian equity analyst. Each NSE stock below was picked TODAY by three
independent screeners agreeing (a Darvas box breakout + a quality/momentum screen + an institutional
screen). You are the daily news check. Judge ONLY from the headlines given; do not invent facts.

For each stock return a verdict:
- "EXIT": recent news that should remove it today (fraud/governance, auditor exit, promoter pledge or
  big promoter selling, SEBI/RBI/USFDA action, guidance cut, big earnings miss, or a spike clearly
  driven by an unverified rumour).
- "WATCH": something to keep an eye on but not disqualifying.
- "KEEP": nothing in the news against it.

Return JSON only, exactly:
{{"market_mood": "one short line on today's market",
  "stocks": {{"SYMBOL": {{"verdict": "KEEP|WATCH|EXIT", "one_line": "max 20 words", "reason": "max 15 words"}}}}}}

MARKET HEADLINES:
{market}

STOCKS AND THEIR HEADLINES:
{stocks}
"""


def headlines(query: str, days: int = 4, limit: int = 6) -> list[dict]:
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query)
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            root = ET.fromstring(r.read())
    except Exception as e:  # noqa: BLE001
        print(f"[news] {query}: {e}")
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        try:
            dt = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
        except Exception:  # noqa: BLE001
            dt = None
        if dt and dt < cutoff:
            continue
        out.append({"title": title, "link": item.findtext("link"),
                    "date": dt.strftime("%d %b") if dt else ""})
        if len(out) >= limit:
            break
    return out


def build_prompt(rows: list[dict], market_news: list[dict]) -> str:
    blocks = []
    for r in rows:
        heads = "\n".join(f"   - {n['date']}: {n['title']}" for n in r.get("news", [])) or "   - (no recent news)"
        blocks.append(f"{r['symbol']}:\n{heads}")
    return PROMPT.format(
        market="\n".join(f"- {h['title']}" for h in market_news) or "- (none)",
        stocks="\n\n".join(blocks),
    )


def _gemini(prompt: str) -> dict | None:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        return None
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}).encode()
    for m in GEMINI_MODELS:
        try:
            req = urllib.request.Request(GEMINI_URL.format(m=m) + "?key=" + key,
                                         data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.loads(r.read())
            return json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
        except Exception as e:  # noqa: BLE001
            print(f"[ai] {m} failed: {e}")
    return None


def parse_verdicts(ai: dict | None, symbols: list[str]) -> dict[str, dict]:
    stocks = (ai or {}).get("stocks", {}) if isinstance(ai, dict) else {}
    out = {}
    for s in symbols:
        v = stocks.get(s) or {}
        verdict = str(v.get("verdict", "")).upper()
        if verdict not in ("KEEP", "WATCH", "EXIT"):
            verdict = "—"  # no AI opinion (no key, or name not returned)
        out[s] = {"verdict": verdict, "one_line": v.get("one_line", ""), "reason": v.get("reason", "")}
    return out


def build_watchlist(confluence_payload: dict, with_ai: bool = True) -> dict[str, Any]:
    """Confluence names + news + an AI keep/watch/exit check. Simple and daily."""
    rows_in = confluence_payload.get("watchlist", [])
    symbols = [r["symbol"] for r in rows_in]
    for r in rows_in:
        r["news"] = headlines(f'"{r["symbol"]}" NSE share') if symbols else []
    market_news = headlines("Nifty Sensex stock market today", days=1, limit=8) if symbols else []
    ai = _gemini(build_prompt(rows_in, market_news)) if (with_ai and symbols) else None
    verdicts = parse_verdicts(ai, symbols)

    names = []
    for r in rows_in:
        v = verdicts[r["symbol"]]
        d = (r.get("darvas") or {}).get("detail") or {}
        names.append({
            "symbol": r["symbol"],
            "verdict": v["verdict"],
            "one_line": v["one_line"],
            "reason": v["reason"],
            "box_top": d.get("box_top"),
            "news": r.get("news", [])[:4],
        })
    return {
        "schema_version": 1,
        "generated": datetime.now(timezone.utc).astimezone(
            timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M IST"),
        "market_mood": (ai or {}).get("market_mood", "") if isinstance(ai, dict) else "",
        "ai_on": bool(ai),
        "count": len(names),
        "names": names,
        "note": ("Strict confluence: Darvas, NSE Scanner and Wave all agree the same day, then a daily "
                 "AI news check. KEEP = clean, WATCH = keep an eye, EXIT = news says drop it. "
                 "Research only, not advice."),
    }


if __name__ == "__main__":
    from . import confluence as conf
    payload = conf.build_confluence("docs/data/latest.json")
    wl = build_watchlist(payload)
    from pathlib import Path
    Path("docs/data/watchlist.json").write_text(json.dumps(wl, indent=2))
    print(f"Watchlist: {wl['count']} names, AI {'on' if wl['ai_on'] else 'off'}")
