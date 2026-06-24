# WolfQuant Event Study Specification

**Purpose:** Define a repeatable event study framework that, for each signal type, measures price reaction at 9 time windows, benchmarks against QQQ/SPY/Nasdaq, analyzes volume and options IV, quantifies fade/reversal probability, and feeds 3–5 actionable strategies.

**Applies to:** All tickers in the WolfQuant universe (NVDA, TSLA, AAPL, MSFT, META, GOOGL, AMZN, PLTR, ARM, CRWD, SNOW, COIN, MSTR, RIVN, LCID, SOFI, HOOD, SMCI, IONQ, RDDT, SHOP, AMD, NFLX, APP, MDB)

**Authoritative references:** AGENT_ARCHITECTURE.md (prior signal ranking, strategy definitions, risk framework), event_driven_data_sources.md (live-tested API endpoints)

---

## 1. Event Definition

Every event is a tuple:
```
{ signal_type, ticker, event_timestamp, event_date, side(bullish|bearish|neutral),
  confidence[0,1], magnitude(optional), source, source_timestamp, details }
```

**Signal types** (16 ranked categories from AGENT_ARCHITECTURE.md):
1. Earnings beat/miss
2. FOMC rate decision surprise
3. Insider cluster selling (3+ execs, same week)
4. Analyst upgrade w/ PT raise >15%
5. Government contract award (PLTR/CRWD)
6. CPI/NFP surprise vs consensus
7. Options flow — large OTM call sweeps
8. Product launch / major partnership
9. SEC filing (8-K material event)
10. Insider single sale >25% of holdings
11. Patent grant
12. Social sentiment spike (Reddit/WSB)
13. Commodity/FX shock (via ticker exposure)
14. Dividend/buyback announcement
15. General news (no clear category) — SKIP
16. Regulatory investigation start

**Confidence heuristic per source tier:**
- Tier 1 (SEC filings, company IR, official govt): 0.90
- Tier 2 (earnings print, analyst research, news wires): 0.75
- Tier 3 (social media with velocity shift before price move): 0.40
- Tier 4 (unverified rumor, chat, generic news): SKIP

---

## 2. Reaction Measurement Windows

For each event, compute **cumulative abnormal return (CAR)** at 9 time horizons.

### 2.1 Time Windows

| # | Window | Label | Data Required | Notes |
|---|--------|-------|---------------|-------|
| 1 | T+5min | `r_5m` | 1m bars | Initial reflex reaction |
| 2 | T+15min | `r_15m` | 1m bars | Algorithmic algo exhaustion point |
| 3 | T+30min | `r_30m` | 1m bars | First mean-reversion test |
| 4 | T+1hr | `r_1h` | 1m bars | Standard event study minimum window |
| 5 | Same-day close | `r_sd_close` | 1m bars | Day-trade settlement |
| 6 | Next-day open | `r_nd_open` | 1m bars | Overnight gap, after-hours digestion |
| 7 | Next-day close | `r_nd_close` | Daily bars | Full session after event |
| 8 | T+3 days | `r_3d` | Daily bars | Short swing horizon |
| 9 | T+5 days | `r_5d` | Daily bars | Standard swing horizon |
| 10 | T+10 days | `r_10d` | Daily bars | Extended drift/degradation horizon |

### 2.2 Abnormal Return Calculation

**Primary method: Market-adjusted model** (preferred — minimal look-ahead bias, no estimation window needed)

```
AR_t(t+Δt) = R_ticker(t, t+Δt) - R_benchmark(t, t+Δt)
```

Where R = cumulative simple return over the window.

**Backup method: Market model** (when 2+ months of pre-event data available)

```
E[R_ticker] = α + β × R_benchmark
AR = R_ticker - E[R_ticker]
```
Estimation window: T-120 to T-21 trading days (100-day window, 20-day gap before event to avoid contamination).

### 2.3 Benchmarks

