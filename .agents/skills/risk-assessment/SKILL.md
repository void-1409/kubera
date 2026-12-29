---
name: risk-assessment
description: >-
  Use this skill when evaluating portfolio risk, correlation, concentration,
  volatility regimes, ATR-based stop-losses, or pre-trade position sizing before
  buying, adding to, or trimming a stock.
---

# Risk Assessment Skill (Position Sizing & 3-Way Risk Debate)

This skill computes deterministic portfolio risk metrics and pre-trade sizing via `TradingAgents v0.5.0` (`yfinance` + `stockstats`) and guides you through `TradingAgents`'s 3-way risk management debate (**Conservative** vs. **Aggressive** vs. **Neutral** $\rightarrow$ **Portfolio Manager Verdict**).

## Step-by-Step Workflow

### Step 1: Run Deterministic Risk & Sizing Calculator via `.venv`

Run [assess_risk.py](./scripts/assess_risk.py) using the workspace virtual environment:

- **Portfolio-wide risk audit** (concentration, VaR, correlation pairs, volatility regimes):
  ```powershell
  E:\Python\kubera\.venv\Scripts\python.exe E:\Python\kubera\.agents\skills\risk-assessment\scripts\assess_risk.py
  ```
- **Pre-trade sizing & guardrail simulation** (for buying, adding, or trimming a stock):
  ```powershell
  E:\Python\kubera\.venv\Scripts\python.exe E:\Python\kubera\.agents\skills\risk-assessment\scripts\assess_risk.py --ticker <TICKER> --action BUY --risk-tolerance medium
  ```
  Optional flags: `--shares <N>`, `--budget <USD>`, `--cash <AVAILABLE_CASH>`, `--risk-tolerance conservative|medium|aggressive`.

Then **read the generated Markdown file** (`E:\Python\kubera\outputs\risk_assessment_<LABEL>_<DATE>.md`) with `read_file`.

### Step 2: Run the 3-Way Risk Debate

Modeled after `refs/TradingAgents/tradingagents/agents/risk_mgmt/` (`conservative_debator.py`, `aggressive_debator.py`, `neutral_debator.py`) and `agents/managers/portfolio_manager.py`:

1. **Conservative Debater**:
   - Focuses on capital preservation, correlation clustering (`>= 0.70` daily return correlation with existing holdings), sector overcrowding (`> 50%`), single-stock weight (`> 20%`), 1-year max drawdown, and `ATR %` tail risk.
2. **Aggressive Debater**:
   - Focuses on upside asymmetry, opportunity cost of under-sizing high-conviction setups, trend strength, and where additional risk budget is justified.
3. **Neutral Debater**:
   - Balances both views quantitatively using the ATR-sized share count, volatility haircut, and marginal change in 1-day 95% historical VaR.
4. **Portfolio Manager Final Verdict**:
   - Issue `APPROVED`, `APPROVED WITH SIZE ADJUSTMENT`, or `REJECTED`, specifying exact **Share Count**, **Dollar Allocation**, **Post-Trade Weight %**, and **ATR Stop / Invalidation Price**.
