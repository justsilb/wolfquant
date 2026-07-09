"""WolfQuant Market Signal Intelligence — public signal detection and edge analysis.

This package collects public signals (earnings, SEC filings, insider trades, analyst
actions, news, social sentiment) and measures their price impact on volatile tech stocks.
It identifies repeatable edges through statistical analysis.

Modules:
    schema — Signal events, price reactions, and edge score tables
    collectors — Public signal scrapers (Yahoo, SEC EDGAR, news, analyst actions)
    price_reaction — Historical price impact measurement engine
    edge_scoring — Statistical edge scoring (Sharpe, win rate, effect size)
"""

__version__ = "0.1.0"
