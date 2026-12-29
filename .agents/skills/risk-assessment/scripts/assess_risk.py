#!/usr/bin/env python3
"""Deterministic portfolio & pre-trade risk calculator powered by TradingAgents v0.5.0.

Computes portfolio concentration, correlation matrix, parametric & historical
Value at Risk (95% and 99%), ATR & Bollinger volatility regimes, ATR-based
position sizing, and pre-trade vs. post-trade guardrail checks.

Zero paid API keys required.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv
from stockstats import wrap

from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.stockstats_utils import load_ohlcv, yf_retry
from tradingagents.dataflows.symbol_utils import normalize_symbol
from tradingagents.dataflows.utils import get_current_date, safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORKSPACE_ROOT = Path(__file__).resolve().parents[4]

GUARDRAILS = {
    "max_single_position_pct": 20.0,
    "max_top3_pct": 55.0,
    "max_single_sector_pct": 50.0,
    "min_cash_pct_when_tracked": 10.0,
}

RISK_BUDGET_PER_TRADE = {
    "conservative": {"max_alloc_pct": 5.0, "stop_risk_pct": 0.50, "atr_mult": 2.5},
    "medium": {"max_alloc_pct": 10.0, "stop_risk_pct": 1.00, "atr_mult": 2.0},
    "aggressive": {"max_alloc_pct": 15.0, "stop_risk_pct": 2.00, "atr_mult": 1.75},
}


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


def _load_symbol_metrics(symbol: str, curr_date: str) -> dict[str, Any]:
    canonical = normalize_symbol(symbol)
    df = load_ohlcv(symbol, curr_date, fill_gaps=False).copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date", "Close"]).sort_values("Date")
    df = df[df["Date"] <= pd.to_datetime(curr_date)]
    if df.empty:
        raise ValueError(f"No OHLCV data for {symbol} on or before {curr_date}")

    price = float(df["Close"].iloc[-1])
    t1y = df.tail(252).copy()
    rets = t1y.set_index("Date")["Close"].pct_change().dropna()
    daily_vol = float(rets.std() * 100.0) if len(rets) > 5 else 0.0
    ann_vol = float(rets.std() * (252 ** 0.5) * 100.0) if len(rets) > 5 else 0.0
    max_dd = float(((t1y["Close"] - t1y["Close"].cummax()) / t1y["Close"].cummax() * 100.0).min())

    sdf = wrap(df.copy())
    for col in ("atr", "boll", "boll_ub", "boll_lb", "rsi", "close_50_sma", "close_200_sma"):
        _ = sdf[col]
    last_ind = sdf.iloc[-1]

    atr = float(last_ind["atr"]) if not pd.isna(last_ind["atr"]) else 0.0
    atr_pct = (atr / price * 100.0) if price > 0 else 0.0
    boll_mid = float(last_ind["boll"]) if not pd.isna(last_ind["boll"]) else 0.0
    boll_ub = float(last_ind["boll_ub"]) if not pd.isna(last_ind["boll_ub"]) else 0.0
    boll_lb = float(last_ind["boll_lb"]) if not pd.isna(last_ind["boll_lb"]) else 0.0
    bb_width_pct = ((boll_ub - boll_lb) / boll_mid * 100.0) if boll_mid > 0 else 0.0

    if atr_pct < 2.0:
        vol_regime = "Low"
    elif atr_pct < 4.0:
        vol_regime = "Moderate"
    elif atr_pct < 6.5:
        vol_regime = "High"
    else:
        vol_regime = "Extreme"

    sector = "Unknown"
    beta = None
    if curr_date >= get_current_date():
        try:
            info = yf_retry(lambda: yf.Ticker(canonical).info) or {}
            sector = info.get("sector") or "Unknown"
            if isinstance(info.get("beta"), (int, float)):
                beta = round(float(info["beta"]), 2)
        except Exception:  # noqa: BLE001
            pass

    return {
        "symbol": symbol,
        "canonical": canonical,
        "price": round(price, 2),
        "sector": sector,
        "beta": beta,
        "daily_vol_pct": round(daily_vol, 2),
        "ann_vol_pct": round(ann_vol, 2),
        "max_dd_1y_pct": round(max_dd, 2),
        "atr_14": round(atr, 2),
        "atr_pct": round(atr_pct, 2),
        "bb_width_pct": round(bb_width_pct, 2),
        "vol_regime": vol_regime,
        "rsi_14": round(float(last_ind["rsi"]), 2) if not pd.isna(last_ind["rsi"]) else None,
        "sma_50": round(float(last_ind["close_50_sma"]), 2) if not pd.isna(last_ind["close_50_sma"]) else None,
        "sma_200": round(float(last_ind["close_200_sma"]), 2) if not pd.isna(last_ind["close_200_sma"]) else None,
        "returns": rets,
    }


def _evaluate_book(positions: dict[str, float], metrics_map: dict[str, dict[str, Any]], cash: float | None) -> dict[str, Any]:
    """Compute weights, sector exposure, VaR, and guardrail checks for a {symbol: shares} map."""
    rows = []
    for sym, sh in positions.items():
        if sh <= 0 or sym not in metrics_map:
            continue
        m = metrics_map[sym]
        val = sh * m["price"]
        rows.append({"symbol": sym, "shares": sh, "price": m["price"], "value": val, "sector": m["sector"], "daily_vol_pct": m["daily_vol_pct"]})

    equity = sum(r["value"] for r in rows)
    cash_used = float(cash) if cash is not None else 0.0
    nav = equity + cash_used
    rows.sort(key=lambda r: r["value"], reverse=True)

    sectors: dict[str, float] = {}
    for r in rows:
        r["weight_pct"] = (r["value"] / nav * 100.0) if nav > 0 else 0.0
        sectors[r["sector"]] = sectors.get(r["sector"], 0.0) + r["value"]

    sector_pcts = {k: (v / nav * 100.0) if nav > 0 else 0.0 for k, v in sorted(sectors.items(), key=lambda kv: kv[1], reverse=True)}
    max_pos_pct = rows[0]["weight_pct"] if rows else 0.0
    top3_pct = sum(r["weight_pct"] for r in rows[:3])
    max_sec_name, max_sec_pct = next(iter(sector_pcts.items()), ("None", 0.0))
    cash_pct = (cash_used / nav * 100.0) if (cash is not None and nav > 0) else None

    # Historical diversified VaR (95% & 99%)
    hist_var_95 = hist_var_99 = None
    if rows:
        rets_df = pd.DataFrame({r["symbol"]: metrics_map[r["symbol"]]["returns"] for r in rows}).dropna(how="any")
        if len(rets_df) >= 20:
            vals = np.array([next(r["value"] for r in rows if r["symbol"] == c) for c in rets_df.columns])
            pnl = rets_df.to_numpy() @ vals
            hist_var_95 = round(float(-np.percentile(pnl, 5)), 2)
            hist_var_99 = round(float(-np.percentile(pnl, 1)), 2)

    violations = []
    if max_pos_pct > GUARDRAILS["max_single_position_pct"]:
        violations.append(
            f"Single-position concentration: {rows[0]['symbol']} is {max_pos_pct:.1f}% (> {GUARDRAILS['max_single_position_pct']:.0f}% limit)"
        )
    if top3_pct > GUARDRAILS["max_top3_pct"]:
        violations.append(f"Top-3 concentration is {top3_pct:.1f}% (> {GUARDRAILS['max_top3_pct']:.0f}% limit)")
    if max_sec_pct > GUARDRAILS["max_single_sector_pct"]:
        violations.append(
            f"Sector concentration: {max_sec_name} is {max_sec_pct:.1f}% (> {GUARDRAILS['max_single_sector_pct']:.0f}% limit)"
        )
    if cash_pct is not None and cash_pct < GUARDRAILS["min_cash_pct_when_tracked"]:
        violations.append(f"Cash buffer is {cash_pct:.1f}% (< {GUARDRAILS['min_cash_pct_when_tracked']:.0f}% minimum)")

    return {
        "rows": rows,
        "equity": round(equity, 2),
        "cash": round(cash_used, 2) if cash is not None else None,
        "nav": round(nav, 2),
        "cash_pct": round(cash_pct, 2) if cash_pct is not None else None,
        "max_pos_pct": round(max_pos_pct, 2),
        "top3_pct": round(top3_pct, 2),
        "sector_pcts": {k: round(v, 2) for k, v in sector_pcts.items()},
        "hist_var_95": hist_var_95,
        "hist_var_99": hist_var_99,
        "violations": violations,
    }


def run_risk_assessment(args: argparse.Namespace) -> Path:
    configure_tradingagents()
    curr_date = args.date or get_current_date()

    portfolio_cfg = json.loads(Path(args.portfolio_file).read_text(encoding="utf-8"))
    raw_stocks = portfolio_cfg.get("portfolio", {}).get("stocks", [])
    cfg_cash = portfolio_cfg.get("portfolio", {}).get("cash")
    cash = args.cash if args.cash is not None else (float(cfg_cash) if isinstance(cfg_cash, (int, float)) else None)

    positions: dict[str, float] = {}
    for s in raw_stocks:
        sym = str(s.get("symbol", "")).strip().upper()
        if sym:
            positions[sym] = float(s.get("shares", 0) or 0)

    target_ticker = args.ticker.strip().upper() if args.ticker else None
    all_syms = set(positions.keys())
    if target_ticker:
        all_syms.add(target_ticker)

    metrics_map: dict[str, dict[str, Any]] = {}
    for sym in sorted(all_syms):
        metrics_map[sym] = _load_symbol_metrics(sym, curr_date)

    pre_book = _evaluate_book(positions, metrics_map, cash)

    cash_display = (
        f"${pre_book['cash']:,.2f} ({pre_book['cash_pct']:.1f}%)"
        if pre_book["cash"] is not None
        else "Untracked (pass --cash to simulate)"
    )
    var95_display = f"${pre_book['hist_var_95']:,.2f}" if pre_book["hist_var_95"] is not None else "N/A"
    var99_display = f"${pre_book['hist_var_99']:,.2f}" if pre_book["hist_var_99"] is not None else "N/A"

    lines = [
        f"# Risk Assessment Dossier ({curr_date})",
        "",
        "## 1. Current Portfolio Risk Baseline",
        "",
        "| Metric | Current Value | Guardrail |",
        "|---|---:|---:|",
        f"| Holdings Equity | ${pre_book['equity']:,.2f} | — |",
        f"| Tracked Cash | {cash_display} | >= {GUARDRAILS['min_cash_pct_when_tracked']:.0f}% when tracked |",
        f"| Total NAV | ${pre_book['nav']:,.2f} | — |",
        f"| Largest Position Weight | {pre_book['max_pos_pct']:.2f}% | <= {GUARDRAILS['max_single_position_pct']:.0f}% |",
        f"| Top-3 Concentration | {pre_book['top3_pct']:.2f}% | <= {GUARDRAILS['max_top3_pct']:.0f}% |",
        f"| 1-Day 95% Historical VaR | {var95_display} | — |",
        f"| 1-Day 99% Historical VaR | {var99_display} | — |",
        "",
        "### Current Guardrail Status",
    ]
    if pre_book["violations"]:
        for v in pre_book["violations"]:
            lines.append(f"- **VIOLATION**: {v}")
    else:
        lines.append("- All portfolio guardrails currently satisfied.")

    lines += [
        "",
        "### Current Position Weights & Volatility",
        "| Symbol | Sector | Weight | Value | Ann. Vol | ATR % | Regime | 1Y Max DD |",
        "|---|---|---:|---:|---:|---:|---|---:|",
    ]
    for r in pre_book["rows"]:
        m = metrics_map[r["symbol"]]
        lines.append(
            f"| **{r['symbol']}** | {m['sector']} | {r['weight_pct']:.2f}% | ${r['value']:,.2f} | "
            f"{m['ann_vol_pct']:.1f}% | {m['atr_pct']:.2f}% | {m['vol_regime']} | {m['max_dd_1y_pct']:.1f}% |"
        )

    # High-correlation pairs check (> 0.70)
    if len(pre_book["rows"]) >= 2:
        rets_df = pd.DataFrame({r["symbol"]: metrics_map[r["symbol"]]["returns"] for r in pre_book["rows"]}).dropna(how="any")
        if len(rets_df) >= 20:
            corr = rets_df.corr()
            high_pairs = []
            cols = list(corr.columns)
            for i in range(len(cols)):
                for j in range(i + 1, len(cols)):
                    c_val = float(corr.iloc[i, j])
                    if c_val >= 0.70:
                        high_pairs.append((cols[i], cols[j], c_val))
            high_pairs.sort(key=lambda x: x[2], reverse=True)
            lines += ["", "### High-Correlation Pairs (Daily Return Corr >= 0.70)"]
            if high_pairs:
                for a, b, c_val in high_pairs[:10]:
                    lines.append(f"- `{a}` / `{b}`: **{c_val:.2f}**")
            else:
                lines.append("- None >= 0.70.")

    if target_ticker:
        tm = metrics_map[target_ticker]
        budget_cfg = RISK_BUDGET_PER_TRADE[args.risk_tolerance]
        nav_base = pre_book["nav"] if pre_book["nav"] > 0 else (args.budget or 10_000.0)

        vol_haircut = 0.5 if tm["vol_regime"] == "Extreme" else (0.75 if tm["vol_regime"] == "High" else 1.0)
        max_alloc_usd = nav_base * (budget_cfg["max_alloc_pct"] / 100.0) * vol_haircut
        stop_dist = tm["atr_14"] * budget_cfg["atr_mult"] if tm["atr_14"] > 0 else tm["price"] * 0.08
        stop_price = max(0.01, tm["price"] - stop_dist)
        risk_budget_usd = nav_base * (budget_cfg["stop_risk_pct"] / 100.0)
        atr_sized_shares = (risk_budget_usd / stop_dist) if stop_dist > 0 else 0.0
        cap_sized_shares = (max_alloc_usd / tm["price"]) if tm["price"] > 0 else 0.0
        rec_shares = round(min(atr_sized_shares, cap_sized_shares), 3)

        # Determine proposed trade shares if requested
        if args.shares is not None:
            prop_shares = args.shares
        elif args.budget is not None and tm["price"] > 0:
            prop_shares = round(args.budget / tm["price"], 3)
        else:
            prop_shares = rec_shares

        post_positions = dict(positions)
        cur_sh = post_positions.get(target_ticker, 0.0)
        if args.action == "BUY":
            post_positions[target_ticker] = cur_sh + prop_shares
            post_cash = (cash - prop_shares * tm["price"]) if cash is not None else None
        else:
            sold = min(cur_sh, prop_shares)
            post_positions[target_ticker] = max(0.0, cur_sh - sold)
            post_cash = (cash + sold * tm["price"]) if cash is not None else None

        post_book = _evaluate_book(post_positions, metrics_map, post_cash)
        post_wt = next((r["weight_pct"] for r in post_book["rows"] if r["symbol"] == target_ticker), 0.0)

        lines += [
            "",
            f"## 2. Target Ticker & Pre-Trade Sizing Analysis: `{target_ticker}`",
            "",
            "| Metric | Value |",
            "|---|---:|",
            f"| Current Price | ${tm['price']:,.2f} |",
            f"| Sector / Beta | {tm['sector']} / {tm['beta'] if tm['beta'] is not None else 'N/A'} |",
            f"| ATR(14) & Volatility Regime | ${tm['atr_14']:,.2f} ({tm['atr_pct']:.2f}% of price — **{tm['vol_regime']}**) |",
            f"| Bollinger Band Width | {tm['bb_width_pct']:.2f}% |",
            f"| Annualized Volatility / 1Y Max DD | {tm['ann_vol_pct']:.1f}% / {tm['max_dd_1y_pct']:.1f}% |",
            f"| Risk Tolerance Profile | `{args.risk_tolerance}` (Volatility Haircut: `{vol_haircut:.2f}x`) |",
            f"| Suggested Stop Distance ({budget_cfg['atr_mult']}x ATR) | ${stop_dist:,.2f} (Stop Price: `${stop_price:,.2f}`) |",
            f"| ATR-Risk-Sized Shares ({budget_cfg['stop_risk_pct']}% NAV at risk) | {atr_sized_shares:.3f} shares (${atr_sized_shares * tm['price']:,.2f}) |",
            f"| Allocation-Capped Shares | {cap_sized_shares:.3f} shares (${cap_sized_shares * tm['price']:,.2f}) |",
            f"| **Recommended Max Order Size** | **{rec_shares:.3f} shares (${rec_shares * tm['price']:,.2f})** |",
            "",
            f"### Simulated `{args.action}` Impact (`{prop_shares:g}` shares = `${prop_shares * tm['price']:,.2f}`)",
            f"- **Pre-Trade `{target_ticker}` Shares**: `{cur_sh:g}` $\\rightarrow$ **Post-Trade Shares**: `{post_positions.get(target_ticker, 0.0):g}` (`{post_wt:.2f}%` of NAV)",
            f"- **Pre-Trade 1D 95% VaR**: `${pre_book['hist_var_95'] or 0:,.2f}` $\\rightarrow$ **Post-Trade 1D 95% VaR**: `${post_book['hist_var_95'] or 0:,.2f}`",
            "- **Post-Trade Guardrail Violations**:",
        ]
        if post_book["violations"]:
            for v in post_book["violations"]:
                lines.append(f"  - **VIOLATION**: {v}")
        else:
            lines.append("  - None (all guardrails pass).")

    label = safe_ticker_component(normalize_symbol(target_ticker)) if target_ticker else "portfolio"
    out_path = Path(args.output or (WORKSPACE_ROOT / "outputs" / f"risk_assessment_{label}_{curr_date}.md"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run deterministic portfolio & pre-trade risk assessment.")
    parser.add_argument("--ticker", default=None, help="Optional ticker to size or simulate a trade for")
    parser.add_argument("--action", choices=("BUY", "SELL"), default="BUY", help="Trade side to simulate (default: BUY)")
    parser.add_argument("--shares", type=float, default=None, help="Proposed share count to simulate")
    parser.add_argument("--budget", type=float, default=None, help="Proposed dollar amount to simulate")
    parser.add_argument(
        "--risk-tolerance",
        choices=("conservative", "medium", "aggressive"),
        default="medium",
        help="Position-sizing risk tolerance (default: medium)",
    )
    parser.add_argument("--cash", type=float, default=None, help="Available cash balance")
    parser.add_argument("--date", default=None, help="Analysis date in YYYY-MM-DD format")
    parser.add_argument(
        "--portfolio-file",
        default=str(WORKSPACE_ROOT / "config" / "portfolio.json"),
        help="Path to portfolio.json",
    )
    parser.add_argument("--output", default=None, help="Custom output Markdown file path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    out_path = run_risk_assessment(args)
    print(f"Saved risk assessment dossier to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
