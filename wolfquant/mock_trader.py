"""Mock Trader — real-time paper trading engine for WolfQuant.

Manages a $12K paper account using live market data. Trades are triggered
by signal edge scores and executed at live quoted prices. All trades go
into the same trades/portfolio_snapshots tables as the dashboard expects.

Designed to run like a real system: market-hours aware, FIFO P&L,
position limits, stop-losses, daily P&L summaries.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from datetime import datetime, timezone, date
from pathlib import Path
from typing import Any
from collections import defaultdict, deque

LOG = logging.getLogger("wolfquant.mock_trader")

# ── Constants ──────────────────────────────────────────────────────────
CAPITAL = 12_000.0
MAX_POSITIONS = 5
MAX_POSITION_PCT = 0.25  # Max 25% of capital in any single position
MIN_SHARPE = 15.0           # Minimum Sharpe ratio to consider an edge tradeable (p-value has numerical issues)
MIN_EVENT_COUNT = 10        # Min signal events needed to trust an edge score
MIN_WIN_RATE = 0.85         # Minimum win rate to trust the edge
STOP_LOSS_PCT = 0.08       # 8% stop-loss on any position
TAKE_PROFIT_PCT = 0.15     # 15% take-profit on any position
COMMISSION_PCT = 0.001     # 0.1% commission per trade (realistic for retail)
MAX_CONSECUTIVE_STOPS = 3   # Blacklist ticker after this many stop-losses on same edge
POSITION_MAX_AGE_DAYS = 5   # Auto-rotate positions older than this if flat/negative
ROTATION_SHARPE_MARGIN = 10  # New signal must beat weakest position's Sharpe by this much

# ── Death-spiral prevention ────────────────────────────────────────────
# Tracks consecutive stop-losses on (symbol, edge_key) pairs.
# After MAX_CONSECUTIVE_STOPS, the ticker is blacklisted for all edges that day.
_STOP_LOSS_COUNTER: dict[tuple[str, str], int] = {}
_BLACKLISTED_TICKERS: set[str] = set()


def _edge_key(category: str, subcategory: str, signal_side: str) -> str:
    return f"{category}/{subcategory}/{signal_side}"


def _record_stop_loss(symbol: str, edge_category: str, edge_subcategory: str, edge_side: str) -> None:
    key = (symbol, _edge_key(edge_category, edge_subcategory, edge_side))
    _STOP_LOSS_COUNTER[key] = _STOP_LOSS_COUNTER.get(key, 0) + 1
    if _STOP_LOSS_COUNTER[key] >= MAX_CONSECUTIVE_STOPS:
        _BLACKLISTED_TICKERS.add(symbol)
        LOG.warning("🚫 BLACKLISTED %s after %d consecutive stop-losses on %s",
                     symbol, _STOP_LOSS_COUNTER[key], key[1])


def _is_blacklisted(symbol: str) -> bool:
    return symbol in _BLACKLISTED_TICKERS


def _reset_blacklist() -> None:
    """Reset blacklist at start of each trading day."""
    _STOP_LOSS_COUNTER.clear()
    _BLACKLISTED_TICKERS.clear()

# Edge timeframes we act on: priority order
EDGE_TIMEFRAMES = ["1h", "4h", "1d"]

# Universe of tickers we actively monitor for trading signals
TRADING_TICKERS = [
    "TSLA", "NVDA", "AMD", "PLTR", "ARM", "SMCI", "MSTR", "COIN", "RDDT",
    "SOFI", "HOOD", "META", "NFLX", "APP", "CRWD", "SNOW", "MDB", "SHOP",
    "IONQ", "RIVN", "LCID",
    "AAPL", "MSFT", "GOOGL", "AMZN",
]

# ── Quote fetcher ──────────────────────────────────────────────────────

_YAHOO_LAST_CALL = 0.0
_YAHOO_DELAY = 0.25


def _rate_limit():
    global _YAHOO_LAST_CALL
    elapsed = time.time() - _YAHOO_LAST_CALL
    if elapsed < _YAHOO_DELAY:
        time.sleep(_YAHOO_DELAY - elapsed)
    _YAHOO_LAST_CALL = time.time()


def fetch_live_quote(symbol: str) -> dict[str, Any] | None:
    """Fetch a single live quote from Yahoo Finance v8 chart API.

    Returns {price, change_pct, volume, high, low} or None.
    """
    _rate_limit()
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1m&range=1d&includePrePost=false"
    )
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        result = data.get("chart", {}).get("result", [])
        if not result:
            return None
        meta = result[0].get("meta", {})
        return {
            "price": meta.get("regularMarketPrice", 0),
            "change_pct": meta.get("regularMarketChangePercent", 0),
            "volume": meta.get("regularMarketVolume", 0),
            "high": meta.get("regularMarketDayHigh", 0),
            "low": meta.get("regularMarketDayLow", 0),
        }
    except Exception as exc:
        LOG.debug("Quote fetch failed for %s: %s", symbol, exc)
        return None


def fetch_all_quotes(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch live quotes for all tickers. Returns {symbol: {price, ...}}."""
    quotes: dict[str, dict[str, Any]] = {}
    for sym in tickers:
        q = fetch_live_quote(sym)
        if q:
            quotes[sym] = q
    return quotes


