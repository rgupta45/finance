# C5: Portfolio and risk rules

Status: **Approved** (2026-12-16; the section 7 risk-level settings were accepted as written, which closes Q13) · **Amended 2026-12-19 by D-079: all settings, buy reasons, watchlists and test portfolios are per user** · **Amended 2026-12-20 by D-094: a per-user early-ideas bucket (10% total, 2–3% per position; settings) for discoveries from C10, with staged buying and stops, still counting towards theme and single-stock caps** · **Amended 2026-12-20 by D-102: the C8 investable surplus sets the cash available for new buys, and new buys are held off while the emergency fund is below target** · **Amended 2026-12-20 by D-116: new-buy size is also capped by a historical worst-case gap (3% of portfolio, a setting); and by D-117/D-118: robust volatility and portfolio beta; D-123: co-movement groups found by correlation; D-124: weekly scenarios and stress tests** · Related decisions: D-002, D-017, D-026, D-030, D-040, D-046, D-047 to D-058

## 1. Purpose
C5 turns signals and scores (from C3) into **recommendations for the owner**. It uses the owner's holdings, risk levels, exposure caps and tax situation. It also does every calculation behind a recommendation: positions, exposure, stops, risk/reward, sizing and tax.

C5 only **recommends**. The owner places every trade (D-002). C5 does not send messages (that is C6) or learn weights (that is C4).

## 2. Requirements
- Keep holdings and exposure current from the trade ledger (D-017). Exposure is measured per stock, per sector, per theme, and per group of stocks that move together.
- Apply the holding style, caps, dip-buying rules, risk/reward rules and tax checks below.
- Produce recommendations with exact figures calculated in code. Claude only writes the explanation, from anonymized context (D-046).
- All numbers in this document are **settings** (D-045).

## 3. Holding style (D-047)
| | **Long-term (default for every holding)** | **Trade (optional, set per holding)** |
|---|---|---|
| Stop | Wide **review alert 25% below the peak**: "check whether your buy reason still holds", not "sell" | Trailing stop ≈ 2× the stock's normal daily move (ATR), moving up only |
| Take-profit trims | No | Trim ⅓ near the target |
| Main sell triggers | The buy reason breaks (severe news), a cap is exceeded (section 5), or the review alert | Stop hit, target reached |
| Tax | Weighs heavily; prefers holding past the one-year mark | Considered |
| Severe-news alerts | Always | Always |

## 4. Theme and exposure caps (D-048)
- Exposure is measured **by theme** (e.g. AI, which spans chips, cloud and power), **by sector**, and **by groups of stocks that move together**. Labels alone hide concentration.
- **The base cap is 35% per theme or group.** It can rise by up to **+25 points (to 60%)** while the theme is strong, and it drops back as the theme fades.
- **Theme strength** is an evidence score built from price trend, earnings and revenue growth, deal flow in the relationship graph (C10), and market phase (C4).
- **Core and satellite:** the target share for a diversified "core" is a setting, **starting at 0%**. New money can build a core gradually if the owner raises it later.

## 5. Single-stock cap and gradual rebalancing (D-049)
- **Single-stock cap: 15%** of the portfolio.
- **Glide path when over a cap** (the current portfolio is more than 70% tech):
  - **No forced sales of profitable positions** just to rebalance.
  - New money and dip-buys are directed to under-weight areas.
  - A trim is suggested **only when it is tax-efficient**: long-term lots, or gains that can be offset by losses.
  - **Severe news overrides the glide path.**

## 6. Dip-buying rules (D-050)
- **Buy in stages:** ⅓ at −10%, ⅓ at −20%, ⅓ at −30% from the recent high.
- **Prefer market-wide dips.** For company-specific bad news, wait until the story has clarified (C3 severity and corroboration have settled).
- Never recommend a buy that would break a cap from sections 4 or 5.

## 7. Risk/reward and sizing for new buys (D-051)
1. **Stop:** based on volatility, e.g. a multiple of ATR below the price. The multiple depends on the risk level.
2. **Target:** a real price level, by default the recent high. It is chosen independently of the stop, so the ratio is a real filter. **The target method can be swapped**, and C4 tests the methods.
3. **Ratio** = (target − price) ÷ (price − stop). It must meet the risk level's minimum.
4. **Size** is the smaller of:
   - at most **1% of the portfolio lost** if the stop is hit, and
   - the single-stock cap (15%) and theme caps.
5. Long-term holdings use section 3 instead of a tight stop.

