# Finance Platform: Design Overview

Status: **Design complete** (closed 2026-12-20, D-107). All components C0–C10 are approved. Amended 2026-12-20 by D-116 to D-125 (quant methods review, see [reuse-review.md](reuse-review.md)) and 2026-12-21 by D-126 to D-128 (AWS account findings, Reddit dropped) and D-129 to D-134 (build plan, CloudFormation, paper period, earnings signal, XBRL tag mapper). Open questions in section 6 must be answered before or during the build.
Owner: project owner. Last updated: 2026-12-20.
Decisions are recorded in [decisions.md](decisions.md).

## 1. Goals

The platform has two products that share one data platform.

**A. Trader analyst portal**
- Monitor holdings and a watchlist across US and Indian markets.
- Detect market-moving events fast. Examples: a CEO scandal, a fraud allegation, a guidance cut, an abnormal price or volume move. The target is an alert within minutes, not hours.
- Score each opportunity and each risk, and give a risk/reward summary for it.
- Send high-importance alerts to phone and email.
- Recommend actions under rules that the owner defines. The owner places every trade by hand.
- Discover disruptors, emerging companies and new markets (in phase 1, D-094).

**B. Spend intelligence**
- Track spending end to end across every card and bank account, with deduplication and transfers detected.
- Feed spending data into investing decisions.
- Monitor loans, compare refinance rates, and help negotiate quotes. Every outgoing message needs owner approval.

## 2. Non-goals (for now)

- Autonomous trading. The system recommends and the owner executes.
- High-frequency or sub-second trading.
- ~~Multiple users.~~ Reversed by D-079: the app is multi-user (family) from day one, and is built as a reusable product (D-082).
- Closed-source or proprietary software components. See D-007.

## 3. Architecture principles

1. **Event-driven pattern, simple infrastructure.** Sources publish events, processors enrich and score them, and the alerting component reacts. The queue sits behind an interface so a heavier broker can be swapped in later.
2. **Two speeds.**
   - *Fast path* (latency matters): news shock or price anomaly → severity → alert. Target: under 1 minute from when the source publishes.
   - *Slow path* (correctness matters): factor research, regime detection, discovery, backtests. Runs daily or weekly.
3. **Point-in-time correctness.** Any data used for research or backtests must be what was known at that moment.
4. **Read-only access first.** Use statements, exports and read-only APIs. No credentials that can write until a later decision allows it.
5. **Every signal earns its weight.** A signal must be backtested before it influences a recommendation.
6. **Budget-agnostic (D-045).** A bigger budget or more data must only mean changing settings or adding plug-ins (adapters, signal modules), never rewriting the app. More data means more data points, which improves decisions through the weights that signals earn.

## 4. Components

| ID | Component | Purpose | Path | Status |
|---|---|---|---|---|
| C0 | Platform foundation | AWS EC2 (production) and the Mac (development), Docker Compose, Parameter Store secrets, layered encryption, security, Procrastinate, budget guard, watchdog, deployment — [C0-platform.md](C0-platform.md) | fast and slow | **Approved** |
| C1 | Data ingestion | One adapter per source, standard event shape, deduplication, silent-source alarms — [C1-ingestion.md](C1-ingestion.md) | fast and slow | **Approved** |
| C2 | Data store and reference data | Company master list, prices, point-in-time facts, event log, trade ledger, graph (Apache AGE), scores — [C2-data-store.md](C2-data-store.md) | both | **Approved** |
| C3 | Signal engine | Plug-in signals, two-stage news classification (rules, then Claude Haiku, Opus for severe stories), graph propagation, buy/hold/sell scores — [C3-signal-engine.md](C3-signal-engine.md) | fast and slow | **Approved** |
| C4 | Market phase and signal weights | Bull/bear/sideways/high-vol detection; evidence-based signal weights (owner approves); graph link strengths; backtesting (D-084 to D-090) | slow | **Approved** |
| C5 | Portfolio and risk rules | Long-term default style, theme caps that move with evidence, single-stock cap, gradual rebalancing, dip-buying, risk/reward, tax, the paper benchmark and the $1,000 real test, ask-about-any-ticker — [C5-portfolio-risk.md](C5-portfolio-risk.md) | fast and slow | **Approved** |
| C6 | Alerting and messaging | **Two-way.** P1–P3 levels, P1 phone calls, quiet time that follows the market, controls on alert volume, WhatsApp templates and commands, owner-only access — [C6-alerting.md](C6-alerting.md) | fast | **Approved** |
| C7 | Dashboard | Multi-user web app: API-first FastAPI + React/TypeScript, passkey login, per-user pages, admin System page — [C7-dashboard.md](C7-dashboard.md) | — | **Approved** |
| C8 | Spend tracking | SimpleFIN daily feed plus monthly statement reconciliation, dedupe, transfers, categories (Firefly III), card intelligence, spending health check, investable surplus for C5 (D-097 to D-102) | slow | **Approved** |
| C9 | Loan refinance assistant | Loan list, FRED rate watching, refinance and pay-off-vs-invest maths, email negotiation from a dedicated mailbox with approval of every message (D-103 to D-106) | slow | **Approved** |
| C10 | Relationship graph and discovery | Customer, supplier, partner and investor links from public filings and news, updated continuously and readable as of any date; discovery of disruptors and new markets in phase 1 (D-015, D-091 to D-096) | slow | **Approved** |

