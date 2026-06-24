"""Signal collectors — scrape public data sources for market-moving signals.

This module uses only freely accessible public APIs — Yahoo Finance v8 chart
(OHLCV data) and Yahoo v6 news headlines available without authentication.

Architecture is pragmatic: Yahoo's free tier gives us daily OHLCV bars and
limited news. We use this to detect price anomalies, measure reaction patterns,
and identify repeatable edges.

Rate limiting: 0.25s between Yahoo API calls. Higher delays for news endpoints.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

LOG = logging.getLogger("wolfquant.signals")

# ── Signal categories ─────────────────────────────────────────────────
CAT_EARNINGS = "earnings"
CAT_GUIDANCE = "guidance"
CAT_ANALYST = "analyst_action"
CAT_PRODUCT = "product_launch"
CAT_SENTIMENT = "social_sentiment"
CAT_INSIDER = "insider_trade"
CAT_REGULATORY = "regulatory"
CAT_ECONOMIC = "economic_data"
CAT_GOV_CONTRACT = "gov_contract"
CAT_PARTNERSHIP = "partnership"
CAT_OPTIONS_FLOW = "options_flow"

VALID_CATEGORIES = {
    CAT_EARNINGS, CAT_GUIDANCE, CAT_ANALYST, CAT_PRODUCT, CAT_SENTIMENT,
    CAT_INSIDER, CAT_REGULATORY, CAT_ECONOMIC, CAT_GOV_CONTRACT,
    CAT_PARTNERSHIP, CAT_OPTIONS_FLOW,
}

# Universe tickers for signal intelligence (volatile tech + benchmarks)
SIGNAL_TICKERS = [
    "TSLA", "NVDA", "AMD", "PLTR", "ARM", "SMCI", "MSTR", "COIN", "RDDT",
    "SOFI", "HOOD", "META", "NFLX", "APP", "CRWD", "SNOW", "MDB", "SHOP",
    "IONQ", "RIVN", "LCID",
    "SPY", "QQQ",  # Benchmarks
]

# ── Rate limiting ─────────────────────────────────────────────────────
_YAHOO_DELAY = 0.25
_LAST_YAHOO_CALL: float = 0.0


def _rate_limit_yahoo() -> None:
    """Throttle Yahoo Finance API calls."""
    global _LAST_YAHOO_CALL
    elapsed = time.time() - _LAST_YAHOO_CALL
    if elapsed < _YAHOO_DELAY:
        time.sleep(_YAHOO_DELAY - elapsed)
    _LAST_YAHOO_CALL = time.time()


def _yahoo_get(url: str, timeout: int = 15) -> dict[str, Any] | None:
    """Make an HTTP GET to Yahoo Finance with proper headers. Returns parsed JSON or None."""
    _rate_limit_yahoo()
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return json.loads(body)
    except Exception as exc:
        LOG.debug("Yahoo fetch failed [%s]: %s", url.split("?")[0][-50:], exc)
        return None


# ── Historical OHLCV data ─────────────────────────────────────────────

def fetch_daily_bars(symbol: str, years: int = 2) -> list[dict[str, Any]] | None:
    """Fetch daily OHLCV bars from Yahoo Finance v8 chart API.

    Args:
        symbol: Ticker symbol
        years: Years of historical data (max ~5 before Yahoo truncates)

    Returns:
        List of {ts, open, high, low, close, volume, date}, sorted oldest first
    """
    ranges = {1: "1y", 2: "2y", 3: "5y", 5: "5y"}
    rng = ranges.get(years, "2y")
    data = _yahoo_get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1d&range={rng}&includePrePost=false"
    )
    if not data:
        return None

    result = data.get("chart", {}).get("result", [None])[0]
    if not result:
        return None

    timestamps = result.get("timestamp", [])
    quotes = result.get("indicators", {}).get("quote", [{}])[0]
    adjclose_data = result.get("indicators", {}).get("adjclose", [{}])[0]
    adjcloses = adjclose_data.get("adjclose", []) if adjclose_data else []

    bars: list[dict[str, Any]] = []
    for i, ts in enumerate(timestamps):
        close_val = quotes.get("close", [None])[i]
        if close_val is None:
            continue
        bar = {
            "ts": ts,
            "date": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d"),
            "open": quotes.get("open", [None])[i],
            "high": quotes.get("high", [None])[i],
            "low": quotes.get("low", [None])[i],
            "close": close_val,
            "volume": quotes.get("volume", [0])[i] or 0,
            "adjclose": adjcloses[i] if i < len(adjcloses) and adjcloses[i] else close_val,
        }
        bars.append(bar)

    # Sort oldest first
    bars.sort(key=lambda b: b["ts"])
    return bars


# ── Price anomaly detection ───────────────────────────────────────────

def detect_price_anomalies(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Scan daily bars for significant price anomalies.

    Detects:
    - Gap-ups / gap-downs (open > previous close X%)
    - Volume spikes (volume > 3x 20-day average)
    - Abnormal daily ranges (high-low > 2x 20-day average range)
    - Consecutive large moves (3+ days of >3% moves)

    Args:
        bars: Sorted list of daily bars (oldest first)

    Returns:
        List of anomaly dicts
    """
    anomalies: list[dict[str, Any]] = []

    for i in range(20, len(bars)):
        bar = bars[i]
        prev = bars[i - 1]

        # 20-day lookback averages
        lookback = bars[i - 20:i]
        avg_volume = sum(b["volume"] for b in lookback) / 20 if lookback else 1
        avg_range = sum(b["high"] - b["low"] for b in lookback) / 20 if lookback else 1
        prev_close = prev["close"]

        if prev_close <= 0:
            continue

        # Gap
        gap_pct = (bar["open"] - prev_close) / prev_close * 100

        # Daily range
        daily_range = bar["high"] - bar["low"]
        range_ratio = daily_range / avg_range if avg_range > 0 else 0

        # Return
        ret_pct = (bar["close"] - prev_close) / prev_close * 100
        open_to_close = (bar["close"] - bar["open"]) / bar["open"] * 100

        # Volume ratio
        vol_ratio = bar["volume"] / avg_volume if avg_volume > 0 else 0

        # Accumulate anomalies
        signals = []

        # Gap > 3%
        if abs(gap_pct) > 2.5:
            signals.append({
                "category": CAT_SENTIMENT,
                "subcategory": "gap_up" if gap_pct > 0 else "gap_down",
                "title": f"{bar['date']}: {bar['close']:.2f} — "
                         f"Gap {'up' if gap_pct > 0 else 'down'} {gap_pct:+.2f}%",
                "confidence": min(abs(gap_pct) / 5, 1.0),
                "signal_side": "bullish" if gap_pct > 0 else "bearish",
            })

        # Volume spike > 3x
        if vol_ratio > 3.0:
            signals.append({
                "category": CAT_SENTIMENT,
                "subcategory": "volume_spike",
                "title": f"{bar['date']}: Volume spike {vol_ratio:.1f}x 20-day avg",
                "confidence": min(vol_ratio / 6, 1.0),
                "signal_side": "neutral",
            })

        # Abnormal range > 2x average
        if range_ratio > 2.5:
            side = "bullish" if open_to_close > 0 else "bearish"
            signals.append({
                "category": CAT_SENTIMENT,
                "subcategory": "abnormal_volatility",
                "title": f"{bar['date']}: Range {daily_range:.2f} ({range_ratio:.1f}x avg)",
                "confidence": min(range_ratio / 4, 1.0),
                "signal_side": side,
            })

        # Big single-day move
        if abs(ret_pct) > 4.0:
            side = "bullish" if ret_pct > 0 else "bearish"
            signals.append({
                "category": CAT_SENTIMENT,
                "subcategory": "large_move",
                "title": f"{bar['date']}: {ret_pct:+.2f}% daily return",
                "confidence": min(abs(ret_pct) / 6, 1.0),
                "signal_side": side,
            })

        for sig in signals:
            sig.update({
                "ts": bar["ts"],
                "date": bar["date"],
                "price": bar["close"],
                "open": bar["open"],
                "gap_pct": round(gap_pct, 2),
                "ret_pct": round(ret_pct, 2),
                "volume_ratio": round(vol_ratio, 2),
                "range_ratio": round(range_ratio, 2),
            })
            anomalies.append(sig)

    return anomalies


