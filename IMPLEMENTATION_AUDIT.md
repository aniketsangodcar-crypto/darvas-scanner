# Implementation Audit — Darvas Scanner v1 → v2

Audit date: 9 Dec 2026. Scope: every file in the repo, the GitHub Actions workflow, the published dashboard and the output of the live scan from 9 Dec 2026 (2,611 symbols).

---

## 1. Existing functionality (v1)

| Area | What v1 does | Files |
|---|---|---|
| Universe | All NSE equities, series EQ and BE, from NSE `EQUITY_L.csv`. Falls back to a cached copy. | `scanner/data.py` |
| Prices | Yahoo Finance via `yfinance`, 1 year of daily bars, batches of 200, 3 retries | `scanner/data.py` |
| Liquidity filter | Price ≥ ₹20 and 50-day average turnover ≥ ₹2 Cr | `scanner/darvas.py` |
| Trend filter | Price > SMA200, SMA50 > SMA200, box top within 10% of the 52-week high | `scanner/darvas.py` |
| Box detection | Longest window of 15–60 bars with depth ≤ 15% whose top and bottom were not touched in the last 3 bars | `find_box()` |
| Signals | BREAKOUT (above top, ≥ 2× volume), BREAKOUT_LOW_VOL, NEAR (≤ 3% below top), IN_BOX | `analyse()` |
| Intraday volume | Today's volume ÷ the share of the session elapsed (linear) | `session_fraction()` |
| Score | Ad-hoc, unbounded sum of volume, tightness, length and 3-month RS | `analyse()` |
| Regime | Nifty 50 vs SMA50/SMA200 → STRONG / OK / WEAK. Display only. | `run.py` |
| Paper trading | Enters at the breakout-day close. Stop at the box low, trailed to new box lows, exits on a close below the stop. No quantity, no costs, no targets. | `run.py` |
| Alerts | Email (SMTP), one per stock per session | `notify.py` |
| Dashboard | Static GitHub Pages site with tabs, sortable tables and a per-stock SVG chart with the box, volume, trade plan and position sizer | `docs/index.html` |
| Scheduling | GitHub Actions at 09:45, 12:00, 14:15 and 16:00 IST on weekdays. Commits state JSON and deploys Pages from an artifact. | `.github/workflows/scan.yml` |
| Tests | One synthetic end-to-end script. Not run in CI. | `tests/test_synthetic.py` |

## 2. Findings from live data (9 Dec 2026 scan)

Measured on the 149 boxed candidates the live scan produced:

| Metric | Min | 25% | Median | 75% | Max |
|---|---|---|---|---|---|
| Box depth % | 6.4 | 13.3 | **14.1** | 14.6 | 15.0 |
| Stop distance from trigger % | 6.6 | 13.5 | **14.3** | 14.8 | 15.2 |
| Reward:risk to measured target | 0.94 | 0.97 | 0.97 | 0.97 | 0.97 |

**Conclusion.** v1 picks the *longest* window that still fits under the 15% cap, so most boxes are stretched to the cap. They include the run-up into the high, not just the consolidation after it. A stop at that box low sits about 14% below the entry. That is incompatible with a 3–4% target, and the reward:risk of about 0.97 everywhere is an artefact of the method.

## 3. Missing functionality (against the v2 brief)

- No dedicated pre-breakout logic. "Near" is only distance-based, so any stock drifting sideways near a high qualifies. There are no checks for volume contraction or range tightening.
- No failed breakout, retest or continuation detection. A breakout disappears from the scanner the day after it happens.
- No momentum scanner.
- RS is measured against Nifty 50 over 3 months only. There is no Nifty 500, no sector, no 1-week/1-month/6-month RS and no leaderboard.
- The regime uses a single index and is not used in decisions. There is no breadth or volatility measure.
- The score is not bounded, not transparent and not configurable. There are no hard rejections.
- No EMAs, ATR, OBV, CMF or delivery data. No sector mapping or sector rotation view.
- No 2/3/4% targets, no check of targets against overhead resistance or volatility, and no transaction costs.
- Paper trading has no position size, capital, partial exits, costs, equity curve or concentration checks.
- No backtest, which means there is no evidence the strategy works.
- No Telegram alerts and no AI summaries.
- Tests are not run before deployment.

## 4. Technical debt and bugs

1. **Box definition** (section 2): the main defect. It doesn't match Darvas' own definition, where the box starts at the new high and the floor is the lowest low *after* that high.
2. **Scalar box search** (`find_box`, a Python loop of up to 46 windows per call) is fine for one scan, but far too slow to run for every stock on every day of a 5-year backtest.
3. **Paper entries at the signal bar's close** are slightly optimistic. A system that confirms on the close can only buy at the next open.
4. **The linear intraday volume projection overstates morning volume.** NSE volume is U-shaped, so at 09:45 about 15–18% of the day's volume has traded, not the 8% a linear model assumes. Early runs therefore flagged too many stocks as high volume.
5. **One year of history** is borderline for a 200-day average and 6-month RS.
6. **No data validation**: no check for stale bars, bad ticks or unadjusted corporate actions.
7. **Signals vanish the next day**: no state carries over between days except the paper book.
8. **SMA trend filters** can be kept, but the brief asks for EMA alignment.
9. **The dashboard shows an empty Breakouts tab** on most days, which looks broken.

