# C10: Company relationship graph and discovery

Status: **Approved** (2026-12-20) · Related decisions: D-015, D-020, D-025, D-039, D-090, D-091, D-092, D-093, D-094, D-095, D-096

## 1. Purpose
C10 has two jobs:
1. **Connect the dots.** It finds, checks and maintains links between companies: customer, supplier, partner, investor, competitor and parent/subsidiary. It uses public sources only, so news about one company can be traced to the others it affects.
2. **Discover disruptors and new markets (phase 1, D-094).** It spots technology or market themes that are accelerating, along with the companies leading or supplying them. These are surfaced as ideas to analyze.

**What C10 does not do:**
- It doesn't spread news through the graph. C3 does that (D-039).
- It doesn't calibrate link strengths. C4 does that (D-090).
- It doesn't size or approve trades. C5 does that.
- It doesn't use non-public information (D-015).

## 2. Requirements
**Functional**
- Build links from public filings, news, government contract data and open data. Every link carries a source and an evidence quote.
- Keep the graph current:
  - Add new deals within minutes of a filing or story arriving.
  - Re-check links when each new annual report (10-K) is filed.
  - Never delete links. Ended links get an end date, so the graph can be read as of any past date.
- Let the owner add, correct or end links. Manual edits win.
- Detect emerging themes and companies from several independent sources, and deliver them as a digest and as alerts.

**Non-functional**
- Scope: holdings and watchlists of all users, plus their direct neighbours: roughly 2,000–5,000 companies, fully tracked. Neighbours of neighbours are kept by name only. Scope is a setting.
- Cost: about $1–3/month for link extraction, about $1–2/month for theme tagging, and about $0.50–1/month for mixed reading of structured sources (D-096). A one-time backfill costs about $3–8 (from the reserve). To confirm with Q12.

## 3. Inputs and outputs
**Inputs**
- **C1:**
  - SEC filings: 10-K, 8-K, 13D/13G, Form 4, Exhibit 21
  - SEC full-text search (2001 onward) and XBRL company facts
  - news and press releases
  - GDELT
  - the owner's curated X list
- **USAspending.gov** and **Wikidata** (both free and open). Patents and job postings are possible later sources.
- **C2:** the company master list (for name matching) and the stored graph.
- **C4:** the approved link-type strengths.
- **C7:** the owner's link edits, review-queue decisions, and X-list approvals.

**Outputs**
- **Graph links in C2 (Apache AGE):** layer 1 facts and layer 2 impact weights (C2 4.6).
- **`link_change` events:** new, possibly ended, or ended. They go to C3 (rescoring), C6 (deal alerts) and C7 ("what changed").
- **`discovery`:** theme or company, evidence and score. It goes to C6 (the weekly digest and P3 alerts), C7 (the discovery page), C5 (ask-ticker analysis and the early-ideas bucket) and C4 (how well discoveries perform).

## 4. Data model (owned by C10, stored in C2)
| Item | Key fields |
|---|---|
| Graph link (AGE) | from/to company_id, type, direction, value or % of revenue if stated, confidence, status (active / possibly_ended / ended), valid_from/valid_to, known_at, manual_override flag |
| `link_evidence` | link id, source type (filing / press release / news / open data / manual), document ref, **evidence quote**, extracted_at, extractor version |
| `link_review_item` | proposed link, match confidence, reason, status (pending / accepted / rejected), decided_by |
| `link_edit_log` | who changed what, when, and old/new values (add-only) |
| `theme` | theme_id, name, aliases, parent theme, status (proposed / active / merged), created_by (system/owner) |
| `theme_mention` | theme_id, company_id (optional), source type, source ref, timestamp |
| `discovery` | id, theme/company, score, source types agreeing, evidence refs, liquidity check result, status, created_at |
| `x_watch_account` | handle, added_by (owner/system-suggested), status (active/suggested/rejected), track record of early calls |

**Shared and private data:**
- The graph, themes and discoveries are **shared** (D-079).
- Each user's **curated X list** and **early-ideas positions** are per user and private (D-080).
- Private companies (e.g. OpenAI) are allowed as nodes in the company master list, with no ticker and no score.

