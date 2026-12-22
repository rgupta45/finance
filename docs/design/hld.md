# Personal Finance Platform: High-Level Design (HLD)

| | |
|---|---|
| **Author** | Project owner |
| **Status** | Approved (design closed 2026-12-20, D-107) |
| **Last updated** | 2026-12-20 |
| **Reviewers** | Project owner |
| **Detailed design** | Component docs [C0](C0-platform.md) to [C10](C10-relationship-graph.md), [decisions.md](decisions.md) (D-001 to D-134), [build-plan.md](build-plan.md), [lld.md](lld.md) |

> This document summarizes the approved component designs into one architecture view. Where they disagree, the component docs and decision log win. Decision IDs (D-xxx) point into [decisions.md](decisions.md).

---

## 1. Overview and context

### 1.1 What it is
A self-hosted, multi-user personal-finance platform with two products on one shared backbone:

**A. Investment analyst** (it recommends, and the user trades by hand)
- Watches news, SEC filings, trading halts, prices and social media in near real time.
- Detects market-moving events about the companies a user holds or watches, e.g. a CEO scandal breaking overnight.
- Turns these into buy/hold/sell recommendations with exact risk, size and tax figures.
- Alerts by phone call, push notification, WhatsApp and email.
- Maintains a company relationship graph to trace second-order effects, and finds emerging themes and disruptors.

**B. Spending and debt**
- Tracks spending across every card and bank account.
- Checks spending against common personal-finance guidelines.
- Works out how much money is available to invest.
- Helps refinance loans through user-approved email negotiation.

### 1.2 Problem statement
- **Speed:** retail investors learn about company-changing events hours late, and they have no consistent rules for stops, sizing, concentration or tax.
- **Concentration:** holdings drift into heavy concentration, e.g. most of a portfolio in one sector, without anyone noticing.
- **Spending:** across many cards, double counting (card payments, refunds, pending charges) makes spending figures wrong. So nobody knows how much is truly available to invest.
- **No existing tool:** none of the open-source projects we reviewed covers holdings-aware real-time alerts, a relationship graph and two-way messaging (see [reuse-review.md](reuse-review.md)).

### 1.3 Goals
| ID | Goal |
|---|---|
| G-1 | A severe event about a held stock reaches the user's phone **within 60 seconds** of the platform detecting it, at any hour (P1). |
| G-2 | Every recommendation carries **exact figures computed in code**: size, stop, risk/reward, caps, tax lots. A language model writes only the explanation (D-046). |
| G-3 | **Multi-user from day one:** each household member has a private profile, their own settings and their own channels (D-079, D-080). |
| G-4 | **Budget-agnostic:** a larger budget or more data means changing settings or adding plug-ins, never a rewrite (D-045). Total running cost is about $64/month shared plus a per-user cap of about $10 (D-070, D-081). |
| G-5 | Accurate spending: deduplicated, transfer-aware, and **reconciled to the cent** against monthly statements (D-097, D-098). |
| G-6 | **Learning by evidence:** signal weights and link strengths are earned through backtests and event studies. The user approves every change (D-085, D-090). |
| G-7 | **Open source only** for our software stack. Paid third-party APIs are allowed as services (D-007). |

### 1.4 Non-goals
- **No automatic trading on real accounts.** The user places every trade (D-002). The only automatic trading is the paper benchmark, plus an optional capped Alpaca test account after strict criteria are met (D-057).
- **No write access** to bank or broker accounts, **no screen scraping**, and **no stored bank or broker passwords** (D-009, D-017).
- **No money movement, bill payment or loan applications.** The user does these with the institution directly (D-103).
- **No non-public (insider) information** (D-015).
- **Not in phase 1:** live India markets and accounts (phase 2, D-083), a native mobile app (a PWA is used, D-012), and a hosted public service, which has regulatory implications (D-082).

---

## 2. Requirements