# ── Market hours ───────────────────────────────────────────────────────

def is_market_open() -> bool:
    """Check if US equity markets are currently open (rough check).

    Markets are open Mon-Fri 9:30 AM - 4:00 PM ET.
    This is approximate — doesn't account for holidays.
    """
    now = datetime.now(timezone.utc)
    # ET = UTC - 4 (EDT) or UTC - 5 (EST). Use EDT for simplicity.
    et_hour = now.hour - 4
    et_min = now.minute
    et_day = now.weekday()

    if et_day >= 5:  # Saturday=5, Sunday=6
        return False

    # 9:30 AM to 4:00 PM ET
    market_open = (et_hour > 9) or (et_hour == 9 and et_min >= 30)
    market_close = et_hour < 16
    return market_open and market_close


# ── Core mock trader ───────────────────────────────────────────────────

class MockAccount:
    """Manages the $12K paper trading account.

    All state is persisted to the SQLite database so the dashboard
    (and human) can see what's happening in real-time.
    """

    def __init__(self, db_path: Path, capital: float = CAPITAL):
        self.db_path = db_path
        self.capital = capital
        self.cash = capital
        self.positions: dict[str, dict[str, Any]] = {}
        self._trade_count = 0
        self._load_state()

    def _get_conn(self):
        """Get a fresh DB connection."""
        from wolfquant.database import get_connection
        return get_connection(self.db_path)

    def _load_state(self):
        """Load current positions and cash from the DB."""
        from wolfquant.database import get_connection
        conn = get_connection(self.db_path)
        try:
            # Get latest cash from portfolio snapshots
            latest = conn.execute(
                "SELECT cash, portfolio_value FROM portfolio_snapshots ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
            if latest and latest["cash"] is not None and latest["cash"] > 0:
                self.cash = float(latest["cash"])
            else:
                # Compute cash from deposits + P&L - spent on buys
                total_deposits = conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM deposits"
                ).fetchone()[0] or 0.0
                if total_deposits == 0:
                    # First run — deposit the capital
                    conn.execute(
                        "INSERT INTO deposits (amount, note) VALUES (?, ?)",
                        (self.capital, "Mock trading initial deposit"),
                    )
                    conn.commit()
                    total_deposits = self.capital
                    self.cash = self.capital

                # Cash = deposits - cost of all buys + proceeds from all sells
                total_buys = conn.execute(
                    "SELECT COALESCE(SUM(quantity * COALESCE(price, 0)), 0) FROM trades WHERE side='buy'"
                ).fetchone()[0]
                total_sells = conn.execute(
                    "SELECT COALESCE(SUM(quantity * COALESCE(price, 0)), 0) FROM trades WHERE side='sell'"
                ).fetchone()[0]
                total_fees = conn.execute(
                    "SELECT COALESCE(SUM(fees), 0) FROM trades"
                ).fetchone()[0] or 0.0
                self.cash = float(total_deposits - total_buys + total_sells - total_fees)

            # Load open positions (bought but not fully sold)
            pos_rows = conn.execute("""
                SELECT symbol, SUM(CASE WHEN side='buy' THEN quantity ELSE -quantity END) as shares
                FROM trades
                GROUP BY symbol
                HAVING shares > 0.005
            """).fetchall()
            for row in pos_rows:
                sym = row["symbol"]
                shares = float(row["shares"])
                # Get average cost from buy trades
                buy_rows = conn.execute(
                    "SELECT quantity, price FROM trades WHERE symbol = ? AND side='buy' ORDER BY timestamp",
                    (sym,),
                ).fetchall()
                qty_acc = 0.0
                cost_acc = 0.0
                for br in buy_rows:
                    q = float(br["quantity"])
                    p = float(br["price"])
                    taken = min(q, shares - qty_acc)
                    if taken > 0:
                        cost_acc += taken * p
                        qty_acc += taken
                    if qty_acc >= shares - 0.005:
                        break
                avg_cost = cost_acc / qty_acc if qty_acc > 0 else 0
                self.positions[sym] = {
                    "shares": shares,
                    "avg_cost": avg_cost,
                }
        except Exception as exc:
            LOG.warning("Could not load account state: %s", exc)
        finally:
            conn.close()

    def _get_entry_metadata(self, symbol: str) -> dict[str, Any]:
        """Get the entry Sharpe and date for a position from its buy reason."""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT reason, timestamp FROM trades WHERE symbol=? AND side='buy' "
                "ORDER BY timestamp DESC LIMIT 1",
                (symbol,),
            ).fetchone()
            if row and row["reason"] and "sharpe_" in str(row["reason"]):
                m = re.search(r"sharpe_(\d+\.?\d*)", str(row["reason"]))
                sharpe = float(m.group(1)) if m else 0.0
                return {"entry_sharpe": sharpe, "entry_date": str(row["timestamp"])[:10]}
            return {"entry_sharpe": 0.0, "entry_date": "unknown"}
        finally:
            conn.close()

    def get_portfolio_value(self, quotes: dict[str, dict[str, Any]]) -> float:
        """Compute total portfolio value (cash + positions at market)."""
        equity = 0.0
        for sym, pos in self.positions.items():
            quote = quotes.get(sym, {})
            price = float(quote.get("price", 0))
            if price > 0:
                equity += pos["shares"] * price
            else:
                equity += pos["shares"] * pos["avg_cost"]
        return round(self.cash + equity, 2)

    def get_buying_power(self) -> float:
        """How much cash is available for new positions."""
        return round(self.cash, 2)

    def get_equity(self, quotes: dict[str, dict[str, Any]]) -> float:
        """Total market value of all open positions."""
        equity = 0.0
        for sym, pos in self.positions.items():
            quote = quotes.get(sym, {})
            price = float(quote.get("price", 0))
            if price > 0:
                equity += pos["shares"] * price
            else:
                equity += pos["shares"] * pos["avg_cost"]
        return round(equity, 2)

    def execute_buy(self, symbol: str, quantity: float, price: float,
                    reason: str = "", strategy: str = "signal_edge") -> dict[str, Any] | None:
        """Execute a mock buy order. Returns trade dict or None on failure."""
        notional = round(quantity * price, 2)
        fees = round(notional * COMMISSION_PCT, 2)
        total_cost = notional + fees

        if total_cost > self.cash:
            LOG.info("❌ BUY %s: insufficient cash (need $%.2f, have $%.2f)",
                     symbol, total_cost, self.cash)
            return None

        # Check position limit
        if len(self.positions) >= MAX_POSITIONS and symbol not in self.positions:
            LOG.info("❌ BUY %s: max positions reached (%d)", symbol, MAX_POSITIONS)
            return None

        # Check position size limit
        if total_cost > self.capital * MAX_POSITION_PCT:
            LOG.info("❌ BUY %s: position too large (%.2f > %.2f * %.0f%% = %.2f)",
                     symbol, total_cost, self.capital, MAX_POSITION_PCT*100,
                     self.capital * MAX_POSITION_PCT)
            return None

        trade_id = f"mock-{int(time.time()*1000)}-{symbol}-buy"
        timestamp = datetime.now(timezone.utc).isoformat()
        self._trade_count += 1

        conn = self._get_conn()
        try:
            conn.execute(
                """INSERT INTO trades
                   (trade_id, timestamp, symbol, side, type, quantity, price,
                    notional, fees, reason, strategy, placed_agent)
                   VALUES (?, ?, ?, 'buy', 'market', ?, ?, ?, ?, ?, ?, 'mock_trader')""",
                (trade_id, timestamp, symbol, quantity, price, notional, fees,
                 reason, strategy),
            )
            conn.commit()
        finally:
            conn.close()

        # Update in-memory state
        self.cash -= total_cost
        if symbol in self.positions:
            old_shares = self.positions[symbol]["shares"]
            old_cost = self.positions[symbol]["avg_cost"]
            new_shares = old_shares + quantity
            new_cost = (old_cost * old_shares + price * quantity) / new_shares
            self.positions[symbol] = {"shares": new_shares, "avg_cost": new_cost}
        else:
            self.positions[symbol] = {"shares": quantity, "avg_cost": price}

        LOG.info("✅ BUY  %s %d @ $%.2f = $%.2f (fees: $%.2f) | cash: $%.2f",
                 symbol, quantity, price, notional, fees, self.cash)

        return {
            "trade_id": trade_id,
            "timestamp": timestamp,
            "symbol": symbol,
            "side": "buy",
            "quantity": quantity,
            "price": price,
            "notional": notional,
            "fees": fees,
            "reason": reason,
        }

    def execute_sell(self, symbol: str, quantity: float, price: float,
                     reason: str = "", strategy: str = "signal_edge") -> dict[str, Any] | None:
        """Execute a mock sell order. Returns trade dict or None on failure."""
        if symbol not in self.positions:
            LOG.info("❌ SELL %s: no position to sell", symbol)
            return None

        pos = self.positions[symbol]
        if quantity > pos["shares"]:
            LOG.info("❌ SELL %s: insufficient shares (want %d, have %.4f)",
                     symbol, quantity, pos["shares"])
            return None

        notional = round(quantity * price, 2)
        fees = round(notional * COMMISSION_PCT, 2)
        cost_basis = quantity * pos["avg_cost"]
        pnl_dollar = round(notional - cost_basis - fees, 2)
        pnl_pct = round((price - pos["avg_cost"]) / pos["avg_cost"] * 100, 2)

        trade_id = f"mock-{int(time.time()*1000)}-{symbol}-sell"
        timestamp = datetime.now(timezone.utc).isoformat()

        conn = self._get_conn()
        try:
            conn.execute(
                """INSERT INTO trades
                   (trade_id, timestamp, symbol, side, type, quantity, price,
                    notional, fees, pnl_dollar, pnl_pct, reason, strategy, placed_agent)
                   VALUES (?, ?, ?, 'sell', 'market', ?, ?, ?, ?, ?, ?, ?, ?, 'mock_trader')""",
                (trade_id, timestamp, symbol, quantity, price, notional, fees,
                 pnl_dollar, pnl_pct, reason, strategy),
            )
            conn.commit()
        finally:
            conn.close()

        # Update in-memory state
        self.cash += notional - fees
        remaining = pos["shares"] - quantity
        if remaining < 0.005:
            del self.positions[symbol]
        else:
            self.positions[symbol]["shares"] = remaining

        LOG.info("✅ SELL %s %d @ $%.2f = $%.2f (P&L: $%+.2f, %.2f%%) | cash: $%.2f",
                 symbol, quantity, price, notional, pnl_dollar, pnl_pct, self.cash)

        return {
            "trade_id": trade_id,
            "timestamp": timestamp,
            "symbol": symbol,
            "side": "sell",
            "quantity": quantity,
            "price": price,
            "notional": notional,
            "fees": fees,
            "pnl_dollar": pnl_dollar,
            "pnl_pct": pnl_pct,
            "reason": reason,
        }

    def take_snapshot(self, quotes: dict[str, dict[str, Any]]):
        """Record a portfolio snapshot to the DB."""
        portfolio_value = self.get_portfolio_value(quotes)
        equity = self.get_equity(quotes)
        positions_json = json.dumps([
            {"symbol": sym, "shares": round(p["shares"], 4), "avg_cost": round(p["avg_cost"], 2)}
            for sym, p in self.positions.items()
        ])

        # Get SPY/VXX prices
        spy = quotes.get("SPY", {})
        vxx = quotes.get("VXX", {})

        conn = self._get_conn()
        try:
            conn.execute(
                """INSERT INTO portfolio_snapshots
                   (timestamp, portfolio_value, cash, buying_power, equity_value,
                    spy_price, spy_change_pct, vxx_price, vxx_change_pct,
                    positions_json, phase)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'mock_trading')""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    portfolio_value, self.cash, self.get_buying_power(), equity,
                    spy.get("price"), spy.get("change_pct"),
                    vxx.get("price"), vxx.get("change_pct"),
                    positions_json,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        LOG.info("📸 Snapshot: portfolio=$%.2f cash=$%.2f equity=$%.2f positions=%d",
                 portfolio_value, self.cash, equity, len(self.positions))

    def check_stop_losses(self, quotes: dict[str, dict[str, Any]],
                          entry_edges: dict[str, tuple[str, str, str]] | None = None) -> list[dict[str, Any]]:
        """Check if any positions hit stop-loss or take-profit. Returns executed sells.

        entry_edges: optional map of symbol -> (category, subcategory, signal_side)
                     for the edge that triggered the entry. Used for blacklist tracking.
        """
        sells = []
        for sym, pos in list(self.positions.items()):
            quote = quotes.get(sym, {})
            price = float(quote.get("price", 0))
            if price <= 0:
                continue

            change_pct = (price - pos["avg_cost"]) / pos["avg_cost"]

            # Stop-loss: sell all if down more than STOP_LOSS_PCT from avg cost
            if change_pct <= -STOP_LOSS_PCT:
                result = self.execute_sell(
                    sym, pos["shares"], price,
                    reason=f"stop_loss_{STOP_LOSS_PCT*100:.0f}pct_hit",
                    strategy="risk_management",
                )
                if result:
                    sells.append(result)
                    # Track for death-spiral blacklist
                    if entry_edges and sym in entry_edges:
                        cat, sub, side = entry_edges[sym]
                        _record_stop_loss(sym, cat, sub, side)

            # Take-profit: sell all if up more than TAKE_PROFIT_PCT
            elif change_pct >= TAKE_PROFIT_PCT:
                result = self.execute_sell(
                    sym, pos["shares"], price,
                    reason=f"take_profit_{TAKE_PROFIT_PCT*100:.0f}pct_hit",
                    strategy="risk_management",
                )
                if result:
                    sells.append(result)

        return sells

    @property
    def position_count(self) -> int:
        return len(self.positions)

    def create_daily_summary(self, quotes: dict[str, dict[str, Any]]):
        """End-of-day summary — create a daily_summaries row."""
        portfolio_value = self.get_portfolio_value(quotes)

        conn = self._get_conn()
        try:
            today = date.today().isoformat()

            # Get today's trade count
            trade_count = conn.execute(
                "SELECT COUNT(*) FROM trades WHERE date(timestamp) = ?",
                (today,),
            ).fetchone()[0] or 0

            # P&L from today
            total_pnl = conn.execute("""
                SELECT COALESCE(SUM(pnl_dollar), 0) FROM trades
                WHERE side='sell' AND date(timestamp) = ?
            """, (today,)).fetchone()[0] or 0.0

            # Check for existing summary
            existing = conn.execute(
                "SELECT id FROM daily_summaries WHERE date = ?", (today,)
            ).fetchone()

            if existing:
                conn.execute(
                    """UPDATE daily_summaries SET
                       end_portfolio = ?, total_trades = ?, pnl_dollar = ?,
                       total_fees = (SELECT COALESCE(SUM(fees), 0) FROM trades WHERE date(timestamp) = ?)
                       WHERE date = ?""",
                    (portfolio_value, trade_count, float(total_pnl), today, today),
                )
            else:
                conn.execute(
                    """INSERT INTO daily_summaries
                       (date, start_portfolio, end_portfolio, pnl_dollar, total_trades, pnl_pct)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (today, self.capital, portfolio_value,
                     float(total_pnl), trade_count,
                     round((portfolio_value - self.capital) / self.capital * 100, 4)),
                )
            conn.commit()
        finally:
            conn.close()