# ── Historical price indexing (for reaction measurement without events) ─

def build_price_index(bars: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build a date-keyed price index from daily bars.

    Returns dict: date_str -> {date, open, high, low, close, volume, adjclose}
    """
    idx: dict[str, dict[str, Any]] = {}
    for bar in bars:
        idx[bar["date"]] = bar
    return idx


def compute_historical_reactions(
    bars: list[dict[str, Any]], anomaly_index: int,
    lookforward_days: int = 5
) -> dict[str, Any]:
    """Compute price reactions following a given bar index.

    Args:
        bars: Sorted daily bars
        anomaly_index: Index of the signal bar
        lookforward_days: How many days ahead to measure

    Returns:
        Dict with pre/post prices, returns, and volatility
    """
    if anomaly_index < 1 or anomaly_index >= len(bars) - 1:
        return {}

    pre_bar = bars[anomaly_index - 1]
    signal_bar = bars[anomaly_index]
    future_bars = bars[anomaly_index + 1:anomaly_index + 1 + lookforward_days]

    if not future_bars:
        return {}

    pre_price = pre_bar["close"]
    if pre_price == 0:
        return {}

    # Returns at N days
    result: dict[str, Any] = {
        "pre_price": pre_price,
        "pre_volume": pre_bar["volume"] or 0,
        "signal_open": signal_bar["open"],
        "signal_close": signal_bar["close"],
        "signal_high": signal_bar["high"],
        "signal_low": signal_bar["low"],
        "signal_volume": signal_bar["volume"] or 0,
    }

    intervals = {1: "1d", 2: "2d", 3: "3d", 5: "5d", 10: "10d", 20: "20d"}

    for days_count, label in intervals.items():
        idx = min(days_count, len(future_bars)) - 1
        if idx >= 0:
            post_price = future_bars[idx]["close"]
            ret = (post_price - pre_price) / pre_price * 100
            result[f"return_{label}"] = round(ret, 4)

            # Post window high/low
            window = future_bars[:idx + 1]
            if window:
                result[f"high_{label}"] = max(b["high"] for b in window)
                result[f"low_{label}"] = min(b["low"] for b in window)
                result[f"range_{label}"] = round(
                    (max(b["high"] for b in window) - min(b["low"] for b in window)) / pre_price * 100, 4
                )

    # Volume in 5-day window vs 20-day pre average
    window_vol = sum(b["volume"] or 0 for b in future_bars[:5])
    pre_window = bars[max(0, anomaly_index - 21):anomaly_index - 1]
    pre_avg_vol = sum(b["volume"] or 0 for b in pre_window) / max(len(pre_window), 1)
    result["volume_ratio_5d"] = round(window_vol / pre_avg_vol, 2) if pre_avg_vol > 0 else 0
    result["intraday_signal_return"] = round(
        (signal_bar["close"] - signal_bar["open"]) / signal_bar["open"] * 100, 4
    )

    return result


# ── Full ticker scan ──────────────────────────────────────────────────

def scan_ticker_for_signals(
    conn, symbol: str, years: int = 2,
    min_gap: float = 2.5,  # Minimum % gap to record
    min_volume_spike: float = 3.0,
    min_daily_move: float = 4.0,
) -> int:
    """Full scan of a single ticker for all signal types.

    1. Fetch N years of daily bars
    2. Detect price anomalies (gaps, volume spikes, large moves)
    3. Record as signal_events
    4. Measure historical reactions

    Returns:
        Number of new signal events recorded
    """
    bars = fetch_daily_bars(symbol, years)
    if not bars or len(bars) < 21:
        LOG.warning("Insufficient data for %s (%d bars)", symbol, len(bars) if bars else 0)
        return 0

    # Detect anomalies
    anomalies = detect_price_anomalies(bars)

    # Build date index for reaction measurement
    price_idx = build_price_index(bars)

    count = 0
    for i, anomaly in enumerate(anomalies):
        # Find the bar index in the original bar array
        bar_idx = None
        for j, bar in enumerate(bars):
            if bar["date"] == anomaly["date"]:
                bar_idx = j
                break

        if bar_idx is None or bar_idx < 1:
            continue

        # Dedup: check if we've already recorded this signal
        source_id = f"{symbol}-{anomaly['date']}-{anomaly['subcategory']}"
        existing = conn.execute(
            "SELECT id FROM signal_events WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        if existing:
            continue

        # Compute reactions
        reactions = compute_historical_reactions(bars, bar_idx)

        # Get SPY price
        spy_bar = price_idx.get(anomaly["date"], {})
        spy_open = spy_bar.get("open")
        spy_close = spy_bar.get("close")
        spy_ret = None
        if spy_open and spy_close and spy_open > 0 and spy_close > 0:
            spy_ret = round((spy_close - spy_open) / spy_open * 100, 4)

        body = json.dumps({
            "date": anomaly["date"],
            "price": anomaly["price"],
            "open": anomaly["open"],
            "gap_pct": anomaly.get("gap_pct"),
            "ret_pct": anomaly.get("ret_pct"),
            "volume_ratio": anomaly.get("volume_ratio"),
            "range_ratio": anomaly.get("range_ratio"),
            "reactions": reactions,
            "spy_return": spy_ret,
        })
        body_hash = hashlib.sha256(body.encode()).hexdigest()

        # Insert signal event
        timestamp = datetime.fromtimestamp(anomaly["ts"], tz=timezone.utc).isoformat()
        conn.execute(
            """INSERT OR IGNORE INTO signal_events
               (symbol, timestamp, category, subcategory, source, source_id,
                title, body, body_hash, signal_side, confidence, price_at_signal,
                spy_price_at_signal, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                symbol, timestamp, anomaly["category"], anomaly["subcategory"],
                "yahoo_finance", source_id, anomaly["title"], body, body_hash,
                anomaly["signal_side"], anomaly["confidence"],
                anomaly["price"], spy_bar.get("close"),
                json.dumps(anomaly),
            ),
        )
        conn.commit()

        # Get the signal event id for reactions
        signal_row = conn.execute(
            "SELECT id FROM signal_events WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        if not signal_row:
            continue
        signal_id = signal_row["id"]

        # Measure and insert price reaction
        if reactions:
            reaction = {
                "signal_event_id": signal_id,
                "symbol": symbol,
                "pre_price": reactions["pre_price"],
                "pre_volume": reactions["pre_volume"],
                "gap_pct": round(
                    (anomaly["open"] - reactions["pre_price"]) / reactions["pre_price"] * 100, 4
                ) if reactions["pre_price"] > 0 else 0,
                "intraday_high_pct": round(
                    (reactions["signal_high"] - reactions["pre_price"]) / reactions["pre_price"] * 100, 4
                ) if reactions["pre_price"] > 0 else 0,
                "intraday_low_pct": round(
                    (reactions["signal_low"] - reactions["pre_price"]) / reactions["pre_price"] * 100, 4
                ) if reactions["pre_price"] > 0 else 0,
                "intraday_range_pct": round(
                    (reactions["signal_high"] - reactions["signal_low"]) / reactions["pre_price"] * 100, 4
                ) if reactions["pre_price"] > 0 else 0,
                "volume_ratio_1h": 0.0,  # Daily data, no intraday volume
                "avg_daily_volume_20d": None,
            }

            # Map returns from the reaction engine
            # Supported return fields in schema: 15m, 30m, 1h, 4h, 1d, 1w
            # compute_historical_reactions returns: 1d, 2d, 3d, 5d, 10d, 20d
            # We map the closest matching timeframes
            reaction["return_15m"] = reactions.get("intraday_signal_return", 0)
            reaction["return_30m"] = reactions.get("intraday_signal_return", 0)
            reaction["return_1h"] = reactions.get("return_1d", 0)  # best we have with daily data
            reaction["return_4h"] = reactions.get("return_1d", 0)
            reaction["return_1d"] = reactions.get("return_1d", 0)
            reaction["return_1w"] = reactions.get("return_5d", reactions.get("return_1d", 0))

            # Post prices
            reaction["post_price_1d"] = reactions.get("signal_close", 0)
            reaction["post_price_1w"] = 0.0  # placeholder

            # Volume at 5d
            if "volume_ratio_5d" in reactions:
                reaction["volume_ratio_1h"] = reactions["volume_ratio_5d"]
                reaction["post_volume_1d"] = 0.0

            # Alpha vs SPY
            if spy_ret is not None:
                reaction["spy_return_1d"] = spy_ret
                r1d = reaction.get("return_1d")
                if r1d is not None and r1d != 0:
                    reaction["alpha_1d"] = round(r1d - spy_ret, 4)

            cols = ", ".join(reaction.keys())
            placeholders = ", ".join(["?"] * len(reaction))
            try:
                conn.execute(
                    f"INSERT OR IGNORE INTO price_reactions ({cols}) VALUES ({placeholders})",
                    list(reaction.values()),
                )
                conn.commit()
            except Exception as exc:
                LOG.debug("Failed reaction insert for %s: %s", source_id, exc)

        count += 1

    LOG.info("Scanned %s: %d signals detected", symbol, count)
    return count


# ── Full universe scan ────────────────────────────────────────────────

def scan_universe(
    conn, tickers: list[str] | None = None,
    years: int = 2,
    concurrency: int = 1,
) -> dict[str, int]:
    """Scan the entire universe for signals and compute edge scores.

    Processes tickers sequentially to respect Yahoo rate limits.
    Each ticker: fetch OHLCV -> detect anomalies -> record signals -> measure reactions.

    Returns:
        dict[symbol] = signal_count
    """
    tickers = tickers or SIGNAL_TICKERS
    results: dict[str, int] = {}

    for i, symbol in enumerate(tickers):
        LOG.info("Scanning %s (%d/%d)...", symbol, i + 1, len(tickers))
        count = scan_ticker_for_signals(conn, symbol, years=years)
        results[symbol] = count

    total = sum(results.values())
    LOG.info("Universe scan complete: %d total signals across %d tickers",
             total, len(tickers))
    return results
