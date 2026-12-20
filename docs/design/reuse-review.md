# Reuse review: existing open-source projects

Date: 2026-12-19, extended 2026-12-20 · Related decisions: D-065 to D-068, D-116 to D-122

This review checks whether existing projects can save build effort. Each repository was cloned into an isolated scratch folder, and its license, README, layout, dependencies and key files were read. No code from these projects was run.

| Project | License | Language | Last activity | Verdict |
|---|---|---|---|---|
| [Firefly III](https://github.com/firefly-iii/firefly-iii) | AGPL-3.0 | PHP (Laravel) | 2026-12-19 | **Adopt for C8** (D-065) |
| [Ghostfolio](https://github.com/ghostfolio/ghostfolio) | AGPL-3.0 | TypeScript (NestJS, Angular), Postgres, Redis | 2026-12-19 | **Evaluate in C7** (D-066) |
| [Apex1441/CloseNotice](https://github.com/Apex1441/CloseNotice) | README says MIT; **no license file** | Python | 2026-09-18 | Ideas only (D-067) |
| [ntsd/stock-news-alert](https://github.com/ntsd/stock-news-alert) | MIT | TypeScript | 2026-10-05 | Ideas only (D-067) |
| [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) | Apache 2.0 | TypeScript command-line tool | 2026-12-13 | Not a building block (D-068) |

**Overall finding:** no project covers our fast path, meaning real-time alerts that use the owner's holdings and tax, the relationship graph, WhatsApp and phone calls. So C1, C3, C5 and C6 stay custom, using borrowed ideas.

## Firefly III
- **What it is:** a self-hosted personal-finance manager. It has transactions, categories, tags, budgets, multiple currencies, reports, a rule engine (32 kinds of action), a REST API (about 300 endpoints) and Docker images. It has no bank connections of its own; data is fed in.
- **Role in C8:**
  1. `statement-extract-and-prove` extracts transactions from statements.
  2. Our own logic removes duplicates and detects card payments and transfers.
  3. The clean transactions are sent to Firefly through its API.
  4. Firefly provides categories, budgets, rules and reports.
  5. Our app reads the results back for investing decisions and for C9.
- **Safety net:** our own clean copy of every transaction stays in C2. Firefly is the viewing and budgeting layer on top, and can be replaced (D-045).
- **What we depend on:**
  - the software itself, which is free and mainly maintained by one developer
  - running it on our server, which costs memory (checked in C0)
  - a database, as a separate database in our Postgres and included in backups
  - applying updates ourselves
  It costs $0.

## Ghostfolio
- **What it is:** wealth tracking for buy-and-hold investors with several brokers. It has performance views (today to max, including dividends), charts, a static portfolio risk analysis, transaction import and export, a mobile-friendly installable web app, and an experimental MCP server.
- **Possible role in C7:** ready-made portfolio views, fed one way from our ledger (C2 stays the single source of truth).
- **Costs:**
  - one more service, which needs Postgres and Redis (Redis 8 offers AGPL licensing, and Valkey can stand in for it)
  - higher memory use
  - code to keep the two in sync
- Decide when we design C7.

## CloseNotice: ideas only
- An "Insufficient Data" guard in its language-model prompts.
- Combining news about a fund's holdings into one fund-level view, close to our ETF scoring (D-058).
- Patterns for a Finnhub news client in Python.
- Its code is **not copied**, because the repo has no license file. Its holdings scraper is not used; we use SEC N-PORT instead.

## stock-news-alert: ideas only
- A paced, rotating watchlist poller that fits Finnhub's free limit (60 requests a minute).
- A duplicate cache with expiry (TTL).
- An urgency filter.
- Short audio voice-note alerts.
- Its code doesn't fit our stack: it is TypeScript and built around a proprietary AI model (TypeSafe Jev), MongoDB and ElevenLabs.

## TradingAgents: not a building block
- It is now a TypeScript command-line research assistant that needs Tauric's own data API, even when the owner's model key is used. It is not a library we can plug into our backend.
- Its tool list (valuation, correlation, risk, filings, corporate actions) is a useful checklist for the ask-about-any-ticker feature (D-058).
- The owner could use it separately, at a cost outside the $50 budget.

## Quant methods review (2026-12-20)

This second review looked for **methods and libraries**, not whole apps. Each repository was cloned into a scratch folder and its README, licence, source and notebook text were read. No code was run.

| Repository | Licence | What we take | Decisions |
|---|---|---|---|
| [wilsonfreitas/awesome-quant](https://github.com/wilsonfreitas/awesome-quant) | None (a curated list) | Library choices and the backtest validation checklist | D-119, D-120, D-121 |
| [LechGrzelak/Computational-Finance-Course](https://github.com/LechGrzelak/Computational-Finance-Course) | BSD-3 | Jump risk (sizing for gaps), Monte Carlo ideas; reference only | D-116, D-122 |
| [cantaro86/Financial-Models-Numerical-Methods](https://github.com/cantaro86/Financial-Models-Numerical-Methods) | **AGPL-3.0** | Ideas only: robust statistics, Kalman beta, volatility tracking. **No code is copied** | D-117, D-118, D-122 |

Licences of the libraries considered, checked on GitHub on 2026-12-20:

| Library | Licence | Status |
|---|---|---|
| empyrical-reloaded, quantstats | Apache-2.0 | Adopted (D-120) |
| edgartools | MIT | Adopted (D-121) |
| arch | NCSA (permissive) | Plug-in for C4 to test (D-117) |
| scikit-learn, scipy | BSD-3 | Adopted for correlation shrinkage and clustering (D-123) |
| statsmodels, skfolio, Riskfolio-Lib | BSD-3 | Candidates; not needed for D-123/D-124 |
| PyPortfolioOpt, filterpy, talipp | MIT | Candidates; talipp is optional (D-122) |
| vectorbt | Apache 2.0 + Commons Clause | **Excluded**: not open source |
| backtrader | GPL-3.0, inactive since 2024 | Not used |
| Backtesting.py | AGPL-3.0, one stock only | Not used |
