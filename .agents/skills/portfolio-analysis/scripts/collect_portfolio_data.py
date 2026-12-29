#!/usr/bin/env python3
"""Deterministic portfolio & watchlist data collector for Kubera + TradingAgents v0.5.0.

Reads holdings (and optionally watchlist tickers) from config/portfolio.json,
fetches live OHLCV, technicals, accurately scaled fundamentals, recent Yahoo
Finance headlines, and StockTwits retail sentiment for every stock, and computes
exact position P&L, portfolio weights, sector exposure, Herfindahl concentration,
and correlation-aware historical + parametric 1-day 95% Value at Risk (VaR).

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

import numpy as np
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv
from stockstats import wrap

from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.stockstats_utils import load_ohlcv, yf_retry
from tradingagents.dataflows.stocktwits import fetch_stocktwits_messages
from tradingagents.dataflows.symbol_utils import normalize_symbol
from tradingagents.dataflows.utils import get_current_date
from tradingagents.dataflows.yfinance_news import _extract_article_data
from tradingagents.default_config import DEFAULT_CONFIG

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORKSPACE_ROOT = Path(__file__).resolve().parents[4]


def configure_tradingagents() -> None:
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
    set_config(cfg)


def _fmt_pct(val: float | None) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "N/A"
    return f"{val:+.2f}%"


def _fmt_num(val: float | None, decimals: int = 2, prefix: str = "") -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "N/A"
    return f"{prefix}{val:,.{decimals}f}"


def _analyze_single_symbol(
    symbol: str,
    curr_date: str,
    holding: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], pd.Series | None]:
    """Collect verified technical, fundamental, risk, news, and sentiment metrics for one symbol."""
    canonical = normalize_symbol(symbol)
    record: dict[str, Any] = {
        "symbol": symbol,
        "canonical": canonical,
        "is_holding": holding is not None,
    }

    df = load_ohlcv(symbol, curr_date, fill_gaps=False)
    df = df.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date", "Close"]).sort_values("Date")
    df = df[df["Date"] <= pd.to_datetime(curr_date)]
    if df.empty:
        raise ValueError(f"No OHLCV bars on or before {curr_date} for {symbol}")

    latest = df.iloc[-1]
    latest_close = float(latest["Close"])
    latest_date = latest["Date"]

    def ret_n(days: int) -> float | None:
        if len(df) <= days:
            return None
        base = float(df["Close"].iloc[-(days + 1)])
        return round((latest_close - base) / base * 100.0, 2) if base > 0 else None

    year_start = pd.Timestamp(year=latest_date.year, month=1, day=1)
    prior_yr = df[df["Date"] < year_start]
    curr_yr = df[df["Date"] >= year_start]
    if not prior_yr.empty and float(prior_yr["Close"].iloc[-1]) > 0:
        ytd_ret = round((latest_close - float(prior_yr["Close"].iloc[-1])) / float(prior_yr["Close"].iloc[-1]) * 100.0, 2)
    elif len(curr_yr) > 1 and float(curr_yr["Close"].iloc[0]) > 0:
        ytd_ret = round((latest_close - float(curr_yr["Close"].iloc[0])) / float(curr_yr["Close"].iloc[0]) * 100.0, 2)
    else:
        ytd_ret = None

    trailing_1y = df.tail(252).copy()
    high_52w = float(trailing_1y["High"].max()) if "High" in trailing_1y else float(trailing_1y["Close"].max())
    low_52w = float(trailing_1y["Low"].min()) if "Low" in trailing_1y else float(trailing_1y["Close"].min())
    range_pos = round((latest_close - low_52w) / (high_52w - low_52w) * 100.0, 1) if high_52w > low_52w else None

    ret_series = trailing_1y.set_index("Date")["Close"].pct_change().dropna()
    daily_vol_pct = round(float(ret_series.std() * 100.0), 2) if len(ret_series) > 5 else 0.0
    ann_vol_pct = round(float(ret_series.std() * (252 ** 0.5) * 100.0), 2) if len(ret_series) > 5 else 0.0

    running_max = trailing_1y["Close"].cummax()
    max_dd_pct = round(float(((trailing_1y["Close"] - running_max) / running_max * 100.0).min()), 2)

    # Technical indicators via stockstats
    sdf = wrap(df.copy())
    ind_vals: dict[str, float | None] = {}
    for ind in ("close_20_sma", "close_50_sma", "close_200_sma", "rsi", "macd", "macds", "atr", "boll_ub", "boll_lb"):
        try:
            _ = sdf[ind]
            val = sdf.iloc[-1][ind]
            ind_vals[ind] = None if pd.isna(val) else round(float(val), 2)
        except Exception:  # noqa: BLE001
            ind_vals[ind] = None

    sma50 = ind_vals.get("close_50_sma")
    sma200 = ind_vals.get("close_200_sma")
    if sma50 and sma200:
        if latest_close > sma50 > sma200:
            trend = "Strong Uptrend (>SMA50>SMA200)"
        elif latest_close < sma50 < sma200:
            trend = "Downtrend (<SMA50<SMA200)"
        elif latest_close > sma50:
            trend = "Recovering (>SMA50, <SMA200)"
        else:
            trend = "Pullback (<SMA50, >SMA200)"
    elif sma50:
        trend = "Bullish (>SMA50)" if latest_close > sma50 else "Bearish (<SMA50)"
    else:
        trend = "Insufficient history"

    atr_val = ind_vals.get("atr")
    atr_pct = round(atr_val / latest_close * 100.0, 2) if atr_val and latest_close > 0 else None

    # Fundamentals (live snapshot)
    info: dict[str, Any] = {}
    if curr_date >= get_current_date():
        try:
            info = yf_retry(lambda: yf.Ticker(canonical).info) or {}
        except Exception:  # noqa: BLE001
            info = {}

    def _pct_field(key: str) -> float | None:
        raw = info.get(key)
        return round(float(raw) * 100.0, 2) if isinstance(raw, (int, float)) else None

    de_raw = info.get("debtToEquity")
    de_ratio = round(float(de_raw) / 100.0, 2) if isinstance(de_raw, (int, float)) else None

    target_mean = info.get("targetMeanPrice")
    target_mean = round(float(target_mean), 2) if isinstance(target_mean, (int, float)) else None
    analyst_upside_pct = (
        round((target_mean - latest_close) / latest_close * 100.0, 2)
        if target_mean and latest_close > 0
        else None
    )

    # Recent headlines (top 4 within 14 days)
    headlines: list[str] = []
    try:
        raw_news = yf_retry(lambda: yf.Ticker(canonical).get_news(count=8)) or []
        cutoff = datetime.strptime(curr_date, "%Y-%m-%d") - timedelta(days=14)
        for art in raw_news:
            parsed = _extract_article_data(art)
            pub = parsed.get("pub_date")
            if pub is not None and pub.replace(tzinfo=None) < cutoff:
                continue
            pub_str = pub.strftime("%Y-%m-%d") if pub else "recent"
            headlines.append(f"[{pub_str}] {parsed['title']} ({parsed['publisher']})")
            if len(headlines) >= 4:
                break
    except Exception:  # noqa: BLE001
        pass

    # StockTwits retail summary line (first line has Bullish/Bearish %)
    news_start = (datetime.strptime(curr_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    st_raw = fetch_stocktwits_messages(symbol, limit=25, timeout=8.0, start_date=news_start, end_date=curr_date)
    st_summary = st_raw.splitlines()[0] if st_raw else "<unavailable>"

    record.update(
        {
            "name": info.get("longName") or info.get("shortName") or symbol,
            "sector": info.get("sector") or "Unknown",
            "industry": info.get("industry") or "Unknown",
            "latest_date": latest_date.strftime("%Y-%m-%d"),
            "current_price": round(latest_close, 2),
            "returns": {
                "1w_pct": ret_n(5),
                "1m_pct": ret_n(21),
                "3m_pct": ret_n(63),
                "6m_pct": ret_n(126),
                "ytd_pct": ytd_ret,
                "1y_pct": ret_n(252),
            },
            "range_52w": {
                "low": round(low_52w, 2),
                "high": round(high_52w, 2),
                "position_pct": range_pos,
            },
            "technicals": {
                "trend": trend,
                "rsi_14": ind_vals.get("rsi"),
                "macd": ind_vals.get("macd"),
                "macd_signal": ind_vals.get("macds"),
                "sma_20": ind_vals.get("close_20_sma"),
                "sma_50": sma50,
                "sma_200": sma200,
                "atr_14": atr_val,
                "atr_pct": atr_pct,
                "boll_upper": ind_vals.get("boll_ub"),
                "boll_lower": ind_vals.get("boll_lb"),
            },
            "fundamentals": {
                "market_cap": info.get("marketCap"),
                "trailing_pe": round(float(info["trailingPE"]), 2) if isinstance(info.get("trailingPE"), (int, float)) else None,
                "forward_pe": round(float(info["forwardPE"]), 2) if isinstance(info.get("forwardPE"), (int, float)) else None,
                "peg_ratio": round(float(info["pegRatio"]), 2) if isinstance(info.get("pegRatio"), (int, float)) else None,
                "revenue_growth_pct": _pct_field("revenueGrowth"),
                "profit_margin_pct": _pct_field("profitMargins"),
                "roe_pct": _pct_field("returnOnEquity"),
                "debt_to_equity_ratio": de_ratio,
                "total_cash": info.get("totalCash"),
                "free_cashflow": info.get("freeCashflow"),
                "beta": round(float(info["beta"]), 2) if isinstance(info.get("beta"), (int, float)) else None,
                "analyst_consensus": str(info.get("recommendationKey") or "N/A").upper(),
                "analyst_target": target_mean,
                "analyst_upside_pct": analyst_upside_pct,
                "analyst_count": info.get("numberOfAnalystOpinions"),
            },
            "risk": {
                "daily_vol_pct": daily_vol_pct,
                "annualized_vol_pct": ann_vol_pct,
                "max_drawdown_1y_pct": max_dd_pct,
            },
            "recent_headlines": headlines,
            "stocktwits_summary": st_summary,
        }
    )

    if holding is not None:
        shares = float(holding.get("shares", 0) or 0)
        avg_cost = float(holding.get("avg_cost", 0) or 0)
        cost_basis = round(shares * avg_cost, 2)
        market_value = round(shares * latest_close, 2)
        unrealized_pl = round(market_value - cost_basis, 2)
        unrealized_pl_pct = round((latest_close - avg_cost) / avg_cost * 100.0, 2) if avg_cost > 0 else 0.0
        var_1d_95 = round(market_value * (daily_vol_pct / 100.0) * 1.645, 2)
        record["position"] = {
            "shares": shares,
            "avg_cost": avg_cost,
            "cost_basis": cost_basis,
            "market_value": market_value,
            "unrealized_pl": unrealized_pl,
            "unrealized_pl_pct": unrealized_pl_pct,
            "var_1d_95_usd": var_1d_95,
        }

    return record, ret_series


def collect_portfolio(args: argparse.Namespace) -> tuple[dict[str, Any], Path, Path]:
    configure_tradingagents()

    portfolio_path = Path(args.portfolio_file)
    if not portfolio_path.exists():
        raise FileNotFoundError(f"Portfolio config not found: {portfolio_path}")

    raw_cfg = json.loads(portfolio_path.read_text(encoding="utf-8"))
    curr_date = args.date or get_current_date()

    portfolio_block = raw_cfg.get("portfolio", {})
    raw_holdings = portfolio_block.get("stocks", [])
    cash_balance = args.cash if args.cash is not None else portfolio_block.get("cash")
    cash_val = float(cash_balance) if isinstance(cash_balance, (int, float)) else 0.0

    filter_syms = (
        {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        if args.symbols
        else None
    )

    holdings_records: list[dict[str, Any]] = []
    return_map: dict[str, pd.Series] = {}
    errors: list[str] = []

    for item in raw_holdings:
        sym = str(item.get("symbol", "")).strip().upper()
        if not sym or (filter_syms and sym not in filter_syms):
            continue
        try:
            rec, ret_s = _analyze_single_symbol(sym, curr_date, holding=item)
            holdings_records.append(rec)
            if ret_s is not None and not ret_s.empty:
                return_map[sym] = ret_s
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{sym}: {exc}")

    total_equity = sum(r["position"]["market_value"] for r in holdings_records)
    total_cost = sum(r["position"]["cost_basis"] for r in holdings_records)
    total_nav = total_equity + cash_val
    total_pl = total_equity - total_cost
    total_pl_pct = (total_pl / total_cost * 100.0) if total_cost > 0 else 0.0

    # Assign weights and compute sector exposure + HHI
    sector_values: dict[str, float] = {}
    weights: list[float] = []
    for r in holdings_records:
        mv = r["position"]["market_value"]
        wt = (mv / total_nav * 100.0) if total_nav > 0 else 0.0
        r["position"]["weight_pct"] = round(wt, 2)
        weights.append(mv / total_nav if total_nav > 0 else 0.0)
        sec = r["sector"]
        sector_values[sec] = sector_values.get(sec, 0.0) + mv

    holdings_records.sort(key=lambda r: r["position"]["market_value"], reverse=True)
    top3_pct = sum(r["position"]["weight_pct"] for r in holdings_records[:3])
    hhi = sum(w * w for w in weights)
    effective_n = (1.0 / hhi) if hhi > 0 else 0.0

    undiversified_var_95 = sum(r["position"]["var_1d_95_usd"] for r in holdings_records)
    diversified_var_95 = None
    if return_map and total_equity > 0:
        rets_df = pd.DataFrame(return_map).dropna(how="any")
        if len(rets_df) >= 20:
            dollar_vec = np.array(
                [
                    next(r["position"]["market_value"] for r in holdings_records if r["symbol"] == col)
                    for col in rets_df.columns
                ]
            )
            port_daily_pnl = rets_df.to_numpy() @ dollar_vec
            diversified_var_95 = round(float(-np.percentile(port_daily_pnl, 5)), 2)

    watchlist_records: list[dict[str, Any]] = []
    if args.include_watchlist:
        held_syms = {r["symbol"] for r in holdings_records}
        for w_sym in raw_cfg.get("watchlist", {}).get("stocks", [])[: args.watchlist_limit]:
            sym = str(w_sym).strip().upper()
            if not sym or sym in held_syms or (filter_syms and sym not in filter_syms):
                continue
            try:
                rec, _ = _analyze_single_symbol(sym, curr_date, holding=None)
                watchlist_records.append(rec)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"Watchlist {sym}: {exc}")

    payload = {
        "analysis_date": curr_date,
        "portfolio_summary": {
            "holdings_count": len(holdings_records),
            "total_cost_basis": round(total_cost, 2),
            "total_holdings_value": round(total_equity, 2),
            "cash_balance": round(cash_val, 2) if cash_balance is not None else None,
            "total_portfolio_nav": round(total_nav, 2),
            "unrealized_pl_usd": round(total_pl, 2),
            "unrealized_pl_pct": round(total_pl_pct, 2),
            "top3_concentration_pct": round(top3_pct, 2),
            "hhi_concentration": round(hhi, 4),
            "effective_positions": round(effective_n, 2),
            "undiversified_var_1d_95_usd": round(undiversified_var_95, 2),
            "diversified_historical_var_1d_95_usd": diversified_var_95,
            "sector_weights_pct": {
                k: round(v / total_nav * 100.0, 2)
                for k, v in sorted(sector_values.items(), key=lambda kv: kv[1], reverse=True)
            }
            if total_nav > 0
            else {},
        },
        "holdings": holdings_records,
        "watchlist": watchlist_records,
        "errors": errors,
    }

    md = _render_markdown(payload)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"portfolio_snapshot_{curr_date}.md"
    json_path = out_dir / f"portfolio_snapshot_{curr_date}.json"
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload, md_path, json_path


def _render_markdown(payload: dict[str, Any]) -> str:
    s = payload["portfolio_summary"]
    lines = [
        f"# Kubera Portfolio Ground-Truth Snapshot ({payload['analysis_date']})",
        "",
        "## 1. Portfolio Overview & Risk Rollup",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Active Holdings Analyzed | {s['holdings_count']} |",
        f"| Total Cost Basis | {_fmt_num(s['total_cost_basis'], 2, '$')} |",
        f"| Live Holdings Equity | {_fmt_num(s['total_holdings_value'], 2, '$')} |",
        f"| Cash Balance | {_fmt_num(s['cash_balance'], 2, '$') if s['cash_balance'] is not None else 'Not specified in portfolio.json'} |",
        f"| Total Portfolio NAV | {_fmt_num(s['total_portfolio_nav'], 2, '$')} |",
        f"| Total Unrealized P&L | {_fmt_num(s['unrealized_pl_usd'], 2, '$')} ({_fmt_pct(s['unrealized_pl_pct'])}) |",
        f"| Top-3 Concentration | {s['top3_concentration_pct']:.2f}% |",
        f"| Effective Number of Bets (1/HHI) | {s['effective_positions']:.2f} (HHI: {s['hhi_concentration']:.3f}) |",
        f"| 1-Day 95% VaR (Undiversified Sum) | {_fmt_num(s['undiversified_var_1d_95_usd'], 2, '$')} |",
        f"| 1-Day 95% Historical VaR (Diversified) | {_fmt_num(s['diversified_historical_var_1d_95_usd'], 2, '$')} |",
        "",
        "### Sector Exposure",
        "| Sector | Weight (%) |",
        "|---|---:|",
    ]
    for sec, wt in s["sector_weights_pct"].items():
        lines.append(f"| {sec} | {wt:.2f}% |")

    lines += [
        "",
        "## 2. Holdings Comparison Table (Sorted by Weight)",
        "",
        "| Symbol | Weight | Value | P&L ($) | P&L (%) | 1M | YTD | 1Y | RSI(14) | Trend | P/E (TTM / Fwd) | Rev Gr | Analyst Target (Upside) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]

    for r in payload["holdings"]:
        p = r["position"]
        ret = r["returns"]
        t = r["technicals"]
        f = r["fundamentals"]
        pe_str = f"{f['trailing_pe'] or 'N/A'} / {f['forward_pe'] or 'N/A'}"
        tgt_str = (
            f"${f['analyst_target']:,.2f} ({_fmt_pct(f['analyst_upside_pct'])})"
            if f["analyst_target"]
            else "N/A"
        )
        lines.append(
            f"| **{r['symbol']}** | {p['weight_pct']:.1f}% | ${p['market_value']:,.2f} | "
            f"${p['unrealized_pl']:+,.2f} | {_fmt_pct(p['unrealized_pl_pct'])} | "
            f"{_fmt_pct(ret['1m_pct'])} | {_fmt_pct(ret['ytd_pct'])} | {_fmt_pct(ret['1y_pct'])} | "
            f"{t['rsi_14'] if t['rsi_14'] is not None else 'N/A'} | {t['trend']} | "
            f"{pe_str} | {_fmt_pct(f['revenue_growth_pct'])} | {tgt_str} |"
        )

    lines += ["", "## 3. Per-Holding Detailed Dossiers", ""]
    for r in payload["holdings"]:
        p = r["position"]
        ret = r["returns"]
        rng = r["range_52w"]
        t = r["technicals"]
        f = r["fundamentals"]
        rk = r["risk"]
        lines += [
            f"### {r['symbol']} — {r['name']} ({r['sector']} / {r['industry']})",
            f"- **Position**: `{p['shares']:g}` shares @ `${p['avg_cost']:,.2f}` avg cost | "
            f"Current: `${r['current_price']:,.2f}` | Value: `${p['market_value']:,.2f}` (`{p['weight_pct']:.2f}%` weight) | "
            f"P&L: `${p['unrealized_pl']:+,.2f}` (`{p['unrealized_pl_pct']:+.2f}%`)",
            f"- **Returns & 52W Range**: 1W `{_fmt_pct(ret['1w_pct'])}` | 1M `{_fmt_pct(ret['1m_pct'])}` | "
            f"3M `{_fmt_pct(ret['3m_pct'])}` | 6M `{_fmt_pct(ret['6m_pct'])}` | YTD `{_fmt_pct(ret['ytd_pct'])}` | "
            f"1Y `{_fmt_pct(ret['1y_pct'])}` | 52W `${rng['low']:,.2f}–${rng['high']:,.2f}` (`{rng['position_pct']}%` of range)",
            f"- **Technicals**: Trend `{t['trend']}` | RSI(14) `{t['rsi_14']}` | MACD `{t['macd']}` (Sig `{t['macd_signal']}`) | "
            f"SMA20/50/200 `${t['sma_20']}` / `${t['sma_50']}` / `${t['sma_200']}` | ATR(14) `${t['atr_14']}` (`{t['atr_pct']}%`)",
            f"- **Fundamentals**: Trailing P/E `{f['trailing_pe']}` | Forward P/E `{f['forward_pe']}` | PEG `{f['peg_ratio']}` | "
            f"Rev Growth `{_fmt_pct(f['revenue_growth_pct'])}` | Net Margin `{_fmt_pct(f['profit_margin_pct'])}` | "
            f"ROE `{_fmt_pct(f['roe_pct'])}` | D/E `{f['debt_to_equity_ratio']}x` | "
            f"Cash `{_fmt_num(f['total_cash'], 0, '$')}` | FCF `{_fmt_num(f['free_cashflow'], 0, '$')}`",
            f"- **Analyst & Risk**: Consensus `{f['analyst_consensus']}` (`{f['analyst_count']}` analysts, Target `${f['analyst_target']}`) | "
            f"Beta `{f['beta']}` | Ann. Vol `{rk['annualized_vol_pct']}%` | 1Y Max DD `{rk['max_drawdown_1y_pct']}%` | 1D 95% VaR `${p['var_1d_95_usd']:,.2f}`",
            f"- **StockTwits Sentiment**: `{r['stocktwits_summary']}`",
            "- **Recent Headlines**:",
        ]
        if r["recent_headlines"]:
            for h in r["recent_headlines"]:
                lines.append(f"  - {h}")
        else:
            lines.append("  - _No recent headlines within 14 days_")
        lines.append("")

    if payload["watchlist"]:
        lines += [
            "## 4. Watchlist Screening Snapshot",
            "",
            "| Symbol | Price | 1M | YTD | 1Y | RSI(14) | Trend | Fwd P/E | Rev Gr | Analyst Target (Upside) |",
            "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|",
        ]
        for r in payload["watchlist"]:
            ret = r["returns"]
            t = r["technicals"]
            f = r["fundamentals"]
            tgt_str = (
                f"${f['analyst_target']:,.2f} ({_fmt_pct(f['analyst_upside_pct'])})"
                if f["analyst_target"]
                else "N/A"
            )
            lines.append(
                f"| **{r['symbol']}** | ${r['current_price']:,.2f} | {_fmt_pct(ret['1m_pct'])} | "
                f"{_fmt_pct(ret['ytd_pct'])} | {_fmt_pct(ret['1y_pct'])} | "
                f"{t['rsi_14'] if t['rsi_14'] is not None else 'N/A'} | {t['trend']} | "
                f"{f['forward_pe'] or 'N/A'} | {_fmt_pct(f['revenue_growth_pct'])} | {tgt_str} |"
            )
        lines.append("")

    if payload["errors"]:
        lines += ["## Errors / Warnings", ""]
        for err in payload["errors"]:
            lines.append(f"- {err}")

    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect live portfolio & watchlist snapshot from config/portfolio.json.")
    parser.add_argument(
        "--portfolio-file",
        default=str(WORKSPACE_ROOT / "config" / "portfolio.json"),
        help="Path to portfolio.json",
    )
    parser.add_argument("--date", default=None, help="Analysis date in YYYY-MM-DD format (defaults to today)")
    parser.add_argument("--cash", type=float, default=None, help="Optional free cash balance to include in NAV")
    parser.add_argument("--symbols", default=None, help="Optional comma-separated ticker filter")
    parser.add_argument("--include-watchlist", action="store_true", help="Also screen watchlist tickers")
    parser.add_argument("--watchlist-limit", type=int, default=15, help="Max watchlist tickers when --include-watchlist is set")
    parser.add_argument("--output-dir", default=str(WORKSPACE_ROOT / "outputs"), help="Directory for output files")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload, md_path, json_path = collect_portfolio(args)
    s = payload["portfolio_summary"]
    print(
        f"Analyzed {s['holdings_count']} holdings | Live Equity: ${s['total_holdings_value']:,.2f} | "
        f"Unrealized P&L: ${s['unrealized_pl_usd']:+,.2f} ({s['unrealized_pl_pct']:+.2f}%)"
    )
    print(f"Markdown snapshot: {md_path}")
    print(f"JSON snapshot:     {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