| Benchmark | Ticker | Use Case |
|-----------|--------|----------|
| SPY | SPY | Broad market (baseline) |
| QQQ | QQQ | Tech-heavy alpha (aligns with universe) |
| Nasdaq Composite | ^IXIC | Equal-weight comp (via Yahoo ^IXIC) |
| Sector ETF | XLK/XLV/XLF | Per-ticker sector alignment |

**Rule:** Every reaction measurement produces 4 AR values — AR_SPY, AR_QQQ, AR_NASDAQ, AR_SECTOR. The primary AR is AR_SPY unless the ticker is Nasdaq-listed and highly tech-correlated, in which case AR_QQQ is primary.

### 2.4 Storage Schema

Extend the existing `price_reactions` table:

```sql
-- Extension to existing price_reactions
ALTER TABLE price_reactions ADD COLUMN r_5m REAL;
ALTER TABLE price_reactions ADD COLUMN r_15m REAL;
ALTER TABLE price_reactions ADD COLUMN r_30m REAL;
ALTER TABLE price_reactions ADD COLUMN r_sd_close REAL;
ALTER TABLE price_reactions ADD COLUMN r_nd_open REAL;
ALTER TABLE price_reactions ADD COLUMN r_nd_close REAL;
ALTER TABLE price_reactions ADD COLUMN r_3d REAL;
ALTER TABLE price_reactions ADD COLUMN r_5d REAL;
ALTER TABLE price_reactions ADD COLUMN r_10d REAL;

-- Benchmark columns (primary + secondary)
ALTER TABLE price_reactions ADD COLUMN ar_spy_1h REAL;      -- AR vs SPY at 1h
ALTER TABLE price_reactions ADD COLUMN ar_qqq_1h REAL;
ALTER TABLE price_reactions ADD COLUMN ar_nasdaq_1h REAL;
ALTER TABLE price_reactions ADD COLUMN ar_sector_1h REAL;
-- (repeat columns for each window: 5m, 15m, 30m, 1h, sd_close, nd_open, nd_close, 3d, 5d, 10d)
```

---

## 3. Volume Analysis

For every reaction window, measure **abnormal volume ratio**:

```
AVR(t+Δt) = Volume(t, t+Δt) / avg_volume(t-20d, t)
```

Where `avg_volume` = average volume in the same window length over the trailing 20 trading days.

### Interpretation

| AVR Range | Label | Interpretation |
|-----------|-------|----------------|
| > 3.0 | Extreme | Institutional participation confirmed (signal validated) |
| 1.5 – 3.0 | Elevated | Above-normal interest (supporting) |
| 1.0 – 1.5 | Normal | No unusual volume (signal suspect) |
| < 1.0 | Low | Price move unsupported by volume (likely noise) |

**Decision rule:** If AVR < 1.0 at the 15m window AND AR_1h > 1.5%, treat as a high fade-risk signal. Volume must confirm price.

---

## 4. Options IV Analysis

For events during regular market hours, measure IV shift:

```
ΔIV = post_event_IV - pre_event_IV
IV_change_pct = ΔIV / pre_event_IV × 100
```

### Data Sources (free tier)
- **Yahoo Finance v7 options chain** — At-the-money option IV before and after event (1 call + 1 put, nearest expiry ≥ 7 days out)
- **MarketChameleon** (free/premium) — IV rank + IV percentile (supplemental)

### Storage

```sql
ALTER TABLE price_reactions ADD COLUMN pre_event_iv REAL;     -- IV 5min before event
ALTER TABLE price_reactions ADD COLUMN post_event_iv_30m REAL;  -- IV 30min after
ALTER TABLE price_reactions ADD COLUMN post_event_iv_1h REAL;   -- IV 1h after
ALTER TABLE price_reactions ADD COLUMN iv_change_pct REAL;
ALTER TABLE price_reactions ADD COLUMN put_call_ratio REAL;     -- Put/call OI ratio shift
```

### Interpretation