### 2.1 Functional requirements
| ID | Requirement | Component |
|---|---|---|
| FR-1 | Ingest news, filings, trading halts, 1-minute and daily prices, fundamentals (XBRL numbers read by code; unmapped tags get an AI proposal that the admin approves, D-134), social posts, macro and reference data into one normalized event model, removing duplicates without hiding genuinely new stories. | C1 |
| FR-2 | Classify news (category, severity 1–5, direction) in two stages: instant rules, then a language-model refinement. The fast path never waits for the model. | C3 |
| FR-3 | Produce signals through plug-ins. Price shocks are measured against a robust "normal" volatility and against the market, using a time-varying beta (D-117, D-118). Signals are spread through the relationship graph (at most 2 links), and keep per-company `p_buy`/`p_hold`/`p_sell` scores with explanations. | C3 |
| FR-4 | Build each user's holdings from an add-only trade ledger. The ledger is seeded by CSV, updated by chat and buttons, and reconciled against monthly broker CSVs. | C2, C5, C6 |
| FR-5 | Apply per-user risk rules: holding style, theme and single-stock caps, glide path, staged dip-buying, risk/reward and sizing (capped for both the stop and a historical worst-case gap, D-116), concentration in groups that move together (found by correlation, D-123), tax checks, buy reasons, the early-ideas bucket, and the investable-surplus limit. | C5 |
| FR-6 | Route alerts by urgency (P1/P2/P3/System) and channel, with quiet time based on market hours, deduplication, rate limits, acknowledgement and escalation. | C6 |
| FR-7 | Two-way WhatsApp: trade confirmations, buttons, ask-about-any-ticker, buy reasons, commands. Only registered users' numbers are accepted. | C6 |
| FR-8 | A multi-user web app (PWA) for portfolios, alerts, the review queue, test portfolios, settings, system health and approvals. | C7 |
| FR-9a | Weekly Monte Carlo scenarios (block bootstrap), expected shortfall and stress replays of 2008, 2020 and 2022 per portfolio, plus a 1/3/5-year projection with the investable surplus. Shown only, never alerting (D-124). | C5, C7, C8 |
| FR-9 | A permanent paper benchmark portfolio and a real-money test portfolio, with weekly and monthly reports. | C5 |
| FR-10 | Daily market-phase detection, plus an intraday switch to high volatility; monthly proposals for signal weights and link strengths, applied only after user approval, and only once overfitting checks pass (D-119); on-request backtests. | C4 |
| FR-11 | Keep a relationship graph built from public sources, with evidence quotes. Discover emerging themes and disruptors, with protection against hype. | C10 |
| FR-12 | Daily spending import (SimpleFIN), monthly statement reconciliation, categorization, card intelligence, a spending-health check, and the investable surplus. | C8 |
| FR-13 | Loan tracking, rate watching, refinance and pay-off-vs-invest maths, and email negotiation through a dedicated mailbox, with every message approved by the user. | C9 |
| FR-14 | A single budget checkpoint for every paid call, with per-user and total caps, alerts at 80%, and fallbacks. | C0 |

### 2.2 Non-functional requirements
| Area | Target | Source |
|---|---|---|
| **Alert latency** | P1 on the phone **≤ 60 s** after C5 produces it. A stream news item is on the queue **≤ 5 s** after arrival. Event to provisional signal **< 1 s**. LLM refinement **~10 s** (never on the critical path). | C1, C3, C6 |
| **Read latency** | Fast-path store reads **< 100 ms**. Dashboard API p95 **< 500 ms** (proposed). Ask-ticker reply **1–2 min**. | C2, C5 |
| **Availability** | Single production node. Proposed target **99.5% monthly** for the alert path. A server outage is detected by an external watchdog within about 2 minutes. Outgoing alerts don't depend on the free web-address service. | C0 (target proposed here) |
| **Scale per installation** | About 1–10 users, ~500 listings on 1-min prices, 2,000–5,000 companies in the graph, thousands of events/day, about 10³–10⁴ card transactions/month. | C2, C10 |
| **Hardware** | Fits one ARM `t4g.medium` (2 vCPU, 4 GB). Resizing needs no code change. | C0 |
| **Durability** | Nightly encrypted off-site backups. The ledger and event log are add-only. Restores are tested monthly. | C2, C0 |
| **Retention** | Keep everything. Raw social payloads are summarized after 90 days. Logs are kept 30 days. Statement files are deleted after reconciliation. | D-024, C0, C8 |
| **Cost** | About $64/month shared, plus about $10/month per extra user (caps are settings). | D-070, D-081 |
| **Point-in-time correctness** | Every fact can be read "as known at time T". Backtests have no look-ahead. | D-021, D-028 |
| **Licensing** | OSI-approved licenses only. Source-available licenses (BSL, SSPL, Commons Clause, TSL) are excluded. | D-007 |

