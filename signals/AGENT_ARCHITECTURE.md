# WolfQuant Signal Intelligence Agent — Full Architecture & Build Plan

---

## Table of Contents
1. Executive Summary
2. Ranked Tradeable Signals
3. Major Event Table (Jan 1 - Jun 24, 2026)
4. Source-Timing Analysis
5. Ticker-by-Ticker Catalyst Profile
6. Proposed Strategies
7. Backtest Design
8. Agent Architecture
9. Risk Framework
10. What to Build First

---

## 1. Executive Summary

**WolfQuant Signal Agent** ingests public signals across 12+ categories, measures price reaction at 6 timeframes (15m/30m/1h/4h/1d/1w), computes statistical edge per signal type per ticker, and surfaces only signals where mean return > noise floor. The output feeds a risk-gated strategy engine that paper-trades before any human approval is requested.

**Edge thesis:** Public signals do contain measurable edge — but only for specific signal types, specific tickers, and specific time horizons. The vast majority of signals (social sentiment, generic news) are noise. Earnings beats, insider cluster selling, and FOMC surprises are the three categories with reproducible edge in this universe. Everything else must prove itself with p < 0.05 before capital touches it.

**Current status:** Schema exists (signal_events, price_reactions, signal_edge_scores, signal_timeline). Yahoo Finance earnings + news collectors exist. Price reaction measurement engine exists (1m bars, 6 timeframes, SPY benchmark). Edge scoring engine is stubbed. 10/16 agent modules are either partial or missing.

**Data pipeline gap:** The existing code screams for signals but doesn't scream for them on a schedule. No cron, no event-loop, no incremental backfill. The first engineering priority is the collector scheduler + rate limiter.

**Quant bottom line:** If the edge turns out to be noise, the architecture is designed to prove it before it costs a dollar. If edge exists, the pipeline scales from signal detection to trade execution in ~15 seconds.

---

## 2. Ranked Tradeable Signals

Ranked by **expected Sharpe ratio** (mean return / std return × sqrt(252)) per 1h holding window. Calculable once history is collected. A priori ranking based on published literature + observed market mechanics:

| Rank | Signal Type | Expected Edge | Horizon | Rationale |
|------|-------------|--------------|---------|-----------|
| 1 | **Earnings beat/miss** (actual vs estimate) | High | 15m–4h | Bid-ask skew; 60-70% beat gap persistence first hour |
| 2 | **FOMC rate decision surprise** | High | 30m–1d | Macro shock; first 30m reversal pattern common |
| 3 | **Insider cluster selling** (3+ execs, same week) | Medium | 1d–1w | Information cascade; 2–4% drift over 5 sessions |
| 4 | **Analyst upgrade with PT raise > 15%** | Medium | 1h–1d | Attention signal; front-run by algorithms |
| 5 | **Government contract award** (non-defense) | Medium | 1h–4h | Halo effect for PLTR, CRWD, other fed-heavy tickers |
| 6 | **CPI / NFP surprise vs consensus** | Medium | 30m–4h | Rate-path repricing; VXX hedge timing |
| 7 | **Options flow — large OTM call sweeps** (pre-market) | Medium | 15m–1h | Smart money footprint; expiry-dependent decay |
| 8 | **Product launch / major partnership** | Low-Medium | 1h–1d | Event-driven; quality varies with partner credibility |
| 9 | **SEC filing (8-K material event)** | Low-Medium | 1h–4h | Only if content is truly material (not just board changes) |
| 10 | **Insider single sale > 25% of holdings** | Low | 1d–1w | Single insider less predictive than cluster |
| 11 | **Patent grant** | Low | 1d–1w | Low signal-to-noise; need USPTO pre-grant tracking |
| 12 | **Social sentiment spike** (Reddit/WSB) | Very Low | 15m | Front-run by algorithms; slippage kills edge |
| 13 | **Commodity / FX shock** (via ticker exposure) | Very Low | 1h–1d | Indirect; lagging input to equity pricing |
| 14 | **Dividend / buyback announcement** | Minimal | 1d | Predictable, already priced |
| 15 | **General news (no clear category)** | None | — | Noise; skip entirely |
| 16 | **Regulatory investigation start** | Negative | 1d–1w | Real edge is short; but difficult to hold through reversal |