| IV Change | Signal Meaning |
|-----------|---------------|
| IV increase > 15% | Binary event confirms uncertainty shock — signal is real but reversal likely after implied vol contraction |
| IV increase 5–15% | Moderate confirmation — underlying moved on real information |
| IV unchanged | Options market didn't react — price move is possibly a fluke |
| IV decrease | Event resolved uncertainty — market moving from uncertainty to confidence; continuation more likely |

---

## 5. Fade / Reversal Probability

### 5.1 Multi-Window Fade Detection

Compute for each event the **fade pattern**:

```python
fade_score = 0
if r_30m < r_15m * 0.5 or r_30m moves opposite to r_15m:
    fade_score += 3  # Clear reversal within 30min
if r_1h < r_30m * 0.7:
    fade_score += 2  # Continued erosion from 30m peak
if r_sd_close < (r_15m + r_30m) / 2:
    fade_score += 1  # End-of-day gave back intraday gains
if volume_ratio_1h > 3.0 and volume_ratio_sd_close < 1.5:
    fade_score += 1  # Volume spike faded — liquidity grab pattern
```

Fade probability = `fade_score / 7` (bounded [0, 1])

### 5.2 Categorical Fade by Signal Type

Estimated from published event-study literature:

| Signal Type | Fade within 1h | Fade within 1d | Reversal within 3d |
|-------------|----------------|----------------|-------------------|
| Earnings beat (high momentum stock) | 20% | 35% | 40% |
| Earnings miss | 15% | 30% | 35% |
| FOMC rate surprise | 40% | 55% | 60% |
| Analyst upgrade | 25% | 40% | 45% |
| Insider cluster selling | 5% | 10% | 15% |
| Gov contract award | 10% | 20% | 25% |
| Social sentiment spike | 50% | 65% | 70% |
| CPI/NFP surprise | 35% | 50% | 55% |
| Options flow (OTM call sweep) | 45% | 60% | 65% |

**Rule:** These are starting priors. After 30+ events per signal type, replace with empirical fade rates from `price_reactions`.

### 5.3 Cumulative Degradation Curve

For each signal type, plot mean cumulative AR across all 10 windows. The **degradation half-life** is the window at which the mean AR has lost 50% of its T+5min peak. This tells us how long the edge lives.

Example:
- Earnings beats: peak at 15–30min, degrade to 60% by 1h, 40% by EOD
- Insider clusters: peak at 3d, minimal degradation through 10d

---

## 6. Statistical Testing

### 6.1 Per-Signal-Type Tests (runs after 30+ events collected)

| Test | What It Measures | Pass Threshold |
|------|-----------------|---------------|
| One-sample t-test (AR vs 0) | Is mean AR significantly different from zero? | p < 0.05 |
| Wilcoxon signed-rank | Non-parametric AR test (robust to outliers) | p < 0.05 |
| Cross-sectional t-test | Variance across tickers within signal type | p < 0.05 |
| Bootstrap (5,000 resamples) | 95% CI of mean AR | CI does not cross 0 |
| Event-time portfolio | Equal-weight portfolio of all events → Sharpe | Sharpe > 0.5 |

### 6.2 False Discovery Rate Control

Benjamini-Hochberg procedure across all 16 signal types × 10 windows = 160 tests.

- Sort p-values ascending
- Rank each p-value i from 1 to 160
- Compare p_i ≤ (i / 160) × 0.05
- Only claim significance if p_i passes threshold

This reduces false positives from 8 (5% × 160) to ~1-2 at FDR=0.05.

---

## 7. Candidate Strategies (Refined from AGENT_ARCHITECTURE.md)

The 5 prior strategies are refined below with tighter signal definitions, explicit entry mechanics, and the new fade/AR framework.

---

### Strategy 1: Earnings Momentum (Refined)

**Signal definition:** Earnings beat/miss detected via Yahoo Finance earnings metadata or SEC 8-K Item 2.02 filing. Signal confidence: 0.90. Side: beat = bullish, miss = bearish.