---

## 3. High-level architecture

### 3.1 Architecture style
- **A modular monolith** in Python: one codebase with clear component modules, deployed as several containers from **one Docker Compose file**.
- **Event-driven:** components talk through a **Postgres-backed job queue** (Procrastinate, using LISTEN/NOTIFY) and shared tables, **not** Kafka (D-004).
- **Two paths:**
  - **The fast path** (seconds, correctness-critical): ingestion, rules, risk, alerts.
  - **The slow path** (minutes to days): language-model refinement, market phase, calibration, graph, discovery, spending, loans.

### 3.2 System diagram
The diagram keeps **every box in a fixed column**, so position shows the flow: **Sources → Ingest → Store → Process → Access → Delivery → Users**. **Lines are drawn for one flow at a time**, and boxes outside that flow are faded.

**Interactive version:** [architecture.html](architecture.html). Open it in a browser to switch flows and hover any box for what it does and what it talks to.

**Colour key:**
| Colour | Meaning |
|---|---|
| Blue | External data (read-only) |
| Green | Our services, on one AWS EC2 server (Docker Compose) |
| Amber | Storage |
| Red | Paid third-party services |
| Purple | Users |
| Grey, dashed | Operations: secrets, backups, watchdog, CI. They apply to everything, so no lines are drawn |

Every green box reads and writes the PostgreSQL backbone. Those links are drawn only where the order matters.

#### Overview (boxes only)
![All components](img/architecture-none.png)

#### Flow 1: Breaking news → your phone (fast path, ≤ 60 s)
![Breaking news to phone](img/architecture-news.png)
1. A news story arrives on the live stream.
2. It's normalized, matched to a company, checked for duplicates, saved, and a job is queued.
3. The queue wakes a fast worker at once. Rules rate the severity (C3), the risk rules work out each holder's action (C5), and the router picks the urgency (C6).
4. The alert goes out on all channels at once: push, WhatsApp with buttons, and email. P1 alerts also ring the phone.
5. The phone buzzes or rings. Claude refines the story in the background and updates the same alert, never sending a duplicate.

#### Flow 2: Filings, halts and social (polled sources)
![Polled sources](img/architecture-polled.png)
1. Pollers check press releases, SEC filings, trading halts and social posts every 1–15 minutes, within each source's limits.
2. New items are normalized, deduplicated and saved, and a job is queued.
3. From here it continues exactly like Flow 1, steps 3–5.

#### Flow 3: Your reply: trade, button or acknowledgement
![Reply flow](img/architecture-reply.png)
1. The user taps *Done* or *Skipped*, types "bought 10 NVDA at 180", or presses 1 on a P1 call.
2. WhatsApp or the voice service calls our webhook. Caddy is the only door in.
3. The API checks the signature and the sender's registered number, then answers within a second.
4. The message is saved and a job is queued. A retry of the same webhook is ignored.
5. A fast worker records the trade in the ledger, or marks the alert acknowledged.
6. The bot confirms back, e.g. "Recorded: BUY 10 NVDA @ 180. Reply 'undo' to correct."