# ── Signal edge evaluation ─────────────────────────────────────────────

def get_tradeable_edges(conn, min_events: int = MIN_EVENT_COUNT) -> list[dict[str, Any]]:
    """Get all signal edges that are statistically significant enough to trade.

    Returns sorted list of edge dicts (best sharpe first).
    Each edge: {category, subcategory, signal_side, symbol, sharpe, win_rate,
                mean_return, p_value, event_count, ...}
    """
    edges = conn.execute(
        """SELECT * FROM signal_edge_scores
           WHERE symbol IS NOT NULL
             AND event_count >= ?
             AND sharpe_1h IS NOT NULL
             AND ABS(sharpe_1h) >= ?
             AND (win_rate_1h >= ? OR (signal_side IN ('bearish','neutral','mixed') AND win_rate_1h <= (1 - ?)))
             AND symbol IN ('TSLA','NVDA','AMD','PLTR','ARM','SMCI','MSTR','COIN','RDDT',
                           'SOFI','HOOD','META','NFLX','APP','CRWD','SNOW','MDB','SHOP',
                           'IONQ','RIVN','LCID','AAPL','MSFT','GOOGL','AMZN')
           ORDER BY ABS(sharpe_1h) DESC""",
        (min_events, MIN_SHARPE, MIN_WIN_RATE, MIN_WIN_RATE),
    ).fetchall()

    return [dict(r) for r in edges]


