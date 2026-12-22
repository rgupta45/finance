# C4: Market phase, signal weights and backtesting

Status: **Approved** (2026-12-20) · **Amended 2026-12-20 by D-117 (EWMA volatility; GARCH as a plug-in to test), D-118 (abnormal returns with a Kalman beta), D-119 (deflated Sharpe, overfitting probability, minimum track record) and D-120 (empyrical-reloaded and quantstats for metrics and reports; vectorbt excluded)** · Related decisions: D-084, D-085, D-086, D-087, D-088, D-089, D-090

## 1. Purpose
C4 is the slow "learning" part of the system. It runs in the background, nightly or monthly, and answers three questions:
1. **What phase is the market in?** Bull, bear, sideways or high-volatility (crisis).
2. **Which signals actually work, and how much should each count?** This replaces the starting weights in C3 (R8) with weights backed by evidence.
3. **Would a set of rules have worked in the past?** Backtests of the owner's approach, the C5 rules, and the price-target methods.

**What C4 does not do:** it doesn't produce alerts or recommendations, it never changes weights without the owner's approval, and it never trades.

## 2. Requirements
- **Functional**
  - A daily market phase per market (US now; India in phase 2, D-083), with a confidence level and the inputs behind it.
  - Proposed signal weights for each signal type and each phase, with the evidence, sent to the owner for approval.
  - A backtest engine that reproduces our own rules: tax lots, caps, glide path, staged dip-buying, and the stop and target logic.
- **Non-functional**
  - **No look-ahead bias:** every input is read as of its point-in-time date (D-028).
  - Runs on the existing server at night. No paid services. Extra cost **$0**.
  - Every result can be reproduced from stored data and a recorded config version.

## 3. Inputs and outputs
**Inputs**
- **C2:** stored prices, events and signals (point in time).
- **FRED (free):** VIX (VIXCLS), credit spreads, and the yield curve (10-year minus 2-year).
- **Historical data:**
  - SEC EDGAR filings (free, full history)
  - Alpaca historical prices and news
  - GDELT news history (since 2015)
  - The depth of the news archives still needs verifying (R2).

**Outputs**
- `market_regime`: read by C3 (weights per phase), C5 (market-wide vs company-specific dips, theme-cap strength), C6 ("the market just turned bearish" alert), and C7 (shown on the dashboard).
- `signal_weight_proposal`: shown on the C7 dashboard. After approval it becomes the active weights used by C3.
- `backtest_run` with its results: shown on the C7 dashboard.

## 4. Data model (owned by C4, in C2)
| Table | Key fields |
|---|---|
| `market_regime` | market, date, phase (bull/bear/sideways/high_vol), confidence, inputs (JSON), method_version, known_at |
| `signal_event_study` | signal_type, phase, horizon (1/5/20 days), n_events, mean_abnormal_return, hit_rate, out_of_sample flag, period |
| `signal_weight_proposal` | signal_type, phase, current_weight, proposed_weight, evidence ref, status (pending/approved/rejected), decided_by, decided_at |
| `link_strength_proposal` / `link_strength_active` | link_type, phase, current/proposed strength, evidence ref, status, valid_from/valid_to (same pattern as signal weights) |
| `signal_weight_active` | signal_type, phase, weight, valid_from, valid_to (add-only history) |
| `backtest_run` | id, strategy/config version, period, universe, costs model, results (returns, max drawdown, Sharpe, turnover, vs QQQ/S&P 500), created_at |

Weights and phases are **shared** across users (D-079). Per-user backtests, such as "my approach vs the rules", carry a `user_id` and are private (D-080).

## 5. Design
### 5.1 Market phase detection (D-084)
- **Phase 1 uses clear, transparent rules, computed nightly after the close.**
  - **Trend:** the index (S&P 500, QQQ) relative to its 200-day moving average, and that average's slope.
  - **Breadth:** the share of stocks above their own 200-day average.
  - **Fear and stress:** VIX level, credit spreads, and the yield curve.
  - Example rule: *Bull = index above a rising 200-day average, VIX below 20, and broad participation.* The exact thresholds are a setting.
- **A Hidden Markov Model (`hmmlearn`) may be adopted later**, but only if a backtest shows it beats the rules.
- **Phase changes need confirmation over a few days**, which stops the phase from flip-flopping. The number of days is a setting.
- **Every phase change is stored with the inputs that caused it.**
- **The high-volatility phase can start during the day (D-089), on a "turn on fast, turn off slowly" basis.**
  - **Turning on:** if VIX jumps sharply or the index falls more than about 3–4% in a day, the phase switches to high-volatility immediately, without waiting for the nightly run. C5 and C6 tighten their rules at once.
  - **Turning off:** returning to another phase needs several calm days.
  - Thresholds are settings.