**Initial risk-level settings** (D-026), to be confirmed (Q13):
| Setting | Safe (0.2) | Balanced (0.5) | Aggressive (0.8) |
|---|---|---|---|
| Minimum risk/reward | 3 : 1 | 2 : 1 | 1.5 : 1 |
| Stop width (× ATR) | 1.5 | 2 | 3 |
| Volatility penalty in scores | High | Medium | Low |

Custom values are interpolated between the neighbouring levels.

## 8. Tax checks (D-052)
- Every sell suggestion shows the **short-term or long-term** status per tax lot, and the estimated gain realized.
- If a lot is within about 30 days of long-term status and the news isn't severe, the suggestion is to wait or trim. **Severity 5 overrides tax.**
- **Wash-sale warning** on any buy-back within 30 days of a sale at a loss, **across both the Robinhood and Fidelity accounts**.

## 9. Buy reason per holding (D-053)
- For every holding, the owner gives a one-line reason for buying (the thesis). It is captured through WhatsApp when holdings are loaded and on each new buy.
- News that threatens the thesis gets higher priority.
- Reuses `trader-memory-core` (reviewing its `exec` use first, per D-010).

## 10. Validation before relying on the rules (D-054)
Before the owner relies on these rules, C4 **backtests the owner's current approach against these rules** on the actual holdings and years of history. The backtest includes taxes and missed rebounds, and both are compared with a benchmark.

## 11. Portfolios: real, real test, and paper benchmark (D-055, D-056, D-057)
C5 tracks several portfolios, each with its own ledger, settings and performance record:

| Portfolio | Money | Who places trades | Settings | Purpose |
|---|---|---|---|---|
| **Main** | The owner's real holdings (Robinhood, Fidelity) | The owner | Long-term defaults (sections 3–10) | The owner's investing |
| **Real test** | **$1,000 real** | **The owner, by hand**, following the system's suggestions and alerts | Its own settings, e.g. trade style and a more aggressive risk level | Test the system with real money |
| **Paper benchmark** | **$1,000 of pretend money**, real prices | **The system, automatically**, through Alpaca's free paper-trading account | Same as the real test | "What if every recommendation had been followed". **Runs permanently** |

- **Weekly email report** (with a detailed monthly report) comparing paper, real test, main portfolio, **QQQ** and the **S&P 500**: return, largest drop, number of trades, and costs and taxes for the real test. Live numbers come later on the dashboard (C7).
- The gap between paper and real-test results shows the effect of following by hand, such as delays and skipped trades.

**Moving the real test to automated trading in Alpaca** (D-057) requires **all** of:
1. At least **6 months** of real-test results.
2. It **beat the benchmark after costs and taxes**.
3. Its **largest drop** from peak was **no more than 20%**.
4. The owner's **explicit approval** at the time, logged as a new decision.

Even then, automation is limited to that separate Alpaca account and its capped amount. Short-term gains are taxed at the short-term rate, and day-trading limits on small accounts must be checked when this happens.

## 12. Ask about any stock or ETF (D-058)
- **Request:** the owner messages a ticker over WhatsApp (C6), e.g. "What about AMD?" or "Should I buy QQQ?".
- **For an untracked ticker,** C1 pulls in recent prices, news and SEC filings on demand. C3 then runs the signals, and C5 calculates risk/reward and how the ticker fits the caps.
- **For an ETF,** the score is built from the stocks it holds, weighted, plus its own trend. Holdings come from SEC **N-PORT** filings, which are free. The answer shows the **overlap with what the owner already holds**, e.g. "QQQ is 9% NVDA, which adds to tech exposure that is already above 70%".
- **The reply** gives buy, hold or sell with its probabilities, the top reasons with sources, risk/reward, the fit with caps and tax, and a suggested size. Claude writes it from the app's data only (D-046).
- **Target:** a reply within 1–2 minutes. The ticker can then be added to the watchlist. Each question costs a few Claude requests, within the budget (D-043).

## 13. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R10 | A gap opening below a stop or alert level can't be avoided by any stop | Position caps limit the damage, and overnight severe-news alerts allow pre-market action | C5/C6 |
| R11 | The target method may be wrong | It can be swapped, and C4 tests it | C4 |
| R12 | Theme labels and strength scores may be wrong | Measured movement-together groups back up the labels; the evidence score is shown with its inputs | C5/C10 |
| Q13 | Confirm the initial risk-level settings in section 7 | Owner review | C5 |
| R13 | 1–6 months of results is a small sample, and luck dominates short periods | Always compare with a benchmark, report the largest drop, and require 6 months before automation | C5/C4 |

## 14. Decisions made
D-047 to D-058; amended by D-079, D-094 and D-102. See [decisions.md](decisions.md).
