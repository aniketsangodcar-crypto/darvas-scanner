"""
Darvas Day — confluence watchlist.

Combines three of this account's existing, independently-maintained NSE
screeners by *intersection*, not by mixing or re-weighting their logic:

  1. Darvas Scanner (this repo)   — box breakout / pre-breakout technical setup.
  2. Wave Screener                — Buffett-style fundamentals gate + momentum
                                     timing + an AI news veto.
  3. Daily Scanner ("Final Trader")— institutional-grade fundamentals +
                                     technicals shortlist with its own
                                     conviction score.

A stock only makes today's confluence watchlist if *all three* engines
independently call it good on the same day. Each engine's own thresholds and
code are left untouched — this module only reads their already-published
output and intersects the symbol sets. Nothing here re-scores or overrides
any of the three engines.

This is a *pre-market* watchlist, not a trade trigger. The intraday entry
discipline (box breakout, stop, target, same-day exit) is applied separately,
live, only to names that appear here — see entry_timer.py.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("confluence")

WAVE_SCREENER_URL = "https://aniketsangodcar-crypto.github.io/wave-screener/data.json"
DAILY_SCANNER_URL = "https://aniketsangodcar-crypto.github.io/Daily-Scanner/daily.json"

# Darvas signals worth watching today: an active or forming box setup.
# FAILED_BREAKOUT / WEAK_BREAKOUT are explicitly excluded — those are
# negative signals, not candidates.
DARVAS_OK_SIGNALS = {"IN_BOX", "RETEST", "BREAKOUT", "CONTINUATION"}

_UA = {"User-Agent": "darvas-day-confluence/1.0"}


def _fetch_json(url: str, timeout: int = 30) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        log.warning("confluence: could not fetch %s: %s", url, e)
        return None


def _load_json(path_or_url: str) -> dict[str, Any] | None:
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return _fetch_json(path_or_url)
    p = Path(path_or_url)
    if not p.exists():
        log.warning("confluence: local file missing: %s", p)
        return None
    return json.loads(p.read_text(encoding="utf-8"))


@dataclass
class EngineVote:
    """One engine's opinion on one symbol, kept separate — never merged."""
    engine: str
    approved: bool
    signal: str = ""
    score: float | None = None
    detail: dict = field(default_factory=dict)


def darvas_votes(latest_json: dict[str, Any]) -> dict[str, EngineVote]:
    votes: dict[str, EngineVote] = {}
    for s in latest_json.get("stocks", []):
        sym = s.get("symbol")
        if not sym:
            continue
        sig = s.get("signal", "")
        votes[sym] = EngineVote(
            engine="darvas",
            approved=sig in DARVAS_OK_SIGNALS,
            signal=sig,
            score=s.get("score"),
            detail={
                "grade": s.get("grade"),
                "box_top": s.get("box_top"),
                "box_bottom": s.get("box_bottom"),
                "plan": s.get("plan"),
            },
        )
    return votes


def wave_votes(wave_json: dict[str, Any], mode: str = "strict") -> dict[str, EngineVote]:
    """mode="strict": Wave approves only a live breakout-on-volume (momentum bucket).
    mode="soft": Wave also approves quality names in an uptrend awaiting breakout
    (watch bucket) — looser, fires more often. Both still require the Buffett gate."""
    votes: dict[str, EngineVote] = {}
    for bucket in ("momentum", "watch"):
        for s in wave_json.get(bucket, []) or []:
            sym = s.get("symbol")
            if not sym:
                continue
            t = s.get("t", {}) or {}
            gate_ok = bool(s.get("gate"))
            if mode == "soft":
                # quality + genuine uptrend; a live breakout not required
                approved = gate_ok and (bool(t.get("breakout")) or bool(t.get("trend_ok")))
            else:
                # strict: only the momentum bucket with a live breakout on volume
                approved = gate_ok and bucket == "momentum" and bool(t.get("breakout"))
            # Keep the strongest vote if a symbol appears in both lists.
            if sym in votes and votes[sym].approved and not approved:
                continue
            votes[sym] = EngineVote(
                engine="wave",
                approved=approved,
                signal=s.get("signal", ""),
                score=t.get("rs"),
                detail={"gate": gate_ok, "trend_ok": t.get("trend_ok"),
                        "breakout": t.get("breakout"), "rs": t.get("rs"), "mode": mode},
            )
    return votes


