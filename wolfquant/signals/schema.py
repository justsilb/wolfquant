"""Signal intelligence database schema.

Extends the existing WolfQuant SQLite warehouse with three new tables:
1. signal_events — Individual signal occurrences (earnings, filings, etc.)
2. price_reactions — Measured market response to each signal
3. signal_edge_scores — Aggregated edge metrics per signal category
"""

SIGNAL_SCHEMA = """
-- Signal events: individual public signal occurrences that could move a stock
CREATE TABLE IF NOT EXISTS signal_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    timestamp TEXT NOT NULL,                     -- UTC ISO-8601 when signal occurred
    category TEXT NOT NULL,                       -- earnings, sec_filing, insider_trade, analyst_action, product_launch, gov_contract, social_sentiment, regulatory, economic_data, options_flow, patent, supply_chain, partnership, guidance
    subcategory TEXT,                              -- e.g., 'beat', 'miss', 'upgrade', 'downgrade', 'buy', 'sell', 'raise', 'lower'
    source TEXT NOT NULL,                          -- yahoo_finance, edgar, benzinga, reddit, twitter, pr_newswire, usaspending, uspto, fred, marketchameleon
    source_id TEXT,                                -- e.g., EDGAR accession number, news ID, regulatory filing number
    title TEXT NOT NULL,                           -- Short human-readable signal title
    body TEXT,                                     -- Full text / description of the signal
    body_hash TEXT,                                -- SHA-256 of body for deduplication
    confidence REAL DEFAULT 1.0,                   -- 0.0 (speculative) to 1.0 (confirmed)
    signal_side TEXT CHECK(signal_side IN ('bullish', 'bearish', 'neutral', 'mixed')),
    price_at_signal REAL,                          -- Stock price when signal was detected
    spy_price_at_signal REAL,                      -- SPY price at signal time
    raw_json TEXT,                                 -- Original API response or scraped data (JSON)
    collected_at TEXT DEFAULT (datetime('now')),
    is_duplicate INTEGER DEFAULT 0,
    is_test INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_signals_symbol_ts ON signal_events(symbol, timestamp);
CREATE INDEX IF NOT EXISTS idx_signals_category ON signal_events(category);
CREATE INDEX IF NOT EXISTS idx_signals_side ON signal_events(signal_side);

-- Price reactions: measured market response to each signal event
CREATE TABLE IF NOT EXISTS price_reactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_event_id INTEGER NOT NULL REFERENCES signal_events(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    
    -- Pre-signal prices
    pre_price REAL NOT NULL,                       -- Price just before signal (5 min)
    pre_volume REAL,                                -- Volume in pre-signal window
    pre_vwap REAL,                                  -- VWAP in pre-signal window
    
    -- Post-signal prices at multiple timeframes
    post_price_15m REAL,                            -- 15 minutes after signal
    post_price_30m REAL,                            -- 30 minutes after signal
    post_price_1h REAL,                             -- 1 hour after signal
    post_price_4h REAL,                             -- 4 hours after signal
    post_price_1d REAL,                             -- 1 trading day after signal
    post_price_1w REAL,                             -- 1 week after signal
    
    -- Derived returns
    return_15m REAL,                                -- % change at 15m
    return_30m REAL,                                -- % change at 30m
    return_1h REAL,                                 -- % change at 1h
    return_4h REAL,                                 -- % change at 4h
    return_1d REAL,                                 -- % change at 1d
    return_1w REAL,                                 -- % change at 1w
    
    -- Market-relative returns (alpha vs SPY)
    spy_return_1h REAL,                             -- SPY % over same 1h window
    spy_return_1d REAL,                             -- SPY % over same 1d window
    alpha_1h REAL,                                  -- return_1h - spy_return_1h
    alpha_1d REAL,                                  -- return_1d - spy_return_1d
    
    -- Gap/volatility metrics
    gap_pct REAL,                                   -- Pre-market gap % if measured before open
    intraday_high_pct REAL,                         -- max(high) vs pre_price
    intraday_low_pct REAL,                          -- min(low) vs pre_price
    intraday_range_pct REAL,                        -- high - low within signal window
    volume_ratio_1h REAL,                           -- volume_1h / average_volume_1h
    
    -- Volume at timeframes
    post_volume_1h REAL,
    post_volume_4h REAL,
    post_volume_1d REAL,
    avg_daily_volume_20d REAL,                      -- 20-day average daily volume
    
    -- Implied volatility change (if options data available)
    iv_change_pct REAL,
    
    measured_at TEXT DEFAULT (datetime('now')),
    UNIQUE(signal_event_id)
);

CREATE INDEX IF NOT EXISTS idx_reactions_symbol ON price_reactions(symbol);
CREATE INDEX IF NOT EXISTS idx_reactions_signal ON price_reactions(signal_event_id);
CREATE INDEX IF NOT EXISTS idx_reactions_return_1h ON price_reactions(return_1h);
CREATE INDEX IF NOT EXISTS idx_reactions_return_1d ON price_reactions(return_1d);

-- Aggregated edge scores by signal type
CREATE TABLE IF NOT EXISTS signal_edge_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    subcategory TEXT,
    signal_side TEXT CHECK(signal_side IN ('bullish', 'bearish', 'neutral', 'mixed')),
    symbol TEXT,                                     -- Nullable: NULL means aggregated across universe
    symbol_count INTEGER DEFAULT 0,
    event_count INTEGER DEFAULT 0,
    
    -- Aggregate statistics at each timeframe
    mean_return_15m REAL,
    std_return_15m REAL,
    sharpe_15m REAL,                                 -- mean_return_15m / std_return_15m * sqrt(252*26)
    
    mean_return_1h REAL,
    std_return_1h REAL,
    sharpe_1h REAL,
    
    mean_return_4h REAL,
    std_return_4h REAL,
    sharpe_4h REAL,
    
    mean_return_1d REAL,
    std_return_1d REAL,
    sharpe_1d REAL,
    
    -- Win rates (return > 0)
    win_rate_15m REAL,
    win_rate_1h REAL,
    win_rate_4h REAL,
    win_rate_1d REAL,
    
    -- Timing
    avg_lag_minutes REAL,                            -- Avg time from signal to max movement
    median_lag_minutes REAL,
    
    -- Statistical significance
    t_stat_1h REAL,                                  -- t-test: is return_1h significantly != 0?
    p_value_1h REAL,
    cohens_d_1h REAL,                                -- Effect size: mean / std (how big is the edge)
    t_stat_1d REAL,
    p_value_1d REAL,
    cohens_d_1d REAL,
    
    -- Consistency: what fraction of events move in the expected direction?
    direction_consistency REAL,                       -- 0.0 to 1.0
    
    -- Recency-weighted score (more weight to last 20 events)
    recency_weighted_return_1h REAL,
    
    -- Last update
    last_updated TEXT DEFAULT (datetime('now')),
    
    UNIQUE(category, subcategory, signal_side, symbol)
);

CREATE INDEX IF NOT EXISTS idx_edges_category ON signal_edge_scores(category);

-- Comprehensive signal timeline (for time-series analysis)
CREATE TABLE IF NOT EXISTS signal_timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    event_date TEXT NOT NULL,
    category TEXT NOT NULL,
    signal_count INTEGER DEFAULT 1,
    net_signal_side REAL,                            -- Weighted sum: bullish=+1, bearish=-1, mixed=0, neutral=0
    avg_confidence REAL,
    price_open REAL,
    price_close REAL,
    price_change_pct REAL,
    spy_change_pct REAL,
    alpha_pct REAL,
    volume_ratio REAL,
    UNIQUE(symbol, event_date)
);

CREATE INDEX IF NOT EXISTS idx_timeline_sym_date ON signal_timeline(symbol, event_date);
"""


def create_signal_tables(conn) -> None:
    """Create signal intelligence tables if they don't exist."""
    conn.executescript(SIGNAL_SCHEMA)
    conn.commit()
