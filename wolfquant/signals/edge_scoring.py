"""Edge scoring engine — statistical analysis of signal effectiveness.

Computes:
- Mean return, standard deviation, Sharpe ratio at each timeframe
- Win rate (fraction of signals where return > 0)
- Statistical significance (t-test against null hypothesis of zero return)
- Effect size (Cohen's d)
- Direction consistency (do signals move in the expected direction?)
- Recency-weighted returns (more weight to last N events)
- Average/median lag time to max movement

This tells you: "Does signal X actually move the stock, and can you trade it?"
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any

LOG = logging.getLogger("wolfquant.signals")


def _sharpe_ratio(mean_return: float, std_return: float,
                  periods_per_year: float = 252 * 26) -> float:
    """Annualized Sharpe ratio from period returns.

    Default periods_per_year = 252 trading days * 26 half-hour periods = ~6552
    For 1h returns: 252 * 6.5 = 1638
    """
    if std_return == 0:
        return 0.0
    return mean_return / std_return * math.sqrt(periods_per_year)


def _welch_t_test(sample: list[float], mu: float = 0.0) -> tuple[float, float]:
    """One-sample Welch's t-test: is sample mean significantly different from mu?

    Returns:
        (t_statistic, p_value)
    """
    n = len(sample)
    if n < 2:
        return 0.0, 1.0

    mean = sum(sample) / n
    variance = sum((x - mean) ** 2 for x in sample) / (n - 1)
    se = math.sqrt(variance / n)

    if se == 0:
        return float("inf") if mean != mu else 0.0, 0.0

    t = (mean - mu) / se

    # Approximate p-value using normal distribution for large n
    # t-distribution for smaller n
    if n > 30:
        # Normal approximation
        p = 2 * (1 - _normal_cdf(abs(t)))
    else:
        # t-distribution with n-1 df
        p = 2 * (1 - _student_t_cdf(abs(t), n - 1))

    return t, p


def _normal_cdf(x: float) -> float:
    """Standard normal CDF using Abramowitz and Stegun approximation."""
    if x < 0:
        return 1 - _normal_cdf(-x)
    k = 1 / (1 + 0.2316419 * x)
    poly = k * (0.319381530 + k * (-0.356563782 + k * (1.781477937 +
                    k * (-1.821255978 + k * 1.330274429))))
    return 1 - 0.3989422804014327 * math.exp(-x * x / 2) * poly


def _student_t_cdf(t: float, df: int) -> float:
    """Student's t CDF using regularized incomplete beta function approx."""
    x = df / (df + t * t)
    # Simple approximation using normal for large df
    if df > 100:
        return _normal_cdf(t)
    # Beta regularized incomplete — use approximation
    a = df / 2.0
    b = 0.5
    return 1 - 0.5 * _betainc(a, b, x)