**Rule:** If a signal type's mean return_1h < 0.15% after 50+ events, exclude from strategy. The data decides, not the hypothesis.

---

## 3. Major Event Table (Since Jan 1, 2026)

Known macro and ticker-specific events that will appear in signal_events once collectors are running. This table is the **expected data** — actual ingestion depends on collector coverage.

### Macro

| Date | Event | Expected Impact |
|------|-------|-----------------|
| Jan 7 | FOMC Minutes | Rate-path signal |
| Jan 10 | NFP (Dec) | Employment regime shift |
| Jan 14 | PPI (Dec) | Pipeline inflation |
| Jan 15 | CPI (Dec) | Core inflation; rate-path trigger |
| Jan 16 | Retail Sales (Dec) | Consumer health |
| Jan 22 | ECB Rate Decision | USD cross-impact |
| Jan 24 | Existing Home Sales | Housing |
| Jan 29 | FOMC Rate Decision | The big one |
| Jan 30 | GDP Advance (Q4) | Growth regime |
| Feb 5 | Trade Balance | USD direction |
| Feb 7 | NFP (Jan) | Employment |
| Feb 12 | CPI (Jan) | Inflation |
| Feb 13 | PPI (Jan) | Pipeline |
| Feb 14 | Retail Sales (Jan) | Consumer |
| Feb 19 | FOMC Minutes | Rate-path tone |
| Feb 25 | Consumer Confidence | Sentiment |
| Feb 27 | GDP Second (Q4) | Growth revision |
| Feb 28 | PCE (Jan) | Fed-preferred inflation |
| Mar 7 | NFP (Feb) | Employment |
| Mar 12 | CPI (Feb) | Inflation |
| Mar 14 | Michigan Sentiment | Consumer expectation |
| Mar 19 | FOMC Rate Decision | Rate path |
| Mar 27 | GDP Third (Q4) | Final revision |
| Mar 28 | PCE (Feb) | Core inflation |
| Apr 4 | NFP (Mar) | Employment |
| Apr 10 | CPI (Mar) | Inflation |
| Apr 16 | Retail Sales (Mar) | Consumer |
| Apr 30 | GDP Advance (Q1) | Growth surprise |
| May 2 | NFP (Apr) | Employment |
| May 7 | FOMC Rate Decision | Rate path |
| May 13 | PPI (Apr) | Pipeline |
| May 14 | CPI (Apr) | Inflation |
| May 21 | FOMC Minutes | Rate-path tone |
| May 30 | PCE (Apr) | Core inflation |
| Jun 4 | ADP Employment | NFP preview |
| Jun 5 | ISM Services | Service sector |
| Jun 6 | NFP (May) | Employment |
| Jun 11 | CPI (May) | Inflation — recent |
| Jun 12 | PPI (May) | Pipeline — recent |
| Jun 17 | Retail Sales (May) | Consumer — recent |
| Jun 18 | FOMC Rate Decision | Rate path — *projected* |
| Jun 26 | GDP Third (Q1) | Growth revision — *upcoming* |
| Jun 27 | PCE (May) | Core inflation — *upcoming* |

### Ticker-Specific (Expected Q1-Q2 2026 Earnings)

| Ticker | Recent Report | Beat/Miss | EPS Surprise |
|--------|--------------|-----------|-------------|
| NVDA | Late Feb 2026 | Likely beat | Est ~$0.85 + |
| TSLA | Late Jan 2026 | Mixed | Auto margin focus |
| AAPL | Late Jan 2026 | In-line | Services growth |
| MSFT | Late Jan 2026 | Beat | Cloud/Azure |
| META | Late Jan 2026 | Beat | Ad revenue |
| GOOGL | Late Jan 2026 | Beat | Cloud |
| AMZN | Early Feb 2026 | Beat | AWS/AI |
| PLTR | Early Feb 2026 | Beat | Government |
| ARM | Early Feb 2026 | Beat | Royalty ramp |
| CRWD | Mar 2026 | Beat | Cyber spend |
| SNOW | Late Feb 2026 | Mixed | Consumption |
| COIN | Late Feb 2026 | Beat | Crypto vol |
| MSTR | Late Feb 2026 | BTC mark | Vol correlation |
| RIVN | Late Feb 2026 | Miss | Margin pressure |
| LCID | Late Feb 2026 | Miss | Cash burn |
| SOFI | Late Jan 2026 | Beat | Member growth |
| HOOD | Late Jan 2026 | Beat | Crypto/trading |
| SMCI | Late Jan 2026 | Beat | AI server demand |
| IONQ | Early Mar 2026 | Mixed | Quantum hype |
| RDDT | Early Mar 2026 | Beat | DAU/ad growth |