## 5. Data reliability

| Data | Source | Reliability | v2 handling |
|---|---|---|---|
| Daily OHLCV | Yahoo Finance (`yfinance`) | Free and unofficial. About 15 minutes delayed intraday. Occasional missing bars. Split-adjusted, not dividend-adjusted. | Keep. Add freshness, gap and bad-tick checks, extend history to 2 years for the live scan and 5 years for the backtest, and log failures |
| Universe | NSE `EQUITY_L.csv` | Official. Cloud IPs are sometimes blocked. | Keep, with the existing cache fallback |
| Indices | Yahoo (`^NSEI`, `^CRSLDX`, `^INDIAVIX`, sector `^CNX…`) | Some sector tickers may be missing | Use what loads; show N/A for the rest. Never substitute silently. |
| Sector mapping | NSE Nifty 500 constituent list (`Industry` column) | Official. Covers Nifty 500 stocks only | Other stocks are shown as "Unclassified" |
| Delivery % | NSE `sec_bhavdata_full_DDMMYYYY.csv` | Official. May be blocked from GitHub runners | Use when it loads. Otherwise N/A, clearly labelled, never estimated. |
| Corporate actions | Yahoo split adjustment | Usually correct. Some misses. | Flag one-day moves beyond ±35% as possible bad data and exclude those stocks from signals |
| Delisted stocks | Not available free | — | The backtest has survivorship bias. This is stated on the Backtesting page. |

## 6. Proposed changes

**Phase 1 — foundation**
- Vectorised Darvas box engine using the classic definition: the top is the highest high of the last 60 bars, held for 3 sessions; the floor is the lowest low since that top, also held for 3 sessions. One engine serves both the live scan and the backtest. A scalar reference version is kept for tests.
- Indicators: EMA 20/50/200, ATR14, relative volume, range tightening and volume contraction.
- Signal classifier: PRE_BREAKOUT, BREAKOUT, WEAK_BREAKOUT, FAILED_BREAKOUT, RETEST, CONTINUATION, MOMENTUM and IN_BOX, each using only bars up to the signal day.
- RS against Nifty 50, Nifty 500 and the sector, over 1 week, 1 month, 3 months and 6 months, plus a percentile RS rank and a leaderboard.
- Market regime with 5 levels, from both indices' trends, breadth (% of stocks above EMA 20/50/200), advance/decline and volatility.
- A configurable 100-point score with factor breakdown and hard rejections.
- Data validation, a U-shaped intraday volume curve and 2 years of history.

**Phase 2 — trading intelligence**
- Trade plan: entry, structure-or-ATR stop, targets at 2%, 3% and 4% checked against overhead resistance and ATR, risk-based sizing and Indian delivery costs (STT, exchange, SEBI, stamp duty, GST, DP charge, slippage).
- Accumulation: OBV trend, CMF20 and price-volume divergence. Delivery % from NSE when available, otherwise N/A.
- Sector rotation from NSE sector indices, with a member-stock median where an index isn't on Yahoo, clearly labelled.
- Paper portfolio v2: fills at the next open, partial exits at T1/T2/T3, breakeven and Darvas trailing stops, time stop, costs, equity curve, drawdown, sector caps and correlation.
- Alerts by Telegram and email, with de-duplication across runs.

**Phase 3 — validation**
- Backtest over 1, 3 and 5 years: signal at the close, fill at the next open, conservative handling when a bar hits both stop and target, costs and slippage, portfolio limits.
- Year-by-year out-of-sample table, parameter sensitivity check (not optimisation) and Nifty 500 buy-and-hold benchmark.
- Runs weekly as its own workflow.

**Phase 4 — AI and UX**
- Research summary per shortlisted stock, built from the computed numbers. Optionally reworded by Gemini (free tier) when a key is set. Any AI text containing a number not in the input data is discarded and the factual summary is used instead.
- New dashboard with Overview, Pre-Breakout, Breakouts, Momentum, Top Ranked, Sectors, Portfolio, Backtest Lab, Stock Research and Settings, plus search, filters, sorting and mobile layout.

## 7. Files

**Modified:** `scanner/config.py`, `scanner/darvas.py`, `scanner/data.py`, `scanner/run.py`, `scanner/notify.py` (kept as the email backend), `docs/index.html`, `.github/workflows/scan.yml`, `README.md`, `requirements.txt`, `.gitignore`

