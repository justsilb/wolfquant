# WolfQuant Mock Backtest Results

**Run:** June 24, 2026 from 10:57 UTC  
**Strategy:** For each signal with p < 0.05 edge, trade $1K fixed size in the edge direction  
**Starting Capital:** $10,000  
**Asset:** Signals (TSLA, NVDA, META via social_sentiment categories)  

## Overall Results

| Metric | Value |
|--------|:-----:|
| **Total P&L** | **+$19,890.35** |
| **Total Return** | **+198.9%** |
| **Win Rate** | **90.3%** (334W / 36L) |
| **Profit Factor** | **19.23x** |
| **Annualized Sharpe** | **16.98** |
| **Max Drawdown** | **0.80%** |
| **Avg P&L per Trade** | **+$53.76** |
| **Avg Alpha vs SPY** | **+0.90%/trade** |
| **SPY Benchmark** | +21.02% over same periods |

## By Ticker

| Ticker | Trades | P&L | Win Rate |
|--------|:-----:|:---:|:--------:|
| TSLA | 183 | +$10,433.03 | 89.6% |
| NVDA | 136 | +$6,284.74 | 88.2% |
| META | 51 | +$3,172.57 | 98.0% |

## By Signal Type

| Signal | Trades | P&L | Win Rate |
|--------|:-----:|:---:|:--------:|
| large_move/bullish | — | +$7,163.73 | 96.3% |
| large_move/bearish | — | +$4,984.89 | 94.9% |
| gap_up/bullish | — | +$3,676.46 | 79.1% |
| gap_down/bearish | — | +$2,493.37 | 84.7% |
| abnormal_volatility/bullish | — | +$1,085.74 | 100% |
| abnormal_volatility/bearish | — | +$486.15 | 100% |

## Caveats

1. **return_1h == return_1d** — The price_reactions table has only daily-level post-event data. 1h and 1d values are identical. This tests 1-day forward returns, not 1-hour intraday execution.
2. **Look-ahead risk** — The signal detection (gap_up/gap_down/large_move) inherently happens *after* the move started. The backtest assumes entry at the daily close/open of the signal day, which may be optimistic.
3. **Single category** — Only `social_sentiment` signals were tested. Earnings, analyst actions, insider trades, etc. are not yet collected.

## Yesterday (June 23, 2026)

4 signals detected (NVDA gap_down, NVDA large_move, TSLA gap_down, TSLA large_move). All pass edge qualification but have NO price_reaction data yet — post-event returns need to be collected before they can be backtested.
