---
name: portfolio-analysis
description: >-
  Use this skill whenever the user asks to analyze or review their stock
  portfolio, evaluate current holdings in config/portfolio.json, decide what to
  do with existing positions (BUY MORE, HOLD, TRIM POSITION, SELL), or screen
  their watchlist for rotation ideas.
---

# Portfolio Analysis Skill (Holdings Review & Rebalancing Decisions)

This skill evaluates every position in [portfolio.json](../../../config/portfolio.json) using live keyless data from `TradingAgents v0.5.0` (`yfinance`, `stockstats`, and `StockTwits`), computing exact P&L, portfolio weights, sector tilt, concentration (HHI), and diversified 1-day 95% Value at Risk (VaR).

## Grounding Rules

1. **Exact Numbers Only**: Cite exact shares, cost basis, live market value, unrealized P&L, returns (`1W`/`1M`/`3M`/`6M`/`YTD`/`1Y`), technicals, and fundamentals directly from the generated snapshot. Never guess or reuse stale `current_price` fields stored inside `config/portfolio.json`.
2. **Position-Aware Decisions**: Unlike a flat-book stock screen, every holding recommendation must account for **current portfolio weight**, **sector concentration**, **unrealized gain/loss**, and **downside volatility / VaR**.

---

## Step-by-Step Workflow

### Step 1: Generate Live Portfolio Snapshot via `.venv`

Run [collect_portfolio_data.py](./scripts/collect_portfolio_data.py) using the workspace virtual environment:

```powershell
E:\Python\kubera\.venv\Scripts\python.exe E:\Python\kubera\.agents\skills\portfolio-analysis\scripts\collect_portfolio_data.py
```

Optional flags:
- `--include-watchlist` — Also screen watchlist tickers in `config/portfolio.json` for replacement/new-capital candidates.
- `--cash <AMOUNT>` — Include free cash balance if not specified in `config/portfolio.json`.
- `--symbols AMD,NVDA,TSLA` — Analyze a specific subset of holdings.

Then **read the generated Markdown file** (`E:\Python\kubera\outputs\portfolio_snapshot_<DATE>.md`) with `read_file`.

### Step 2: Optional Deep-Dive on Flagged Positions

If 1–3 holdings show critical signals (e.g., outsized portfolio weight `>20%`, steep drawdown, broken `SMA200` support, negative cash flow / high burn, or major news catalysts), optionally run the `market-analysis` skill's `collect_market_data.py` on those specific tickers to inspect quarterly SEC EDGAR statements, Reddit chatter, and Polymarket catalysts before finalizing your call.

### Step 3: Evaluate Portfolio Health & Every Holding

1. **Portfolio-Level Health**:
   - Total equity, unrealized P&L, sector concentration (flag if a single sector exceeds `40–50%`), single-stock concentration (flag any position `>20%`), and diversified vs. undiversified 1-day 95% VaR (correlation benefit).
2. **Per-Holding Action Matrix**:
   Assign one explicit action to every holding:
   - `BUY MORE` — Strong technical + fundamental thesis AND current weight has room to add without breaching concentration limits.
   - `HOLD` — Thesis intact and position appropriately sized, or waiting for a specific confirmation trigger.
   - `TRIM POSITION` — Extended valuation/RSI, oversized portfolio weight, or rising risk where partial profit-taking / de-risking improves portfolio Sharpe.
   - `SELL` — Broken fundamental thesis, severe technical breakdown, or much weaker risk/reward than alternatives.

---

## Required Output Report Structure

1. **Portfolio Executive Summary** (Live Equity, Total Cost, Unrealized P&L `$` & `%`, Effective Bets `1/HHI`, Sector Concentration, Diversified 1D 95% VaR, and Top Portfolio Risks).
2. **Action Summary Table** across all holdings:
   `| Symbol | Weight | P&L (%) | Action | Conviction (1-10) | 6-12M Target | Key Stop / Watch Level | Core Thesis |`
3. **Position-by-Position Breakdown** (grouped by priority: Urgent Actions `SELL` / `TRIM` / `BUY MORE` first, then `HOLD` positions).
4. **Rebalancing & Risk Recommendations** (how to redeploy trimmed capital or reduce correlated tail risk).