## 5. Design
### 5.1 Link sources and extraction (D-091)
| Source | Links | Base confidence | How it's read |
|---|---|---|---|
| 10-K: business, major customers (>10% of revenue), competition, risk factors | customer, supplier, competitor | High | Claude Haiku on the relevant sections only |
| 8-K Item 1.01 and contract exhibits | deal, partner, customer | High | Claude Haiku |
| 13D/13G | investor, **activist** | High | Code reads the XML numbers (holder, shares, %). Haiku reads the free text of **Item 4, "Purpose of transaction"** |
| Form 4 | insider trades | High | Code (XML) |
| Exhibit 21 | parent/subsidiary | High | Code for clean tables; Haiku as a fallback for messy formats |
| USAspending.gov | government contracts | High | Code reads the amounts, parties and agency. Haiku tags themes in the contract description (for discovery) |
| Press releases and news | deal, partner, contract win | Medium | Claude Haiku |
| Wikidata | parent company, owner, industry | Medium | Code |
| Later: patents, job postings | technology links | Low–medium | To be decided |

- **Extraction:** Claude Haiku returns structured output: *company A, company B, link type, direction, value if stated,* and **an exact quote** as evidence.
  - Links whose quote isn't found in the source text are rejected.
  - Only public text is sent (D-046).
- **Mixed reading (D-096):** code reads the numbers and exact fields, because it's precise, free and repeatable. AI reads only the free-text parts, and the evidence-quote rule still applies.
- **Activist detection (D-096):** a new 13D whose Item 4 shows activist intent (board seats, pushing for a sale, a breakup or buybacks) is scored as a **severity 3–4 event** in C3, and the holders of that stock are alerted under C6 rules.
- **Matching names to companies:** names are matched against the master list using ticker, SEC CIK, and aliases.
  - At **0.85 or above**, the link is added automatically.
  - **Below 0.85**, it goes to the **review queue** on the dashboard (same thresholds as C3). Haiku first suggests the likely company with a reason, to speed up review. It never decides alone (D-096).
- **Confidence:**
  - Filings count more than press releases, and press releases more than news.
  - Several independent sources raise confidence.
  - A single news mention has little effect until confirmed.
- **Paid supply-chain data** (e.g. FactSet Revere) can be added later as a source plug-in, with no rewrite (D-045).

### 5.2 Keeping the graph current (D-092)
- **New 8-Ks and news:** links are added within minutes of arriving.
  - A **major new deal** sends an alert to the holders of the affected stocks (P2 or P3, by size and confidence, under C6 rules).
- **New 10-K:** the company's links are re-checked.
  - A link no longer mentioned is marked **possibly ended**, and its impact weight fades over a set period.
  - A link is **ended** when the end is confirmed, e.g. by an 8-K announcing termination.
  - Links are never deleted, so the graph can be read as of any past date.
- **Owner edits win:** links that have been manually added, corrected or ended are protected from being overwritten by automatic updates. Every edit is logged.
- **Backfill at setup:** SEC full-text search (2001 onward) and past 10-K/8-Ks for the starting companies. This also builds the history that discovery needs from day one.

### 5.3 Scope (D-093)
- Fully tracked: all users' holdings and watchlists, plus their direct neighbours (about 2,000–5,000 companies).
- Neighbours of neighbours are tracked by name only, so 2-link effects still reach them (C3).
- Scope is a setting and can grow with budget (D-045).

### 5.4 Discovery of disruptors and new markets (D-094)
**Themes**
- Claude Haiku tags each story, filing section and X post with themes, e.g. "liquid cooling", "GLP-1", "small nuclear reactors". This is part of the call C3 already makes.
- New themes are proposed automatically. The owner can rename, merge or reject them.

**Acceleration signals.** Activity is compared with each theme's and company's usual level:

| Source | Signal |
|---|---|
| Graph growth | Many new links (deals, contracts, partners) around a company or theme |
| Curated X list | First mentions and fast-rising mentions by tracked accounts |
| News and GDELT | Week-over-week rise in coverage |
| SEC filings | New business lines or risk factors mentioning the theme, new 8-K deals |
| Fundamentals (XBRL) | Revenue growth speeding up |