**Note:** These are expected calendar dates based on historical patterns. Actual dates will be populated by the earnings collector from Yahoo Finance.

---

## 4. Source-Timing Analysis

### How Fast Markets React to Signal Categories

| Source | Alpha Window | Capture Feasibility | Notes |
|--------|-------------|---------------------|-------|
| **Yahoo Finance chart events** (earnings meta) | 0–15 min | **Medium** | Earnings times baked into chart; lag is ~5 min from press release |
| **SEC EDGAR filing time** | 15–60 min | **High** | Filings go live at same instant; advantage: no media intermediary |
| **Benzinga / Fly on the Wall** | 0–5 min | **Low** | Requires paid API for real-time; free tier is delayed |
| **Social sentiment** (Reddit/X) | 15–60 min | **Medium** | Front-run by trading algorithms; retail arrives late |
| **Yahoo News v6 API** | 10–60 min | **Low** | Aggregated; not real-time; useful for context, not entry |
| **Insider Form 4 filings** | 1–24 hours | **High** | Filed by end of trade date; no real-time stream (yet) |
| **Options flow** | 0–5 min | **Low** | High cost for real-time data; delayed data is useless |
| **CPI / NFP / FOMC** | 0–30 sec | **Low** | BLS/SEC release times known; algos trade in milliseconds |

### Strategy Implication
- **Real-time sources** (earnings, SEC, economic) → entry within 5–15 min
- **Delayed sources** (insider, analyst, filings) → extended horizon strategies (4h+)
- **Low-feasibility sources** (social, options flow, real-time) → only as confirmation, not triggers

### Rate Limit Constraints
- Yahoo Finance: 0.25s between calls → 5 tickers/minute, 60/min for universe
- SEC EDGAR: 10 req/sec with bulk endpoint → batch 50+ filings
- All web scraping: implement exponential backoff to 60s on 429

---

## 5. Ticker-by-Ticker Catalyst Profile

| Ticker | Primary Catalysts | Volatility Pattern | Best Signal Horizon | Risk Note |
|--------|------------------|-------------------|--------------------|-----------|
| **NVDA** | Earnings, product launches (GTC), supply chain | Pre-earnings IV > 8% | 15m–1h | Gap + continuation pattern; pre-market gap trading viable |
| **TSLA** | Earnings, deliveries, Elon tweets, regulatory | Extreme IV (>10%) | 1h–4h | Regulatory risk + tweet risk; position sizing critical |
| **PLTR** | Gov contracts, earnings, new products | Mid-high IV (~6%) | 1h–4h | Contract award = strong alpha; miss = 5%+ drop |
| **MSTR** | BTC price, earnings (NAV accounting) | Correlated with BTC | 1d | Hedging required; pure beta to crypto |
| **COIN** | BTC/ETH volatility, earnings, regulatory | High IV (~8%) | 1h–4h | Dual sensitivity: crypto + SEC |
| **HOOD** | Crypto vol, earnings, user metrics | High IV | 1h–1d | Revenue tied to crypto trading volume |
| **SOFI** | Earnings, membership growth, rate path | Mid IV | 1h–1d | Fintech; rate-sensitive |
| **SMCI** | Earnings, AI demand, supply (liquid cooling) | Mid-high IV | 1h–4h | Earnings beat = 10%+; miss = 20%- wipeout |
| **ARM** | Royalty reports, product roadmaps | Mid IV | 1h–1d | IP licensing; slow to react to news |
| **RDDT** | DAU growth, ad revenue, earnings | Mid-high IV | 1h–1d | Young public company; earnings = biggest catalyst |
| **CRWD** | Earnings, breach/outage events, gov contracts | Mid IV | 1h–4h | Outage risk = negative catalyst (see summer 2024) |
| **SNOW** | Consumption revenue, earnings, competition | Mid IV | 1h–4h | Multiples compression risk |
| **MDB** | Earnings, product releases | Mid IV | 1h–4h | Earnings-driven; 10%+ moves common |
| **RIVN** | Deliveries, earnings, cash runoff, VW partnership | High IV (~8%) | 1h–1d | Liquidity risk; short interest check |
| **LCID** | Deliveries, earnings, cash position | High IV (~10%) | 1h–1d | Dilution risk; small positioning only |
| **APP** | Earnings, ad platform growth | Mid-high IV | 1h–4h | Adtech; consumer sensitive |
| **IONQ** | Quantum announcements, earnings, partnerships | Very high IV (~12%) | 15m–1h | Speculative; tight stops required |
| **SHOP** | Earnings, merchant growth, consumer spend | Mid IV | 1h–4h | E-commerce proxy |
| **NFLX** | Subscriber growth, earnings, ad tier | Mid IV | 1h–1d | Subscriber guidance = 5-8% move |
| **AMD** | Earnings, product launches, AI chip demand | Mid IV | 1h–4h | Secondary to NVDA in AI; supply chain |