Status values: Not started → Drafting → In review → Approved.

### Data flow (fast path)

```
sources ──► C1 ingestion ──► event queue ──► C3 signal engine ──► C5 risk rules ──► C6 alerting ──► ntfy / WhatsApp / email
                                   │                                    ▲  ▲                        │
                                   └────────► C2 store ◄────────────────┘  └── trade confirmations ◄┘
                                                                              (WhatsApp replies, D-017)
```

### Data flow (slow path)

```
C2 store ──► C4 market phase + signal weights (batch) ──► approved weights ──► C3 / C5
         ├─► C10 relationship graph (daily updates) ──► second-order signals ──► C3
         └─► C8 spend ──► C9 loans
C7 dashboard reads from C2 and the alert history
```

## 5. Proposed design order

1. **C2 Data store and reference data.** Every other component depends on its schema.
2. **C1 Data ingestion.** Its scope is the fast-path sources for holdings first.
3. **C3 Signal engine.** The fast-path part: news severity and price anomalies.
4. **C5 Portfolio and risk rules.**
5. **C6 Alerting.** With this done, the fast path is fully designed.
6. **C0 Platform foundation.** It is finalized once the needs of C1–C6 are known.
7. **C7 Dashboard.**
8. **C4 Market phase and signal weights.**
9. **C10 Company relationship graph.**
10. **C8 Spend tracking**, then **C9 Loan refinance assistant**.

## 6. Open questions (cross-cutting)

