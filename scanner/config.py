"""All tunable settings in one place. Edit and commit — the next run picks them up."""

# ---------- Universe / liquidity ----------
SERIES = ["EQ", "BE"]          # NSE series to include (EQ = normal, BE = trade-for-trade)
MIN_PRICE = 20                 # ignore penny stocks (₹)
MIN_TURNOVER_CR = 2.0          # min 50-day average traded value, ₹ crore per day
HISTORY = "1y"                 # price history to pull (needs ≥ 200 sessions for the trend filter)

# ---------- Box definition (Darvas) ----------
BOX_MIN_LEN = 15               # box must last at least this many sessions (~3 weeks)
BOX_MAX_LEN = 60               # look back at most this many sessions (~3 months)
BOX_MAX_DEPTH = 0.15           # (top - bottom) / top must be ≤ 15% → "tight" box
BOX_CONFIRM = 3                # box top/bottom must hold for 3 sessions (Darvas' 3-day rule)

# ---------- Trend filters (Darvas only bought leaders near highs) ----------
NEAR_52W_HIGH = 0.90           # box top must be within 10% of the 52-week high
REQUIRE_ABOVE_200DMA = True    # price above 200-day average
REQUIRE_50_ABOVE_200 = True    # 50-day average above 200-day average

# ---------- Breakout rules ----------
BREAKOUT_BUFFER = 0.002        # price must clear box top by 0.2%
MIN_VOLUME_RATIO = 2.0         # breakout volume ≥ 2× the 50-day average (reel example was ~9×)
MAX_EXTENSION = 0.08           # > 8% above box top = "extended", flagged as chasing
NEAR_BREAKOUT = 0.03           # within 3% below box top → watchlist

# ---------- Market regime ----------
INDEX_TICKER = "^NSEI"         # Nifty 50
BLOCK_ENTRIES_IN_WEAK_MARKET = False   # True = no new paper entries when Nifty < 50 DMA

# ---------- Paper trade tracking ----------
TRAIL_BOX_MIN_LEN = 10         # new box after entry: min sessions before the stop is raised
TRACK_PAPER_TRADES = True

# ---------- Session (IST) ----------
MARKET_OPEN = (9, 15)
MARKET_CLOSE = (15, 30)
EOD_AFTER = (15, 35)           # runs after this time confirm breakouts on the closing price

# ---------- Output ----------
MAX_ROWS = 150                 # rows kept per dashboard table
