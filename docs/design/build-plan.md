# Build plan

| | |
|---|---|
| **Status** | Approved (2026-12-21) |
| **Decisions** | D-129 to D-134 in [decisions.md](decisions.md) |
| **Based on** | [hld.md](hld.md) §8 (rollout) and the component docs C0–C10 |

This plan turns the approved design into an ordered set of milestones. Each milestone says what is built, what "done" means, and which outside accounts it needs. Where this plan and the HLD's draft rollout table disagree, this plan wins.

## 1. How we work (D-130)
- **Branches:** `main` is the only permanent branch. Each change goes on a temporary branch with a pull request into `main`. It is squash-merged, and the branch is then deleted.
- **Roles:** the AI assistant writes the code and tests. The owner reviews and merges every pull request.
- **Gates for every pull request:**
  - CI passes: lint, type checks and tests;
  - the cross-user isolation tests pass;
  - no secrets or personal data appear in the diff.
- **Secrets:** API keys are kept in the owner's password manager. In production they go into AWS Parameter Store, entered by the owner through a script with hidden input. In development they go into a local `.env` file that git ignores. The assistant can check that a secret exists, but never reads its value (D-126).
- **Infrastructure as code:** a plain CloudFormation template, checked with `cfn-lint` and deployed by GitHub Actions through a GitHub OIDC role, so no AWS keys are stored in GitHub (D-129).

## 2. Phases and milestones

### Phase 0: Foundations
| Milestone | Scope | Done when | Accounts needed |
|---|---|---|---|
| **0.1 Repo and dev environment** | LLD module layout, uv/ruff/pytest, pre-commit, Docker Compose on the Mac (Postgres 18 + Apache AGE 1.8, D-135; workers, ntfy, Caddy), CI on GitHub Actions | `make test` passes in CI, and the full stack starts on the Mac with one command | None |
| **0.2 Core platform** | Settings registry, per-user envelope encryption, row-level security and user scoping, BudgetGuard, LLMGateway, logging with redaction, Procrastinate queues | Isolation tests (LLD tests 25–29) and crypto tests pass | None |
| **0.3 AWS infrastructure** | CloudFormation stack (EC2 `t4g.medium`, firewall, Elastic IP, encrypted disk, instance role), helper script for entering secrets, Caddy + DuckDNS, restic → R2, healthchecks.io, deploy pipeline | HTTPS works on the server, the nightly backup runs, a restore test passes, and a deploy takes one command | DuckDNS, Cloudflare R2, healthchecks.io |

### Phase 1a: Fast path (news to the phone)
| Milestone | Scope | Done when | Accounts needed |
|---|---|---|---|
| **1a.1 Data in** | Company master (SEC tickers, OpenFIGI), Alpaca news + prices (30 streamed, the rest polled every minute), EDGAR via edgartools, halts, Finnhub news **and earnings calendar**, press feeds, dedupe, silent-source alarm | Adapter fixture tests pass, and a 7-day soak run leaves no silent source unflagged | Alpaca, Finnhub, OpenFIGI (all created) |
| **1a.2 Signals** | Rule classifier, Haiku refinement with an Opus second look, price shock (robust baseline, abnormal return), **earnings signal (D-132)**, **XBRL tag mapper (D-134)**, seed graph and propagation | Fixture tests pass, and classification and earnings extraction are checked on recorded samples | **Anthropic** ($15 cap) |
| **1a.3 Alerts** | ntfy, email, WhatsApp test number, P1–P3 routing, quiet time, cooldown, acknowledgement and escalation, morning digest | **End-to-end: severe news on a held stock reaches the phone in under 60 s** (LLD test 34) | WhatsApp Cloud API (test number), ntfy app |

