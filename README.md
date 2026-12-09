# Darvas Box Scanner · NSE

Scans **every NSE-listed stock** for Nicolas Darvas–style box breakouts, **4 times each trading day**, free on GitHub Actions. Results go to a GitHub Pages dashboard and an email alert.

## What it looks for

1. **Leader in an uptrend**: price above its 200-DMA, 50-DMA above 200-DMA, box top within 10% of the 52-week high.
2. **Quiet, tight box**: 15–60 sessions in a range no deeper than 15%. The top and bottom must each hold for 3 sessions (Darvas' 3-day rule).
3. **Breakout**: price clears the box top on **≥ 2× the 50-day average volume**. During market hours, live volume is projected to a full day.
4. **Stop**: the box low. After entry, the stop moves up to the low of each new box and never moves down.

Liquidity filter: price ≥ ₹20 and 50-day average turnover ≥ ₹2 Cr/day. All thresholds are in `scanner/config.py`.

## Schedule (Mon–Fri, IST)

| Time  | Run | What happens |
|-------|-----|--------------|
| 09:45 | Intraday | Live scan, emails fresh breakouts |
| 12:00 | Intraday | Live scan, emails any new ones (never repeats a stock) |
| 14:15 | Intraday | Live scan, also warns if a paper trade is below its stop |
| 16:00 | **End of day** | Confirms breakouts on the close, opens paper trades, trails stops, exits trades that closed below the stop |

GitHub's scheduler can start runs 5–20 minutes late. Market holidays are detected and skipped automatically.

## Setup (about 10 minutes)

1. **Create a repo**: on github.com click **New repository** and name it e.g. `darvas-scanner`. Public repos get free unlimited Actions minutes and free Pages. Private repos also work: the free plan includes 2,000 min/month, and this uses roughly 400.
2. **Upload the files**: unzip, then on the repo page choose **Add file → Upload files** and drag in *everything*, including the `.github` folder. On a Mac, press `Cmd+Shift+.` in Finder to show hidden folders. Commit.
3. **Allow the bot to save results**: go to **Settings → Actions → General → Workflow permissions**, choose **Read and write permissions**, and save.
4. **Turn on the dashboard**: go to **Settings → Pages** and set Source to **GitHub Actions**. Each scan publishes the site itself. Your dashboard will be at `https://<your-username>.github.io/darvas-scanner/`.
5. **Email alerts (optional)**: go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `SMTP_USER`: your Gmail address
   - `SMTP_PASS`: a Gmail **App Password** (Google Account → Security → 2-Step Verification → App passwords), not your normal password
   - `ALERT_TO`: where alerts go. Comma-separate multiple addresses.
   - (only if not using Gmail) `SMTP_HOST`, `SMTP_PORT`
6. **First run**: go to **Actions → Darvas scan → Run workflow**. Choose `eod` to test outside market hours. It takes about 3–6 minutes. Then open the dashboard.

## Files

```
scanner/config.py    ← all settings
scanner/darvas.py    ← box detection, breakout scoring, trailing stop
scanner/data.py      ← NSE stock list + Yahoo Finance prices (free)
scanner/run.py       ← runs the scan, keeps the paper-trade book, writes results
scanner/notify.py    ← email alerts
docs/index.html      ← dashboard (GitHub Pages). Tap any stock for its box chart, volume check and trade plan
docs/data/*.json     ← results, written by the bot after each run (per-stock chart files are published, not committed)
tests/               ← offline test on simulated data: python -m tests.test_synthetic
```

## Notes

- Data comes from Yahoo Finance via `yfinance`. It's free but unofficial and can be delayed by about 15 minutes. If it ever breaks, run `pip install -U yfinance`, or bump the version in `requirements.txt`.
- Intraday breakouts are **unconfirmed** until the 16:00 run. Many intraday breaks fail by the close.
- The paper-trade book is a test record, not a backtest. Give it a few months before trusting the win rate.
- Paper signals for study only. This is not investment advice.
