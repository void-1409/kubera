#!/usr/bin/env python3
"""Deterministic single-ticker market data collector powered by TradingAgents v0.5.0.

Collects verified OHLCV + technical indicators, multi-horizon returns, company
fundamentals, point-in-time SEC EDGAR / Yahoo financial statements, insider
transactions, Yahoo Finance news, StockTwits + Reddit retail sentiment,
Polymarket event odds, and optional FRED macro indicators.

Zero paid API keys required.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf
from dotenv import load_dotenv

from tradingagents.agents.utils.agent_utils import (
    build_instrument_context,
    get_balance_sheet,
    get_cashflow,
    get_fundamentals,
    get_global_news,
    get_income_statement,
    get_indicators,
    get_insider_transactions,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
    get_verified_market_snapshot,
    resolve_instrument_identity,
)
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.reddit import fetch_reddit_posts
from tradingagents.dataflows.stockstats_utils import load_ohlcv, yf_retry
from tradingagents.dataflows.stocktwits import fetch_stocktwits_messages
from tradingagents.dataflows.symbol_utils import normalize_symbol
from tradingagents.dataflows.utils import get_current_date, safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORKSPACE_ROOT = Path(__file__).resolve().parents[4]


def configure_tradingagents() -> dict[str, Any]:
    """Load workspace .env and configure keyless TradingAgents v0.5.0 vendors."""
    load_dotenv(WORKSPACE_ROOT / ".env")

    cache_dir = Path(os.getenv("TRADINGAGENTS_CACHE_DIR", str(WORKSPACE_ROOT / "data" / "cache")))
    results_dir = Path(
        os.getenv("TRADINGAGENTS_RESULTS_DIR", str(WORKSPACE_ROOT / "outputs" / "tradingagents_logs"))
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    cfg = DEFAULT_CONFIG.copy()
    cfg["data_cache_dir"] = str(cache_dir)
    cfg["results_dir"] = str(results_dir)
    cfg["data_vendors"] = {
        "core_stock_apis": "yfinance",
        "technical_indicators": "yfinance",
        "fundamental_data": "sec_edgar,yfinance",
        "news_data": "yfinance",
        "macro_data": "fred",
        "prediction_markets": "polymarket",
    }
    set_config(cfg)
    return cfg


def _safe_call(label: str, fn, *args, **kwargs) -> str:
    """Run a dataflow call and return an explicit error banner instead of crashing."""
    try:
        result = fn(*args, **kwargs)
        return str(result).strip() if result is not None else f"<{label}: empty response>"
    except Exception as exc:  # noqa: BLE001
        return f"<{label} unavailable: {type(exc).__name__}: {exc}>"


def _fmt_pct(val: float | None) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    return f"{val:+.2f}%"


def _fmt_num(val: float | int | None, decimals: int = 2, prefix: str = "") -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "N/A"
    return f"{prefix}{val:,.{decimals}f}"


def _compute_return_structure(ticker: str, curr_date: str) -> tuple[str, float | None]:
    """Compute multi-horizon returns, 52-week structure, and volume profile from cached OHLCV."""
    try:
        df = load_ohlcv(ticker, curr_date, fill_gaps=False)
    except Exception as exc:  # noqa: BLE001
        return f"<Return structure unavailable: {exc}>", None

    if df is None or df.empty:
        return "<No OHLCV data available to compute returns>", None

    df = df.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date", "Close"]).sort_values("Date")
    df = df[df["Date"] <= pd.to_datetime(curr_date)]
    if df.empty:
        return "<No OHLCV rows on or before analysis date>", None

    latest_row = df.iloc[-1]
    latest_close = float(latest_row["Close"])
    latest_date = latest_row["Date"]

    def horizon_return(trading_days: int) -> float | None:
        if len(df) <= trading_days:
            return None
        base = float(df["Close"].iloc[-(trading_days + 1)])
        return ((latest_close - base) / base * 100.0) if base > 0 else None

    # YTD return from last trading session of prior calendar year (or first bar of current year)
    year_start = pd.Timestamp(year=latest_date.year, month=1, day=1)
    prior_year = df[df["Date"] < year_start]
    curr_year = df[df["Date"] >= year_start]
    if not prior_year.empty:
        ytd_base = float(prior_year["Close"].iloc[-1])
        ytd_ret = ((latest_close - ytd_base) / ytd_base * 100.0) if ytd_base > 0 else None
    elif len(curr_year) > 1:
        ytd_base = float(curr_year["Close"].iloc[0])
        ytd_ret = ((latest_close - ytd_base) / ytd_base * 100.0) if ytd_base > 0 else None
    else:
        ytd_ret = None

    # Trailing 252-trading-day (52-week) window
    trailing_1y = df.tail(252)
    high_52w = float(trailing_1y["High"].max()) if "High" in trailing_1y else float(trailing_1y["Close"].max())
    low_52w = float(trailing_1y["Low"].min()) if "Low" in trailing_1y else float(trailing_1y["Close"].min())
    range_pos = ((latest_close - low_52w) / (high_52w - low_52w) * 100.0) if high_52w > low_52w else None

    daily_rets = trailing_1y["Close"].pct_change().dropna()
    daily_vol = float(daily_rets.std() * 100.0) if len(daily_rets) > 5 else None
    ann_vol = float(daily_rets.std() * (252 ** 0.5) * 100.0) if len(daily_rets) > 5 else None

    running_max = trailing_1y["Close"].cummax()
    drawdowns = (trailing_1y["Close"] - running_max) / running_max * 100.0
    max_dd_1y = float(drawdowns.min()) if not drawdowns.empty else None

    latest_vol = float(latest_row.get("Volume", 0) or 0)
    avg_vol_20d = float(df["Volume"].tail(20).mean()) if "Volume" in df and len(df) >= 5 else 0.0
    rel_vol = (latest_vol / avg_vol_20d) if avg_vol_20d > 0 else None

    lines = [
        "| Metric | Value |",
        "|---|---:|",
        f"| Latest Close ({latest_date:%Y-%m-%d}) | {_fmt_num(latest_close, 2, '$')} |",
        f"| 1-Week Return (5 trading days) | {_fmt_pct(horizon_return(5))} |",
        f"| 1-Month Return (21 trading days) | {_fmt_pct(horizon_return(21))} |",
        f"| 3-Month Return (63 trading days) | {_fmt_pct(horizon_return(63))} |",
        f"| 6-Month Return (126 trading days) | {_fmt_pct(horizon_return(126))} |",
        f"| Year-to-Date (YTD) Return | {_fmt_pct(ytd_ret)} |",
        f"| 1-Year Return (252 trading days) | {_fmt_pct(horizon_return(252))} |",
        f"| 52-Week Low (intraday) | {_fmt_num(low_52w, 2, '$')} |",
        f"| 52-Week High (intraday) | {_fmt_num(high_52w, 2, '$')} |",
        f"| Position in 52-Week Range | {f'{range_pos:.1f}%' if range_pos is not None else 'N/A'} |",
        f"| Daily Return Volatility (1Y) | {f'{daily_vol:.2f}%' if daily_vol is not None else 'N/A'} |",
        f"| Annualized Volatility (1Y) | {f'{ann_vol:.2f}%' if ann_vol is not None else 'N/A'} |",
        f"| 1-Year Max Drawdown | {f'{max_dd_1y:.2f}%' if max_dd_1y is not None else 'N/A'} |",
        f"| Latest Volume | {_fmt_num(latest_vol, 0)} |",
        f"| 20-Day Avg Volume | {_fmt_num(avg_vol_20d, 0)} |",
        f"| Relative Volume (Latest / 20D Avg) | {f'{rel_vol:.2f}x' if rel_vol is not None else 'N/A'} |",
    ]
    return "\n".join(lines), latest_close


def _collect_extended_valuation_and_consensus(ticker: str, curr_date: str, latest_close: float | None) -> str:
    """Supplement yfinance fundamentals with Wall Street consensus & cleanly scaled ratios."""
    if curr_date < get_current_date():
        return (
            "_Live Wall Street consensus & extended Yahoo profile withheld because "
            f"analysis date ({curr_date}) is earlier than today ({get_current_date()})._"
        )

    canonical = normalize_symbol(ticker)
    try:
        info = yf_retry(lambda: yf.Ticker(canonical).info) or {}
    except Exception as exc:  # noqa: BLE001
        return f"<Extended valuation/consensus unavailable: {exc}>"

    if not info:
        return "<No extended profile returned by Yahoo Finance>"

    # Explicitly normalize percentages vs ratios to prevent 100x confusion
    def _dec_to_pct(val: Any) -> str:
        if isinstance(val, (int, float)):
            return f"{val * 100.0:.2f}%"
        return "N/A"

    de_raw = info.get("debtToEquity")
    if isinstance(de_raw, (int, float)):
        # Yahoo reports debtToEquity in percentage points (e.g. 17.08 = 17.08% = 0.17x)
        de_display = f"{de_raw / 100.0:.2f}x ({de_raw:.1f}%)"
    else:
        de_display = "N/A"

    target_mean = info.get("targetMeanPrice")
    upside_str = "N/A"
    if isinstance(target_mean, (int, float)) and latest_close and latest_close > 0:
        upside_str = f"{((target_mean - latest_close) / latest_close) * 100.0:+.2f}%"

    rows = [
        ("Wall Street Recommendation", str(info.get("recommendationKey") or "N/A").upper()),
        ("Number of Analyst Opinions", str(info.get("numberOfAnalystOpinions") or "N/A")),
        ("Analyst Target Mean", _fmt_num(target_mean, 2, "$") if isinstance(target_mean, (int, float)) else "N/A"),
        ("Analyst Target Low / High", f"{_fmt_num(info.get('targetLowPrice'), 2, '$')} / {_fmt_num(info.get('targetHighPrice'), 2, '$')}"),
        ("Implied Upside to Mean Target", upside_str),
        ("Revenue Growth (YoY)", _dec_to_pct(info.get("revenueGrowth"))),
        ("Earnings Growth (YoY)", _dec_to_pct(info.get("earningsGrowth"))),
        ("Gross Margin", _dec_to_pct(info.get("grossMargins"))),
        ("Operating Margin", _dec_to_pct(info.get("operatingMargins"))),
        ("Net Profit Margin", _dec_to_pct(info.get("profitMargins"))),
        ("Return on Equity (ROE)", _dec_to_pct(info.get("returnOnEquity"))),
        ("Price / Sales (TTM)", _fmt_num(info.get("priceToSalesTrailing12Months"), 2)),
        ("EV / EBITDA", _fmt_num(info.get("enterpriseToEbitda"), 2)),
        ("Total Cash", _fmt_num(info.get("totalCash"), 0, "$") if isinstance(info.get("totalCash"), (int, float)) else "N/A"),
        ("Total Debt", _fmt_num(info.get("totalDebt"), 0, "$") if isinstance(info.get("totalDebt"), (int, float)) else "N/A"),
        ("Debt-to-Equity (Ratio & %)", de_display),
        ("Short % of Float", _dec_to_pct(info.get("shortPercentOfFloat"))),
    ]

    lines = ["| Field | Value |", "|---|---:|"]
    for label, val in rows:
        lines.append(f"| {label} | {val} |")
    return "\n".join(lines)


def _check_portfolio_context(ticker: str, portfolio_path: Path, latest_close: float | None) -> str:
    """Check whether the user currently holds or watches this ticker in config/portfolio.json."""
    if not portfolio_path.exists():
        return f"Portfolio file not found at `{portfolio_path}`."

    try:
        data = json.loads(portfolio_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return f"Could not parse `{portfolio_path}`: {exc}"

    wanted = {ticker.strip().upper(), normalize_symbol(ticker).upper()}
    stocks = data.get("portfolio", {}).get("stocks", [])
    watchlist = [str(s).strip().upper() for s in data.get("watchlist", {}).get("stocks", [])]

    total_book_equity = 0.0
    matched_holding = None
    for s in stocks:
        sym = str(s.get("symbol", "")).strip().upper()
        shares = float(s.get("shares", 0) or 0)
        ref_price = latest_close if (sym in wanted and latest_close) else float(s.get("current_price", s.get("avg_cost", 0)) or 0)
        total_book_equity += shares * ref_price
        if sym in wanted:
            matched_holding = s

    if matched_holding:
        shares = float(matched_holding.get("shares", 0) or 0)
        avg_cost = float(matched_holding.get("avg_cost", 0) or 0)
        price = latest_close if latest_close else float(matched_holding.get("current_price", avg_cost) or 0)
        cost_basis = shares * avg_cost
        market_val = shares * price
        pl_usd = market_val - cost_basis
        pl_pct = ((price - avg_cost) / avg_cost * 100.0) if avg_cost > 0 else 0.0
        weight_pct = (market_val / total_book_equity * 100.0) if total_book_equity > 0 else 0.0
        return (
            f"- **Status**: CURRENT PORTFOLIO HOLDING (`{matched_holding.get('symbol')}`)\n"
            f"- **Shares Held**: `{shares:g}`\n"
            f"- **Average Cost Basis**: `${avg_cost:,.2f}` (Total Cost: `${cost_basis:,.2f}`)\n"
            f"- **Live Market Value**: `${market_val:,.2f}` at `${price:,.2f}`\n"
            f"- **Unrealized P&L**: `${pl_usd:+,.2f}` (`{pl_pct:+.2f}%`)\n"
            f"- **Approx. Portfolio Weight**: `{weight_pct:.2f}%` (across {len(stocks)} holdings)"
        )

    if wanted.intersection(watchlist):
        return f"- **Status**: WATCHLIST CANDIDATE (not currently held across the {len(stocks)} active portfolio positions)."

    return f"- **Status**: NEW CANDIDATE (neither held in `portfolio` nor listed in `watchlist` in `{portfolio_path.name}`)."


def build_dossier(args: argparse.Namespace) -> tuple[str, Path]:
    configure_tradingagents()

    ticker = args.ticker.strip().upper()
    curr_date = args.date or get_current_date()
    news_start = (datetime.strptime(curr_date, "%Y-%m-%d") - timedelta(days=args.news_days)).strftime("%Y-%m-%d")

    identity = resolve_instrument_identity(ticker)
    instrument_context = build_instrument_context(ticker, identity=identity, curr_date=curr_date)

    return_table, latest_close = _compute_return_structure(ticker, curr_date)
    portfolio_block = _check_portfolio_context(ticker, Path(args.portfolio_file), latest_close)

    verified_snapshot = _safe_call(
        "Verified market snapshot",
        get_verified_market_snapshot.func,
        ticker,
        curr_date,
        args.indicator_window,
    )
    volume_indicators = _safe_call(
        "Volume & money-flow indicators",
        get_indicators.func,
        ticker,
        "vwma,mfi",
        curr_date,
        15,
    )
    fundamentals_overview = _safe_call(
        "Fundamentals overview",
        get_fundamentals.func,
        ticker,
        curr_date,
    )
    extended_valuation = _collect_extended_valuation_and_consensus(ticker, curr_date, latest_close)

    income_stmt = _safe_call("Income statement", get_income_statement.func, ticker, args.statement_freq, curr_date)
    balance_sheet = _safe_call("Balance sheet", get_balance_sheet.func, ticker, args.statement_freq, curr_date)
    cashflow_stmt = _safe_call("Cash flow statement", get_cashflow.func, ticker, args.statement_freq, curr_date)
    insider_tx = _safe_call("Insider transactions", get_insider_transactions.func, ticker, curr_date)

    company_news = _safe_call("Company news", get_news.func, ticker, news_start, curr_date)
    global_news = _safe_call("Global macro news", get_global_news.func, curr_date, args.news_days, 8)
    stocktwits_feed = _safe_call(
        "StockTwits stream",
        fetch_stocktwits_messages,
        ticker,
        30,
        10.0,
        news_start,
        curr_date,
    )
    reddit_feed = _safe_call(
        "Reddit search",
        fetch_reddit_posts,
        ticker,
        start_date=news_start,
        end_date=curr_date,
    )

    company_topic = args.polymarket_topic or identity.get("company_name") or ticker
    polymarket_company = _safe_call(
        "Polymarket company/topic",
        get_prediction_markets.func,
        company_topic,
        5,
        curr_date,
    )
    polymarket_macro = _safe_call(
        "Polymarket Fed/macro",
        get_prediction_markets.func,
        "Fed interest rates recession",
        5,
        curr_date,
    )

    if os.getenv("FRED_API_KEY", "").strip():
        macro_blocks = []
        for series in [s.strip() for s in args.macro.split(",") if s.strip()]:
            macro_blocks.append(_safe_call(f"FRED {series}", get_macro_indicators.func, series, curr_date, 365))
        macro_section = "\n\n".join(macro_blocks)
    else:
        macro_section = (
            "_Skipped live FRED API queries because `FRED_API_KEY` is not set in `.env` "
            "(optional free key at https://fred.stlouisfed.org/docs/api/api_key.html). "
            "Macro context is still covered via Global Market News and Polymarket odds above._"
        )

    sections = [
        f"# Market Analysis Data Dossier: {ticker}",
        f"- **Analysis Date**: `{curr_date}`\n- **News & Social Window**: `{news_start}` to `{curr_date}`\n- **Instrument Context**: {instrument_context}",
        "## 1. Portfolio Context (`config/portfolio.json`)\n\n" + portfolio_block,
        "## 2. Multi-Horizon Returns, Volatility & 52-Week Structure\n\n" + return_table,
        "## 3. Deterministic Ground-Truth Snapshot (`TradingAgents` Validator)\n\n" + verified_snapshot,
        "## 4. Volume & Money-Flow Indicators (`vwma`, `mfi`)\n\n" + volume_indicators,
        "## 5. Fundamental Overview (`yfinance`)\n\n```text\n" + fundamentals_overview + "\n```",
        "## 6. Wall Street Consensus & Scaled Ratios\n\n" + extended_valuation,
        f"## 7. Financial Statements (`{args.statement_freq}` — SEC EDGAR XBRL primary, Yahoo fallback)\n\n"
        f"### 7.1 Income Statement\n```csv\n{income_stmt}\n```\n\n"
        f"### 7.2 Balance Sheet\n```csv\n{balance_sheet}\n```\n\n"
        f"### 7.3 Cash Flow Statement\n```csv\n{cashflow_stmt}\n```",
        "## 8. Insider Transactions\n\n```csv\n" + insider_tx + "\n```",
        "## 9. Institutional News (`yfinance`)\n\n### 9.1 Company News\n" + company_news + "\n\n### 9.2 Global / Macro News\n" + global_news,
        "## 10. Retail Social Sentiment (Keyless StockTwits + Reddit RSS)\n\n"
        f"### 10.1 StockTwits Cashtag Stream\n```text\n{stocktwits_feed}\n```\n\n"
        f"### 10.2 Reddit Finance Communities (`r/wallstreetbets`, `r/stocks`, `r/investing`)\n```text\n{reddit_feed}\n```",
        "## 11. Prediction Markets (`Polymarket` Implied Event Probabilities)\n\n"
        f"### 11.1 Topic: `{company_topic}`\n{polymarket_company}\n\n"
        f"### 11.2 Macro Backdrop\n{polymarket_macro}",
        "## 12. Macroeconomic Series (`FRED`)\n\n" + macro_section,
    ]

    markdown = "\n\n---\n\n".join(sections) + "\n"

    if args.output:
        out_path = Path(args.output)
    else:
        safe_sym = safe_ticker_component(normalize_symbol(ticker))
        out_path = WORKSPACE_ROOT / "outputs" / f"market_data_{safe_sym}_{curr_date}.md"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8")
    return markdown, out_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collect verified keyless market, fundamental, SEC, news, social, and event data for a ticker."
    )
    parser.add_argument("ticker", help="Ticker symbol (e.g. NVDA, AMD, TSM, BTC-USD, XAUUSD)")
    parser.add_argument("--date", default=None, help="Analysis date in YYYY-MM-DD format (defaults to today)")
    parser.add_argument("--indicator-window", type=int, default=30, help="Trailing rows in verified snapshot (default: 30)")
    parser.add_argument("--news-days", type=int, default=7, help="Lookback days for news & social feeds (default: 7)")
    parser.add_argument(
        "--statement-freq",
        choices=("quarterly", "annual"),
        default="quarterly",
        help="Financial statement frequency (default: quarterly)",
    )
    parser.add_argument("--polymarket-topic", default=None, help="Custom Polymarket topic search query")
    parser.add_argument(
        "--macro",
        default="fed_funds_rate,10y_treasury,yield_curve,cpi,vix",
        help="Comma-separated FRED macro aliases when FRED_API_KEY is configured",
    )
    parser.add_argument(
        "--portfolio-file",
        default=str(WORKSPACE_ROOT / "config" / "portfolio.json"),
        help="Path to portfolio.json for holding context",
    )
    parser.add_argument("--output", default=None, help="Custom output Markdown file path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    markdown, out_path = build_dossier(args)
    print(f"Saved complete market data dossier ({len(markdown):,} chars) to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