**Protection against hype**
- **Two independent source types are needed:** a discovery surfaces only when at least 2 independent source types agree. **X alone is never enough.**
- **Liquidity filter:** below about $300M market cap or low average volume, a stock is filtered out by default (a setting).
- **Coordinated posting:** many accounts posting the same thing at the same time is flagged and doesn't count as independent.
- **Scores:** X keeps zero weight in buy/hold/sell scores (D-085). It's used to find ideas, not to rate stocks.

**Delivery**
- A **weekly discovery digest** goes out on WhatsApp, by email and on the dashboard page.
- A strong, fast-moving theme also sends an immediate **P3 alert**.
- Each item shows the theme, the leading companies, the "picks and shovels" suppliers found through the graph, and the evidence.
- **One tap on "Analyze"** runs the C5 ask-ticker report, and the company can then be added to the watchlist.

**Learning**
- Every discovery is **tracked on paper automatically**, whether or not anyone buys.
- C4 measures discovery performance by source, so the sources and X accounts that are actually worth listening to are learned over time.

### 5.5 Curated X list (D-095)
- Each user picks their own accounts: experts, founders, investors, analysts.
- The system **suggests** accounts whose early calls proved right, but only from what it has already seen, for example accounts quoted or retweeted by tracked accounts. The user approves or rejects each suggestion.
- The list size is limited by the X plan's read cap (Q9) and is a setting.

### 5.6 Early-ideas bucket (D-094, applied in C5)
- Each user has an "early ideas" bucket, **capped at 10% of the portfolio**, with **2–3% per position**. These are per-user settings.
- Buying happens in stages, with stops set by the user's risk level (C5 section 7).
- Positions in this bucket still count towards theme and single-stock caps (C5 sections 4–5).

### 5.7 Dashboard (in C7)
- **Graph view per company** (ECharts): colour shows link type, line thickness shows strength, and a time slider shows the graph as of any past date.
- **"What changed this week":** new links, possibly-ended links, and review-queue items.
- **Discovery page:** themes, companies, evidence, paper performance, and the X-list suggestions.
- **Every recommendation explains its graph path**, e.g. "*SMCI score fell: NVDA (customer, ~40% of revenue) severity-5 scandal, 1 link away.*"

### 5.8 Failures
- **An extraction job fails:** the source is retried through the job queue, and existing links are unaffected.
- **A source is unavailable** (e.g. USAspending): its links stay, and a System alert is raised if the outage lasts more than a day.
- **The model returns a quote not found in the source:** the link is rejected and logged for evaluation.

## 6. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Graph storage and queries | Apache AGE (openCypher) | Apache 2.0 | Already chosen in C2 |
| Text extraction and theme tagging | Claude Haiku 5.5, structured output, via the `anthropic` SDK | SDK: MIT; API: paid service | Already in the budget (C3) |
| Name matching | rapidfuzz plus the master list's aliases | MIT | Fast fuzzy matching |
| SEC access | EDGAR APIs and full-text search, with a dedicated contact email (D-035) | Public data | Free and complete |
| Open company data | Wikidata SPARQL | CC0 data | Parent companies and industries |
| Government contracts | USAspending.gov API | Public data | Free |
| Graph view | ECharts graph series | Apache 2.0 | Already in C7 |
| Acceleration statistics | pandas/polars, statsmodels | BSD-3 / MIT | Comparing activity with each theme's usual level |

## 7. Risks and open questions
| # | Item | Owner |
|---|---|---|
| R1 | Wrong links from model extraction. Mitigated by evidence quotes, the review queue, confidence from multiple sources, and owner edits. | C10 |
| R2 | Hype and pump-and-dump schemes in discovery. Mitigated by the two-source rule, the liquidity filter, coordination flags, and the bucket caps. | C10, C5 |
| R3 | The X read cap may limit the list size (Q9). | C1 |
| R4 | Wikidata and news name variants cause matching errors. Mitigated by aliases and the review queue. | C10 |
| R5 | Too many themes, making the digest noisy. Mitigated by ranking, a top-N setting, and owner merging. | C10 |
| R6 | Cost of the backfill and extraction, to confirm with Q12. | C0 |

## 8. Decisions made
D-091 (link sources and extraction), D-092 (keeping the graph current), D-093 (scope), D-094 (phase-1 discovery and the early-ideas bucket), D-095 (curated X list), D-096 (mixed code and AI reading, and activist detection). Earlier: D-015, D-020, D-025, D-039, D-090. See [decisions.md](decisions.md).