---

## 6. Proposed Strategies

### Strategy 1: Earnings Momentum
- **Trigger:** Earnings beat/miss signal with confidence >= 0.9
- **Entry:** 5 minutes after print (let initial spike settle)
- **Horizon:** 1h to 4h (mean reversion starts after 4h per literature)
- **Exit:** Time-stop at 4h OR 2 × ATR take-profit
- **Stop:** 0.5 × ATR from entry
- **Filter:** Only if pre-earnings IV > 5% and volume_ratio_1h > 2.0

### Strategy 2: Macro Surprise
- **Trigger:** CPI/NFP/FOMC surprise vs consensus (delta > 0.5 std dev)
- **Entry:** 15 minutes after release (initial reflexive move subsides)
- **Horizon:** 1d
- **Exit:** Close at EOD or target (typically reversal after 30m)
- **Hedge:** Pair with VXX if rate-path changes direction
- **Filter:** Only trade >0.5 standard deviation surprises

### Strategy 3: Insider Cluster
- **Trigger:** 3+ insiders selling >10% of holdings within same week (same ticker)
- **Entry:** Next-day open (Form 4 filed at T+0 end-of-day)
- **Horizon:** 1d to 1w
- **Exit:** Trailing stop at 3%
- **Filter:** Exclude C-suite scheduled sales (Rule 10b5-1 plans)

### Strategy 4: Analyst Upgrade Surprise
- **Trigger:** Analyst upgrade + PT raise > 15% (exclude consensus following)
- **Entry:** Within 1h of signal detection
- **Horizon:** 1h to 4h
- **Exit:** Close at EOD if horizon < 4h
- **Filter:** Exclude if event detected > 2h after release (already priced)

### Strategy 5: Contact-Award Momentum (PLTR, CRWD)
- **Trigger:** Government contract announcement via USASpending.gov or PR
- **Entry:** Market open following detection
- **Horizon:** 1d to 1w
- **Exit:** Trailing stop at 5%
- **Filter:** Confirm contract value > $50M for PLTR, > $10M for CRWD

### Entry Management (All Strategies)
- Use **limit orders** at midpoint of spread (not market orders)
- If limit not filled in 5 minutes → cancel and requote
- Max slippage budget: 0.05% per trade
- Only trade regular session (9:30–16:00 ET) unless pre-market gap is clearly identified

---

## 7. Backtest Design

### Data Requirements
- **Price:** 1-min bars (Yahoo Finance v8 API, already implemented)
- **Volume:** Per-bar volume and 20-day average daily volume
- **Benchmarks:** SPY 1-min bars for alpha computation
- **Signals:** Historical events from Yahoo earnings meta + macro calendar
- **Time range:** Jan 2024 – present (18 months min, but Yahoo limits to ~120d range)

### Gold Standard Backtesting Rules