| # | Question | Blocks | Status |
|---|---|---|---|
| Q1 | Holdings list (ticker, qty, cost, account, market), from a one-time CSV export per broker | C5 | Answered: owner uploads by hand (D-030) |
| Q2 | Brokerages used in the US and India, and whether they have APIs | C1, C5 | Answered: D-016, D-017 |
| Q3 | Alert channel | C6 | Answered: D-012 |
| Q4 | Where it runs | C0 | Answered: D-013 |
| Q5 | Data budget | C1 | Answered: D-014 |
| Q6 | Exact accounts held at each broker | C5 | Answered: Robinhood individual, Fidelity individual (D-030) |
| Q7 | Does the WhatsApp Business Cloud API support posting to groups? | C6 | Answered: only with a verified business badge, max 8 people, no buttons. Not used (D-111) |
| Q8 | Where off-server backups are stored | C0 | Answered: D-029 |
| Q9 | Is X's live filtered stream available on pay-per-use, and what is the real read cap? | C1 | Answered: $0.005/post, 3M/month cap, stream not priced on pay-per-use. Poll about 20 accounts within $15 (D-109) |
| Q10 | Is StockTwits API access open to new sign-ups? | C1 | Open |
| Q11 | Do the terms of the Alpaca free news feed and the Reddit API allow personal use? | C1 | Alpaca: answered. The free plan is meant for personal use, but streams only 30 stocks (D-108). Reddit: Data API now limited to moderation use; **dropped** (D-128) |
| Q12 | Confirm current Claude API prices, and measure actual story volume in the first month | C3 | Prices confirmed 2026-12-20: Haiku 5.5 $0.10/$0.50, Opus 5.5 $4/$20 per million tokens; batch 50% off. Cost settings in D-114; provider in D-115; volume measured in month 1 |
| Q14 | Confirm voice-service and phone-number prices, and whether US business WhatsApp calling changes | C6 | Answered: about $1.15/month plus 1–1.5¢/min; WhatsApp business calls still unavailable in the US. Number bought at go-live (D-112) |
| Q15 | Confirm AWS prices, which 1-year plan type, and the starting credits for new accounts | C0 | Answered: $24.53/month without a commitment, about $14–17 on a 1-year plan; up to $200 credits. Credits first, commit at go-live (D-110). Update 2026-12-21: the account is a new-experience account in us-east-2, where 1-year discounts are blocked; decide at go-live, Free plan ends Jun 20, 2027 (D-126, D-127). Update 2026-12-28: moved to the Paid plan early because the Free plan blocks t4g.medium; $120 credit kept (plan on it lasting until Jun 20, 2027; possibly Dec 2027); $40 hard spend limit (D-139) |
| Q16 | License for our own code before any public release (D-082) | C7 | Open |
| Q17 | Does SimpleFIN support each of the owner's cards and banks? Check during setup; statements are the fallback | C8 | Open |
| Q13 | Confirm the initial risk-level settings (minimum risk/reward, stop width, volatility penalty) | C5 | Answered: accepted as written in C5 section 7 |

## 7. Monthly budget (D-043, updated by D-070)

| Item | Cap | When the cap is reached |
|---|---|---|
| AWS EC2 server, 1-year plan, with disk and IP address | ~$20–24 | — |
| Web address | $0 (free DuckDNS subdomain, D-137; own domain later, D-074) | — |
| Claude API | $15 | Rules-only classification, marked "not refined" |
| WhatsApp | $5 | ntfy and email instead |
| X/Twitter | $15 | X pauses until next month |
| Reserve | $5 | Also covers P1 phone calls (~$1–2/month plus cents per call, D-062) and extra X reading when a holding has an event (D-044) |
| **Total** | **~$64** | ntfy alert at 80% of any cap and of the total |

**Per user (D-081):** each additional active user adds their own usage (Claude, WhatsApp, calls, and SimpleFIN at about $1.25/month, D-097), capped at about $10/month by default. The ~$64 above covers the shared costs plus the owner.

All caps are settings. Review after 3 months using the "which source was first" data.

## 8. Component docs

- [hld.md](hld.md): high-level design (whole system), 2026-12-20
- [build-plan.md](build-plan.md): phases, milestones, paper period and go-live criteria, 2026-12-21
- [lld.md](lld.md): low-level design (phase-1 path in full; C4, C8, C9, C10 at module level), draft 2026-12-20

- [C2-data-store.md](C2-data-store.md): approved 2026-12-16
- [C1-ingestion.md](C1-ingestion.md): approved 2026-12-16
- [C3-signal-engine.md](C3-signal-engine.md): approved 2026-12-16
- [C5-portfolio-risk.md](C5-portfolio-risk.md): approved 2026-12-16
- [C6-alerting.md](C6-alerting.md): approved 2026-12-16
- [reuse-review.md](reuse-review.md): review of existing open-source projects, 2026-12-19 (D-065 to D-068)
- [C0-platform.md](C0-platform.md): approved 2026-12-19
- [C7-dashboard.md](C7-dashboard.md): approved 2026-12-19
- [C4-regime-weights.md](C4-regime-weights.md): approved 2026-12-20
- [C10-relationship-graph.md](C10-relationship-graph.md): approved 2026-12-20
- [C8-spend-tracking.md](C8-spend-tracking.md): approved 2026-12-20
- [C9-loan-refinance.md](C9-loan-refinance.md): approved 2026-12-20
- Template: [component-template.md](component-template.md)
