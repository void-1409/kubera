---
name: market-analysis
description: >-
  Use this skill whenever the user asks to analyze a stock ticker (new candidate,
  watchlist stock, or existing holding), evaluate technicals/fundamentals/SEC
  filings/news/sentiment, or generate actionable BUY/HOLD/SELL signals and price
  targets using the keyless TradingAgents v0.5.0 data engine.
---

# Market Analysis Skill (Top-to-Bottom Stock Research & Signals)

This skill runs a deterministic, zero-API-cost data pipeline via `TradingAgents v0.5.0` in `.venv` and guides you (Antigravity) through an institutional 5-stage analysis and Bull-vs-Bear debate.

## Anti-Hallucination & Grounding Rules

1. **Deterministic Source of Truth**: Treat **Section 2 (Multi-Horizon Returns & 52-Week Structure)**, **Section 3 (Deterministic Ground-Truth Snapshot)**, **Section 6 (Scaled Ratios)**, and **Section 7 (SEC EDGAR / Yahoo Statements)** of the generated dossier as the sole numeric source of truth.
2. **Never Conflate Metrics**:
   - Keep **Trailing P/E** distinct from **Forward P/E**.
   - Keep **YTD Return** distinct from **6-Month** and **1-Year** returns.
   - Cite **Debt-to-Equity** accurately using the normalized ratio (`0.17x`) vs percentage (`17.1%`) shown in Section 6.
3. **Respect Missing/Unavailable Feeds**: If a feed returns `<unavailable>` or `NO_DATA_AVAILABLE`, explicitly report it as unavailable—never estimate or invent figures.

---

## Step-by-Step Workflow

### Step 1: Collect Verified Market Data via `.venv`

Run [collect_market_data.py](./scripts/collect_market_data.py) using the workspace virtual environment:

```powershell
E:\Python\kubera\.venv\Scripts\python.exe E:\Python\kubera\.agents\skills\market-analysis\scripts\collect_market_data.py <TICKER>
```

Optional flags:
- `--date YYYY-MM-DD` — Run a point-in-time historical analysis (look-ahead guards automatically withhold live-only profiles/odds).
- `--statement-freq annual` — Pull annual SEC EDGAR / Yahoo statements instead of `quarterly` (or run both when evaluating multi-year compounding).
- `--polymarket-topic "<keyword>"` — Search Polymarket for a specific macro/sector catalyst (e.g., `"tariffs"`, `"AI semiconductors"`, `"FDA"`).

Then **read the saved Markdown dossier** printed by the script (`E:\Python\kubera\outputs\market_data_<TICKER>_<DATE>.md`) using `read_file`.

### Step 2: 4-Pillar Specialist Synthesis

Evaluate the collected dossier across all four dimensions:

1. **Technical & Market Structure**:
   - Trend alignment across `close_10_ema`, `close_50_sma`, and `close_200_sma` (golden/death cross, extension above/below moving averages).
   - Momentum & money flow: `rsi` (14), `macd` / `macds` / `macdh` trajectory, `mfi`, and `vwma` + relative volume.
   - Volatility & key levels: `boll_ub` / `boll` / `boll_lb`, `atr` (14), 52-week range position, and recent daily close action.
2. **Fundamentals & SEC XBRL Filings**:
   - Revenue trajectory, gross/operating/net margins, diluted EPS trend, operating cash flow vs. CapEx (free cash flow conversion).
   - Balance sheet durability: cash vs. total debt, current liquidity, debt-to-equity, and valuation multiples (`Trailing P/E`, `Forward P/E`, `PEG`, `P/S`, `EV/EBITDA`) relative to growth and Wall Street consensus targets.
   - Insider transactions: notable open-market buys vs. routine/ cluster sales.
3. **Institutional News, Macro & Implied Event Odds**:
   - Company-specific catalysts, earnings surprises, guidance shifts, regulatory/competitive headlines.
   - Global macro news, Polymarket crowd-implied probabilities, and FRED macro series (when configured).
4. **Retail Social Sentiment**:
   - StockTwits cashtag bull/bear ratio and message velocity vs. `r/wallstreetbets`, `r/stocks`, and `r/investing` narrative tone (contrarian crowding vs. early momentum).

### Step 3: Adversarial Bull vs. Bear Debate

Before choosing a rating, explicitly steelman **both** sides using concrete numbers from the dossier:
- **Bull Case**: Top 3–4 data-backed arguments for upside, re-rating, or momentum continuation.
- **Bear Case**: Top 3–4 data-backed risks (valuation compression, margin/cash-flow deterioration, technical breakdown, macro/event headwinds).
- **Judge Verdict**: Weigh which case has stronger risk-reward asymmetry at today's price.

*(Tip: When the user asks for an extra-deep institutional dive or multi-stock comparison, you can invoke parallel `research` subagents as dedicated Bull and Bear researchers reading the saved dossier!)*

### Step 4: Portfolio-Aware Signal & Risk Sizing

Check **Section 1 (Portfolio Context)** of the dossier:
- **If not currently held**: Issue `STRONG BUY`, `BUY`, `WATCH / HOLD OFF`, or `AVOID / SHORT`, with an ideal **Entry Zone**, **Invalidation / Stop Level** (anchored to structure and $1.5\text{–}2.5 \times \text{ATR}$), and **3–6M / 12M Target Range**. If the user wants exact share sizing against their book, run the `risk-assessment` skill script.
- **If already held in `config/portfolio.json`**: Factor in current portfolio weight and unrealized P&L to issue `BUY MORE`, `HOLD`, `TRIM POSITION`, or `SELL`.

---

## Required Output Report Structure

Present a clean, high-signal report containing:

1. **Executive Signal Banner**:
   - **Action / Signal**: `STRONG BUY` | `BUY` | `HOLD` | `TRIM POSITION` | `SELL` | `AVOID`
   - **Conviction**: `X / 10`
   - **Risk Level**: `Low` | `Moderate` | `High` | `Very High` (cite `ATR %` and `1Y Annualized Volatility`)
   - **Trade Levels**: Current Price | Ideal Entry Zone | Stop / Invalidation | 6–12M Target Range | Risk/Reward Ratio
2. **Ground-Truth Key Metrics Table** (Price, Multi-Horizon Returns, RSI, MACD, SMA50/200, ATR, Trailing & Forward P/E, Revenue Growth, FCF/Cash/Debt, Analyst Target).
3. **4-Pillar Breakdown** (Technicals, Fundamentals & SEC Filings, News/Macro/Polymarket, Social & Insider Sentiment).
4. **Bull vs. Bear Debate & Verdict**.
5. **Action Plan & Catalysts / Invalidation Triggers to Watch**.