### Phase 1b: Holdings and recommendations
| Milestone | Scope | Done when |
|---|---|---|
| **1b.1 Ledger** | CSV import, WhatsApp trade capture, monthly reconciliation, splits and dividends | The owner's real Robinhood and Fidelity holdings are loaded and reconcile |
| **1b.2 Risk rules** | Caps and co-movement groups, gap-aware sizing, tax and wash-sale checks, buy reasons, ask-ticker | Every recommendation carries exact figures computed in code |
| **1b.3 Dashboard v1** | Passkey login, portfolio, alerts, review queue, settings, system page | Two users each see only their own data (isolation tests and manual check) |
| **1b.4 Paper benchmark** | Paper portfolio, weekly report (D-131), scenarios and stress tests (D-124) | **The paper period starts** |

### Phase 1c: Learning and discovery (during the paper period)
| Milestone | Scope | Done when | Accounts needed |
|---|---|---|---|
| **1c.1 Learning (C4)** | Phase rules, event studies (including the earnings signal), backtest engine, overfitting checks (D-119) | A first weight proposal passes the checks and the owner approves it | None |
| **1c.2 Graph and discovery (C10)** | Graph extraction, X adapter, Bluesky adapter, discovery digest | A first weekly discovery digest | **X credits** ($15, auto top-up off) |

### Phase 1d: Spending (C8)
SimpleFIN, Firefly III, statement proofs, categories, card intelligence, spending health check, investable surplus feeding C5, 1/3/5-year projection (D-124).
**Done when** one month reconciles to the cent for two users. **Accounts:** SimpleFIN ($15/year per user).

### Phase 1e: Loans (C9)
FRED rates, refinance maths, dedicated-mailbox negotiation with approval of every message.
**Done when** a refinance analysis and one approved test message to the owner's own address both work. **Accounts:** refinance Gmail.

### Phase 2 (separate decisions)
Live India support, Alpaca automation (only after D-057), StockTwits (Q10), earnings-call transcripts if a source is found, native app if needed.

## 3. Paper period and go-live (D-131)
- **Length:** at least **8 weeks**, extended until the minimum track-record length (D-119) says the results can be told apart from luck.
- **Weekly report:** paper performance versus QQQ and the S&P 500, plus:
  - the hit rate and returns after each recommendation, over 1, 5 and 20 days;
  - **calibration** (for example, "70% buy" scores are right about 70% of the time);
  - **agreement with analyst consensus** (Finnhub recommendation trends), and who was right when they disagreed.
- **Go-live criteria:**
  - no missed P1 alert on a held stock;
  - 95% of P1/P2 alerts arrive in under 60 s;
  - the isolation tests are clean;
  - a monthly restore test has passed;
  - costs stayed within budget for 4 consecutive weeks;
  - the owner signs off.
- **At go-live:**
  - decide on the AWS discount: stay on demand or buy the 1-year plan (D-127). The account is already on the Paid plan (D-139);
  - buy the voice number (D-112);
  - switch to a real WhatsApp number;
  - start the **$1,000 real test**, placed by the owner (D-056).

## 4. Testing at every level
- **Unit tests:** risk and quant maths (checked against reference values), parsers, classifiers, earnings extraction and comparison, alert routing.
- **Adapter tests:** recorded sample payloads for each source.
- **Isolation tests:** these block every merge.
- **End-to-end tests:** the full Compose stack, with fake channels that record timestamps.
- **Operations:** a monthly restore test, and a 7-day soak before each phase-1a milestone closes.
- **Acceptance:** the owner and spouse test before go-live.

## 5. When each remaining account is needed
| Account | Milestone |
|---|---|
| DuckDNS, Cloudflare R2, healthchecks.io | 0.3 |
| Anthropic Console ($15 limit) | 1a.2 |
| WhatsApp Cloud API test number, ntfy app | 1a.3 |
| X credits ($15, auto top-up off) | 1c.2 |
| SimpleFIN | 1d |
| Refinance Gmail | 1e |
| Voice number, real WhatsApp number, AWS discount decision (Paid plan already done, D-139) | Go-live |
