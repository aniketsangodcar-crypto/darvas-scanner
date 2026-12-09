"""Universe and price data (free sources: NSE equity list + Yahoo Finance via yfinance)."""
from __future__ import annotations

import io
import time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

from . import config as C

UNIVERSE_URLS = [
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://archives.nseindia.com/content/equities/EQUITY_L.csv",
]
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "text/csv,*/*"}


def load_universe(cache: Path) -> list[str]:
    """All NSE-listed equities. Falls back to the last cached copy if NSE refuses."""
    for url in UNIVERSE_URLS:
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            df.columns = [c.strip().upper() for c in df.columns]
            df["SERIES"] = df["SERIES"].astype(str).str.strip()
            df = df[df["SERIES"].isin(C.SERIES)]
            syms = sorted(df["SYMBOL"].astype(str).str.strip().unique())
            if len(syms) > 500:
                cache.parent.mkdir(parents=True, exist_ok=True)
                pd.Series(syms, name="SYMBOL").to_csv(cache, index=False)
                print(f"Universe: {len(syms)} symbols from NSE")
                return syms
        except Exception as e:  # noqa: BLE001
            print(f"Universe fetch failed ({url}): {e}")
    if cache.exists():
        syms = pd.read_csv(cache)["SYMBOL"].astype(str).tolist()
        print(f"Universe: {len(syms)} symbols from cache")
        return syms
    raise RuntimeError("No universe available (NSE unreachable and no cache).")


def download(symbols: list[str], chunk: int = 200) -> dict[str, pd.DataFrame]:
    """Daily OHLCV for every symbol. During market hours the last row is today's live bar."""
    out: dict[str, pd.DataFrame] = {}
    tickers = [f"{s}.NS" for s in symbols]
    for i in range(0, len(tickers), chunk):
        batch = tickers[i:i + chunk]
        for attempt in range(3):
            try:
                raw = yf.download(batch, period=C.HISTORY, interval="1d", group_by="ticker",
                                  auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                print(f"Batch {i} attempt {attempt + 1} failed: {e}")
                time.sleep(5 * (attempt + 1))
        else:
            continue
        for t in batch:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                if len(df):
                    df.index = pd.to_datetime(df.index).tz_localize(None)
                    out[t[:-3]] = df
            except Exception:  # noqa: BLE001
                pass
        print(f"Downloaded {min(i + chunk, len(tickers))}/{len(tickers)}")
        time.sleep(1)
    return out


def index_bars() -> pd.DataFrame:
    df = yf.download(C.INDEX_TICKER, period=C.HISTORY, interval="1d", auto_adjust=False, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df.dropna(subset=["Close"])