**Entry (exact):**
1. Wait 5 minutes after signal timestamp for algorithmic spike to settle
2. If pre-earnings IV > 5% AND volume_ratio_15m > 2.0: enter at market
3. If IV < 5% OR volume_ratio_15m < 1.5: skip (insufficient conviction)
4. Use limit order at mid-spread, requote at T+10min if unfilled

**Exit:** Time-stop at 4h OR trailing stop at 1.5 × ATR(14, 1h) whichever comes first
**Holding period:** 1h to 4h (never hold overnight regardless)
**Position sizing:** 10% of portfolio per position; reduce to 5% if IV > 8%
**Stop loss:** 0.75 × ATR(14, 1h) from entry
**Take profit:** None — riding trailing stop for 4h max
**Expected win rate:** 60-70% beat-side, 50-60% miss-side (bears are harder to ride)
**Gain/loss profile:** Avg win = 1.8 × ATR, Avg loss = 0.75 × ATR → profit factor ~1.4
**False-positive risks:** In-line results with algorithmic front-running (move and fade); stale guidance not captured in the beat/miss binary
**Data latency issues:** Yahoo Finance earnings meta has ~5 min lag from press release; 5 min entry delay means total latency ~10 min. Front-running risk: real. Mitigation: the first spike often overshoots; entering at T+5min captures the second leg.
**Best for:** Day trading. Options not recommended (earnings IV crush eats premium).
**Fade check:** If AR_30m < AR_15m × 0.5, exit at T+30min (early fade exit).
**Paper trade first:** YES — 40 events minimum before live capital.

### Strategy 2: Insider Cluster (Refined)

**Signal definition:** 3+ insiders (excl. 10b5-1 scheduled sales) filing Form 4 for sales >10% of holdings within any rolling 5-trading-day window for the same ticker. Side: bearish.
**Source priority:** SEC EDGAR Form 4 filings via data.sec.gov.

**Entry:**
1. Signal detected at T+0 (day of filing)
2. Enter at next-day open (T+1 9:30 ET)
3. Use limit order at VWAP of first 5 minutes for fill reliability
4. Skip if ticker has less than 500K shares/day ADV

**Exit:** Trailing stop at 3% below entry. Hard time-stop at 10 trading days.
**Holding period:** 1d to 10d
**Position sizing:** 5% of portfolio (bearish signal in bull-biased markets carries more risk)
**Stop loss:** 3% trailing
**Take profit:** None (trailing captures drift)
**Expected win rate:** 60-70% (information cascade thesis)
**Gain/loss profile:** Avg win = 3-5%, Avg loss = 3% → profit factor ~0.8-1.2 depending on drift magnitude
**False-positive risks:** 10b5-1 confusion (algorithmic detection must verify plan exclusion); scheduled compensation sales; single division restructuring that looks like insider pessimism
**Data latency issues:** Form 4 must be filed by end of trade date. The trade itself happens on date T. Filing can arrive T+0 after hours or T+1 before open. Detection window: 0-24h after trade. Entry at T+1 open is realistic.
**Best for:** Swing trading (1-10 day hold).
**Fade check:** Expected to be lowest-fade signal type (5% immediate fade). If open gap exceeds -3% in direction of cluster signal, avoid entry — signal already fully priced.
**Paper trade first:** YES — 30 events minimum (this is rarer than earnings).

### Strategy 3: Macro Surprise (Refined)

**Signal definition:** CPI, NFP, or FOMC rate decision deviates from consensus by > 0.5 standard deviations. Side: determined by direction of surprise relative to market impact.
**Source:** BLS API (NFP, CPI), Federal Reserve (FOMC), FRED for consensus comparison.

**Entry:**
1. Wait 15 minutes after release (initial 30-second algorithmic move can reverse violently)
2. Check AR_15m vs benchmark: if AR_15m > 0.5% in direction of surprise, enter
3. If AR_15m < 0.3% in direction of surprise → skip (inconclusive market reaction)
4. Use market order (slippage is acceptable; missing the move is worse for macro)

