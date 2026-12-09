"""All tunable settings in one place. Edit and commit — the next run picks them up.
Every threshold used anywhere in the scanner, scorer, planner, portfolio or backtest lives here."""

# ---------- Universe / data ----------
SERIES = ["EQ", "BE"]          # NSE series to include
MIN_PRICE = 20                 # ₹ — hard rejection below this
MIN_TURNOVER_CR = 2.0          # ₹ crore/day (50-day average) — hard rejection below this
HISTORY = "2y"                 # live scan history (EMA200 + 6-month RS need > 1 year)
BACKTEST_HISTORY = "5y"
MIN_BARS = 220                 # fewer bars → "insufficient history", rejected
MAX_ONE_DAY_MOVE = 0.35        # |1-day return| above this inside the lookback → possible bad tick / unadjusted action
STALE_DAYS = 1                 # last bar older than the index's last bar by more than this → stale

# ---------- Darvas box (classic definition) ----------
BOX_LOOKBACK = 60              # top = highest high of the last 60 sessions
BOX_MIN_LEN = 10               # sessions from the top to today
BOX_MAX_DEPTH = 0.15           # (top - floor) / top
BOX_CONFIRM = 3                # top and floor must each hold for 3 sessions

# ---------- Pre-breakout ----------
PRE_DIST_MIN = 0.0             # % below resistance (brief: 1–5; 0 keeps stocks right at the top)
PRE_DIST_MAX = 5.0
PRE_MIN_CONTRACTION = 0.10     # volume in the last 10 box sessions ≥ 10% below the 50-day average …
PRE_MAX_TIGHTENING = 0.85      # … or ATR(10)/ATR(box) ≤ 0.85 (range tightening). At least one is required.
PRE_MIN_RS_RANK = 50

# ---------- Breakout confirmation ----------
BREAKOUT_BUFFER = 0.002        # close must clear the box top by 0.2%
MIN_RVOL = 2.0                 # relative volume for a confirmed breakout
REQUIRE_EMA_TREND = True       # close > EMA20 > EMA50
REQUIRE_POSITIVE_RS = True     # 1-month return above Nifty 50
MAX_UPPER_WICK = 0.5           # (high-close)/(high-low) above this = weak close
MAX_EXTENSION = 0.05           # > 5% above the box top on the signal day = chasing → rejected
BREAKOUT_LOOKBACK = 10         # sessions in which a past breakout is tracked (retest / continuation / failure)
FAIL_BUFFER = 0.01             # close back below box top by 1% after a breakout = failed
RETEST_ZONE = 0.02             # low within 2% above the old top and close holding above it = retest

# ---------- Momentum ----------
MOM_MIN_RS_RANK = 80
MOM_MAX_FROM_HIGH = 0.07       # within 7% of the 52-week high
MOM_MAX_ABOVE_EMA20 = 0.06     # further than 6% above EMA20 = extended

# ---------- Score (100 points) ----------
WEIGHTS = {
    "darvas": 25,
    "volume": 20,
    "trend": 15,
    "rs": 15,
    "accumulation": 10,
    "liquidity": 10,
    "regime": 5,
}
GRADES = [(85, "Excellent"), (75, "Strong"), (65, "Watchlist"), (0, "Avoid")]

# ---------- Market regime ----------
INDEX_N50 = "^NSEI"
INDEX_N500 = "^CRSLDX"
INDEX_VIX = "^INDIAVIX"
REGIME_POINTS = {"STRONG BULLISH": 5, "BULLISH": 4, "NEUTRAL": 2.5, "BEARISH": 1, "STRONG BEARISH": 0}
BLOCK_ENTRIES_IN = ["STRONG BEARISH"]      # no new paper entries in these regimes
DOWNGRADE_IN = ["BEARISH", "STRONG BEARISH"]  # grades drop one level in these regimes

# ---------- Trade plan ----------
TARGETS = [0.02, 0.03, 0.04]
STOP_ATR_MULT = 1.2            # stop = tighter of structure floor and entry - 1.2 × ATR14
MAX_STOP_PCT = 0.06            # wider stop than 6% → rejected
TARGET_ATR_MULT = 3.0          # a target further than 3 × ATR% is flagged as a stretch
RESISTANCE_LOOKBACK = 250
LOT_SIZE = 1                   # cash equities

# ---------- Costs (equity delivery, typical discount broker; edit to match yours) ----------
COSTS = {
    "brokerage_pct": 0.0, "brokerage_cap": 20.0,   # per order
    "stt_pct": 0.001,                              # 0.1% on buy and sell
    "exchange_pct": 0.0000297,                     # NSE transaction charge, both sides
    "sebi_pct": 0.000001,                          # ₹10 per crore
    "stamp_pct": 0.00015,                          # buy side
    "gst_pct": 0.18,                               # on brokerage + exchange + SEBI
    "dp_per_sell": 15.93,                          # per scrip per sell day
    "slippage_pct": 0.001,                         # each side
}

# ---------- Paper portfolio ----------
PAPER_CAPITAL = 1_000_000
RISK_PER_TRADE = 0.01          # 1% of capital at risk per trade
MAX_EXPOSURE = 1.0             # 100% of capital may be invested
MAX_POSITIONS = 8
MAX_PER_SECTOR = 3
MAX_CORRELATION = 0.80         # skip a new entry this correlated (60-day returns) with an open one
MIN_SCORE_TO_TRADE = 75
ENTRY_SIGNALS = ["BREAKOUT", "RETEST"]
MAX_GAP_ABOVE_ENTRY = 0.03     # skip the fill if the next open gaps > 3% above the planned entry
PARTIALS = [1/3, 1/3, 1/3]     # sold at T1, T2, T3
TIME_STOP_DAYS = 15            # exit at the close after this many sessions
TRACK_PAPER_TRADES = True

# ---------- Alerts ----------
ALERT_TYPES = ["PRE_BREAKOUT", "BREAKOUT", "FAILED_BREAKOUT", "STOP", "TARGET", "MOMENTUM"]
ALERT_MIN_SCORE = {"PRE_BREAKOUT": 75, "BREAKOUT": 65, "MOMENTUM": 80}
ALERT_MAX_PER_TYPE = 10        # per run, to avoid spam
ALERT_MEMORY_DAYS = 10

# ---------- AI analyst ----------
AI_MAX_STOCKS = 12             # summaries per end-of-day run
GEMINI_MODEL = "gemini-2.5-flash"

# ---------- Session (IST) ----------
MARKET_OPEN = (9, 15)
MARKET_CLOSE = (15, 30)
EOD_AFTER = (15, 35)
# Cumulative share of a day's NSE volume traded by each time (approximate U-shaped profile;
# replaces v1's linear assumption which overstated early-session volume)
VOLUME_CURVE = [((9, 15), 0.0), ((9, 30), 0.10), ((10, 0), 0.20), ((11, 0), 0.36), ((12, 0), 0.49),
                ((13, 0), 0.60), ((14, 0), 0.72), ((15, 0), 0.88), ((15, 30), 1.0)]

# ---------- Output ----------
MAX_ROWS = 400