#### Flow 4: Learning, spending and loans (slow path)
![Slow path](img/architecture-slow.png)
1. Nightly and daily batches bring in filings, fundamentals, macro data and card transactions.
2. Everything is stored. The scheduler starts nightly, weekly and monthly jobs.
3. Slow workers run market phase and signal weights (C4), the relationship graph and discovery (C10), spending (C8) and loans (C9).
4. Claude refines news and extracts links from public text only.
5. Research snapshots go to Parquet. Cleaned transactions go to Firefly III.
6. Refinance emails go to lenders only after the user approves each one.

#### Flow 5: Dashboard
![Dashboard flow](img/architecture-dash.png)
1. The user opens the installed web app and signs in with a passkey, or a password plus a 6-digit code.
2. Caddy forwards the request to the API.
3. The API reads only that user's rows, and the database enforces this too (row-level security).
4. Spending budgets and reports open in Firefly III.

### 3.3 Core components
| # | Component | Responsibility | Path |
|---|---|---|---|
| C0 | Platform | EC2, Compose, Caddy, secrets (Parameter Store), encryption, jobs, budget guard, watchdog, CI/CD, logs | — |
| C1 | Ingestion | One adapter per source. Normalizes to the standard event shape, deduplicates (SHA-256 + MinHash), watches source health, records "which source was first" | Fast |
| C2 | Data store | Postgres + AGE. Company master list, point-in-time facts, prices, event log, trade ledger, graph, scores, settings. Parquet snapshots for research | Both |
| C3 | Signal engine | Signal plug-ins, two-stage news classification, graph propagation, buy/hold/sell scores with explanations | Fast (rules), slow (LLM) |
| C4 | Market phase and weights | Daily phase plus intraday high-volatility switch, event studies, weight and link-strength proposals, backtest engine | Slow |
| C5 | Portfolio and risk | Holdings and exposure, caps, glide path, dip-buying, risk/reward and sizing, tax, buy reasons, test portfolios, ask-ticker | Fast |
| C6 | Alerting and messaging | Urgency levels, routing, quiet time, deduplication, P1 calls and acknowledgement, WhatsApp in and out, digests | Fast |
| C7 | Dashboard | FastAPI JSON API + React/TypeScript PWA. Passkey or TOTP login, roles, households, sharing | — |
| C8 | Spend tracking | SimpleFIN daily, statement reconciliation, cleaning, categories (Firefly III), card intelligence, spending health, investable surplus | Slow |
| C9 | Loan refinance | Loans, FRED rates, refinance and pay-off maths, email negotiation from a dedicated mailbox with per-message approval | Slow |
| C10 | Relationship graph and discovery | Links with evidence quotes from public sources, graph upkeep, theme acceleration, discovery digest | Slow |

### 3.4 Fast path: a severe news story about a held stock
```mermaid
sequenceDiagram
  autonumber
  participant S as Alpaca news stream
  participant C1 as C1 stream ingestor
  participant DB as Postgres (events + queue)
  participant C3 as C3 rules + scoring
  participant C5 as C5 risk (per user)
  participant C6 as C6 router
  participant U as User phone
  participant L as Claude (Haiku/Opus)

  S->>C1: story (t=0)
  C1->>C1: normalize, match company, dedupe
  C1->>DB: insert event + enqueue "signal" (≤5 s)
  DB-->>C3: NOTIFY job
  C3->>C3: rule classification (severity 5, provisional)
  C3->>DB: signal + score update + enqueue "risk" (<1 s)
  C3-)L: enqueue LLM refinement (slow queue)
  DB-->>C5: job: which users hold or watch this company?
  C5->>C5: per user: exposure, tax lots, thesis, suggested action (code)
  C5->>DB: recommendation + enqueue "alert"
  C6->>U: P1: voice call + ntfy (max) + WhatsApp (buttons) + email (≤60 s)
  U->>C6: press 1 / tap button (ack)
  L--)C3: refined classification (~10 s), update or escalate
  C3->>C6: update to the same alert (no new flood)
```

### 3.5 Slow-path flows
- **Nightly:**
  - daily prices, fundamentals and macro data
  - market phase
  - Parquet snapshot export
  - backups
  - graph re-checks from new 10-Ks
