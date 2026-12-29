# Kubera — Antigravity Stock & Portfolio Research Suite

Local, zero-subscription stock research and portfolio management workspace powered by **Antigravity** and **[TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) (`v0.5.0`)**.

Instead of paying for external multi-LLM API routers, `kubera` uses `TradingAgents v0.5.0` as a deterministic, keyless Python market-data and verification engine inside `.venv`, while **Antigravity** performs the multi-pillar synthesis, Bull-vs-Bear debate, risk debate, and final trade/portfolio recommendations.

---

## Workspace Structure

```text
kubera/
├── .agents/
│   └── skills/
│       ├── market-analysis/        # Top-to-bottom single-stock research & trade signals
│       │   ├── SKILL.md
│       │   └── scripts/collect_market_data.py
│       ├── portfolio-analysis/     # Full portfolio & watchlist review (BUY MORE/HOLD/TRIM/SELL)
│       │   ├── SKILL.md
│       │   └── scripts/collect_portfolio_data.py
│       └── risk-assessment/        # Concentration, VaR, ATR sizing & 3-way risk debate
│           ├── SKILL.md
│           └── scripts/assess_risk.py
├── config/
│   └── portfolio.json              # Your current holdings (shares, avg_cost) & watchlist
├── data/
│   └── cache/                      # Local 15m OHLCV & 24h SEC EDGAR XBRL caches
├── outputs/                        # Generated ground-truth Markdown & JSON dossiers
├── refs/
│   └── TradingAgents/              # Editable install of TradingAgents v0.5.0
├── .env                            # Local config (no paid keys needed)
├── .env.example                    # Environment template
└── requirements.txt                # Editable install pointer (-e ./refs/TradingAgents)
```

---

## Data Sources & API Keys

### Works 100% Free with Zero API Keys
- **Yahoo Finance + `stockstats`**: Historical OHLCV, multi-horizon returns (`1W` to `1Y` + `YTD`), 52-week structure, deterministic verified indicator snapshot (`RSI`, `MACD`, `SMA 10/50/200`, `Bollinger Bands`, `ATR`, `VWMA`, `MFI`), fundamentals, Wall Street consensus targets, insider transactions, and company/global news.
- **SEC EDGAR (`data.sec.gov`)**: Point-in-time quarterly and annual XBRL Income Statements, Balance Sheets, and Cash Flow Statements for US filers (only needs a `Name email@domain.com` string in `SEC_EDGAR_USER_AGENT`).
- **StockTwits**: Live retail cashtag stream with user-tagged `Bullish` / `Bearish` ratios.
- **Reddit RSS**: Recent ticker discussions across `r/wallstreetbets`, `r/stocks`, and `r/investing`.
- **Polymarket Gamma API**: Crowd-implied probabilities for forward-looking macro and sector events.

### Optional Free API Key
- **FRED (`FRED_API_KEY`)**: Free key from [fred.stlouisfed.org](https://fred.stlouisfed.org/docs/api/api_key.html) to add Federal Reserve time series (`fed_funds_rate`, `10y_treasury`, `yield_curve`, `cpi`, `vix`, `real_gdp`, `unemployment`). Degrades cleanly when left blank.

---

## Setup

1. Ensure `refs/TradingAgents` (`v0.5.0`) is installed in `.venv`:
   ```powershell
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
2. Update `SEC_EDGAR_USER_AGENT` in `.env` with your name and email address (and optionally add `FRED_API_KEY`).
3. Edit `config/portfolio.json` with your actual holdings (`symbol`, `shares`, `avg_cost`, optional `"cash"` under `"portfolio"`) and `watchlist`.

---

## Using Inside Antigravity

Antigravity automatically discovers `.agents/skills/*`:
- **Deep Single-Stock Analysis**: Ask *"Analyze NVDA from top to bottom and give me trade signals"* (activates `market-analysis`).
- **Portfolio Review**: Ask *"Analyze my current portfolio and tell me what to buy more, hold, trim, or sell"* (activates `portfolio-analysis`).
- **Pre-Trade Risk & Position Sizing**: Ask *"Check risk and position size for buying $1,500 of AMD"* (activates `risk-assessment`).

---

## Disclaimer

For educational and informational research purposes only. Not financial advice.