def evaluate_signal_today(conn) -> list[dict[str, Any]]:
    """Check for actionable signals right now.

    Looks at today's signal_events (price anomalies detected) and
    cross-references with qualified edge scores to decide what to trade.
    """
    # Use the most recent signal date (not today), since signals are
    # timestamped with the source market day, not the collection day.
    # During market hours, the latest signals are from the prior session.
    latest_date_row = conn.execute(
        "SELECT MAX(date(timestamp)) FROM signal_events"
    ).fetchone()
    latest_date = latest_date_row[0] if latest_date_row and latest_date_row[0] else date.today().isoformat()
    today_signals = conn.execute(
        """SELECT se.*, pr.return_1h, pr.return_1d, pr.alpha_1h, pr.alpha_1d
           FROM signal_events se
           LEFT JOIN price_reactions pr ON se.id = pr.signal_event_id
           WHERE date(se.timestamp) = ?
           ORDER BY se.confidence DESC""",
        (latest_date,),
    ).fetchall()

    if not today_signals:
        return []

    # Get qualified edges
    edges = get_tradeable_edges(conn)
    edge_map: dict[tuple, dict] = {}
    for e in edges:
        key = (e["category"], e["subcategory"], e["signal_side"], e["symbol"])
        edge_map[key] = e

    actions = []
    for sig in today_signals:
        d = dict(sig)
        key = (d["category"], d["subcategory"], d["signal_side"], d["symbol"])
        edge = edge_map.get(key)
        if edge:
            actions.append({
                "signal": d,
                "edge": edge,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

    return actions


# ── Main trading loop ──────────────────────────────────────────────────

def mock_trading_tick(db_path: Path) -> dict[str, Any]:
    """Run one tick of the mock trading system.

    This is the main entry point called by the trading cron job.
    Returns a dict summary of what happened.
    """
    result: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "market_open": is_market_open(),
    }

    if not is_market_open():
        result["status"] = "market_closed"
        result["message"] = "US markets are closed."
        return result

    # Ensure signal tables exist
    from wolfquant.database import get_connection
    conn = get_connection(db_path)
    from wolfquant.signals.schema import create_signal_tables
    create_signal_tables(conn)
    conn.close()

    # Load account
    account = MockAccount(db_path)

    # Fetch all live quotes
    all_tickers = list(set(TRADING_TICKERS + ["SPY", "VXX"]))
    quotes = fetch_all_quotes(all_tickers)
    result["quote_count"] = len(quotes)

    if not quotes:
        result["status"] = "no_quotes"
        result["message"] = "Failed to fetch live quotes."
        return result

    # Check stop-losses / take-profits first
    # Build entry_edges map from open positions (parse edge info from buy reason)
    entry_edges: dict[str, tuple[str, str, str]] = {}
    conn = get_connection(db_path)
    buy_reasons = conn.execute(
        "SELECT symbol, reason FROM trades WHERE side='buy' AND pnl_dollar IS NULL ORDER BY created_at"
    ).fetchall()
    conn.close()
    for br in buy_reasons:
        reason = br["reason"] or ""
        # Parse: signal_edge_social_sentiment/large_move (bullish)_sharpe_43.3
        if reason.startswith("signal_edge_"):
            parts = reason.replace("signal_edge_", "").split("_sharpe_")
            edge_part = parts[0]  # social_sentiment/large_move (bullish)
            # Extract: category/subcategory (signal_side)
            m = re.match(r"(.+?)/(.+?)\s+\((.+?)\)", edge_part)
            if m:
                entry_edges[br["symbol"]] = (m.group(1), m.group(2), m.group(3))

    stop_sells = account.check_stop_losses(quotes, entry_edges)
    result["stop_losses"] = len(stop_sells)
    result["take_profits"] = len([s for s in stop_sells if "take_profit" in str(s.get("reason", ""))])

    # Re-query for fresh edges
    conn = get_connection(db_path)
    actions = evaluate_signal_today(conn)
    conn.close()

    result["signal_actions"] = len(actions)

    # ── Position Rotation Logic ─────────────────────────────────────
    # When portfolio is full, rotate out the weakest position if a stronger
    # signal arrives. Also auto-close stale positions (older than 5 days, flat/negative).
    rotations = 0
    if account.position_count >= MAX_POSITIONS and actions:
        position_meta = {
            sym: account._get_entry_metadata(sym)
            for sym in account.positions
        }

        for action in actions:
            sig = action["signal"]
            edge = action["edge"]
            sym = sig["symbol"]
            signal_side = sig.get("signal_side", edge.get("signal_side", "neutral"))

            # Skip bearish, blacklisted, or already held
            if signal_side not in ("bullish", "neutral"):
                continue
            if _is_blacklisted(sym):
                continue
            if sym in account.positions:
                continue

            new_sharpe = abs(float(edge.get("sharpe_1h", 0) or 0))
            if new_sharpe == 0:
                continue

            # Rank positions: find weakest by entry Sharpe, and stale by age
            weakest_sym = None
            weakest_sharpe = float("inf")
            stale_candidates = []

            for p_sym, meta in position_meta.items():
                # Track staleness
                if meta["entry_date"] != "unknown":
                    try:
                        entry_date = datetime.strptime(
                            meta["entry_date"], "%Y-%m-%d"
                        ).date()
                        age_days = (date.today() - entry_date).days
                        if age_days >= POSITION_MAX_AGE_DAYS:
                            pos = account.positions[p_sym]
                            quote = quotes.get(p_sym, {})
                            price = float(quote.get("price", 0))
                            if price > 0:
                                pnl_pct = (price - pos["avg_cost"]) / pos["avg_cost"]
                                if pnl_pct < 0.03:  # Less than 3% — not earning
                                    stale_candidates.append(
                                        (p_sym, meta["entry_sharpe"], age_days)
                                    )
                    except ValueError:
                        pass

                # Track weakest by Sharpe
                if meta["entry_sharpe"] < weakest_sharpe:
                    weakest_sharpe = meta["entry_sharpe"]
                    weakest_sym = p_sym

            # Decide rotation target: stale first, then weakest-by-Sharpe if margin met
            rotation_target = None
            if stale_candidates:
                # Pick the stalest position (oldest)
                stale_candidates.sort(key=lambda x: x[2], reverse=True)
                rotation_target = stale_candidates[0][0]
            elif weakest_sym and (new_sharpe - weakest_sharpe) >= ROTATION_SHARPE_MARGIN:
                rotation_target = weakest_sym

            if rotation_target:
                rquote = quotes.get(rotation_target)
                if rquote and rquote.get("price"):
                    rprice = float(rquote["price"])
                    rpos = account.positions[rotation_target]
                    sell_result = account.execute_sell(
                        rotation_target,
                        rpos["shares"],
                        rprice,
                        reason=(
                            f"rotation_out_for_{sym}"
                            f"_old_sharpe_{weakest_sharpe:.1f}"
                        ),
                        strategy="position_rotation",
                    )
                    if sell_result:
                        rotations += 1
                        # Remove from meta so we don't double-rotate
                        position_meta.pop(rotation_target, None)
                        LOG.info(
                            "🔄 ROTATION: Sold %s (Sharpe %.1f) → %s (Sharpe %.1f)",
                            rotation_target,
                            weakest_sharpe,
                            sym,
                            new_sharpe,
                        )

    result["rotations"] = rotations

    # Execute trades for high-confidence signals
    buys = 0
    for action in actions:
        sig = action["signal"]
        edge = action["edge"]
        sym = sig["symbol"]
        signal_side = sig.get("signal_side", edge.get("signal_side", "neutral"))
        quote = quotes.get(sym)
        if not quote or not quote.get("price"):
            continue

        price = float(quote["price"])
        if price <= 0:
            continue

        # DIRECTION GATE: long-only strategy — only trade bullish or neutral signals
        if signal_side not in ("bullish", "neutral"):
            continue

        # BLACKLIST: skip tickers that have been blacklisted after death spirals
        if _is_blacklisted(sym):
            continue

        # Skip if we already have a position in this symbol
        if sym in account.positions:
            continue

        # Determine position size: 25% of capital max, scale by edge strength
        sharpe = float(edge.get("sharpe_1h", 0) or edge.get("sharpe_1d", 0) or 1.0)
        # Scale: sharpe 1-2 = 10%, sharpe 2-5 = 15%, sharpe 5+ = 20%
        if sharpe >= 5.0:
            alloc_pct = 0.20
        elif sharpe >= 2.0:
            alloc_pct = 0.15
        else:
            alloc_pct = 0.10

        position_size = min(
            round(account.capital * alloc_pct / price, 4),
            round(account.cash * 0.9 / price, 4),  # Leave 10% cash buffer
        )

        if position_size < 1:
            continue  # Can't even buy 1 share

        # Execute buy
        edge_name = f"{edge['category']}/{edge['subcategory']} ({edge['signal_side']})"
        trade = account.execute_buy(
            sym, position_size, price,
            reason=f"signal_edge_{edge_name}_sharpe_{sharpe:.1f}",
            strategy=f"signal_edge_{edge['category']}",
        )
        if trade:
            buys += 1
            # Track entry edge for future stop-loss blacklisting
            entry_edges[sym] = (edge["category"], edge["subcategory"], edge["signal_side"])

    result["buys"] = buys

    # Take a portfolio snapshot
    account.take_snapshot(quotes)

    # Create daily summary if end of day or first run
    # (We create it every tick during market hours — the daily summary
    #  upserts so it just updates the latest figures)
    account.create_daily_summary(quotes)

    result["status"] = "ok"
    result["portfolio_value"] = account.get_portfolio_value(quotes)
    result["cash"] = account.cash
    result["positions"] = {sym: round(p["shares"], 4) for sym, p in account.positions.items()}

    return result


# ── CLI entry point ────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    from wolfquant.config import settings

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    result = mock_trading_tick(settings.DB_PATH)
    print(json.dumps(result, indent=2, default=str))
