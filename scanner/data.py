"""Data access (free sources): NSE equity list, Yahoo Finance daily bars via yfinance.
Retries with back-off, rate-limit pauses, validation and a health report. Missing data stays missing."""
from __future__ import annotations

import io
import logging
import time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

from . import config as C

log = logging.getLogger("darvas.data")
UNIVERSE_URLS = [
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://archives.nseindia.com/content/equities/EQUITY_L.csv",
]
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "text/csv,*/*"}


def load_universe(cache: Path) -> tuple[list[str], str]:
    for url in UNIVERSE_URLS:
        for attempt in range(2):
            try:
                r = requests.get(url, headers=HEADERS, timeout=30)
                r.raise_for_status()
                df = pd.read_csv(io.StringIO(r.text))
                df.columns = [c.strip().upper() for c in df.columns]
                df["SERIES"] = df["SERIES"].astype(str).str.strip()
                syms = sorted(df[df["SERIES"].isin(C.SERIES)]["SYMBOL"].astype(str).str.strip().unique())
                if len(syms) > 500:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    pd.Series(syms, name="SYMBOL").to_csv(cache, index=False)
                    return syms, "NSE EQUITY_L.csv (live)"
            except Exception as e:  # noqa: BLE001
                log.warning("universe %s attempt %d: %s", url, attempt + 1, e)
                time.sleep(3)
    if cache.exists():
        return pd.read_csv(cache)["SYMBOL"].astype(str).tolist(), "NSE EQUITY_L.csv (cached copy)"
    raise RuntimeError("No universe available (NSE unreachable and no cache).")


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
    df = df[(df["Close"] > 0) & (df["High"] >= df["Low"])]
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    return df[~df.index.duplicated(keep="last")].sort_index()


def download(symbols: list[str], period: str = C.HISTORY, chunk: int = 150, suffix: str = ".NS") -> tuple[dict, dict]:
    out: dict[str, pd.DataFrame] = {}
    failed_batches = 0
    tickers = [f"{s}{suffix}" for s in symbols]
    for i in range(0, len(tickers), chunk):
        batch = tickers[i:i + chunk]
        raw = None
        for attempt in range(3):
            try:
                raw = yf.download(batch, period=period, interval="1d", group_by="ticker", auto_adjust=False,
                                  threads=True, progress=False, timeout=30)
                break
            except Exception as e:  # noqa: BLE001
                log.warning("batch %d attempt %d: %s", i, attempt + 1, e)
                time.sleep(5 * (attempt + 1))
        if raw is None or raw.empty:
            failed_batches += 1
            continue
        for t in batch:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = _clean(df)
                if len(df):
                    out[t[: -len(suffix)] if suffix else t] = df
            except Exception:  # noqa: BLE001
                pass
        log.info("downloaded %d/%d", min(i + chunk, len(tickers)), len(tickers))
        time.sleep(1.0)   # rate-limit courtesy
    return out, {"requested": len(symbols), "received": len(out), "failed_batches": failed_batches}


def series(ticker: str, period: str = C.HISTORY) -> pd.DataFrame | None:
    for attempt in range(3):
        try:
            df = yf.download(ticker, period=period, interval="1d", auto_adjust=False, progress=False, timeout=30)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = _clean(df) if len(df) else df
            return df if len(df) else None
        except Exception as e:  # noqa: BLE001
            log.warning("%s attempt %d: %s", ticker, attempt + 1, e)
            time.sleep(3 * (attempt + 1))
    return None


def index_bars() -> pd.DataFrame:
    df = series(C.INDEX_N50)
    if df is None:
        raise RuntimeError("Nifty 50 data unavailable — cannot determine the session date")
    return df


def validate(raw: dict[str, pd.DataFrame], session: pd.Timestamp) -> tuple[dict, dict]:
    """Splits symbols into usable vs excluded, with reasons. Excluded stocks never produce signals."""
    good, reasons = {}, {"stale": [], "short_history": [], "bad_tick": []}
    for s, df in raw.items():
        # Allow up to STALE_DAYS calendar days behind the index's last bar (per config.py's own
        # comment). An *exact*-match requirement here wrongly excludes almost the whole universe
        # whenever per-symbol batch downloads land a session behind the separately-fetched index
        # (a known yfinance batch-vs-single-ticker timing quirk) — this was observed emptying the
        # scan on 2026-12-12 (2595/2615 symbols wrongly marked stale). A bar *ahead* of the index
        # (data glitch) is still rejected.
        lag = (session - df.index[-1]).days
        if lag > C.STALE_DAYS or lag < 0:
            reasons["stale"].append(s)
            continue
        if len(df) < C.MIN_BARS:
            reasons["short_history"].append(s)
            continue
        r = df["Close"].pct_change()
        # a >35% one-day move inside the box window, or a >45% one-day drop in the last year
        # (typical of an unadjusted split/bonus) makes box levels and stops unreliable → exclude
        if (r.tail(C.BOX_LOOKBACK).abs() > C.MAX_ONE_DAY_MOVE).any() or (r.tail(250) < -0.45).any():
            reasons["bad_tick"].append(s)
            continue
        good[s] = df
    return good, {k: {"count": len(v), "examples": v[:12]} for k, v in reasons.items()}