def daily_scanner_votes(daily_json: dict[str, Any]) -> dict[str, EngineVote]:
    votes: dict[str, EngineVote] = {}
    for s in daily_json.get("stocks", []) or []:
        sym = s.get("ticker")
        if not sym:
            continue
        approved = (
            s.get("shortlist_eligible") == "YES"
            and s.get("fundamentals_approved") == "YES"
            and s.get("technicals_approved") == "YES"
            and s.get("entry_signal") == "BUY ZONE"
        )
        votes[sym] = EngineVote(
            engine="daily_scanner",
            approved=approved,
            signal=s.get("entry_signal", ""),
            score=s.get("conviction"),
            detail={
                "conviction_label": s.get("conviction_label"),
                "red_flag_severity": s.get("red_flag_severity"),
            },
        )
    return votes


def build_confluence(
    darvas_latest_path: str,
    wave_url: str = WAVE_SCREENER_URL,
    daily_url: str = DAILY_SCANNER_URL,
    wave_mode: str = "strict",
    min_votes: int = 3,
    darvas_required: bool = True,
) -> dict[str, Any]:
    """Returns the day's confluence payload.
    min_votes: how many of the three engines must approve (3 = strict all-three,
    2 = any two). darvas_required: if True, the Darvas box setup must be one of
    them (the entry engine) — a name can't qualify on Wave+Daily alone."""
    darvas_json = _load_json(darvas_latest_path) or {}
    wave_json = _load_json(wave_url) or {}
    daily_json = _load_json(daily_url) or {}

    dv = darvas_votes(darvas_json)
    wv = wave_votes(wave_json, mode=wave_mode)
    fv = daily_scanner_votes(daily_json)

    all_symbols = set(dv) | set(wv) | set(fv)
    rows = []
    for sym in sorted(all_symbols):
        d, w, f = dv.get(sym), wv.get(sym), fv.get(sym)
        approved_count = sum(1 for v in (d, w, f) if v and v.approved)
        confluence = approved_count >= min_votes and (not darvas_required or bool(d and d.approved))
        rows.append({
            "symbol": sym,
            "confluence": confluence,
            "approved_count": approved_count,
            "darvas": {"present": d is not None, "approved": bool(d and d.approved),
                       "signal": d.signal if d else None, "score": d.score if d else None,
                       "detail": d.detail if d else None},
            "wave": {"present": w is not None, "approved": bool(w and w.approved),
                     "signal": w.signal if w else None, "score": w.score if w else None,
                     "detail": w.detail if w else None},
            "daily_scanner": {"present": f is not None, "approved": bool(f and f.approved),
                               "signal": f.signal if f else None, "score": f.score if f else None,
                               "detail": f.detail if f else None},
        })

    watchlist = sorted([r for r in rows if r["confluence"]], key=lambda r: r["symbol"])

    return {
        "schema_version": 1,
        "sources": {
            "darvas": bool(darvas_json),
            "wave": bool(wave_json),
            "daily_scanner": bool(daily_json),
        },
        "universe_sizes": {
            "darvas": len(dv), "wave": len(wv), "daily_scanner": len(fv),
        },
        "wave_mode": wave_mode,
        "min_votes": min_votes,
        "darvas_required": darvas_required,
        "watchlist": watchlist,
        "watchlist_symbols": [r["symbol"] for r in watchlist],
        "all_rows": rows,
        "note": (
            "A stock is on today's watchlist only if Darvas Scanner, Wave Screener "
            "and Daily Scanner independently approve it the same day. This is a "
            "pre-market shortlist, not a trade signal by itself — the actual entry "
            "trigger is a live intraday Darvas box breakout on one of these names."
        ),
    }


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    out_path = sys.argv[1] if len(sys.argv) > 1 else "docs/data/confluence.json"
    payload = build_confluence("docs/data/latest.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Confluence watchlist: {len(payload['watchlist'])} symbols -> {out_path}")
    for r in payload["watchlist"]:
        print(" ", r["symbol"])
