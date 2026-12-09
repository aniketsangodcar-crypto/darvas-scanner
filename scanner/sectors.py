"""Sector mapping and rotation.

Mapping: NSE's official Nifty 500 constituent list ('Industry' column). Stocks outside the Nifty 500 are
'Unclassified'. Sector performance uses the NSE sector index from Yahoo where one exists; otherwise the
median return of the sector's member stocks — always labelled with its source.
"""
from __future__ import annotations

import io
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import requests

log = logging.getLogger("darvas.sectors")

LIST_URLS = [
    "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
]
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0"}

# NSE industry → (display name, Yahoo index ticker or None)
INDEX_FOR = {
    "Financial Services": ("Nifty Financial Services", "NIFTY_FIN_SERVICE.NS"),
    "Information Technology": ("Nifty IT", "^CNXIT"),
    "Automobile and Auto Components": ("Nifty Auto", "^CNXAUTO"),
    "Healthcare": ("Nifty Pharma", "^CNXPHARMA"),
    "Fast Moving Consumer Goods": ("Nifty FMCG", "^CNXFMCG"),
    "Metals & Mining": ("Nifty Metal", "^CNXMETAL"),
    "Realty": ("Nifty Realty", "^CNXREALTY"),
    "Oil Gas & Consumable Fuels": ("Nifty Energy", "^CNXENERGY"),
    "Power": ("Nifty Energy", "^CNXENERGY"),
    "Media Entertainment & Publication": ("Nifty Media", "^CNXMEDIA"),
    "Construction": ("Nifty Infrastructure", "^CNXINFRA"),
    "Consumer Durables": ("Nifty Consumer Durables", "NIFTY_CONSR_DURBL.NS"),
}
EXTRA_INDICES = {"Nifty Bank": "^NSEBANK", "Nifty PSU Bank": "^CNXPSUBANK"}


def load_map(cache: Path) -> dict[str, str]:
    for url in LIST_URLS:
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            df.columns = [c.strip() for c in df.columns]
            if "Industry" in df and "Symbol" in df and len(df) > 400:
                cache.parent.mkdir(parents=True, exist_ok=True)
                df[["Symbol", "Industry"]].to_csv(cache, index=False)
                log.info("sector map: %d stocks from %s", len(df), url)
                return dict(zip(df["Symbol"].str.strip(), df["Industry"].str.strip()))
        except Exception as e:  # noqa: BLE001
            log.info("sector list %s failed: %s", url, e)
    if cache.exists():
        df = pd.read_csv(cache)
        return dict(zip(df["Symbol"], df["Industry"]))
    return {}


def tickers() -> dict[str, str]:
    t = {name: tk for name, tk in INDEX_FOR.values()}
    t.update(EXTRA_INDICES)
    return t


def _ret(s: pd.Series, n: int) -> float | None:
    s = s.dropna()
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1) if len(s) > n else None


def table(smap: dict[str, str], closes: dict[str, pd.Series], index_closes: dict[str, pd.Series],
          n500: pd.Series | None, rs_rank: dict[str, float]) -> tuple[list[dict], dict[str, pd.Series]]:
    """Returns (sector rows ranked strongest first, {industry: series used for RS-vs-sector})."""
    by_ind: dict[str, list[str]] = {}
    for sym, ind in smap.items():
        if sym in closes:
            by_ind.setdefault(ind, []).append(sym)
    rows, series_for = [], {}
    nb = {p: _ret(n500, n) if n500 is not None else None for p, n in (("1w", 5), ("1m", 21), ("3m", 63))}
    for ind, syms in by_ind.items():
        name, tk = INDEX_FOR.get(ind, (ind, None))
        s = index_closes.get(tk) if tk else None
        if s is not None and len(s.dropna()) > 70:
            src = f"{name} index"
        else:
            mat = pd.DataFrame({x: closes[x] for x in syms}).dropna(how="all")
            if mat.shape[1] < 3:
                continue
            s = (mat / mat.bfill().iloc[0]).median(axis=1)
            src = f"median of {mat.shape[1]} member stocks (no index data)"
        series_for[ind] = s
        r = {p: _ret(s, n) for p, n in (("1w", 5), ("1m", 21), ("3m", 63))}
        rel = {p: (r[p] - nb[p]) * 100 if r[p] is not None and nb[p] is not None else None for p in r}
        members = sorted([x for x in syms if x in rs_rank], key=lambda x: -rs_rank[x])
        rows.append({"sector": ind, "basis": src, "stocks": len(syms),
                     "ret_1w": round(r["1w"] * 100, 2) if r["1w"] is not None else None,
                     "ret_1m": round(r["1m"] * 100, 2) if r["1m"] is not None else None,
                     "ret_3m": round(r["3m"] * 100, 2) if r["3m"] is not None else None,
                     "rs_1m": round(rel["1m"], 2) if rel["1m"] is not None else None,
                     "rs_3m": round(rel["3m"], 2) if rel["3m"] is not None else None,
                     "avg_rs_rank": round(float(np.mean([rs_rank[x] for x in members])), 1) if members else None,
                     "leaders": [{"symbol": x, "rs_rank": round(rs_rank[x], 0)} for x in members[:5]]})
    valid = [r for r in rows if r["rs_1m"] is not None and r["rs_3m"] is not None]
    for key in ("rs_1m", "rs_3m"):
        for i, r in enumerate(sorted(valid, key=lambda r: -r[key]), 1):
            r[f"rank_{key[3:]}"] = i
    for r in valid:
        r["score"] = round(0.5 * r["rs_1m"] + 0.5 * r["rs_3m"], 2)
        d = r["rank_3m"] - r["rank_1m"]
        r["trend"] = "improving" if d >= 2 else "deteriorating" if d <= -2 else "steady"
    rows.sort(key=lambda r: -(r.get("score") if r.get("score") is not None else -1e9))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        n = len(valid)
        r["strength"] = ("strong" if i <= max(1, n // 3) else "weak" if i > n - max(1, n // 3) else "neutral") if r.get("score") is not None else "n/a"
    return rows, series_for