#### Look-Ahead Bias Prevention
1. **Time-stamp strictness:** Signal timestamp must predate price reaction window by at least one bar (1 min). No signal can "see" the price it's supposed to predict.
2. **Fill delay:** Entry occurs at first-bar open after signal detection + 60s. No fill-at-signal-price.
3. **Late data penalty:** If signal detected > 30 min after event, exclude from backtest (lagging signals are front-run).
4. **Corporate actions:** Use adjusted close. Exclude dividend capture (not a signal edge).
5. **Survivorship bias:** Include tickers that were delisted. Backtest on the universe that existed at the time.

#### Realistic Frictions
1. **Slippage:** 0.03% for liquid (>1M shares/day), 0.10% for mid, 0.30% for thin (<200K/day). Apply to both entry and exit.
2. **Spread:** Add half-spread to entry price, subtract half-spread from exit. Use VWAP-level data when available.
3. **Commission:** $0.003/share, min $0.35 per trade. (Zero-commission brokers exist but use for cost baseline.)
4. **Market impact:** For positions > 1% of daily volume, apply 0.10% additional slippage.
5. **Trading window:** Only regular session (9:30–16:00 ET). Pre-market and after-hours signals get next-day-open fill.
6. **Gap treatment:** Gaps at open use the open price, not the previous close. No "gap fill" assumption.

#### Validation
1. **In-sample (70%):** Jan 2024 – Aug 2025 (or first ~60% of available data)
2. **Out-of-sample (30%):** Sep 2025 – present (or remaining data)
3. **Walk-forward:** 6-month rolling windows, re-evaluate signal edge quarterly
4. **Monte Carlo:** Randomly shuffle signal event timestamps 1,000 times; compare return distribution vs observed
5. **Benchmark comparison:** Compare Sharpe, max drawdown, win rate vs:
   - SPY buy-and-hold
   - QQQ buy-and-hold
   - Equal-weight basket of signal universe tickers (buy-and-hold)

#### Backtest Metrics Table (Output)

```
+------------------------+----------+----------+----------+
| Metric                 | In-Sample| OOS      | Monte-Carlo-p95 |
+------------------------+----------+----------+----------+
| Total Return           |  XX%     |  XX%     |  XX%     |
| CAGR                   |  XX%     |  XX%     |  XX%     |
| Sharpe Ratio           |  X.XX    |  X.XX    |  X.XX    |
| Sortino                |  X.XX    |  X.XX    |  X.XX    |
| Max Drawdown           |  -XX%    |  -XX%    |  -XX%    |
| Win Rate               |  XX%     |  XX%     |  XX%     |
| Avg Win / Avg Loss     |  X.XX    |  X.XX    |  X.XX    |
| Profit Factor          |  X.XX    |  X.XX    |  X.XX    |
| # Trades               |  X,XXX   |  XXX     |  X,XXX   |
+------------------------+----------+----------+----------+
```

---

## 8. Agent Architecture

### Module Map

```
┌──────────────────────────────────────────────────────────────────┐
│                      Layer 6: Dashboard                          │
│  FastAPI endpoints / React panels / PerformanceTracker           │
├──────────────────────────────────────────────────────────────────┤
│                      Layer 5: Strategy Engine                    │
│  Strategy 1 (Earnings) → PaperTrader → RiskManager → HumanLayer │
│  Strategy 2 (Macro)    → PaperTrader → RiskManager → HumanLayer │
│  Strategy 3 (Insider)  → PaperTrader → RiskManager → HumanLayer │
│  Strategy 4 (Analyst)  → PaperTrader → RiskManager → HumanLayer │
│  Strategy 5 (Contract) → PaperTrader → RiskManager → HumanLayer │
├──────────────────────────────────────────────────────────────────┤
│                      Layer 4: Scoring Pipeline                   │
│  CausalityScorer → SignalScorer → EdgeAggregator                │
├──────────────────────────────────────────────────────────────────┤
│                      Layer 3: Signal Classification              │
│  EventClassifier (category, subcategory, side, confidence)      │
├──────────────────────────────────────────────────────────────────┤
│                      Layer 2: Collectors                         │
│  ┌──────────┬──────────┬──────────┬──────────┬──────────┐       │
│  │Earnings  │ SEC      │Analyst   │Insider   │ News/    │       │
│  │Calendar  │EDGAR     │Actions   │Form 4    │Social    │       │
│  ├──────────┼──────────┼──────────┼──────────┼──────────┤       │
│  │ Macro    │Options   │Gov       │ Patent   │ Supply   │       │
│  │Data/FRED│Flow      │Contracts │USPTO     │Chain     │       │
│  └──────────┴──────────┴──────────┴──────────┴──────────┘       │
├──────────────────────────────────────────────────────────────────┤
│                      Layer 1: Data + Compute                     │
│  SQLite (existing) + Python collectors + Hermes cron             │
└──────────────────────────────────────────────────────────────────┘
```