- **Weekly:**
  - performance email
  - rate watching (C9)
  - discovery digest (C10)
- **Monthly:**
  - event studies, then weight and link-strength proposals, then user approval
  - broker CSV reconciliation
  - statement reconciliation
  - spending-health report
  - investable surplus
- **On demand:**
  - ask-ticker (backfill, then score, then risk, then reply)
  - backtests
  - refinance negotiation

---

## 4. API and data model (summary)

### 4.1 External API surface
- **JSON API** under `/api/v1`, documented with OpenAPI. Every endpoint is scoped to the signed-in user (D-078).
- **Webhooks:**
  - `/webhooks/whatsapp`: Meta signature verified.
  - `/webhooks/voice`: provider signature verified.
- **Firefly III UI:** proxied by Caddy at its own path or subdomain, with per-user Firefly logins.

| Group | Key endpoints |
|---|---|
| Auth | `POST /auth/passkey/*`, `POST /auth/login`, `POST /auth/totp/verify`, `POST /auth/logout` |
| Portfolio | `GET /portfolios`, `GET /portfolios/{id}/holdings`, `GET /portfolios/{id}/exposure`, `POST /portfolios/{id}/csv-uploads` |
| Ledger | `GET /ledger`, `POST /ledger/entries` (manual or correction), `GET /reconciliations/{id}` |
| Alerts | `GET /alerts`, `POST /alerts/{id}/ack`, `POST /alerts/{id}/outcome` |
| Recommendations | `GET /recommendations`, `POST /ask` (ticker question) |
| Review queue | `GET /review-items`, `POST /review-items/{id}/resolve` |
| Approvals | `GET /approvals` (weights, link strengths, refinance messages), `POST /approvals/{id}` |
| Settings | `GET/PATCH /settings`, `GET /settings/history`, `POST /shares` |
| Spending and loans | `GET /spend/health`, `GET /spend/surplus`, `GET /loans`, `POST /negotiations` |
| System (admin) | `GET /system/sources`, `GET /system/budget`, `GET /system/users` |

The full endpoint contracts are in [lld.md §8](lld.md).

### 4.2 Data domains (PostgreSQL schemas)
| Schema | Contents | Per user? |
|---|---|---|
| `ref` | company, listing, identifier, alias (point in time) | Shared |
| `market` | price_daily, price_1min (monthly partitions), corporate_action, market_regime | Shared |
| `events` | event (add-only), event_cluster, source_health | Shared |
| `signals` | signal, company_score, signal_weight_active and proposals | Shared |
| `graph` (AGE) + `graphmeta` | company nodes, links (fact + impact weight), link_evidence, themes, discoveries | Shared |
| `portfolio` | portfolio, account, ledger_entry (add-only), reconciliation, thesis, recommendation, risk_profile | **Private** |
| `alerts` | alert, delivery, acknowledgement, inbound_message, mute | **Private** |
| `spend` | fin_account, raw_txn, txn, statement_check, subscription, guideline settings, reports | **Private** |
| `loans` | loan, refi_analysis, negotiation, message, offer, lender_contact | **Private** |
| `auth` | app_user, household, credentials, sessions, share_grant, audit_log | Private |
| `ops` | settings, setting_change, budget_ledger, budget_cap, job metadata | Mixed |
| `crypto` | wrapped per-user data keys | Private |

**Modelling rules:**
- Facts are point in time (`valid_*`, `known_*`).
- The ledger and event log are add-only.
- Every private row carries `user_id`.
- Sensitive values are encrypted per user at the application level.
- Holdings are always derived from the ledger, never stored as editable state.

---

## 5. Security and privacy