**New:** `scanner/indicators.py`, `scanner/signals.py`, `scanner/scoring.py`, `scanner/regime.py`, `scanner/sectors.py`, `scanner/plan.py`, `scanner/delivery.py`, `scanner/portfolio.py`, `scanner/alerts.py`, `scanner/analyst.py`, `scanner/backtest.py`, `tests/test_*.py` (pytest), `.github/workflows/backtest.yml`, `IMPLEMENTATION_AUDIT.md`

**Removed or replaced (with reason):**
- `trades.json` is replaced by `portfolio.json`. It held the v1 paper book, which had no open trades, and any legacy entries are migrated automatically.
- `analyse()` is replaced by `signals.classify()`, because the new classifier covers all v1 states.
- `tests/test_synthetic.py` is replaced by the pytest suite, which covers the same scenarios.
- Nothing user-facing is dropped. "In a box", "near breakout", "low-volume break", paper trades, history, the stock chart and the sizer all carry over.

## 8. Decisions that differ from the brief (and why)

- **Pre-breakout distance is 0–5% below resistance, not 1–5%.** A stock 0.3% below the top is the most relevant pre-breakout and shouldn't be hidden. This can be changed in `config.py`.
- **Delivery % in the score.** When delivery data is missing, the accumulation score is built from OBV and CMF only, scaled to its 10 points, and the stock is marked "delivery N/A". No delivery value is ever invented.
- **The stop is the tighter of the box floor and 1.2 × ATR below entry.** Setups needing a stop wider than 6% are rejected, because a 3–4% target system can't carry that risk.
- **Walk-forward without optimisation.** Parameters are fixed in advance. The backtest reports year-by-year results and a sensitivity grid to show robustness. It doesn't search for the best historical settings.

---

## Phase log

### Phase 1 — Audit and foundation ✅
- **Built:** classic vectorised box engine (`darvas.py`), indicators (`indicators.py`), classifier with 8 signal types (`signals.py`), RS vs Nifty 50, Nifty 500 and sector with a percentile rank (`relstrength.py`), five-level regime (`regime.py`), 100-point score with hard rejections and grade caps (`scoring.py`), data validation, a U-shaped intraday volume curve and 2 years of history (`data.py`).
- **Fixed during testing:** volume contraction was measured against a baseline that included the box itself, so a quiet box never looked quiet. It now compares the last 10 sessions with the 50 sessions before them. "Resistance tests" now counts separate approaches to the top, not days spent near it.
- **Tests:** vectorised box = reference implementation on 6 random price series; breakout, weak, chasing, failed, retest, continuation, pre-breakout quality, no look-ahead, missing data, relative volume.

### Phase 2 — Trading intelligence ✅
- **Built:** trade plan with resistance and ATR checks and Indian delivery costs (`plan.py`), delivery % from NSE or N/A (`delivery.py`), sector rotation (`sectors.py`), paper portfolio v2 (`portfolio.py`, which migrates the v1 book), Telegram and email alerts with stable de-duplication keys (`alerts.py`).
- **Tests:** position-size formula, the tighter-stop rule, wide-stop rejection, cost magnitude, resistance detection, portfolio fill → T1 → breakeven → stop path, gap-up cancel, regime and score entry blocks, v1 migration, alert de-duplication, failed-breakout alert only after a breakout alert.

### Phase 3 — Validation ✅
- **Built:** `backtest.py` using the same classifier, scorer and planner as live; next-open fills; stop counted before target when both happen on the same bar; costs; partial exits; trailing and time stops; sector caps; 1/3/5-year runs; year-by-year results; 3×3 sensitivity grid; regime-filter comparison; Nifty 500 benchmark. Runs weekly (`backtest.yml`) and republishes the site.
- **Tests:** metrics add up; entry happens at the next open, not the signal close; signals are unchanged when future prices are rewritten; stop beats target on the same bar; streak counting.
- **Performance:** about 30 seconds of signal building per 500 symbols over 5 years. The full universe should finish well inside the 120-minute limit.

### Phase 4 — AI and UX ✅
- **Built:** `analyst.py` writes a factual summary for every shortlisted stock. Optional Gemini rewording is accepted only if every number in it appears in the input data. New dashboard with 10 sections, search, sector and signal filters, minimum score, strong-sector filter, sorting, mobile layout and user settings for sizing.
- **Fixed after visual review:** overlapping price tags on the chart, ambiguous volume-contraction wording.

### Deployment notes
- Code updates are delivered as one compressed bundle. `apply-bundle.yml` unpacks it, runs the full test suite and commits only if every test passes. Workflow files and live state are never overwritten by a bundle.
- `scan.yml` runs the tests before every scan.
- On market-closed days the site is rebuilt read-only from the last session, so new backtests and code changes still publish.

### Remaining issues / next steps
- Delivery data depends on NSE allowing GitHub's servers. Check Data health after the first live run.
- Some Yahoo sector-index tickers may not exist. Those sectors fall back to a labelled median of member stocks.
- Survivorship bias in the backtest can't be removed with free data.