### Module Descriptions

#### Collectors (Layer 2)
| Module | Status | Source | Schedule |
|--------|--------|--------|----------|
| `EarningsCollector` | ✅ Implemented | Yahoo Finance v8 | Daily after-hours |
| `NewsCollector` (includes analyst/product/gov) | ✅ Implemented | Yahoo News v6 | Every 4h |
| `PriceReactionEngine` | ✅ Implemented | Yahoo 1m bars | After signal insert |
| `MacroDataCollector` | ❌ Missing | BLS/FRED/Yahoo | On economic calendar |
| `SECEdgarCollector` | ❌ Missing | SEC EDGAR | Hourly (bulk) |
| `InsiderTradeCollector` | ❌ Missing | SEC Form 4 | Daily |
| `OptionsFlowCollector` | ❌ Missing | MarketChameleon/Yahoo | Real-time (feasibility TBD) |
| `SocialSentimentCollector` | ❌ Missing | Reddit/X | Every 2h |

#### Scoring Pipeline (Layer 4)
| Module | Status | Function |
|--------|--------|----------|
| `EventClassifier` | Partial (basic keyword) | Category + side + confidence |
| `SignalScorer` | ❌ Missing | 0–100 composite score (defined below) |
| `CausalityScorer` | ❌ Missing | Granger causality / correlation vs price |
| `EdgeAggregator` | ❌ Missing | Statistical aggregation per signal type |

#### Strategy & Execution (Layer 5)
| Module | Status | Function |
|--------|--------|----------|
| `StrategyEngine` | ❌ Missing | Strategy definitions + signal matching |
| `Backtester` | ❌ Missing | Historical simulation with full friction model |
| `PaperTrader` | ❌ Missing | Live forward simulation, no real capital |
| `RiskManager` | ❌ Missing | Position limits, circuit breakers, drawdown stops |
| `HumanApprovalLayer` | ❌ Missing | Pending trade queue, Discord/GUI approval |
| `TradeJournal` | ❌ Missing | Every signal → decision → fill → P&L (immutable log) |

#### Dashboard (Layer 6)
| Module | Status | Function |
|--------|--------|----------|
| `PerformanceDashboard` | ❌ Missing | Edge analytics, trade history, signal heatmap |
| Existing WolfQuant dashboard | ✅ Running | P&L, positions, quotes |

---

## 9. Signal Scoring System (0–100)

### Composite Formula

```
SIGNAL_SCORE = W1 × CREDIBILITY + W2 × TIMELINESS + W3 × IMPACT + W4 × SURPRISE + W5 × REGIME + W6 × ALIGNMENT + W7 × CONFIRMATION + W8 × LIQUIDITY - W9 × REVERSAL_RISK - W10 × TRADEABILITY_PENALTY
```

All sub-scores normalized to 0–10, weighted by W_n (sum = 1.0, all weights positive except W9/W10 which subtract).

### Sub-Score Definitions

#### CREDIBILITY (Weight: 0.15)
- **10:** Official government release (BLS, Fed, SEC)
- **9:** Verified earnings print (company IR, Yahoo confirmed)
- **7:** Analyst firm (Goldman, MS, JPM — paid research)
- **5:** News wire (PR Newswire, BusinessWire, Reuters)
- **3:** Social media (Reddit, X, StockTwits)
- **1:** Unverified rumor / chat board