| Concern | Design |
|---|---|
| **Secrets** | All API keys, webhook secrets, mailbox credentials and the master encryption key are in **AWS SSM Parameter Store** (SecureString), read through the **EC2 instance role**. No AWS keys on disk, no secrets in git. Recovery copies are kept in the owner's password manager (D-071). |
| **Encryption at rest** | Three layers: **app-level AES-256-GCM** for sensitive fields, with an **envelope per-user data key** wrapped by the master key (D-072, D-080); EBS disk encryption; restic-encrypted backups in R2. |
| **Encryption in transit** | TLS through Caddy (Let's Encrypt). Internal services are not exposed. Postgres is never public. |
| **Authentication** | A passkey (WebAuthn), **or** a password plus TOTP. Rate-limited, sessions expire, and every login is audited (D-075). |
| **Authorization and isolation** | Roles: Admin and Member. **Admin cannot read members' financial data** (D-080). Every private table carries `user_id`, enforced both in the app's query layer **and** by Postgres **row-level security**. Sharing is explicit, read-only, and audited. **Automated cross-user isolation tests run on every change.** |
| **Inbound messages** | WhatsApp and voice webhooks are signature-verified. Only registered users' phone numbers are accepted; others are ignored and logged (D-063, D-079). |
| **Data sent to language models** | Only **public text** (news, filings, posts) and **anonymized context** (percentages, no amounts, names, accounts or brokers). Spending: **merchant name only**. Loans: **placeholders** for names, addresses and account numbers. **All maths is in code** (D-046, D-099, D-104). |
| **Outgoing negotiation email** | Hard blocks on SSNs, full account or card numbers, and dates of birth. Per-message user approval. The approved text is stored as a hash (D-103, D-104). |
| **PII minimization** | Only the last 4 card digits are stored. Statement files are deleted after reconciliation. Logs redact tokens, phone numbers, emails and account details. |
| **Limitation (accepted)** | The server must decrypt data to produce alerts 24/7, so full control of the server implies access. The protection applies inside the app and against stolen disks or backups (D-080). |
| **Infrastructure** | MFA on the AWS account; no day-to-day root use; **no SSH**: shell access through Session Manager with the AWS login and MFA (D-136); security group allows 80/443 only; IMDSv2 only; automatic OS security updates; encrypted disks; non-root containers (D-073). |

---

## 6. Failure modes, resilience and observability

### 6.1 Failure modes
| Failure | Impact | Mitigation |
|---|---|---|
| A news stream or source goes silent | Missed events | Per-source heartbeat that knows trading hours; System alert; auto-reconnect with backoff, then REST backfill (D-034) |
| Rate limit (429) from a source | Slower ingestion | Per-source limiter; backoff with jitter; respecting limits takes priority over speed |
| Claude API down or cap reached | No refinement or explanations | The rule result stands, marked "not refined"; template text replaces generated text; alerts still go out (D-038) |
| WhatsApp failure or cap | Fewer channels | ntfy and email fallback; P1 also gets a voice call (D-063) |
| P1 not acknowledged in 10 min | User may not know | Re-notify through ntfy, a second call, and an "unacknowledged" email (D-062) |
| Whole server down | No alerts | healthchecks.io notices the missing heartbeat and emails and pushes the owner; restart or restore from R2 (D-073) |
| DuckDNS (web address) outage | Incoming webhooks and dashboard unreachable | Outgoing alerts unaffected; move to Route 53 if needed (D-074) |
| Duplicate events or payloads | Double alerts | SHA-256 + MinHash clusters; idempotent inserts on `(source, source_item_id)`; one alert per story cluster |
| Wrong company match | Wrong alert | Confidence threshold; "unconfirmed match" label; review queue; corrections become aliases (D-041) |
| SimpleFIN token expired | Spending data stale | Mark the connection as needing re-authentication; fall back to statements; System alert after 3 days (D-097) |
| Budget cap reached | A feature pauses | Per-service fallback; alerts at 80% (D-043, D-081) |
| Out of memory on 4 GB | Restarts | Container memory limits; memory alerts; resize the instance (D-045) |
| Database corruption or loss | Data loss | Nightly restic backups to R2 (outside AWS); monthly test restores; a test restore before every upgrade |
| Market crash during the day | Rules too loose | Intraday switch to the high-volatility phase (D-089); severe events always alert (D-088) |

### 6.2 Monitoring
- **Metrics** (stored in Postgres, shown on the System page):
  - **Source health:** per-source lag, items/min, error rate, and "first to report" counts.
  - **Alert performance:** queue depth and job age per queue; alert latency (event to send, send to acknowledge); acknowledgement rate.
  - **Cost:** budget spend per service and user.
  - **Platform:** API p95 and error rate; memory and disk use.
- **Logs:** structured JSON with a `correlation_id` that follows an event from ingestion to alert. A redaction filter removes secrets and PII. Kept 30 days.
- **Alerts:** System-level alerts through ntfy. Triggers:
  - a silent source
  - a job queue backlog above its threshold
  - a failed job
  - budget at 80%
  - a failed backup
  - low disk or memory
- An external watchdog covers a total outage.

---

## 7. Alternatives considered and trade-offs

| Decision | Chosen | Rejected | Why |
|---|---|---|---|
| Messaging backbone | Postgres job queue (Procrastinate) | Kafka, Redis | Our volume (thousands of events/day) doesn't justify Kafka's operational cost. The queue sits behind an interface so it can be swapped later (D-004) |
| Architecture | Modular monolith, multiple containers | Microservices | One developer, one server. Module boundaries keep a later split possible |
| Graph store | Apache AGE inside Postgres | Neo4j Community, NebulaGraph, JanusGraph, Memgraph | One database to back up, and new link types need no schema change. Neo4j would be a separate system with advanced features only in its paid edition; Nebula and Janus are overkill at our scale; Memgraph is not OSI-licensed (D-020) |
| Time series | Native Postgres partitioning | TimescaleDB | TimescaleDB's key features are TSL (source-available), so excluded by D-007 |
| Hosting | AWS EC2 1-year plan | Hetzner (US), home server | Hetzner US prices rose to about $38/month. AWS offers instance roles, Parameter Store and reliability at about $20–24 (D-069) |
| Language model | Claude Haiku + Opus (paid API) | Self-hosted open model | A small server can't run a good model at acceptable speed (D-038) |
| Frontend | React + TypeScript PWA | Server-rendered pages, native app | Multi-user product and reuse; the API-first backend keeps the frontend replaceable (D-078) |
| Spending base | Firefly III (AGPL) + our own cleaning | Building budgets ourselves; Ghostfolio | Mature budgets, rules and reports; our C2 copy keeps it replaceable (D-065, D-076) |
| Bank data | SimpleFIN Bridge ($15/yr) + statements | Plaid, scraping | Read-only token, no stored passwords, supported by Firefly; Plaid is built for companies (D-097) |
| Backtesting | Own engine on DuckDB | vectorbt, backtesting.py, backtrader | vectorbt carries the Commons Clause (excluded); backtesting.py is single-asset (AGPL); backtrader is GPL and inactive; our rules are custom (D-086, D-120) |
| Performance metrics and reports | empyrical-reloaded + quantstats (Apache-2.0) | Our own code | Standard, well-tested metrics; less code to maintain (D-120) |
| SEC filings client | edgartools (MIT) behind our adapter | Our own EDGAR parser | Already parses 8-K, Form 4, 13D/G, Exhibit 21 and XBRL; replaceable (D-121) |
| Mapping XBRL tags to concepts | Built-in aliases; AI proposals only for unmapped tags, approved by the admin, then applied by code (D-134) | AI reading every filing's numbers | Code is exact and free per filing; AI is used only where labels need interpreting, and each mapping becomes a tested rule |
| Quant methods | Our own code for robust volatility, Kalman beta and gap sizing, based on published methods | Copying notebook code from Financial-Models-Numerical-Methods | That repo is AGPL-3.0; copying would put the app under AGPL while our licence is still open (D-122) |
| Alerts by phone | Hosted voice API | WhatsApp calls | Business-initiated WhatsApp calls are reportedly blocked for US numbers (D-062) |
| Domain | Free DuckDNS subdomain + Caddy (D-137) | Route 53 now | $0 now, and an easy switch later (D-074) |

---

## 8. Rollout and testing plan

### 8.1 Delivery phases (finalized in [build-plan.md](build-plan.md), D-130; the build plan wins where they differ)
| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Foundation | C0 platform, C2 schema and migrations, auth and user model, encryption, budget guard, CI | Isolation tests are green; backup and restore are proven |
| 1a. Fast alerts on holdings | C1 core sources (including the earnings calendar), C3 rules + LLM refinement + earnings signal (D-132), C5 core rules, C6 (ntfy, WhatsApp, voice, email), C7 core pages, ledger and CSV seeding | P1 end-to-end under 60 s in staging; owner UAT |
| 1b. Recommendations in use | Ledger, risk rules, dashboard v1, paper benchmark, weekly reports | The paper period starts; go-live after at least 8 weeks plus the D-131 criteria |
| 1c. Learning and discovery | C4 phase, event studies and backtests; C10 graph and discovery | First approved weight proposal; first discovery digest |
| 1d. Spending | C8 with Firefly III and SimpleFIN | One month reconciled to the cent for two users |
| 1e. Loans | C9 | A refinance analysis and one approved test message |
| 2 | Live India support, Alpaca automation (only after the D-057 criteria), native app if needed | Separate decisions |

### 8.2 Testing strategy
- **Unit tests:**
  - parsers
  - deduplication (exact and near)
  - classifiers (rule stage)
  - risk maths (sizing, stops, gap caps, caps, tax lots, wash sales)
  - quant maths (robust baseline, EWMA volatility, Kalman beta, abnormal returns, deflated Sharpe, overfitting probability, correlation clusters, bootstrap scenarios), checked against known reference values
  - alert routing (quiet time, cooldown, escalation)
  - refinance maths
  - redaction and blocking rules
- **Adapter tests:** replay recorded sample payloads per source, which also covers format changes.
- **Cross-user isolation tests (mandatory on every change):**
  - for every API endpoint and every private table, a user can't read or write another user's data unless it's shared
  - row-level security is checked directly in SQL
- **Integration tests:** the full Compose stack with fake external services (stubbed WhatsApp, voice, Claude, SimpleFIN).
- **End-to-end:** a scripted "severe news on a held stock" goes from the stream to a P1 on a test phone, and must arrive within 60 s.
- **UAT:** the owner and one household member use the system with their own profiles before anyone relies on it.
- **Paper period:** recommendations run on paper before the real-money test; automation criteria per D-057.
- **Operational drills:** a monthly restore test, and an upgrade rehearsal on a restored copy before any Postgres or AGE upgrade.

### 8.3 Deployment and rollback
- GitHub Actions builds the ARM64 images and runs the tests.
- **Deploy:** the owner runs one command (pull the images, run migrations, restart).
- **Rollback:**
  - restart with the previous image tag
  - migrations are forward-compatible (expand, then contract)
  - a backup is taken before every migration
- **Kill switches (settings, no deploy):** disable any source, channel, LLM refinement or paid feature per installation or per user.

---

## 9. Open questions
| # | Question | Blocks |
|---|---|---|
| Q7 | Can the WhatsApp Cloud API post to groups? | C6 group alerts |
| Q9 | X filtered stream on pay-per-use, and the real read cap | C1, C10 X list size |
| Q10 | StockTwits API access for new sign-ups | C1 (phase 2) |
| Q11 | Do Alpaca news and Reddit API terms allow personal use? | Answered: Alpaca yes; Reddit dropped (D-128) |
| Q12 | Claude prices and actual story volume | C3 budget |
| Q14 | Voice-service and phone-number prices | C6 P1 calls |
| Q15 | AWS prices, plan type, credits | C0 |
| Q16 | License for our own code before any public release | Release |
| Q17 | SimpleFIN coverage of each user's institutions | C8 setup |
