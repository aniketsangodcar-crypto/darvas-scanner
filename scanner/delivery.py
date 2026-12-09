"""Delivery statistics from NSE's official daily security-wise bhavcopy (sec_bhavdata_full).
If NSE refuses the request (common from cloud servers) every value is None and the UI shows N/A.
Nothing is estimated or substituted."""
from __future__ import annotations

import io
import logging
import time

import pandas as pd
import requests

log = logging.getLogger("darvas.delivery")
URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d}.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/124.0 Safari/537.36", "Accept": "text/csv,*/*", "Referer": "https://www.nseindia.com/"}


def parse(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text))
    df.columns = [c.strip().upper() for c in df.columns]
    df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip()
    df["SERIES"] = df["SERIES"].astype(str).str.strip()
    df = df[df["SERIES"].isin(["EQ", "BE"])]
    for c in ("DELIV_QTY", "DELIV_PER", "TTL_TRD_QNTY"):
        df[c] = pd.to_numeric(df[c].astype(str).str.strip().replace({"-": None, "": None}), errors="coerce")
    return df[["SYMBOL", "DELIV_QTY", "DELIV_PER", "TTL_TRD_QNTY"]]


def fetch(dates: list[pd.Timestamp], max_fail: int = 3) -> tuple[dict, dict]:
    """dates: most recent first. Returns ({symbol: {...}}, status)."""
    frames, fails, got = [], 0, []
    s = requests.Session()
    for d in dates:
        try:
            r = s.get(URL.format(d=d.strftime("%d%m%Y")), headers=HEADERS, timeout=15)
            if r.status_code == 200 and "DELIV_PER" in r.text[:500].upper():
                f = parse(r.text)
                f["date"] = d
                frames.append(f)
                got.append(str(d.date()))
                fails = 0
            else:
                fails += 1
        except Exception as e:  # noqa: BLE001
            log.info("delivery %s: %s", d.date(), e)
            fails += 1
        if fails >= max_fail and not frames:
            break
        time.sleep(0.3)
    if not frames:
        return {}, {"available": False, "note": "NSE delivery file unavailable from this server — shown as N/A"}
    all_ = pd.concat(frames)
    out = {}
    for sym, g in all_.groupby("SYMBOL"):
        g = g.sort_values("date")
        last = g.iloc[-1]
        if pd.isna(last["DELIV_PER"]):
            continue
        q = g["DELIV_QTY"].dropna()
        out[sym] = {
            "delivery_pct": round(float(last["DELIV_PER"]), 1),
            "delivery_avg20": round(float(g["DELIV_PER"].mean()), 1),
            "delivery_qty": int(last["DELIV_QTY"]) if not pd.isna(last["DELIV_QTY"]) else None,
            "delivery_qty_trend": round(float(q.tail(5).mean() / q.mean() - 1) * 100, 1) if len(q) >= 10 and q.mean() > 0 else None,
            "delivery_date": str(last["date"].date()),
        }
    return out, {"available": True, "days": len(got), "latest": got[0] if got else None, "source": "NSE sec_bhavdata_full"}