**Exit:** Market close on same trading day (macro surprises fade intraday; 55% reversal within 1d)
**Holding period:** 1h to EOD (never hold overnight)
**Position sizing:** 8% of portfolio (higher conviction than ticker-specific)
**Stop loss:** 0.5% from entry (tight — macro moves fast, stop should catch violent reversals)
**Take profit:** 1.5% target (don't get greedy on macro)
**Expected win rate:** 55-65% for >0.5σ surprises
**Gain/loss profile:** Avg win = 1.0%, Avg loss = 0.5% → profit factor ~1.3
**False-positive risks:** Paradoxical market reaction (e.g., "good news is bad news" in tightening cycles); headline vs core divergence (NFP headline beat but downward revisions = mixed)
**Data latency issues:** 0-30 second alpha window — retail cannot trade this. The strategy acknowledges it and waits for the second-leg move (15 min) where retail participation drives continuation.
**Best for:** Day trading only. Options: SPY/QQQ options for leverage on the macro move (not ticker-specific).
**Hedge:** Pair long/short via QQQ/SPY correlation. If long on CPI miss (dovish), add VXX call as tail hedge.
**Fade check:** If AR_30m < AR_15m × 0.6, exit immediately. Macro reversals are violent.
**Paper trade first:** YES — all macro events from 2026 calendar (20+ events already).

### Strategy 4: Analyst Upgrade Surprise (New — tighter than AGENT_ARCHITECTURE.md)

**Signal definition:** Analyst upgrade AND price target increase > 15% AND the ticker's pre-upgrade return over trailing 5 days < 5%. This last filter ensures the upgrade is a genuine surprise, not following a rally.
**Side:** Bullish.

**Entry:**
1. Within 1 hour of detection (algorithms front-run; any delay reduces edge)
2. Check AR_1h(SPY) < 0.5% (market not moving the sector independently)
3. Limit order at mid-spread
4. Skip if ticker ADV < 500K shares

**Exit:** Time-stop at EOD (close all analyst-driven positions by market close)
**Holding period:** 1h to EOD
**Position sizing:** 3% of portfolio (low conviction — analyst upgrades are often consensus-following)
**Stop loss:** 1.5% from entry (looser — upgrades are slower catalysts)
**Take profit:** None (EOD exit)
**Expected win rate:** 50-55% (analyst upgrades are the third-weakest genuine signal)
**Gain/loss profile:** Avg win = 1.2%, Avg loss = 1.5% → profit factor ~0.8 (marginal)
**False-positive risks:** Consensus-following upgrade (ticker already ran 10% before the upgrade); price target increase from a non-influential shop; upgrade triggered by sector rotation, not company fundamentals
**Data latency issues:** Free data sources (Yahoo Finance analyst data) have 1-2 hour latency. Paid terminals (Bloomberg, Refinitiv) have real-time. If using free tier, the strategy realistically trades on T+1.
**Best for:** Intraday/day trading with real-time data; swing trading with free data (T+1 entry).
**Fade check:** High fade (40% within 1h). If AR_30m < AR_15m, exit early.
**Paper trade first:** YES — needs 50+ events to determine if edge exists.

### Strategy 5: Pre-Market Gap + Continuation (NEW)

**Signal definition:** Ticker gaps > 2% at pre-market open AND the gap is accompanied by a detectable catalyst (earnings, analyst action, product news, or SEC filing). Not a gap without news.

**Signal stack:** Requires BOTH gap > 2% AND confirmed news source. If no catalyst found within 2 hours before gap, skip.

**Entry:**
1. At regular session open (9:30 ET), check gap magnitude vs catalyst
2. If gap direction aligns with catalyst side AND volume at open > 5 × 5-min average volume:
   Enter at market on first 1-minute bar
3. If volume at open < 2 × average: skip (gap without follow-through)

**Exit:** Trailing stop at 1 × ATR(14, 1h) from peak. Hard time-stop at 4h.
**Holding period:** 1h to 4h
**Position sizing:** 6% of portfolio
**Stop loss:** Gap fill — 0.5 × ATR below entry if gap-up, 0.5 × ATR above entry if gap-down
**Take profit:** 2 × ATR target
**Expected win rate:** 55-65% for catalyzed gaps > 2%
**Gain/loss profile:** Avg win = 2 × ATR, Avg loss = 0.5 × ATR → profit factor ~2.4 (when catalyst confirmed)
**False-positive risks:** Gap-and-trap (manipulation in thin pre-market); catalyst detected but is stale news; sector-wide gap (ticker moving with sector, not its own catalyst)
**Data latency issues:** Pre-market data from Yahoo Finance is available but requires checking before 9:30. The gap is visible at 8:00-9:00 ET. If SEC filing catalyst, EDGAR is live immediately.
**Best for:** Day trading. Options: buy calls/puts at the open for leveraged gap continuation (risk: IV crush if gap fills).
**Fade check:** This is the highest-fade strategy. If AR_15m < gap_magnitude × 0.3 (first 15 minutes retraced 70%+ of gap), exit immediately. Gap-and-fade is the dominant pattern.
**Paper trade first:** YES — 30 events.

---

## 8. Event Study Output (Per Event)

For each event, after data collection, produce:

```json
{
  "event_id": "EVT-20260624-001",
  "signal_type": "earnings_beat",
  "ticker": "NVDA",
  "side": "bullish",
  "source_tier": 2,
  "event_timestamp": "2026-06-24T16:00:00Z",

  "reactions": {
    "5m": { "return": 1.2, "ar_spy": 1.0, "ar_qqq": 0.9, "volume_ratio": 8.5 },
    "15m": { "return": 1.8, "ar_spy": 1.6, "ar_qqq": 1.5, "volume_ratio": 6.2 },
    "30m": { "return": 1.5, "ar_spy": 1.3, "ar_qqq": 1.2, "volume_ratio": 4.0 },
    "1h":  { "return": 1.1, "ar_spy": 0.9, "ar_qqq": 0.8, "volume_ratio": 2.5 },
    "sd_close": { "return": 0.8, "ar_spy": 0.6, "ar_qqq": 0.5, "volume_ratio": 1.8 },
    "nd_open": { "return": 0.3, "ar_spy": 0.1, "ar_qqq": 0.0, "volume_ratio": 1.2 },
    "nd_close": { "return": 0.5, "ar_spy": 0.3, "ar_qqq": 0.2, "volume_ratio": 1.1 },
    "3d":  { "return": 0.7 },
    "5d":  { "return": 0.4 },
    "10d": { "return": 0.2 }
  },

  "options": {
    "pre_iv": 0.38,
    "post_iv_30m": 0.42,
    "post_iv_1h": 0.40,
    "iv_change_pct": 5.3,
    "put_call_ratio_pre": 0.85,
    "put_call_ratio_post": 0.65
  },

  "fade": {
    "score": 3,
    "probability": 0.43,
    "degradation_half_life": "1h",
    "early_exit_recommended": false
  },

  "verdict": "VALIDATED",
  "fits_strategies": ["earnings_momentum", "pre_market_gap"]
}
```

---

## 9. Aggregation Layer (Per Signal Type)

After 30+ events of same signal type, compute:

```json
{
  "signal_type": "earnings_beat",
  "n_events": 45,
  "win_rate_weighted": 0.64,

  "mean_ar_curve": {
    "5m": 1.1, "15m": 1.6, "30m": 1.3, "1h": 1.0,
    "sd_close": 0.7, "nd_open": 0.4, "nd_close": 0.5,
    "3d": 0.5, "5d": 0.4, "10d": 0.3
  },

  "std_ar_curve": {
    "5m": 1.8, "15m": 1.9, "30m": 1.8, "1h": 1.7,
    "sd_close": 1.5, "nd_open": 1.4, "nd_close": 1.3,
    "3d": 1.2, "5d": 1.1, "10d": 1.0
  },

  "sharpe_by_window": {
    "5m": 0.35, "15m": 0.49, "30m": 0.42, "1h": 0.34,
    "sd_close": 0.27, "nd_open": 0.16, "nd_close": 0.22,
    "3d": 0.24, "5d": 0.21, "10d": 0.17
  },

  "t_tests": {
    "15m": { "statistic": 2.14, "p_value": 0.038, "significant_05": true },
    "1h":  { "statistic": 1.89, "p_value": 0.065, "significant_05": false },
    "best_window": "15m"
  },

  "fade_rate_empirical": 0.22,
  "avg_volume_ratio_1h": 3.2,
  "avg_iv_change_pct": 8.5,

  "mean_return_bps": {
    "per_event": 45,
    "annualized_by_frequency": 1200
  },

  "benchmark_comparison": {
    "best_benchmark": "QQQ",  // which benchmark had lowest noise
    "ar_qqq_mean": 1.4,
    "ar_qqq_std": 1.5,
    "ar_spy_mean": 1.2,
    "ar_spy_std": 1.7
  },

  "recommendation": "TRADE",
  "max_position_size_pct": 10,
  "total_strategy_capacity": 200000,  // max capital before market impact
  "paper_trade_required": false,
  "n_events_paper_traded": 20
}
```

---

## 10. Decision Rules

### 10.1 Strategy Activation

A strategy becomes eligible for paper trading when:
1. Signal type has 30+ events collected
2. Mean AR at strategy-relevant window > 0.3%
3. AR t-test p < 0.10 (relaxed for paper; p < 0.05 for live)
4. Win rate > 50%
5. No single event with loss > 5 × mean loss (outlier check)

### 10.2 Strategy Promotion (Paper → Live)

Paper trade minimums per strategy:
- **Earnings Momentum:** 40 events paper traded, Sharpe > 0.7
- **Insider Cluster:** 20 events (rarer signal), Sharpe > 0.5
- **Macro Surprise:** 15 events (limited by calendar), Sharpe > 0.6
- **Analyst Upgrade:** 50 events, Sharpe > 0.5
- **Pre-Market Gap:** 30 events, Sharpe > 0.6

### 10.3 Strategy Retirement

Any active strategy is retired when:
- OOS Sharpe < 0.3 for 2 consecutive evaluation windows
- OR 5 consecutive losing trades
- OR max drawdown in paper trading exceeds 15%

---

## 11. Build Priority

### Phase 1 — Measure (This sprint)
1. Extend `price_reactions` with all 10 time window columns + benchmark columns
2. Build `event_study_engine.py` — consumes signal_events, fetches 1m bars from Yahoo Finance, computes all CAR windows, stores to DB
3. Build `volume_analyzer.py` — computes AVR per window per event
4. Build `options_iv_collector.py` — fetches Yahoo Finance options chain at event time, stores IV data
5. Build `fade_detector.py` — computes fade score and probability per event

### Phase 2 — Aggregate
6. Build `signal_aggregator.py` — groups by signal_type, computes mean AR curve, Sharpe, t-tests, FDR correction
7. Build individual curve plots (SVG per signal type — mean AR across all 10 windows)

### Phase 3 — Strategize
8. Wire strategy filters to aggregated results
9. Implement paper trading simulators per strategy
10. Run on historical data — populate signal_events with known 2025-2026 events and backfill

---

## References

- AGENT_ARCHITECTURE.md — Signal ranking, ticker profiles, risk framework, 0-100 scoring
- event_driven_data_sources.md — Live-tested API endpoints (SEC, Yahoo, FRED, BLS, StockTwits)
- Campbell, Lo & MacKinlay (1997) — *The Econometrics of Financial Markets* (market model event study)
- Kothari & Warner (2007) — *Econometrics of Event Studies* (Handbook of Corporate Finance)