def _betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta function (continued fraction approximation)."""
    if x < 0 or x > 1:
        return 0
    if x == 0 or x == 1:
        bt = 0.0
    else:
        bt = math.exp(
            math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
            + a * math.log(x) + b * math.log(1 - x)
        )
    if x < (a + 1) / (a + b + 2):
        return bt * _betacf(a, b, x) / a
    else:
        return 1 - bt * _betacf(b, a, 1 - x) / b


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for incomplete beta function."""
    MAX_ITER = 200
    EPS = 3e-12
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < 1e-30:
        d = 1e-30
    d = 1.0 / d
    h = d
    for m in range(1, MAX_ITER + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-30:
            d = 1e-30
        c = 1.0 + aa / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-30:
            d = 1e-30
        c = 1.0 + aa / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < EPS:
            break
    return h


# ── Core scoring function ─────────────────────────────────────────────

def compute_edge_scores(conn, categories: list[str] | None = None,
                         min_events: int = 3) -> int:
    """Aggregate signal events into edge scores.

    Groups signals by category, subcategory, signal_side, and symbol,
    then computes statistical edge metrics from price reactions.

    Args:
        conn: SQLite connection
        categories: Filter to specific categories (e.g., ['earnings', 'analyst_action'])
        min_events: Minimum events needed to compute edge score

    Returns:
        Number of edge scores updated/inserted
    """
    # Build query
    where_clause = "WHERE pr.id IS NOT NULL"
    params = []
    if categories:
        placeholders = ", ".join(["?"] * len(categories))
        where_clause += f" AND se.category IN ({placeholders})"
        params.extend(categories)

    # Fetch all signals with reactions
    rows = conn.execute(
        f"""SELECT se.id, se.symbol, se.category, se.subcategory, se.signal_side,
                   pr.return_15m, pr.return_30m, pr.return_1h, pr.return_4h,
                   pr.return_1d, pr.return_1w
            FROM signal_events se
            JOIN price_reactions pr ON se.id = pr.signal_event_id
            {where_clause}
            ORDER BY se.category, se.subcategory, se.signal_side, se.symbol""",
        params,
    ).fetchall()

    if not rows:
        LOG.info("No signal events with reactions to score")
        return 0

    # Group by (category, subcategory, signal_side, symbol)
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for r in rows:
        key = (r["category"], r["subcategory"], r["signal_side"], r["symbol"])
        if key not in groups:
            groups[key] = []
        groups[key].append({
            "return_15m": r["return_15m"],
            "return_30m": r["return_30m"],
            "return_1h": r["return_1h"],
            "return_4h": r["return_4h"],
            "return_1d": r["return_1d"],
        })

    # Compute scores per group
    updated = 0
    timeframes = ["15m", "1h", "4h", "1d"]

    for (category, subcategory, signal_side, symbol), events in groups.items():
        n = len(events)
        if n < min_events:
            continue

        score = {
            "category": category,
            "subcategory": subcategory or "",
            "signal_side": signal_side,
            "symbol": symbol,
            "symbol_count": len(set(e.get("symbol") for e in events)),
            "event_count": n,
        }

        for tf in timeframes:
            key = f"return_{tf}"
            raw_vals: list[float | None] = [e.get(key) for e in events
                                      if isinstance(e.get(key), (int, float))]
            vals: list[float] = [v for v in raw_vals if v is not None]

            if len(vals) < min_events:
                score[f"mean_return_{tf}"] = None
                score[f"std_return_{tf}"] = None
                score[f"sharpe_{tf}"] = None
                score[f"win_rate_{tf}"] = None
                continue

            mean_r = sum(vals) / len(vals)
            variance = sum((v - mean_r) ** 2 for v in vals) / (len(vals) - 1)
            std_r = math.sqrt(variance) if variance > 0 else 0.0

            # Periods per year: 1m=16380, 15m=6552, 30m=3276, 1h=1638, 4h=410, 1d=252
            periods_map = {"15m": 6552, "30m": 3276, "1h": 1638, "4h": 410, "1d": 252}
            sharpe = _sharpe_ratio(mean_r, std_r, periods_map.get(tf, 252))

            wins = sum(1 for v in vals if v > 0)
            win_rate = wins / len(vals)

            score[f"mean_return_{tf}"] = round(mean_r, 4)
            score[f"std_return_{tf}"] = round(std_r, 4)
            score[f"sharpe_{tf}"] = round(sharpe, 4)
            score[f"win_rate_{tf}"] = round(win_rate, 4)

            # Statistical tests on 1h and 1d
            if tf in ("1h", "1d"):
                t_stat, p_value = _welch_t_test(vals)
                cohens_d = abs(mean_r / std_r) if std_r > 0 else 0.0
                score[f"t_stat_{tf}"] = round(t_stat, 4)
                score[f"p_value_{tf}"] = round(p_value, 6)
                score[f"cohens_d_{tf}"] = round(cohens_d, 4)

        # Direction consistency
        if signal_side in ("bullish", "bearish"):
            expected_positive = 1 if signal_side == "bullish" else 0
            consistent = 0
            total_checked = 0
            for e in events:
                # Use 1d return for consistency check
                ret_1d = e.get("return_1d")
                if ret_1d is not None:
                    is_positive = ret_1d > 0
                    if is_positive == expected_positive:
                        consistent += 1
                    total_checked += 1
            score["direction_consistency"] = round(consistent / total_checked, 4) if total_checked > 0 else None
        else:
            score["direction_consistency"] = None

        # Recency-weighted return (last 20 events, linear decay)
        sorted_events = sorted(events, key=lambda e: e.get("return_1h") or 0.0,
                                reverse=False)
        recent = sorted_events[-20:] if len(sorted_events) > 20 else sorted_events
        if recent:
            weight_sum = 0
            weighted_sum = 0
            for i, e in enumerate(recent):
                w = i + 1  # linear weight
                ret = e.get("return_1h")
                if ret is not None:
                    weighted_sum += w * ret
                    weight_sum += w
            score["recency_weighted_return_1h"] = round(weighted_sum / weight_sum, 4) if weight_sum > 0 else None
        else:
            score["recency_weighted_return_1h"] = None

        # Avg/median lag — use return_1h as the primary signal horizon
        # (For now we use 1h as the "lag" since we don't have exact peak times)
        returns_1h = [e.get("return_1h") for e in events if e.get("return_1h") is not None]
        if returns_1h:
            sorted_ret = sorted(returns_1h)
            median = sorted_ret[len(sorted_ret) // 2]
            score["median_lag_minutes"] = 60  # 1h as default reaction horizon
            # We approximate: max abs return at 1h or 4h
            avg_max = 0
            for e in events:
                tf_returns = [(e.get("return_15m") or 0, 15),
                              (e.get("return_1h") or 0, 60),
                              (e.get("return_4h") or 0, 240),
                              (e.get("return_1d") or 0, 1440)]
                best = max(tf_returns, key=lambda x: abs(x[0]))
                avg_max += best[1]
            score["avg_lag_minutes"] = round(avg_max / len(events)) if events else 60
        else:
            score["avg_lag_minutes"] = None
            score["median_lag_minutes"] = None

        score["last_updated"] = datetime.now(timezone.utc).isoformat()

        # Upsert
        existing = conn.execute(
            """SELECT id FROM signal_edge_scores
               WHERE category = ? AND subcategory = ? AND signal_side = ?
               AND (symbol = ? OR (symbol IS NULL AND ? IS NULL))""",
            (category, subcategory or "", signal_side, symbol, symbol),
        ).fetchone()

        if existing:
            set_clause = ", ".join(f"{k} = ?" for k in score.keys())
            vals = list(score.values()) + [existing["id"]]
            conn.execute(
                f"UPDATE signal_edge_scores SET {set_clause} WHERE id = ?",
                vals,
            )
        else:
            cols = ", ".join(score.keys())
            placeholders = ", ".join(["?"] * len(score))
            conn.execute(
                f"INSERT INTO signal_edge_scores ({cols}) VALUES ({placeholders})",
                list(score.values()),
            )
        conn.commit()
        updated += 1

    LOG.info("Computed/updated %d edge scores across categories", updated)
    return updated


def compute_aggregate_edge_scores(conn, categories: list[str] | None = None,
                                   min_events: int = 5) -> int:
    """Compute aggregate edge scores across all symbols (per category).

    Runs the same analysis but groups by category/subcategory/side only,
    pooling all tickers together for a universe-level edge score.

    Returns:
        Number of aggregate scores computed
    """
    # Fetch per-symbol scores as base
    rows = conn.execute(
        """SELECT category, subcategory, signal_side, symbol,
                  event_count, mean_return_15m, mean_return_1h,
                  mean_return_4h, mean_return_1d, win_rate_1h, win_rate_1d
           FROM signal_edge_scores
           WHERE symbol IS NOT NULL
           AND event_count >= ?""",
        (min_events,),
    ).fetchall()

    if not rows:
        return 0

    # Group by category/subcategory/side
    group_symbols: dict[tuple, set] = {}
    for r in rows:
        key = (r["category"], r["subcategory"], r["signal_side"])
        if key not in group_symbols:
            group_symbols[key] = set()
        group_symbols[key].add(r["symbol"])

    updated = 0
    for (category, subcategory, signal_side), symbols in group_symbols.items():
        # Get all individual events for this category
        symbol_list = list(symbols)
        # Get raw event data across all symbols
        if len(symbol_list) == 0:
            continue

        symbol_placeholders = ", ".join(["?"] * len(symbol_list))
        events = conn.execute(
            f"""SELECT se.symbol, pr.return_15m, pr.return_1h, pr.return_4h, pr.return_1d
                FROM signal_events se
                JOIN price_reactions pr ON se.id = pr.signal_event_id
                WHERE se.category = ? AND (se.subcategory = ? OR (se.subcategory IS NULL AND ? = ''))
                AND se.signal_side = ?
                AND se.symbol IN ({symbol_placeholders})
                AND pr.return_1h IS NOT NULL""",
            (category, subcategory or "", subcategory or "", signal_side, *symbol_list),
        ).fetchall()

        n_events = len(events)
        if n_events < min_events:
            continue

        score = {
            "category": category,
            "subcategory": subcategory or "",
            "signal_side": signal_side,
            "symbol": None,
            "symbol_count": len(symbol_list),
            "event_count": n_events,
        }

        for tf in ["15m", "1h", "4h", "1d"]:
            key = f"return_{tf}"
            vals = [e[key] for e in events if e[key] is not None]

            if len(vals) < min_events:
                score[f"mean_return_{tf}"] = None
                score[f"std_return_{tf}"] = None
                score[f"sharpe_{tf}"] = None
                score[f"win_rate_{tf}"] = None
                continue

            mean_r = sum(vals) / len(vals)
            variance = sum((v - mean_r) ** 2 for v in vals) / (len(vals) - 1)
            std_r = math.sqrt(variance) if variance > 0 else 0.0
            periods_map = {"15m": 6552, "1h": 1638, "4h": 410, "1d": 252}
            sharpe = _sharpe_ratio(mean_r, std_r, periods_map.get(tf, 252))
            wins = sum(1 for v in vals if v > 0)
            win_rate = wins / len(vals) if vals else 0

            score[f"mean_return_{tf}"] = round(mean_r, 4)
            score[f"std_return_{tf}"] = round(std_r, 4)
            score[f"sharpe_{tf}"] = round(sharpe, 4)
            score[f"win_rate_{tf}"] = round(win_rate, 4)

            if tf in ("1h", "1d"):
                t_stat, p_value = _welch_t_test(vals)
                cohens_d = abs(mean_r / std_r) if std_r > 0 else 0.0
                score[f"t_stat_{tf}"] = round(t_stat, 4)
                score[f"p_value_{tf}"] = round(p_value, 6)
                score[f"cohens_d_{tf}"] = round(cohens_d, 4)

        score["direction_consistency"] = None  # Harder to compute at aggregate
        score["recency_weighted_return_1h"] = None
        score["avg_lag_minutes"] = 60
        score["median_lag_minutes"] = 60
        score["last_updated"] = datetime.now(timezone.utc).isoformat()

        # Upsert aggregate (symbol = NULL)
        existing = conn.execute(
            """SELECT id FROM signal_edge_scores
               WHERE category = ? AND subcategory = ? AND signal_side = ?
               AND symbol IS NULL""",
            (category, subcategory or "", signal_side),
        ).fetchone()

        if existing:
            set_clause = ", ".join(f"{k} = ?" for k in score.keys())
            vals = list(score.values()) + [existing["id"]]
            conn.execute(
                f"UPDATE signal_edge_scores SET {set_clause} WHERE id = ?",
                vals,
            )
        else:
            cols = ", ".join(score.keys())
            placeholders = ", ".join(["?"] * len(score))
            conn.execute(
                f"INSERT INTO signal_edge_scores ({cols}) VALUES ({placeholders})",
                list(score.values()),
            )
        conn.commit()
        updated += 1

    LOG.info("Computed %d aggregate edge scores", updated)
    return updated
