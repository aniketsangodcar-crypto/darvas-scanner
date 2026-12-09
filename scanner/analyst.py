"""AI stock analyst. Explains already-calculated data; it never generates signals.

Every shortlisted stock always gets a factual summary built directly from the scanner's numbers.
If GEMINI_API_KEY is set, Gemini may reword it into plainer prose. The AI text is accepted only if every
number in it also appears in the input data (tolerance 1%); otherwise it is discarded and the factual
summary is kept. This stops the model from inventing prices, ratios or fundamentals."""
from __future__ import annotations

import json
import logging
import os
import re

import requests

from . import config as C

log = logging.getLogger("darvas.analyst")


def _r(v, d=2):
    return "N/A" if v is None else f"{v:,.{d}f}"


def facts(s: dict) -> dict:
    pl = s.get("plan") or {}
    return {k: v for k, v in {
        "symbol": s["symbol"], "signal": s["signal"], "score": s["score"], "grade": s["grade"],
        "price": s["close"], "box_top": s.get("box_top"), "box_bottom": s.get("box_bottom"), "box_days": s.get("box_days"),
        "box_depth_pct": s.get("box_depth_pct"), "touches": s.get("touches"),
        "volume_vs_avg": round(s["rvol"], 2) if s.get("rvol") else None,
        "volume_contraction_pct": round(s["contraction"] * 100, 1) if s.get("contraction") is not None else None,
        "rs_rank": round(s.get("rs_rank") or 0), "rs_vs_nifty50_3m_pp": s.get("rs_n50_3m"), "rs_vs_sector_1m_pp": s.get("rs_sector_1m"),
        "sector": s.get("sector"), "sector_strength": s.get("sector_strength"),
        "ema20": round(s["ema20"], 2), "ema50": round(s["ema50"], 2), "ema200": round(s["ema200"], 2),
        "cmf20": round(s["cmf20"], 3) if s.get("cmf20") is not None else None,
        "delivery_pct": s.get("delivery_pct"), "entry": pl.get("entry"), "stop": pl.get("stop"),
        "stop_pct": pl.get("stop_pct"), "targets": [t["price"] for t in pl.get("targets", [])],
        "resistance": pl.get("resistance"), "reasons": s.get("reasons"), "rejections": s.get("rejections"),
    }.items() if v is not None}


def template(s: dict, regime: str) -> dict:
    f, pl = facts(s), s.get("plan") or {}
    sig = s["signal"].replace("_", " ").lower()
    trend = ("price above EMA20, EMA50 and EMA200 (fully aligned)" if s["close"] > s["ema20"] > s["ema50"] > s["ema200"]
             else "price above EMA50 and EMA200" if s["close"] > s["ema50"] > s["ema200"] else "trend not fully aligned")
    if s.get("box_top"):
        box = (f"{s.get('box_days')}-session box between ₹{_r(s.get('box_bottom'))} and ₹{_r(s.get('box_top'))} "
               f"({s.get('box_depth_pct')}% deep), resistance tested {s.get('touches', 0)} times.")
    else:
        box = "No active box; this is a trend-following setup."
    vol = (f"Volume {s['rvol']:.1f}× its 50-day average." if s.get("rvol") else "")
    if s.get("contraction") is not None:
        vol += f" Volume over the last 10 sessions is {abs(s['contraction'])*100:.0f}% {'below' if s['contraction'] > 0 else 'above'} average."
    if s.get("delivery_pct") is not None:
        vol += f" Delivery {s['delivery_pct']}% (20-day avg {s.get('delivery_avg20')}%)."
    else:
        vol += " Delivery data: N/A."
    rs = f"RS rank {s.get('rs_rank', 0):.0f}/100" + (f"; {s['rs_n50_3m']:+.1f} pp vs Nifty 50 over 3 months" if s.get("rs_n50_3m") is not None else "")
    risks = list(s.get("rejections", []))
    if pl.get("problem"):
        risks.append(pl["problem"])
    for t in pl.get("targets", []):
        risks += t.get("flags", [])
    if regime in C.DOWNGRADE_IN:
        risks.append(f"market regime is {regime}")
    inval = []
    if pl.get("stop"):
        inval.append(f"a close below ₹{_r(pl['stop'])}")
    if s["signal"] in ("BREAKOUT", "RETEST", "CONTINUATION") and s.get("box_top"):
        inval.append(f"a close back below the box top ₹{_r(s['box_top'])}")
    if s["signal"] == "PRE_BREAKOUT":
        inval.append(f"a close below the box floor ₹{_r(s.get('box_bottom'))}")
    return {
        "why": f"Qualified as {sig}: " + "; ".join(s.get("reasons", [])) + ".",
        "structure": box, "trend": trend.capitalize() + ".", "volume": vol.strip(), "relative_strength": rs + ".",
        "sector": f"{s.get('sector') or 'Unclassified'} ({s.get('sector_strength') or 'n/a'} sector).",
        "entry": (f"Entry ₹{_r(pl.get('entry'))} ({pl.get('entry_note')}); stop ₹{_r(pl.get('stop'))} "
                  f"({pl.get('stop_pct')}%); targets " + ", ".join(f"₹{_r(t['price'])}" for t in pl.get("targets", [])) + ".")
                 if pl.get("valid") else "No valid trade plan.",
        "risks": risks or ["no specific flags beyond normal market risk"],
        "invalidation": inval, "source": "calculated",
    }


NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*\.?\d*")


def _numbers(obj) -> set[float]:
    out = set()
    for m in NUM.findall(json.dumps(obj, ensure_ascii=False)):
        try:
            out.add(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def _grounded(text: str, allowed: set[float]) -> bool:
    for m in NUM.findall(text):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        if v in (1, 2, 3, 4, 5, 10, 20, 50, 200) or v == 0:
            continue
        if not any(abs(v - a) <= max(0.011 * abs(a), 0.051) for a in allowed):
            return False
    return True


def gemini(s: dict, base: dict, key: str) -> str | None:
    payload = {"facts": facts(s), "summary": base}
    prompt = ("You are an equity research assistant for an Indian swing-trading scanner. Rewrite the summary below into "
              "4–6 short, plain-English sentences for a trader: why it qualified, the box structure, trend, volume, "
              "relative strength, the entry/stop/targets, the key risks and what would invalidate the setup. "
              "Use ONLY numbers that appear in the JSON. Do not add fundamentals, news, predictions or any new number. "
              "Do not tell the reader to buy or sell.\n\n" + json.dumps(payload, ensure_ascii=False))
    try:
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{C.GEMINI_MODEL}:generateContent",
                          params={"key": key}, json={"contents": [{"parts": [{"text": prompt}]}],
                                                     "generationConfig": {"temperature": 0.2, "maxOutputTokens": 400}},
                          timeout=30)
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:  # noqa: BLE001
        log.info("gemini failed for %s: %s", s["symbol"], e)
        return None
    return text if _grounded(text, _numbers(payload)) else None


def summarise(stocks: list[dict], regime: str, use_ai: bool) -> dict:
    key = os.getenv("GEMINI_API_KEY") if use_ai else None
    out, ai_ok, ai_rejected = {}, 0, 0
    for s in stocks[:C.AI_MAX_STOCKS]:
        base = template(s, regime)
        if key:
            text = gemini(s, base, key)
            if text:
                base["ai_text"], base["source"] = text, f"AI ({C.GEMINI_MODEL}), number-checked"
                ai_ok += 1
            else:
                ai_rejected += 1
        out[s["symbol"]] = base
    return {"summaries": out, "ai": {"enabled": bool(key), "accepted": ai_ok, "fallback": ai_rejected}}
