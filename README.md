> **Moved.** This tool now lives in [wave-screener](https://github.com/aniketsangodcar-crypto/wave-screener/tree/main/tools/darvas) and at https://aniketsangodcar-crypto.github.io/wave-screener/darvas/. This repo is kept for its history.

# Darvas Scanner v2 — NSE swing-trading intelligence

A free, automated research and decision-support system for Indian equities. It looks for stocks with the potential for 3–4% swing moves using Darvas boxes, volume, trend, relative strength and market conditions. It runs on GitHub Actions and publishes to GitHub Pages. **It never places orders**, and its trades are paper trades.

**Dashboard:** https://aniketsangodcar-crypto.github.io/darvas-scanner/

## What it answers

| Question | Where |
|---|---|
| Which stocks are preparing to break out? | Pre-Breakout |
| Which have confirmed breakouts, retests or continuation? | Breakouts |
| Which have the strongest momentum? | Momentum, plus the RS leaderboard |
| Which have the best risk/reward? | Top Ranked (sort by R:R) |
| Which look like false breakouts? | Breakouts → Failed, and the Overview |
| How much capital should go into a trade? | Stock Research → position size (from Settings) |
| How has the strategy done historically? | Backtesting Lab |
| Is the market favourable right now? | Market regime banner on the Overview |

## How a stock is classified

All signals use only data available at the signal's close. The same code runs the live scan and the backtest.

- **Darvas box (classic).** The top is the highest high of the last 60 sessions, held for 3 sessions. The floor is the lowest low *since that top*, also held for 3 sessions. A box needs at least 10 sessions and can be no more than 15% deep.
- **PRE_BREAKOUT:** price 0–5% below the top, volume over the last 10 days at least 10% below the prior 50 days *or* the daily range tightening (ATR10 ÷ box ATR ≤ 0.85), the top tested at least twice, close > EMA50 > EMA200, and RS rank ≥ 50.
- **BREAKOUT:** a close at least 0.2% above yesterday's box top, with relative volume ≥ 2×, close > EMA20 > EMA50, 1-month return ahead of Nifty 50 and no long upper wick. If any of these is missing it becomes **WEAK_BREAKOUT**, with the missing items listed.
- **FAILED_BREAKOUT:** broke out within the last 10 sessions and has now closed more than 1% back below the box top.
- **RETEST:** broke out recently, pulled back to within 2% of the old top and closed above it.
- **CONTINUATION:** broke out recently and made a new closing high.
- **MOMENTUM:** close > EMA20 > EMA50 > EMA200, RS rank ≥ 80 and within 7% of the 52-week high. More than 6% above EMA20 counts as extended.

## Darvas Quality Score (100 points)

| Factor | Weight | Measured by |
|---|---:|---|
| Darvas quality | 25 | box length and depth, separate tests of the top, range tightening, closeness to the 52-week high, close position on breakout day |
| Volume | 20 | relative volume (breakouts and momentum), or volume contraction and up-day vs down-day volume (pre-breakouts and retests) |
| Trend | 15 | close > EMA20, EMA20 > EMA50, EMA50 > EMA200, EMA50 rising |
| Relative strength | 15 | RS rank percentile, and whether it improved over the last month |
| Accumulation | 10 | CMF20, OBV trend, NSE delivery % when available (otherwise "delivery N/A" and scored on CMF and OBV only) |
| Liquidity | 10 | 50-day average traded value |
| Market regime | 5 | five-level regime |

Grades: **85+ Excellent · 75+ Strong · 65+ Watchlist · below 65 Avoid.**

These rules apply after the score is calculated:

- **Hard rejections always mean Avoid**, whatever the score. They are: failed breakout, more than 5% above the box on breakout day, a stop wider than 6%, and illiquid or bad data.
- Weak breakouts and in-box stocks are capped at Watchlist.
- In a bearish market every grade drops one level.

Weights and thresholds are in `scanner/config.py`.

## Trade plan

- **Entry:** the trigger price for pre-breakouts and momentum, or the next open for breakouts and retests.
- **Stop:** the tighter of the structure (box floor, 3% under the old top for retests, or the 10-day low for momentum) and 1.2 × ATR below entry.
- **Targets:** +2%, +3% and +4%. Each target is checked against the nearest overhead swing high and against 3 × daily ATR, and flagged if either gets in the way.
- **Position size** = rupee risk ÷ (entry − stop), capped by maximum position size.
- **Net returns** include STT, exchange charges, SEBI fees, stamp duty, GST, DP charges and slippage.

## Schedule (GitHub Actions)

| When (IST) | What |
|---|---|
| 09:45, 12:00, 14:15 (Mon–Fri) | Live scan. Today's volume is projected with a U-shaped intraday curve. Sends alerts and applies paper stops and targets that have actually traded. |
| 16:00 (Mon–Fri) | End-of-day scan: signals on the close, paper orders for the next open, trailing and time stops, equity curve, AI summaries |
| Saturday 06:00 | 1-, 3- and 5-year backtest, then republishes the dashboard |

You can also run an **on-demand scan**: open [Actions → Darvas scan](https://github.com/aniketsangodcar-crypto/darvas-scanner/actions/workflows/scan.yml), choose **Run workflow**, select `auto`, `intraday` or `eod`, and confirm. When the run finishes and Pages publishes, use **Reload data** on the dashboard to fetch the latest JSON immediately. The dashboard's **Run scan now** shortcut opens this workflow page; it does not bypass GitHub's sign-in and workflow permissions.

The full test suite runs before every scan and every code update. Nothing is published if a test fails.

## Setup and secrets (Settings → Secrets and variables → Actions)

| Secret | Purpose |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram alerts. Create a bot with @BotFather, message it once, then get your chat id. |
| `SMTP_USER`, `SMTP_PASS`, `ALERT_TO` (`SMTP_HOST`, `SMTP_PORT` optional) | Email alerts (a Gmail App Password works) |
| `GEMINI_API_KEY` | Optional. Rewords research summaries. Free tier is enough. |

Repository settings needed: **Actions → Workflow permissions: Read and write**, and **Pages → Source: GitHub Actions**.

## Data sources

| Data | Source | When unavailable |
|---|---|---|
| Daily OHLCV | Yahoo Finance via `yfinance` (split-adjusted, not dividend-adjusted, ~15 min delayed intraday) | Stock excluded and counted in Data health |
| Universe | NSE `EQUITY_L.csv` | Last cached copy |
| Nifty 50, Nifty 500, India VIX, sector indices | Yahoo | Shown as N/A. The regime uses the inputs it has; volatility falls back to Nifty 50 realised volatility, labelled as such. |
| Sector mapping | NSE Nifty 500 constituent list | "Unclassified" |
| Delivery % | NSE `sec_bhavdata_full` daily file | **N/A**. Never estimated. |

Data checks: stale bars, too little history, any one-day move of more than 35% inside the box window, and any one-day drop of more than 45% in the last year (typical of an unadjusted split). These stocks are excluded, not "fixed".

## Files

```
scanner/config.py        all settings
scanner/darvas.py        vectorised classic Darvas box engine, trailing stop, intraday volume curve
scanner/indicators.py    EMA, ATR, relative volume, OBV, CMF, returns
scanner/signals.py       signal classifier (shared by the live scan and the backtest)
scanner/scoring.py       100-point score, grades, hard rejections
scanner/relstrength.py   relative performance vs Nifty 50, Nifty 500 and sector; RS rank
scanner/regime.py        five-level market regime
scanner/sectors.py       sector mapping and rotation table
scanner/plan.py          entry, stop, targets, resistance and ATR checks, sizing, Indian costs
scanner/delivery.py      NSE delivery statistics
scanner/portfolio.py     paper portfolio (next-open fills, partial exits, trailing stops, equity curve)
scanner/alerts.py        Telegram and email alerts, de-duplicated
scanner/analyst.py       research summaries (factual, optionally reworded by AI with a number check)
scanner/backtest.py      backtester; scanner/backtest_run.py downloads data and runs it
scanner/run.py           orchestration for each scan
docs/index.html          dashboard
tests/                   pytest suite (python -m pytest)
IMPLEMENTATION_AUDIT.md  v1 audit, design decisions, phase log
```

## Known limitations

- Yahoo data is free and unofficial and can lag or miss bars.
- The backtest uses today's stock list, so delisted companies are missing (survivorship bias). It also applies today's sector membership to the past. Both are stated on the Backtesting page.
- Delivery data depends on NSE allowing GitHub's servers. If it doesn't, the dashboard shows N/A.

*Research tool. Paper signals only. This is not investment advice.*
