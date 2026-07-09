# Market Signal Intelligence Agent — Architecture

## Mission
Identify public signals that historically moved volatile tech stocks, measure reaction speed/amplitude, and determine repeatable edges.

## Source Scan
| Signal Category | Public Sources | Covered Ticker Examples |
|---|---|---|
| **Earnings** | Yahoo Finance, SEC EDGAR, Earnings Whisper | All tickers (quarterly) |
| **SEC Filings** | EDGAR (8-K, 10-Q, 10-K, 13F, 13D/G, Form 4) | All tickers |
| **Product/Partnership** | PR Newswire, BusinessWire, company blogs | TSLA, NVDA, PLTR, RIVN, META |
| **Government/Contracts** | USASpending.gov, DoD contracts | PLTR, CRWD |
| **Insider Trading** | SEC Form 4 filings | All tickers (follow large insider sales) |
| **Analyst Actions** | Benzinga, Fly on the Wall, Yahoo Finance | All tickers (upgrades/downgrades/PT changes) |
| **Economic Data** | FRED API, BLS, Bureau of Economic Analysis | Macro (SPY, VXX context) |
| **Options Flow** | MarketChameleon (public), Yahoo Options | TSLA, NVDA, MSTR, COIN, HOOD |
| **Social/Sentiment** | Reddit (r/wallstreetbets, r/thetagang), X/Twitter | Meme/retail favorites |
| **Supply Chain** | Company filings, shipping data | NVDA, AMD, TSLA, RIVN, LCID |
| **Regulatory** | SEC, FTC, DOJ news releases | COIN, LCID, TSLA, META |
| **Patent Filings** | USPTO | Tech tickers (leading indicator for products) |

## Core Data Model
```
signal_events             — Individual signal occurrences
  id, symbol, timestamp, category, subcategory, source, title, 
  body_hash, confidence, raw_json

price_reactions           — Market response to each signal
  signal_event_id, pre_price, post_price_1h, post_price_4h, post_price_1d,
  pre_volume, post_volume_1h, pre_volume_4h, pre_gap_pct, intraday_high_low_pct,
  vwap_deviation, spy_relative_return

signal_edge_scores        — Aggregated edge metrics per signal type
  category, subcategory, symbol (or null), symbol_count, event_count,
  signal_side (bullish/bearish/neutral), 
  mean_return_1h, std_return_1h, sharpe_1h,
  mean_return_4h, std_return_4h, sharpe_4h, 
  mean_return_1d, std_return_1d, sharpe_1d,
  win_rate_1h, win_rate_4h, win_rate_1d,
  avg_lag_minutes, median_lag_minutes,
  effect_size_cohens_d, p_value_tstat, 
  consistency_score, last_updated
```

## Architecture Layers

```
┌─────────────────────────────────────────────────────┐
│  Layer 5: Edge Dashboard & Alerting                │
│  (FastAPI endpoints / React dashboard panels)      │
├─────────────────────────────────────────────────────┤
│  Layer 4: Edge Scoring Engine                      │
│  (Statistical analysis, Sharpe ratios, tests)      │
├─────────────────────────────────────────────────────┤
│  Layer 3: Price Reaction Measurement               │
│  (Yahoo Finance historical, gaps, volume, vwap)    │
├─────────────────────────────────────────────────────┤
│  Layer 2: Signal Collectors                        │
│  (earnings, SEC, news, insider, analyst, social)   │
├─────────────────────────────────────────────────────┤
│  Layer 1: Core Data Layer                          │
│  (SQLite tables, dedup, normalization)            │
└─────────────────────────────────────────────────────┘
```

## API Endpoints (to add to FastAPI)
- `GET /api/signals` — Recent signals with price reactions
- `GET /api/signals/edges` — Edge scores by signal type
- `GET /api/signals/timeline?symbol=TSLA&days=30` — Signal timeline with price overlay
- `GET /api/signals/research?category=earnings` — Deep research on a signal category

## Build Phases
**Phase 1** (this session): Database schema + collectors for Yahoo Finance signals (earnings, economic events, historical price) + price reaction measurement engine
**Phase 2**: SEC EDGAR filings + insider trading collectors
**Phase 3**: News/social sentiment + options flow
**Phase 4**: Edge scoring engine + API/UI
**Phase 5**: Automated cron-based collection + alerting