#### TIMELINESS (Weight: 0.15)
- **10:** Signal detected within 1 min of release
- **8:** Within 5 min
- **6:** Within 15 min
- **4:** Within 1 hour
- **2:** Within 4 hours
- **1:** Within 24 hours
- **0:** Older than 24 hours (excluded from trading)

#### IMPACT (Weight: 0.15) — Historical mean return for this signal type at 1h

From signal_edge_scores.mean_return_1h:
- **10:** > 3%
- **8:** > 2%
- **6:** > 1%
- **4:** > 0.5%
- **2:** > 0.2%
- **1:** < 0.2%
- **0:** Negative mean return (trading the wrong direction)

#### SURPRISE_MAGNITUDE (Weight: 0.10)
- Earnings: EPS deviation / consensus × 100 → normalized
- Macro: Standard deviations from consensus
- Analyst: PT change %
- Insider: % of holdings traded

Score = min(10, max(0, |surprise| / threshold))

#### REGIME_ALIGNMENT (Weight: 0.10)
- **+5:** Signal direction aligned with current market regime (bullish in bull market, bearish in volatility spike)
- **-5:** Counter-trend signal (reduces score)
- Calculated via SPY 20-day SMA deviation: positive = bull, negative = bear

#### SECTOR_ALIGNMENT (Weight: 0.05)
- **+3:** Ticker in sector leading this week (Top 3 sectors by SPY sector return)
- **0:** Neutral
- **-3:** Ticker in lagging sector
- Calculate from sector ETF returns (XLK, XLF, XLV, etc.)

#### CONFIRMATION (Weight: 0.10)
Score from 0–10, sum of:
- +3: Volume ratio > 1.5 (elevated)
- +3: IV increase > 5% (options confirming)
- +2: Positive social sentiment (but low weight individually)
- +2: Multiple sources reporting same signal

#### LIQUIDITY (Weight: 0.10)
- **10:** Daily volume > 10M shares (NVDA, TSLA, AMD, AAPL)
- **8:** > 5M shares (META, NFLX, PLTR, SNOW, SHOP)
- **6:** > 1M shares (HOOD, SOFI, COIN, ARM, APP, CRWD, RDDT, MDB, SMCI)
- **4:** > 200K shares (RIVN, LCID)
- **2:** > 50K shares (IONQ, small caps)
- **1:** < 50K shares (skip trading entirely)

#### REVERSAL_RISK (Penalty, Weight: 0.10)
Probability of mean reversion within 4h. Higher for:
- Overnight gaps (+4 if gap > 3%)
- Event-driven +3 if event type is known to fade within 4h
- High IV tickers (+2 for TSLA/IONQ/MSTR)
- Low volume reaction (+1 if volume_ratio_1h < 1.0)

Score = min(10, sum of risk factors)

#### TRADEABILITY_PENALTY (Weight: 0.10)
- +5: Signal detected after-hours (next-day fill = overnight risk)
- +3: Signal detection > 30 min after event (already priced)
- +3: Spread > 0.10% of price
- +2: Pre-market signal with no gap calculation possible
- Penalty = min(10, sum of factors)

### Final Threshold
- **≥ 75:** Strong signal — route to paper trader immediately
- **60–74:** Moderate signal — log for review
- **40–59:** Weak signal — score but don't trade
- **< 40:** Noise — skip

### Example Scores

| Signal | Cred | Time | Impact | Surp | Regime | Confirm | Liquid | Reversal | Trade | **Total** |
|--------|------|------|--------|------|--------|---------|--------|----------|-------|-----------|
| NVDA EPS beat 12% | 9 | 9 | 8 | 10 | 5 | 8 | 10 | 3 | 2 | **75.5** |
| TSLA Elon tweet | 3 | 10 | 4 | 6 | 3 | 4 | 10 | 8 | 5 | **45.5** |
| PLTR $100M contract | 5 | 6 | 6 | 5 | 3 | 5 | 8 | 3 | 2 | **55.0** |
| FOMC rate cut 50bp | 10 | 10 | 8 | 10 | 8 | 6 | 10 | 4 | 1 | **83.0** |
| Reddit pump post | 2 | 4 | 2 | 1 | 0 | 2 | 4 | 5 | 3 | **22.5** |
| Insider cluster (3 execs) | 7 | 6 | 6 | 5 | 2 | 3 | 6 | 3 | 2 | **54.0** |

