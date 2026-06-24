"""FastAPI router for signal intelligence endpoints.

Endpoints:
    GET /api/signals            — Recent signal events
    GET /api/signals/edges      — Edge scores by signal category
    GET /api/signals/timeline   — Signal timeline with price overlay
    POST /api/signals/collect   — Trigger a collection run
    POST /api/signals/score     — Trigger edge scoring
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from wolfquant.database import get_connection
from wolfquant.config import settings

from .schema import create_signal_tables
from .collectors import (
    scan_ticker_for_signals,
    scan_universe,
    SIGNAL_TICKERS,
)
from .edge_scoring import compute_edge_scores, compute_aggregate_edge_scores

LOG = logging.getLogger("wolfquant.signals.router")

router = APIRouter(prefix="/api/signals", tags=["signals"])


@router.get("")
def api_signals(
    symbol: Optional[str] = Query(None, description="Filter by symbol"),
    category: Optional[str] = Query(None, description="Filter by category"),
    limit: int = Query(50, ge=1, le=500),
    has_reaction: bool = Query(False, description="Only signals with price reactions"),
):
    """List recent signal events."""
    try:
        conn = get_connection(settings.DB_PATH)
        create_signal_tables(conn)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    try:
        where = []
        params = []

        if symbol:
            where.append("se.symbol = ?")
            params.append(symbol.upper())
        if category:
            where.append("se.category = ?")
            params.append(category)
        if has_reaction:
            where.append("pr.id IS NOT NULL")

        where_clause = " AND ".join(where) if where else "1=1"

        rows = conn.execute(
            f"""SELECT se.id, se.symbol, se.timestamp, se.category, se.subcategory,
                       se.source, se.title, se.signal_side, se.confidence,
                       se.price_at_signal, se.spy_price_at_signal,
                       pr.return_15m, pr.return_1h, pr.return_4h, pr.return_1d,
                       pr.alpha_1h, pr.alpha_1d, pr.volume_ratio_1h,
                       pr.gap_pct, pr.intraday_range_pct
                FROM signal_events se
                LEFT JOIN price_reactions pr ON se.id = pr.signal_event_id
                WHERE {where_clause}
                ORDER BY se.timestamp DESC
                LIMIT ?""",
            (*params, limit),
        ).fetchall()

        results = []
        for r in rows:
            d = dict(r)
            # Format timestamps
            results.append(d)

        return {
            "count": len(results),
            "signals": results,
            "time": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        LOG.exception("Signals API error")
        return JSONResponse({"error": str(exc)}, status_code=500)
    finally:
        conn.close()


@router.get("/edges")
def api_signal_edges(
    category: Optional[str] = Query(None, description="Filter by category"),
    min_events: int = Query(3, ge=2, le=1000),
    sort_by: str = Query("sharpe_1h", description="Sort metric"),
    ascending: bool = Query(False, description="Sort ascending (worst first)"),
):
    """Get edge scores by signal type."""
    try:
        conn = get_connection(settings.DB_PATH)
        create_signal_tables(conn)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    try:
        where: list = ["event_count >= ?"]
        params: list = [min_events]
        if category:
            where.append("category = ?")
            params.append(category)

        where_clause = " AND ".join(where)
        order_dir = "ASC" if ascending else "DESC"

        # Whitelist sort columns for SQL injection safety
        SAFE_SORTS = {
            "sharpe_1h", "sharpe_1d", "sharpe_15m", "sharpe_4h",
            "mean_return_1h", "mean_return_1d", "mean_return_15m", "mean_return_4h",
            "win_rate_1h", "win_rate_1d", "win_rate_15m", "win_rate_4h",
            "event_count", "direction_consistency", "cohens_d_1h", "cohens_d_1d",
            "avg_lag_minutes", "recency_weighted_return_1h",
        }
        if sort_by not in SAFE_SORTS:
            sort_by = "sharpe_1h"

        rows = conn.execute(
            f"""SELECT * FROM signal_edge_scores
                WHERE {where_clause}
                ORDER BY {sort_by} {order_dir}
                LIMIT 200""",
            params,
        ).fetchall()

        results = [dict(r) for r in rows]

        return {
            "count": len(results),
            "sort_by": sort_by,
            "edges": results,
            "time": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        LOG.exception("Signal edges API error")
        return JSONResponse({"error": str(exc)}, status_code=500)
    finally:
        conn.close()


@router.get("/timeline")
def api_signal_timeline(
    symbol: str = Query(..., description="Ticker symbol"),
    days: int = Query(30, ge=7, le=365),
):
    """Signal timeline with price overlay for a specific symbol."""
    try:
        conn = get_connection(settings.DB_PATH)
        create_signal_tables(conn)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    try:
        symbol = symbol.upper()

        # Get signals for this symbol
        signals = conn.execute(
            """SELECT id, timestamp, category, subcategory, source, title,
                      signal_side, confidence
               FROM signal_events
               WHERE symbol = ?
                 AND timestamp >= datetime('now', ?)
               ORDER BY timestamp ASC""",
            (symbol, f"-{days} days"),
        ).fetchall()

        # Get price reactions for each signal
        signal_list = [dict(s) for s in signals]
        rich_signals = []
        for s in signal_list:
            reaction = conn.execute(
                """SELECT return_15m, return_1h, return_4h, return_1d,
                          alpha_1h, alpha_1d, gap_pct, volume_ratio_1h
                   FROM price_reactions WHERE signal_event_id = ?""",
                (s["id"],),
            ).fetchone()
            s["reaction"] = dict(reaction) if reaction else None
            rich_signals.append(s)

        return {
            "symbol": symbol,
            "count": len(rich_signals),
            "signals": rich_signals,
            "time": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        LOG.exception("Signal timeline API error")
        return JSONResponse({"error": str(exc)}, status_code=500)
    finally:
        conn.close()


@router.get("/research")
def api_signal_research(
    category: str = Query("earnings", description="Signal category to research"),
    min_events: int = Query(5, ge=3),
):
    """Deep research report on a signal category — which tickers show the most edge."""
    try:
        conn = get_connection(settings.DB_PATH)
        create_signal_tables(conn)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    try:
        # Per-ticker scores for this category
        scores = conn.execute(
            """SELECT * FROM signal_edge_scores
               WHERE category = ? AND symbol IS NOT NULL
               AND event_count >= ?
               ORDER BY sharpe_1h DESC""",
            (category, min_events),
        ).fetchall()

        # Aggregate score
        agg = conn.execute(
            """SELECT * FROM signal_edge_scores
               WHERE category = ? AND symbol IS NULL
               AND event_count >= ?""",
            (category, min_events),
        ).fetchone()

        # Top signals for this category
        top_signals = conn.execute(
            """SELECT se.symbol, se.timestamp, se.title, se.subcategory,
                      pr.return_1h, pr.return_1d, pr.alpha_1h
               FROM signal_events se
               JOIN price_reactions pr ON se.id = pr.signal_event_id
               WHERE se.category = ?
               ORDER BY ABS(pr.return_1h) DESC
               LIMIT 20""",
            (category,),
        ).fetchall()

        return {
            "category": category,
            "ticker_scores": [dict(s) for s in scores],
            "aggregate": dict(agg) if agg else None,
            "top_signals": [dict(s) for s in top_signals],
            "universe_tickers": SIGNAL_TICKERS,
            "time": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        LOG.exception("Signal research API error")
        return JSONResponse({"error": str(exc)}, status_code=500)
    finally:
        conn.close()


@router.post("/collect")
def api_collect_signals(
    tickers: Optional[str] = Query(None, description="Comma-separated tickers (default: universe)"),
    years: int = Query(2, ge=1, le=5, description="Years of historical lookback"),
    compute_scores: bool = Query(True, description="Compute edge scores after collection"),
):
    """Manually trigger a collection run. Only lawful public data.

    Scans tickers for price anomalies (gaps, volume spikes, large moves)
    using only Yahoo Finance v8 chart (public OHLCV data).

    Historical signals are detected retrospectively from price patterns.
    No real-time market data — this is a research engine.
    """
    try:
        conn = get_connection(settings.DB_PATH)
        create_signal_tables(conn)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)

    results: dict = {"success": True, "collected": {}}

    try:
        ticker_list = (
            [t.strip().upper() for t in tickers.split(",") if t.strip()]
            if tickers
            else None
        )
        ticker_display = ticker_list or "universe (all tickers)"

        LOG.info("Starting signal collection for %s (%dy lookback)", ticker_display, years)
        scan_results = scan_universe(conn, ticker_list, years=years)
        results["collected"]["signals_per_ticker"] = scan_results
        results["collected"]["total_signals"] = sum(scan_results.values())

        if compute_scores:
            count = compute_edge_scores(conn)
            results["collected"]["edge_scores"] = count
            agg_count = compute_aggregate_edge_scores(conn)
            results["collected"]["aggregate_scores"] = agg_count
            LOG.info("Computed %d per-ticker + %d aggregate edge scores", count, agg_count)

        results["time"] = datetime.now(timezone.utc).isoformat()
        return results

    except Exception as exc:
        LOG.exception("Signal collection error")
        return JSONResponse({"error": str(exc)}, status_code=500)
    finally:
        conn.close()