### 5.2 Earning signal weights (D-085)
- **Event study:** for each past signal, measure the stock's return over the next 1, 5 and 20 days compared with the market (abnormal return) and the hit rate, separately for each phase.
- **Guardrails**
  - **Minimum evidence:** at least about 30 past events before a weight goes above 0. New signal plug-ins start at 0 (C3).
  - **Walk-forward testing:** weights are tuned on one period and checked on a later period they never saw.
  - **Shrinkage:** weights are pulled towards zero when evidence is thin.
  - **Caps:** a maximum weight per signal, and a maximum change per update.
  - **Updates at most monthly.**
- **Owner approval:** each month the dashboard shows a "proposed weight changes" list with the evidence. The owner approves or rejects each change, and only approved changes go live. Weight history is never overwritten.
- **Severe events bypass the weights (D-088).** A severity 4–5 event always produces an alert and a recommendation review, whatever its learned weight. Examples: scandal, fraud, CEO exit or death, trading halt, or financials that can't be relied on. Weights can fine-tune these events but never silence them.
- **Graph link strengths (D-090).** C4 also measures, by the same event-study method, how related companies actually moved after events (for each link type: customer, supplier, partner, investor, competitor). It proposes monthly strengths for each link type, under the same guardrails and with owner approval. Today's graph and the approved strengths are applied instantly when news arrives (C3 propagation). The graph's own updates belong to C10.
- **Social signals (X, Bluesky, StockTwits) stay at weight 0** until about 6–12 months of our own collected data exists, because no affordable history is available.

### 5.3 Backtest engine (D-086)
- **We build our own lightweight engine** on DuckDB and Parquet (C2) with pandas or polars. It reuses the same C5 rule code that runs live, so backtests and live behaviour can't drift apart.
- **It follows the `backtest-expert` method:**
  - realistic costs and slippage
  - no look-ahead, using point-in-time data only
  - survivorship-bias awareness
  - parameter robustness checks
  - always compared with QQQ and the S&P 500
- **First jobs**
  1. The owner's current approach (buy every dip, no stops) vs the C5 rules, on real holdings (D-054).
  2. Which price-target method works best (D-051).
  3. Whether theme-strength scores make sense (D-048).
  4. The rule-based phase method vs the HMM (5.1).
- **On request:** run from the dashboard, with results stored in `backtest_run`.

### 5.4 Schedule and failures
| Job | When |
|---|---|
| Market phase | Nightly after the close, plus an intraday switch to high-volatility (D-089) |
| Event studies, signal-weight and link-strength proposals | Monthly |
| Backtests | On request, at night by default |

- **If a job fails:** the last phase and the active weights stay in force, and a System-level alert is raised (C6).
- **Missing inputs:** if an input is missing (for example, FRED is late), the phase is computed from the available inputs with lower confidence, and the dashboard flags it.

## 6. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Data crunching | DuckDB + Parquet, pandas or polars | MIT / BSD-3 / MIT | Already in C2, and fast for research |
| HMM (later) | hmmlearn | BSD-3 | Standard and small |
| Statistics | statsmodels, scipy | BSD-3 | Event studies and regressions |
| Portfolio test helper (optional) | bt | MIT | Simple portfolio tests |
| Backtest core | Our own code | Ours (Q16) | Custom rules (tax lots, caps, glide path) |
| **Not used** | vectorbt | Apache 2.0 + Commons Clause (to verify) | Not OSI open source (D-007) |
| **Alternative, not chosen** | backtesting.py | AGPL-3.0 | Single-asset focus, doesn't fit portfolio rules |

## 7. Risks and open questions
| # | Item | Owner |
|---|---|---|
| R1 | **Overfitting:** weights that look great on the past and fail live. Mitigated by walk-forward testing, minimum event counts, shrinkage, caps and owner approval. | C4 |
| R2 | The depth of free historical news (Alpaca, GDELT) may limit event studies of news signals. Verify at build time. | C4 |
| R3 | Few bear markets in recent history, so there are few events per phase. Use phase-level shrinkage towards the all-phase weight. | C4 |
| R4 | Survivorship bias: delisted companies may be missing from free data. Keep delisted tickers in the company master list (C2) and note the bias in results. | C4 |
| R5 | Confirm the vectorbt license status. | C4 |

## 8. Decisions made
D-084 (market phase rules first), D-085 (signal weights earned with guardrails and owner approval), D-086 (own backtest engine), D-087 (C4 data and schedule), D-088 (severe events bypass weights), D-089 (intraday high-volatility switch), D-090 (graph link strengths). See [decisions.md](decisions.md).