---

## 10. What to Build First

### Phase 1 — Data Pipeline (Week 1)

Priority: Collectors and scheduling. Without data, nothing else works.

1. ✅ **Database schema** — Done (signal_events, price_reactions, signal_edge_scores, signal_timeline)
2. ✅ **Earnings collector** — Done (Yahoo Finance v8)
3. ✅ **News collector** — Done (Yahoo News v6, keyword classification)
4. ✅ **Price reaction engine** — Done (1m bars, 6 timeframes, SPY benchmark)
5. ❌ **Fix news collector bug** — `collect_news_for_universe` has `del event["_"]` bug (KeyError on `"_"` which doesn't exist). Fix needed.
6. ❌ **Macro economic collector** — Hardcode known 2026 event dates, fetch CPI/NFP/FOMC from BLS/FRED API
7. ❌ **Hermes cron scheduler** — Schedule daily earnings collection, hourly news, macro event day collections

**Deliverable:** cron.py + macro_collector.py. Signal_events table populated with 500+ historical + live signals.

### Phase 2 — Scoring Engine (Week 2)

8. ❌ **Edge scoring engine** — Compute signal_edge_scores from price_reactions. Mean, std, Sharpe, t-test, Cohen's d per category/subcategory/symbol.
9. ❌ **SignalScorer** — Implement 0–100 scoring formula
10. ❌ **Backtester (single-strategy)** — Event-study backtest: for each signal type, simulate entry/exit with all frictions. Use existing price_reactions.
11. ❌ **Backtest output** — Metrics table per strategy (Sharpe, drawdown, win rate, OOS)

**Deliverable:** edge_scorer.py + backtester.py. One strategy proven or disproven.

### Phase 3 — Strategy Engine (Week 3)

12. ❌ **StrategyEngine** — Match incoming signals to strategy definitions
13. ❌ **PaperTrader** — Forward-test with real-time or replayed signal feed
14. ❌ **RiskManager** — Position limits, max exposure, circuit breakers
15. ❌ **TradeJournal** — Log every signal → decision → fill → P&L to SQLite

**Deliverable:** Paper trading live. Human oversight enabled.

### Phase 4 — Live + Dashboard (Week 4)

16. ❌ **HumanApprovalLayer** — Discord notification + approve/reject/skip command
17. ❌ **PerformanceDashboard** — FastAPI endpoints + React panels
18. ❌ **Broker API integration** — Broker-agnostic order execution layer
19. ❌ **OptionsFlow collector** — If real-time data affordable, else skip

**Deliverable:** Full pipeline from signal → score → paper trade → human approval → execution.

### Phase 5 — Validation + Iteration (Ongoing)

20. ❌ **Monte Carlo shuffle test** — 1,000 random timestamp shuffles per signal type
21. ❌ **Walk-forward analysis** — 6-month rolling windows, re-optimize quarterly
22. ❌ **Regime filter tuning** — Adjust strategy parameters per market regime (high/low vol, bull/bear)
23. ❌ **Strategy retirement** — Remove strategies with OOS Sharpe < 0.5 for 2 consecutive quarters

---

## Immediate Action Items — Code Fixes

1. **Fix news collector KeyError** in `/wolfquant/signals/collectors.py`:
   - Lines 209–212: `event.pop("_", None)` and `del event["_"]` are trying to remove a `"_"` key that doesn't exist in the dict built by `_parse_earnings_event`. In `collect_news_for_universe`, the event dict doesn't have `"_"` either. Both need to be removed.

2. **Bump days_back in price reaction** — `measure_price_reaction` uses `days_back=5` for 1m bars, which only yields ~3 trading days. Signals older than 3 days will return None reactions. Increase to 10 or pass a computed range.

3. **Insert bug in earnings collector** — Lines 212-219 reference `del event["_"]` and `event.pop("_", None)` where no `"_"` key exists in the returned dict from `_parse_earnings_event`. Delete these lines.

---

*This document is the master specification. Every module, every formula, every threshold and edge case is written here. Builders: if you cannot measure it, do not code it. If you cannot backtest it, do not trade it. If the data says there is no edge, report "no edge" and move on.*
