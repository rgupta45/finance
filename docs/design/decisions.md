# Decision Log

New decisions go at the bottom and are never edited in place. To change a decision, add a new entry that supersedes it, and set the old entry's status to `Superseded by D-xxx`.

Format: ID, date, status, component, decision, reason, alternatives considered.

---

### D-001: Two products on one shared data platform
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** All
- **Decision:** Build (A) a trader analyst portal and (B) spend intelligence with loan refinancing. Both share storage, ingestion and alerting.
- **Reason:** Spend data informs investing decisions, and both need the same pipeline and messaging.

### D-002: The AI recommends and the owner executes
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** C5, C6
- **Decision:** The system produces recommendations, a risk/reward summary and rule-triggered alerts. The owner places every trade by hand. Exit and entry rules (stops, sizing, caps) are defined by the owner and are visible.
- **Reason:** Safety, and building trust in the signals first. An LLM must never place orders on its own judgment.
- **Alternatives:** Automatic execution. Deferred: a future decision may allow it per rule, paper trading first, with size caps.

### D-003: Loan negotiation needs approval for every message
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** C9
- **Decision:** The assistant drafts outreach, parses quotes and compares them. Nothing is sent without the owner approving that specific message.
- **Reason:** These messages carry highly sensitive personal financial data, and they are outward-facing.

### D-004: Event-driven architecture without Kafka at the start
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** C0, C1
- **Decision:** Use the event-driven pattern with a lightweight queue behind an interface. Kafka is not used at the start.
- **Reason:** The volume is one user and hundreds of tickers, which means thousands of events a day. Kafka's operating cost isn't justified at that volume. The interface keeps a later migration cheap.
- **Alternatives:** Apache Kafka. Revisit if sustained volume or the number of consumers outgrows a simple queue.

### D-005: Separate the fast path from the slow path
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** All
- **Decision:** The fast path (shock news or price anomaly → alert in under 1 minute) is separate from the slow path (research, regime, factors, discovery, in batch).
- **Reason:** The two paths need different trade-offs: latency for the fast path, and correctness and completeness for the slow path.

### D-006: Build the fast path for holdings first
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** Roadmap
- **Decision:** The first deliverable is fast event alerts on current holdings. Discovery and factor research come later.
- **Reason:** It directly addresses missed shock events, such as a headline taking hours to reach the owner, and it delivers value quickly.

### D-007: Open-source software only
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** All
- **Decision:** Every software component must be under an OSI-approved open-source license.
- **Implications:** Source-available licenses do not qualify. Examples: BSL (Redpanda), the RSAL/SSPL editions of Redis (we prefer Valkey, which is BSD), and TimescaleDB's TSL-licensed features (we use only Apache-licensed features or plain Postgres). Each license gets checked when a component is chosen.
- **Open:** Data sources are not software. Free versus paid data is still open (Q5).

### D-008: Markets: US and India
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** C1, C2, C5
- **Decision:** Support both US and Indian markets: multi-currency (USD and INR), multiple exchanges, and different trading hours.

### D-009: Read-only access first
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** C1, C8
- **Decision:** Integrate through statements, exports and read-only APIs. No credentials that can write to brokerage or bank accounts.

### D-010: Reuse existing Claude skills where they fit
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** Tooling
- **Decision:** A curated set of skills is installed in `.claude/skills/`. From tradermonty/claude-trading-skills (MIT): trading-skills-navigator, backtest-expert, portfolio-manager, position-sizer, trader-memory-core. From OneWave-AI/claude-skills (MIT): financial-parser, statement-extract-and-prove, bookkeeping-close.
- **Notes:** `trader-memory-core/scripts/thesis_store.py` uses `exec` to load its own state file; review it before use on real data. These skills assume US markets, so India support is ours to build.

### D-011: Iterative design process
- **Date:** 2026-12-15 · **Status:** Accepted · **Component:** Process
- **Decision:** Design one component at a time, with back-and-forth until it is aligned. Record each decision here. Mark the component Approved in `00-overview.md`, then move on. The overview closes when every component is Approved.

### D-012: Alert channels: ntfy, official WhatsApp, and email
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6, C7
- **Decision:**
  - **ntfy** phone app for urgent push. It is open source, has priority levels, and can bypass Do Not Disturb.
  - **WhatsApp through Meta's official Business Cloud API** for flash messages that say what to do. This needs a dedicated bot number. Messages the bot starts use pre-approved templates and cost a small amount per message. Messages go to the owner's own number; group posting is to be verified in C6.
  - **Email** for digests and summaries.
  - Later, the C7 dashboard becomes an installable web app (PWA) with push. No native mobile app in phase 1.
- **Reason:** These are the fastest native phone notifications available without building an app. WhatsApp is the owner's main messenger.
- **Alternatives:** Unofficial WhatsApp libraries (whatsapp-web.js, Baileys) were rejected because they break WhatsApp's terms and the number can be banned. Telegram was not chosen. SMS was not chosen because of its cost.
- **Note:** WhatsApp and email are third-party services. Our own code stays open source (D-007).

### D-013: Runtime: always-on Linux cloud VM
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C0
- **Decision:** Run on a small, always-on Linux cloud VM using only open-source software.
- **Reason:** The fast path needs 24/7 uptime. A Mac misses events while it is asleep or off.

### D-014: Data budget: free first, paid later
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1
- **Decision:** Start with free data sources. Add paid feeds only where free data proves too slow or thin.
- **Candidates to evaluate in C1:** Alpaca, Finnhub, Tiingo, FMP, EODHD and Benzinga for the US. Broker APIs, TrueData and Global Datafeeds for India.

### D-015: New component C10, a continuously maintained company relationship graph
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C10
- **Decision:**
  - Build a graph where nodes are companies and edges are customer, supplier, partner and investor links.
  - Each edge carries its source, a confidence level (filing > press release > news), and start and end dates.
  - Ended deals are closed, not deleted, so the graph can be read as of any past date.
  - Daily updates come from new filings and news. The owner can add or correct edges by hand.
- **Sources (public only):** SEC 10-K (customers above 10% of revenue), 8-K Item 1.01, press releases and transcripts, USAspending.gov, patents, job postings, GDELT co-mentions, and NSE/BSE announcements. No MNPI (material non-public information).
- **Reason:** The edge is in connecting deals to their second-order beneficiaries, for example a large compute deal pointing to chip and power suppliers.
- **Sequencing:** C10 is designed after the fast path.

### D-016: Brokerages: US only for now
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C5
- **Decision:** Holdings are at Robinhood, IBKR, Fidelity and Schwab. There is no India account yet, so India is watchlist and research only. This refines D-008.

### D-017: Holdings are tracked as a trade ledger with chat capture and a monthly comparison
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C5, C6
- **Decision:**
  1. A one-time CSV export from each broker sets the opening positions.
  2. Trades are captured through WhatsApp chat.
     - The owner can message a trade in free text, for example "bought 10 NVDA at 180 in Schwab".
     - Recommendation messages carry action buttons: *Done as suggested*, *Done – different qty/price*, and *Skipped*. Tapping one records the trade, or the decision not to trade.
     - The bot always replies with a confirmation so mistakes can be corrected.
  3. The system applies splits and dividends itself, so the comparison doesn't flag false differences.
  4. A monthly CSV upload is compared against the ledger, and every difference is listed for the owner to resolve.
  5. Taken and skipped recommendations feed a record of how recommendations performed (reusing `trader-memory-core`).
  6. No screen scraping and no broker passwords stored (D-009).
- **Alternatives:** Parsing broker emails and the IBKR Flex or Schwab API feeds were not chosen now; they can be added later.

### D-018: PostgreSQL as the main store, DuckDB for research
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2
- **Decision:** PostgreSQL holds all live data. A nightly export writes Parquet snapshots, which DuckDB queries for backtests and research.
- **Reason:** One reliable open-source system for live data, with research kept off the live database.

### D-019: Company master list with one internal ID per company
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2
- **Decision:** Each company gets one permanent internal `company_id`. Every ticker and listing, identifier (ISIN, CIK, NSE code, …) and name variant maps to it.
- **Reason:** News, prices, holdings and the graph must all point at the same company.

### D-020: Apache AGE as the graph database
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C10
- **Decision:** The relationship graph lives in Apache AGE (Apache 2.0), an extension inside the same Postgres. New link types can be added without schema changes.
- **Alternatives:** Neo4j Community (a separate system, with advanced features in the paid edition), NebulaGraph and JanusGraph (overkill at our scale), Memgraph (not OSI-licensed).

### D-021: Point-in-time storage
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2
- **Decision:** Fact tables record when each fact was true (valid dates) and when we learned it (known dates). Corrections add new rows and never overwrite old ones.
- **Reason:** Backtests must not see the future.

### D-022: Price detail and an automatic watch list
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C1
- **Decision:**
  - Daily prices for all tracked listings.
  - 1-minute prices only for the automatic watch list: current holdings, listings fully sold within the last 30 days, and the owner's manual watchlist.
  - New holdings join the list automatically with no action from the owner.
  - No tick-by-tick data.
- **Reason:** Alerts within a minute don't need tick data. Keeping sold stocks for 30 days catches buy-back chances.

### D-023: Add-only event log and trade ledger
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2
- **Decision:**
  - Events keep both the raw and the normalized payload, and are never edited. Re-scoring adds new score rows.
  - The trade ledger is add-only: openings, buys, sells, splits, dividends and corrections.
  - Holdings are calculated from the ledger, and each monthly CSV comparison is stored.

### D-024: Retention: keep everything
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2
- **Decision:** Keep all data. Raw social-media payloads are summarized after 90 days.

### D-025: Buy/hold/sell scoring in three layers
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C3, C10
- **Decision:**
  1. Links are facts: type, direction, strength, confidence, source, dates.
  2. Impact weights sit on links: how strongly news about one company affects the other (0–1), and whether it's good or bad.
  3. Company scores hold `p_buy` / `p_hold` / `p_sell` (summing to 1), with the risk/reward and the explanation behind them.
  News propagates along links using the impact weights and updates connected companies' scores. The propagation logic is designed in C3.
- **Reason:** It keeps facts separate from judgements, so changing a risk level doesn't require rewriting links.
- **Alternatives:** Buy/hold/sell scores directly on each link. Rejected because it mixes facts with opinions.

### D-026: Risk levels
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C5
- **Decision:** Levels are safe (0.2), balanced (0.5), aggressive (0.8), or a custom value from 0 to 1. There is one portfolio default, which a per-company setting overrides. The level controls minimum risk/reward, volatility penalty, position size and stop tightness; exact values are defined in C5.

### D-027: Confidence threshold for matching company names
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C2, C3
- **Decision:** Each match from news text to a company carries a confidence score. Matches below the threshold are held for owner review instead of triggering alerts. Owner corrections are saved as new aliases. The threshold value is set in C3.

### D-028: Reducing look-ahead bias from free data
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C2, C4
- **Decision:**
  1. Use SEC EDGAR filing dates as the "known" date for US fundamentals.
  2. Store our own point-in-time snapshots from day one.
  3. Where the filing date is unknown, treat a number as known 45 days after quarter end, or 90 days after year end.
  4. Keep delisted companies, to avoid survivorship bias.
  5. Label each backtest result with its data quality: "point-in-time" or "estimated".
- **Reason:** Free sources don't keep point-in-time history. These measures reduce the bias but do not eliminate it.

### D-029: Encrypted off-server backups with restic to Cloudflare R2
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C0, C2
- **Decision:** Every night, `pg_dump` and the Parquet snapshots are backed up with restic (BSD license). restic encrypts the data before upload. The destination is Cloudflare R2. The backup keys are stored outside the VM too, and a restore is tested monthly.
- **Reason:** Free up to 10 GB, which covers years at our volume, and no fee to download a restore. The storage provider only ever sees encrypted data.
- **Alternatives:** Backblaze B2, Hetzner Storage Box, S3 Glacier Deep Archive, Google Drive.

### D-030: Accounts are Robinhood and Fidelity individual, with holdings uploaded by hand
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C5
- **Decision:** The accounts in scope are a **Robinhood individual** account and a **Fidelity individual** account, both taxable. IBKR and Schwab are not held. This refines D-016. The owner uploads the opening holdings CSVs and the monthly CSVs by hand (D-017).
- **Implications:**
  - Neither broker has an official read-only stock API, so CSV upload plus WhatsApp trade capture is the full integration.
  - Taxable accounts mean C5 must account for short-term versus long-term capital gains.
  - C5 must also apply the **wash-sale rule**: selling at a loss and buying back within 30 days disallows the loss. This interacts with the 30-day buy-back watch window (D-022).

### D-031: Phase-1 data sources
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - **News:** Alpaca news stream (Benzinga) as the main fast source, plus press-release feeds and Finnhub.
  - **Prices:** Alpaca free 1-minute and daily prices.
  - **SEC EDGAR:** 8-K and Form 4 every minute, XBRL fundamentals, 13F.
  - **Social:** X/Twitter (curated, capped per D-036), Reddit, Bluesky.
  - **Other:** GDELT, FRED, SEC ticker list and OpenFIGI, and NSE/BSE end-of-day files for the India watchlist.
- **Alternatives:** StockTwits is deferred until its API access is confirmed (Q10). Paid news wires are deferred (D-014).

### D-032: Three ingestion modes, one adapter per source, two timestamps
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - Data arrives by live stream, polling, or nightly batch.
  - Each source has its own adapter behind a common interface, producing the standard event shape.
  - Every event records the source's publish time and our receive time, in UTC.

### D-033: Deduplication rules
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - **Exact duplicates:** a SHA-256 fingerprint over normalized text plus company and date, and a separate fingerprint of the cleaned-up link. Short texts are never merged on the fingerprint alone.
  - **Near-duplicates:** MinHash similarity of at least 0.8, within 48 hours, same company, and matching key numbers and names.
  - When unsure, don't merge. Merges are reversible links, not deletions. The first arrival is kept. A copy that adds new facts re-alerts.
- **Reason:** A missed merge only causes a duplicate alert, while a wrong merge could hide a real story. Real SHA-256 collisions are not a practical risk; the real risk is text normalization, which the company and date fields address.

### D-034: Source reliability and the silent-source alarm
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C6
- **Decision:**
  - Each source has an expected heartbeat that knows about trading hours. Silence beyond its threshold sends an ntfy alert to the owner.
  - Reconnects use backoff, and missed items are backfilled after a reconnect.
  - Rate limits and terms of service are respected. No forbidden scraping.

### D-035: A dedicated email for the SEC contact, and all secrets kept outside git
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C0
- **Decision:**
  - The SEC requires a contact email on every request. The system uses a new email address created only for this project, never the owner's personal email.
  - That address and all API keys are stored in secret configuration on the VM, never in the repository.

### D-036: X/Twitter is included, with a hard $50/month cap
- **Date:** 2026-12-16 · **Status:** Superseded by D-044 · **Component:** C1
- **Decision:**
  - Read X through its pay-per-use API, reading only curated trusted accounts plus filtered cashtags.
  - The code enforces a hard cap of $50 a month, roughly 300 posts a day at about $0.005 per post read.
  - Start with X's free credits for new accounts, where they are available.
- **Reason:** X often carries breaking news first. Reading everything would cost hundreds of dollars a month.
- **Note:** The pricing comes from third-party sources. Confirm it in the X Developer Console (Q9).

### D-037: Signal types are plug-ins, and new ones start with zero weight
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3
- **Decision:**
  - Every signal type is a module with one interface. A signal record carries type, company, strength, direction, confidence, half-life, explanation, and the events it came from.
  - Phase 1 has news severity, price/volume shock, filing signals, trading halt, social surge, and corroboration.
  - New signal types are added by registering a module.
  - **A new signal type starts with weight 0** in buy/hold/sell until C4's backtests show it works.
  - The category list and severity scale are settings.

### D-038: News is classified in two stages: rules, then Claude Haiku, with Opus for severe stories
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3
- **Decision:**
  - Instant rules (keywords, SEC item codes, halt codes) give a provisional result in under 1 second.
  - **Claude Haiku 5.5** refines every story. **Claude Opus 5.5** gives a second look to stories rated severity 4–5.
  - Models are called through the Claude API, which is separate from the owner's Pro subscription.
  - Only public text is sent; no holdings or personal data.
  - If the API is down or its cap is reached, the rules result stands and is marked "not refined".
- **Reason:** Good quality at about $15/month.
- **Alternatives:** A self-hosted open-weights model (Mistral or Qwen, Apache 2.0). Rejected because it is too slow and too weak without a GPU, and a GPU server costs far more. Rules only was also rejected, because it misses nuance.
- **Note:** The Claude API is a paid third-party service, like WhatsApp and X. Our own code stays open source (D-007).

### D-039: Graph propagation rules
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3, C10
- **Decision:**
  - Signal effects spread **at most 2 links** from the company in the news.
  - The effect is the signal's strength × the link's impact weight, halved at each link. Effects below a minimum strength are dropped.
  - Each link type has its own rule, as a setting. For example, a supplier shock passes on to customers in the same direction, while a competitor link reverses the direction.
  - Each propagated signal records its full path for explanation.

### D-040: Buy/hold/sell scoring in phase 1
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3, C5
- **Decision:**
  - Recent signals are combined using fixed weights per signal type, multiplied by confidence and faded by half-life. The result becomes `p_buy`, `p_hold` and `p_sell`.
  - A wide hold zone stops noise from flipping recommendations.
  - The company's risk level is applied (the parameters are in C5).
  - Every score stores an explanation.
  - C4 later replaces the fixed weights with weights learned per market phase.

### D-041: The company-name matching threshold is 0.85, with an "unconfirmed match" alert for severe stories
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3, C6
- **Decision:**
  - At confidence ≥ 0.85, a story is linked to the company.
  - At 0.6–0.85 with severity 4–5, it alerts anyway, marked "unconfirmed company match".
  - Otherwise it goes to the owner's review queue, and the owner's corrections become new aliases.
  - All threshold values are settings. This refines D-027.
- **Reason:** A severe story should never be held back silently just because the company match is uncertain.

### D-042: Exchange trading halts are added to C1 sources (amends D-031)
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C3
- **Decision:** Add an adapter for the free Nasdaq and NYSE trading-halt feeds, polled every minute. A halt always produces a high-severity signal.
- **Reason:** A halt is often the earliest sign of major news.

### D-043: The whole app costs at most $50 a month, with a cap per service and a budget guard
- **Date:** 2026-12-16 · **Status:** Partly superseded by D-070 (the total and the server line) · **Component:** All (enforced in C0)
- **Decision:**
  - Total monthly cap is **$50**. Server about $10, Claude API $15, WhatsApp $5, X $15, reserve $5.
  - A budget guard tracks spending per service and alerts through ntfy at 80% of any cap and at 80% of the total.
  - When a cap is reached, that service falls back:
    - Claude falls back to rules only.
    - WhatsApp falls back to ntfy and email.
    - X pauses until the next month.
  - **All caps, and the X reading modes, are settings.** They can be raised later without changing the app.
  - **Review after 3 months**, using data on which source reported each story first, and by how many minutes. Raise to about $100 only if that data shows the extra spend helps.
- **Reason:** Spending must earn its place, just as signals earn their weight.

### D-044: X runs at $15 a month on a curated account list (supersedes D-036)
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - Cap of **$15 a month**, about 100 posts a day at about $0.005 per post read.
  - It reads 40–60 curated accounts: holdings' official and investor-relations accounts, their executives, about 10–15 top financial journalists and wire services, and regulators. New holdings propose their official and executive accounts for the owner to confirm.
  - Each account is checked every 1–2 minutes for posts newer than the last one seen. The live stream is used instead if it's available on pay-per-use (Q9).
  - The daily allowance gives priority to holdings over journalists, and unused allowance carries over within the month.
  - **Extra reading on events:** when a holding has a high-severity signal, up to $1 from the reserve can be spent searching X for that company over the next hour.
  - Broad cashtag monitoring is a setting that is turned off now, and can be turned on along with a higher cap later.
- **Reason:** It fits the $50 total while keeping the most valuable part of X: official and executive accounts and top journalists.

### D-045: Budget-agnostic architecture
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** All
- **Decision:** Raising budgets or adding data must never require rewriting the app. Specifically:
  - Caps, reading modes and thresholds are **settings**.
  - New sources are **C1 adapters**.
  - New signals are **C3 plug-in modules** that start with weight 0.
  - A bigger server is an infrastructure change only.
  - Every component design must follow this rule.
- **Reason:** More spending should mean more data points, and better decisions through the weights signals earn, not engineering work.

### D-046: Claude personalizes from anonymized portfolio context; code does all the maths
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C3, C5, C6
- **Decision:**
  - **C3 classification stays holdings-free.** Claude sees only public text.
  - **For personalized recommendations (C5/C6),** Claude gets anonymized context: tickers, % of portfolio, gain/loss %, holding period, account type (taxable), risk level, sector exposure, the owner's buy reason (thesis), and the figures the code calculated. It **never** gets account numbers, dollar amounts, names or broker details.
  - **The code does all calculations:** percentages, tax dates, wash-sale windows, risk/reward. Claude only writes the explanation.
  - **Claude does no web search or research of its own.** It uses only the data the app supplies, so every fact traces back to a stored event.
  - Claude is told to use only the figures given. The code checks that numbers in Claude's output match the inputs. On a mismatch, the alert falls back to plain template text.
  - Before this goes live, check Anthropic's terms for API data handling and retention.
- **Reason:** Position size, tax situation and the owner's thesis decide what an event means for the owner. Language models aren't reliable at exact arithmetic. Keeping Claude to supplied data keeps alerts fast, cheap and traceable.
- **Later:** Web research on severe events could be added as a plug-in (D-045). It is not in phase 1.

### D-047: Long-term holding style by default
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - Every holding is long-term by default.
  - A wide review alert fires 25% below the peak, and means "check your buy reason", not "sell".
  - No profit-trimming at targets. Severe news always alerts.
  - Trade style (a trailing stop of about 2× ATR, plus trims) can be set per holding, and is off by default.
- **Reason:** The owner is a long-term, buy-the-dip investor. Tight stops would trigger taxes and push the owner out of conviction holdings.

### D-048: Theme and exposure caps that move with evidence
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5, C4, C10
- **Decision:**
  - Exposure is measured by theme, by sector, and by groups of stocks that move together.
  - The base cap is 35% per theme or group, rising by up to **+25 points (to 60%)** while a theme is strong.
  - Theme strength is an evidence score: trend, growth, deal flow, market phase.
  - The core/satellite target is a setting, starting at 0%.
- **Reason:** It lets the portfolio lean into strong industries such as AI, and gives a rule-based signal to scale down as they fade, without predicting tops.

### D-049: Single-stock cap of 15%, with gradual rebalancing
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - The single-stock cap is 15%.
  - When over any cap: **no forced sales of profitable positions**. New money and dip-buys go to under-weight areas, and trims are suggested only when tax-efficient.
  - Severe news overrides this.
- **Reason:** The owner is more than 70% in tech, holds large profits, and doesn't want to sell winners just to rebalance.

### D-050: Dip-buying rules
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - Buy in stages: ⅓ each at −10%, −20% and −30%.
  - Prefer market-wide dips. For company-specific bad news, wait until the story clarifies.
  - Never break a cap.

### D-051: Risk/reward method and sizing for new buys
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - The stop is volatility-based (a multiple of ATR, set by risk level).
  - The target is an independent price level (recent high by default). The method can be swapped and is tested in C4.
  - The ratio must meet the risk level's minimum.
  - The size is the smaller of "lose at most 1% of the portfolio at the stop" and the caps.
  - The initial risk-level settings are to be confirmed (Q13).

### D-052: Tax checks on every sell suggestion
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - Every sell suggestion shows short-term or long-term status per lot, and the gain realized.
  - Near the long-term mark, the suggestion is to wait or trim unless the news is severe. Severity 5 overrides tax.
  - A wash-sale warning applies across both accounts.

### D-053: A buy reason (thesis) captured for every holding
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5, C6
- **Decision:**
  - A one-line buy reason is captured over WhatsApp for every holding and every new buy.
  - News that threatens the thesis gets higher priority.
  - Reuses `trader-memory-core`, after reviewing its use of `exec`.

### D-054: Backtest the current approach against the new rules before relying on them
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C4, C5
- **Decision:** C4 backtests the owner's current buy-the-dip approach against the C5 rules on the actual holdings, including taxes and missed rebounds, and compares both with a benchmark. This happens before the owner relies on the rules.

### D-055: A permanent paper benchmark portfolio, with a weekly report
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5, C4, C6
- **Decision:**
  - The system trades $1,000 of pretend money automatically, through Alpaca's free paper account, following every recommendation.
  - It **runs permanently** as a "what could have been earned" benchmark.
  - A weekly email report (plus a detailed monthly one) compares paper, real test, the main portfolio, QQQ and the S&P 500.

### D-056: A real $1,000 test portfolio, placed by the owner
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:**
  - A separate $1,000 real-money portfolio, with its own settings (e.g. trade style, more aggressive risk level).
  - The owner places the trades by hand, based on the system's suggestions and alerts. D-002 still applies.
  - It is tracked separately from the main holdings.

### D-057: Criteria for moving the real test to Alpaca automation
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C5
- **Decision:** All of the following are required:
  - at least 6 months of real-test results
  - it beat the benchmark after costs and taxes
  - its largest drop was no more than 20%
  - the owner's explicit approval at the time, logged as a new decision
  Automation is then limited to a separate, capped Alpaca account.
- **Reason:** This is the "per rule, paper first, with size caps" path that D-002 left open, gated on evidence rather than a gut call.

### D-058: Ask about any stock or ETF over WhatsApp
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C1, C3, C5, C6
- **Decision:**
  - The owner messages a ticker and gets buy/hold/sell with reasons, risk/reward, fit with caps and tax, and a suggested size, within 1–2 minutes.
  - Untracked tickers are pulled in on demand.
  - ETFs are scored from their holdings, using free SEC N-PORT filings, and the reply shows the overlap with what the owner already holds.
  - Claude writes the reply from the app's data only (D-046).
- **Amends C1:** adds on-demand backfill for untracked tickers, and SEC N-PORT as a source.

### D-059: Four urgency levels and their channels
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - **P1 Critical** goes out at any time, as a phone call, ntfy at max priority, WhatsApp and email.
  - **P2 High** goes out as ntfy high and WhatsApp, and is held during quiet time.
  - **P3 Info** goes into the morning email digest.
  - **System** messages go out as ntfy normal, at any time.
  - The mapping from triggers to levels is a setting.

### D-060: Controls on alert volume
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - One alert per story per company, with updates going to the same alert.
  - Escalation to a higher level is always allowed.
  - Alerts of the same type on the same company within 30 minutes are merged.
  - P2 is limited to about 5 an hour, with the rest bundled.
  - The `mute` command never silences P1.

### D-061: Quiet time follows the market, not the owner's time zone
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - Quiet time is the US overnight session (8 pm–4 am ET), weekends and exchange holidays, using an exchange calendar.
  - Held P2 alerts are delivered when pre-market opens at 4 am ET.
  - P1 always breaks through.
  - India watchlist items follow NSE hours.
- **Reason:** Alerts matter when the owner can act on them.

### D-062: Phone calls for P1, and acknowledgement
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - For P1 only, a hosted voice service (Twilio-type) calls the owner and reads the alert. Pressing 1 acknowledges it, as does any button press or reply.
  - If a P1 isn't acknowledged within 10 minutes, it repeats once through ntfy and a second call, plus an "unacknowledged" email.
  - The cost, about $1–2/month plus cents per call, comes from the reserve.
- **Alternatives:**
  - WhatsApp calls. Rejected: business-initiated calls are reportedly blocked for US business numbers, and the call permission lapses after unanswered calls (from third-party sources).
  - Self-hosted Asterisk or FreeSWITCH. Not chosen: more setup and upkeep.
  - Calls for P2 as well. Rejected as too intrusive and costly.
- **Note:** The voice service is a paid third-party service. Our code stays open source (D-007).

### D-063: WhatsApp templates, fallback, commands, and owner-only access
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - Outside WhatsApp's 24-hour window, alerts use a small set of pre-approved templates.
  - The channel falls back to ntfy and email when WhatsApp fails or its cap is reached.
  - Incoming messages: trades (parsed by Claude Haiku and confirmed back), buttons, ticker questions, buy reasons, and the commands `status`, `budget`, `mute` and `more`.
  - **Only the owner's phone number is accepted.** Messages from other numbers are ignored and logged.

### D-064: Scheduled messages
- **Date:** 2026-12-16 · **Status:** Accepted · **Component:** C6
- **Decision:**
  - A morning digest email before pre-market: P3 items, overnight developments, earnings dates, and positions over caps.
  - A weekly performance email, with a detailed monthly report (D-055).

### D-065: Reuse Firefly III as the base for spend tracking (C8)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C8, C9
- **Decision:**
  - Self-host Firefly III (AGPL-3.0) for categories, budgets, rules and reports.
  - We build statement extraction (`statement-extract-and-prove`), deduplication across cards, and detection of card payments and transfers. Clean transactions are sent through Firefly's API.
  - **Our own copy of every transaction stays in C2,** so Firefly can be replaced.
  - The details are finalized in the C8 design.
- **Reason:** It removes most of the budgeting and reporting build, at $0. See [reuse-review.md](reuse-review.md).

### D-066: Evaluate Ghostfolio for portfolio views when designing C7
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C7, C0
- **Decision:** Ghostfolio (AGPL-3.0) is a candidate for ready-made portfolio views, fed one way from our ledger. Adopting it is decided in C7, and its memory and Redis/Valkey needs are checked in C0.

### D-067: Borrow ideas from CloseNotice and stock-news-alert, without copying code
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C1, C3, C6
- **Decision:** Reimplement the useful ideas: the "Insufficient Data" prompt guard, fund-level aggregation, a paced watchlist poller, a duplicate cache with expiry, an urgency filter, and audio voice notes. No code is copied.
- **Reason:** CloseNotice's repo has no license file. stock-news-alert is TypeScript and built on proprietary services.

### D-068: TradingAgents is not used as a building block
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C5
- **Decision:** TradingAgents is not used in the system. It is a TypeScript command-line tool that depends on Tauric's data API. Its tool list serves as a checklist for the ask-about-any-ticker feature (D-058).

### D-069: Production on AWS EC2, development on the Mac
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0 (refines D-013)
- **Decision:**
  - **Production:** an AWS EC2 `t4g.medium` (4 GB, ARM) in us-east-1, on a 1-year plan. Estimated at about $20–24/month including disk and IP address (Q15). The disk is encrypted, and the server is resized if Ghostfolio is adopted.
  - **Development:** the owner's Mac with Colima, running the same images and compose file.
- **Reason:**
  - The Mac can't run P1 alerts reliably, because of sleep and travel.
  - Hetzner's US 4 GB price rose to about $38/month in 2026.
  - AWS gives stronger account security, a free way to handle secrets without stored keys (D-071), and starting credits.
- **Alternatives:**
  - Hetzner Europe (about $7–10). Cheaper, but the owner preferred AWS.
  - AWS Lightsail ($24 flat, no yearly discount, and as far as known no instance roles).
  - The Mac, or an always-on home machine.

### D-070: The budget rises to about $65 a month for the AWS server (supersedes part of D-043)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** All
- **Decision:**
  - The total monthly cap becomes **about $65**: AWS server about $20–24, Claude API $15, WhatsApp $5, X $15, reserve $5, domain about $1.
  - Everything else in D-043 stays the same: per-service caps, fallbacks, the 80% alerts, and the 3-month review.

### D-071: Secrets in AWS Parameter Store, read through an instance role; recovery keys in a password manager
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0 (replaces the sops + age proposal)
- **Decision:**
  - The app's secrets are stored as `SecureString` values in SSM Parameter Store, standard tier (free). The server reads them through an EC2 instance role, so no AWS keys are stored on it.
  - The owner keeps recovery keys in a **free password manager** of their choice (e.g. Bitwarden): the AWS login and multi-factor recovery codes, the restic password, the R2 keys, and a copy of the database encryption key.
- **Alternatives:** AWS Secrets Manager (about $0.40 per secret per month). sops + age (fine, but unnecessary on EC2).

### D-072: Layers of encryption
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0, C2
- **Decision:**
  - Sensitive data (holdings, transactions, loan details) is encrypted by the app with **AES-256-GCM** before storage. The key lives in Parameter Store and is never stored in the database.
  - AWS disk encryption is on, restic encrypts the backups, and all traffic uses TLS.

### D-073: Platform operations
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0
- **Decision:**
  - **Packaging:** one `docker compose` file: Postgres with AGE, Python workers, scheduler, ntfy, Caddy, Firefly III.
  - **Network and access:** a domain (about $1/month) with Caddy HTTPS. A firewall that opens only HTTPS, plus SSH from the owner's IP. SSH keys only. Multi-factor login on the AWS account, and the root user not used day to day.
  - **Patching and webhooks:** automatic security updates. Every webhook is checked for its signature.
  - **Jobs and spending:** Procrastinate for jobs and schedules. One budget checkpoint for all paid calls.
  - **Watchdog:** healthchecks.io, which the server checks in with every minute.
  - **Deployment:** GitHub Actions runs the tests, and deployment is one command.
  - **Upgrades:** the latest backup is restored to a test copy before any Postgres or AGE upgrade, and their versions are pinned together. This closes C2's R1.
  - **Logs and time:** logs are kept 30 days, and UTC is used internally.

### D-074: Free web address now (Caddy plus a deSEC subdomain), Route 53 later (amends D-073)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0
- **Decision:**
  - The app is reached at a **free deSEC subdomain** (e.g. `myfinance.dedyn.io`), at $0.
  - **Caddy** (free, Apache 2.0) handles HTTPS with free automatic certificates, and routes traffic to the webhooks, ntfy and Firefly III.
  - This replaces the "domain at about $1/month" in D-073. The budget total becomes about $64.
- **Later:** our own domain on AWS Route 53, at about $1.70/month for domain plus DNS. This is a two-way door: switching only updates Caddy and the WhatsApp and voice webhooks.
- **Risk:** the free subdomain service has no guarantees. An outage affects incoming messages, but not outgoing alerts.
- **Alternatives:**
  - DuckDNS (free, run by volunteers).
  - An AWS load balancer with a free AWS certificate. Rejected, because it costs about $16+/month.
  - nginx with certbot. Works, but needs more manual setup than Caddy.

### D-075: Dashboard login: passkey, or password plus authenticator code
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C7
- **Decision:**
  - Users log in with a passkey (Face ID or Touch ID), or a password plus a 6-digit authenticator code.
  - Sessions expire, failed logins are rate-limited, and every login is logged.
- **Alternatives:** Private-network-only access (e.g. Tailscale). Not chosen, because it means extra setup on every device.

### D-076: Ghostfolio not adopted for now (resolves D-066)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C7, C0
- **Decision:** We build our own portfolio views from the ledger.
- **Reason:**
  - Our pages are mostly custom.
  - Ghostfolio needs Redis and about +1 GB of memory, which means an 8 GB server.
  - It would keep a second copy of each portfolio.
- Adopting it later remains possible (a two-way door).

### D-077: Dashboard pages in the first version
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C7
- **Decision:**
  - First version: Home, Portfolio, Alerts, Review queue, Test portfolios, Settings, and System (admin only).
  - The company page comes later.
  - Spending links to Firefly III at first.

### D-078: An API-first Python backend with a React + TypeScript frontend
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C7
- **Decision:**
  - The backend is FastAPI and exposes a JSON API. All business logic lives in the backend.
  - The frontend uses React, TypeScript and Vite, with ECharts and Lightweight Charts for charts.
  - It is installable on phones (PWA) and mobile-first.
- **Reason:** Family use and a possible public release call for a rich, app-like interface. Keeping the logic API-first makes the frontend replaceable without a backend rewrite.
- **Alternatives:** HTMX (faster to a first version, but the screens would be rebuilt for multiple users later). Streamlit (weaker on login and on phones).

### D-079: Multi-user from day one (amends C2, C5, C6 and D-063)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** All
- **Decision:**
  - The app serves several users from day one: the owner, then spouse, siblings and parents. Users have the roles Admin and Member, and can be grouped into households.
  - **C2:** every portfolio, ledger entry, alert, score override, setting and review item carries a `user_id`. Users can be grouped by `household_id`.
  - **C5:** risk levels, caps, holding styles, buy reasons, watchlists and the paper and test portfolios are **per user**.
  - **C6:** alerts are routed **per user**: their own phone number, channels and quiet-time settings. "Only the owner's number" (D-063) becomes "only registered users' numbers, each mapped to its user". Messages from unknown numbers are ignored and logged.
  - Market data, signals and company scores are **shared** across users. Personalization happens in C5 and C6.
- **Reason:** The owner's wife, siblings and parents will use the same app with their own profiles. Doing this now avoids a rewrite later.

### D-080: Each user's data is private, with optional sharing
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C2, C7, C0 (extends D-072)
- **Decision:**
  - Each user's sensitive data is encrypted with **that user's own data key**. That key is itself encrypted by the master key in Parameter Store (envelope encryption).
  - Other users, **including the Admin**, can't view a user's data through the app unless it's explicitly shared, e.g. a read-only household view.
  - Every access to another user's shared data is logged.
- **Limitation:** The system must read data 24/7 to produce alerts, so the server can decrypt it. Someone with full control of the server could still access data. The protection applies within the app and against stolen disks or backups.

### D-081: Budget caps per user and in total
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C0, C6 (extends D-043, D-070)
- **Decision:**
  - The server and shared data sources are a shared cost.
  - Per-user usage (Claude, WhatsApp, phone calls, per-user X reading) has a **per-user monthly cap**, about $10 by default, as a setting.
  - The **overall cap** still applies.
  - The budget guard tracks, alerts and falls back per user and in total.

### D-082: Built as a reusable, self-installable product
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** All
- **Decision:**
  - No personal details or configuration in code. Everything is per installation or per user.
  - A setup guide and a one-command install (Docker Compose).
  - Each installation uses its own API keys and budget.
  - The license for our code and any public release are decided later (Q16).
- **Caution:** A hosted service giving personalized investment recommendations to the public may fall under investment-adviser regulations. Software that people install and run themselves is different. Check this before any public hosted offering. This is not legal advice.

### D-083: US markets first; live India support in phase 2 (refines D-016)
- **Date:** 2026-12-19 · **Status:** Accepted · **Component:** C1, C5
- **Decision:**
  - Phase 1 supports US accounts only, for all users.
  - **Phase 2 adds live India support** (NSE/BSE data, Indian brokers, Indian tax rules) for the owner's parents in India, once phase 1 has proven itself.
  - The data model keeps market, currency and tax jurisdiction per account from day one.

### D-084: Market phase detected by clear rules first
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4 (used by C3, C5, C6, C7)
- **Decision:**
  - A daily market phase per market: bull, bear, sideways or high-volatility.
  - It's computed after the close from free inputs: the index vs its 200-day average and slope, breadth, VIX, credit spreads and the yield curve (FRED).
  - Phase 1 uses transparent rules with confirmation days to stop flip-flopping. Thresholds are settings.
  - A statistical model (HMM, hmmlearn) is adopted only if a backtest shows it beats the rules.
- **Reason:** Rules are explainable and testable. A model is added only on evidence.

### D-085: Signal weights are earned by evidence, with guardrails and owner approval
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C3, C7 (replaces the starting weights, C3 R8)
- **Decision:**
  - Weights come from event studies: the abnormal return after past signals over 1, 5 and 20 days, per phase.
  - **Guardrails:** at least about 30 events before any weight goes above 0; walk-forward (out-of-sample) testing; shrinkage towards zero; per-signal caps; a capped change per update; updates at most monthly.
  - **The owner approves or rejects every proposed change** on the dashboard. Weight history is add-only.
  - Social signals (X, Reddit, StockTwits) stay at 0 until about 6–12 months of our own data exist.
- **Reason:** Avoids overfitting, and keeps "the system recommends, the owner decides" (D-003).

### D-086: Our own lightweight backtest engine
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4
- **Decision:**
  - The engine is built on DuckDB, Parquet and pandas/polars.
  - It reuses the live C5 rule code and follows the backtest-expert method: costs, no look-ahead, robustness checks, and comparison with QQQ and the S&P 500.
  - bt (MIT) is an optional helper. vectorbt is not used: as understood, it carries a Commons Clause and isn't OSI open source (to verify). backtesting.py (AGPL) doesn't fit portfolio-level rules.
  - **First jobs:** the owner's approach vs the C5 rules (D-054), target methods (D-051), theme strength (D-048), and rules vs HMM (D-084).
- **Reason:** Our rules (tax lots, caps, glide path) are custom. Sharing the code with live trading keeps backtests honest.

### D-087: C4 data and schedule
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C1, C0
- **Decision:**
  - **History:** SEC EDGAR, Alpaca historical prices and news, GDELT (since 2015) and FRED, all free.
  - **Schedule:** the phase nightly, event studies and weight proposals monthly, backtests on request.
  - It all runs on the existing server. Extra cost **$0**.
  - If a job fails, the last phase and the active weights stay in force, and a System alert is raised.
  - Shared weights and phases; per-user backtests are private (D-079, D-080).

### D-088: Severe events always alert; weights can't silence them
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C3, C5, C6
- **Decision:**
  - A severity 4–5 event always triggers an alert and a recommendation review, whatever its learned weight. Examples: scandal, fraud, CEO exit or death, trading halt, or financials that can't be relied on.
  - Learned weights can only fine-tune these events.
- **Reason:** Monthly weight tuning must never delay or mute an urgent, company-changing event (e.g. the NVDA CEO scenario).

### D-089: The high-volatility phase can start during the day
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C5, C6 (extends D-084)
- **Decision:**
  - Turn on fast, turn off slowly.
  - A sharp VIX jump or an index drop of more than about 3–4% in a day switches to the high-volatility phase immediately, and C5 and C6 tighten their rules.
  - Leaving that phase needs several calm days.
  - Thresholds are settings.
- **Reason:** The nightly check is too slow for a crash. Staying in the phase longer avoids flip-flopping.

### D-090: C4 calibrates graph link strengths monthly, with owner approval
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C3, C10
- **Decision:**
  - Event studies measure how related companies moved after events, per link type: customer, supplier, partner, investor, competitor.
  - C4 proposes monthly link-type strengths under the same guardrails as D-085, and the owner approves.
  - Propagation itself stays instant, using today's graph and the approved strengths.
  - C10 keeps the graph itself up to date as news and filings arrive.
- **Reason:** Graph effects should rest on evidence, not guesses, without slowing the live reaction.

### D-091: Graph links come from free public sources, each with an evidence quote
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10 (extends D-015)
- **Decision:**
  - **Sources:** 10-K, 8-K (Item 1.01 and exhibits), 13D/13G, Form 4, Exhibit 21, press releases and news, USAspending.gov, Wikidata. Patents and job postings may come later.
  - **Reading:** code reads the structured data. Claude Haiku reads text (relevant sections only) and must return an exact quote as evidence, and links whose quote isn't found in the source are rejected.
  - **Name matching:** at 0.85 or above, a link is added automatically. Below that, it goes to a review queue.
  - **Confidence:** filings count more than press releases, and press releases more than news. Several sources raise confidence.
  - Paid supply-chain data can be added later as a plug-in.
- **Reason:** Free, checkable links with a clear trail of evidence.

### D-092: Keeping the graph current
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10, C6
- **Decision:**
  - New deals are added within minutes, and a major new deal alerts holders (P2 or P3).
  - A link missing from the latest 10-K is marked "possibly ended" and fades. It's ended only when that's confirmed, and links are never deleted.
  - The owner's edits win and are logged.
  - The setup backfill uses SEC full-text search (2001 onward).
- **Reason:** Fast to add, slow to remove, and readable as of any past date.

### D-093: Graph scope
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10
- **Decision:**
  - Fully tracked: all users' holdings and watchlists plus their direct neighbours (about 2,000–5,000 companies). Neighbours of neighbours are kept by name only.
  - Private companies are allowed as nodes.
  - Scope is a setting.
- **Reason:** Manageable now, and it can grow with the budget (D-045).

### D-094: Discovery of disruptors and new markets is in phase 1 (amends D-006)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10, C5, C6, C4
- **Decision:**
  - **Themes:** Claude Haiku tags themes. Acceleration is measured across graph growth, the curated X list, news and GDELT, SEC filings, and revenue (XBRL).
  - **Protection:** a discovery needs **at least 2 independent source types**, so X alone is never enough. There's a liquidity filter (about $300M market cap, a setting), coordinated posting is flagged, and X keeps zero weight in scores (D-085).
  - **Delivery:** a weekly digest, P3 alerts for strong themes, and one-tap "Analyze" (C5 ask-ticker).
  - **Early-ideas bucket per user:** 10% of the portfolio in total and 2–3% per position (settings), with staged buying and stops. It still counts towards the C5 theme and single-stock caps.
  - **Learning:** every discovery is tracked on paper, and C4 measures performance by source.
  - Fast event alerts on holdings are still delivered first. Discovery follows within phase 1.
- **Reason:** Early themes can be very profitable. The owner wants them from the start, with protection against hype.

### D-095: The curated X list is picked by the user, and the system suggests additions
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10, C1
- **Decision:**
  - Each user picks the accounts on their X list.
  - The system suggests accounts whose early calls proved right, and the user approves or rejects each one.
  - The list size is limited by the X read cap (Q9) and is a setting.
- **Reason:** The user stays in control, and the list improves from evidence.

### D-096: Mixed code and AI reading of structured sources, and activist detection (amends D-091)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C10, C3
- **Decision:**
  - **Code reads the numbers and exact fields:** 13D/13G XML, Form 4, Wikidata, USAspending amounts and parties, and clean Exhibit 21 tables.
  - **Claude Haiku reads only the free-text parts**, and the evidence-quote rule still applies:
    - 13D Item 4, "Purpose of transaction"
    - messy Exhibit 21 formats (fallback)
    - USAspending contract descriptions (theme tagging for discovery)
  - **Borderline name matches:** Haiku suggests a likely company with a reason before the review queue. The owner decides.
  - **Activists:** a new 13D showing activist intent is a severity 3–4 event and alerts the holders of that stock.
  - **Cost:** about $0.50–1/month, within the Claude budget.
- **Reason:** Code is exact and free for structured fields. AI adds value only on free text, and activist stakes are market-moving.

### D-097: Spending data comes from SimpleFIN daily, plus a monthly statement check
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8 (within D-009)
- **Decision:**
  - Each user links their accounts once on SimpleFIN Bridge, which gives a read-only token. We never store bank passwords. It costs $1.50/month or $15/year for up to 25 institutions (checked 2026-12-20), counted towards that user's cap (D-081).
  - Our own daily job pulls the transactions into C2 first, and they're then sent to Firefly III.
  - **Monthly:** the user uploads each statement. `statement-extract-and-prove` proves it adds up, the period is reconciled to the cent, and any differences are listed, never forced to balance.
  - If SimpleFIN fails for an account, that account falls back to statements only.
- **Reason:** Fresh data without screen scraping or stored passwords, and a monthly proof that nothing was missed.

### D-098: Cleaning rules for spending data
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8
- **Decision:**
  - Pending and posted versions of a charge are merged, and the same transaction arriving from both sources is merged.
  - Card payments and transfers between the user's own accounts (including Zelle or Venmo to self) are transfers, not spending.
  - Refunds are matched to the original purchase.
  - Splits must add up to the original amount.
  - When unsure, don't merge: the item goes to the review queue.
- **Reason:** Double counting is the main reason multi-card tracking goes wrong.

### D-099: Categories come from rules, then a local model, then Haiku on the merchant name only
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8 (extends D-046 to spending)
- **Decision:**
  - Firefly and our own rules come first, and every correction becomes a rule.
  - Next, a local scikit-learn model trained on the user's corrections.
  - Last, Claude Haiku is sent **only the merchant name text**, never amounts, dates, cards, accounts or names. Results are cached per merchant.
  - Anything still uncertain goes to the review queue.
- **Reason:** Good categories with minimal data leaving the server.

### D-100: Card intelligence in phase 1
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8, C6
- **Decision:**
  - **Due dates and autopay:** P2 if no payment is seen.
  - **Interest and late fees:** P2 immediately.
  - **Utilization per card and overall:** P3 above 30%, a setting.
  - **Best card per category,** with missed rewards in the monthly report.
  - **Subscriptions:** new charges, price increases and forgotten ones (P3).
  - **Unusual or duplicate charges:** P2.
  - **Annual fees:** a reminder checking whether the card still beats its fee (P3).
  - Spending alerts are never phone calls.
- **Reason:** The owner uses many cards, and these features prevent fees and credit-score damage and capture missed rewards.

### D-101: Spending health check against common guidelines
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8, C6, C7
- **Decision:**
  - A monthly per-user report, scored green, amber or red, with the 3 most useful actions. It covers:
    - the 50/30/20 split
    - savings rate (at least 15–20%)
    - emergency fund (3–6 months, default 6)
    - housing (at most about 28–30% of gross income)
    - debt-to-income (at most about 36%)
    - utilization (below 30%, ideally below 10%)
    - category benchmarks vs the BLS Consumer Expenditure Survey
    - trend and lifestyle-creep warnings
  - P3 alerts when a guideline turns red or a budget is at risk mid-month.
  - All targets and labels are per-user settings.
- **Reason:** The owner asked for spending to be checked against common guidelines, not just tracked.

### D-102: The investable surplus feeds investment decisions
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C8, C5, C9
- **Decision:**
  - Monthly surplus = income − spending − upcoming bills − emergency-fund top-up.
  - C5 uses it as the cash available for staged dip-buying and the early-ideas bucket.
  - While the emergency fund is below target, C5 holds off new buys and says why.
  - Loan data goes to C9.
- **Reason:** Spending data should directly shape how much is invested (overview goal B).

### D-103: Loan negotiation uses a dedicated mailbox, the user approves every message, and replies are watched 24/7
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C9, C6, C7 (implements D-003)
- **Decision:**
  - Each user has a dedicated refinance mailbox (Gmail through its API). The personal inbox is never accessed.
  - **Lenders:** the user approves the list of lenders, and each is checked against NMLS.
  - **Drafts:** the assistant drafts Loan Estimate requests, "can you match this?" requests, and counter-offers.
  - **Approval:** every outgoing message needs one-tap approval (WhatsApp or the dashboard), and the approved text is stored as a hash.
  - **Replies:** the mailbox is checked every few minutes, and offers go into a side-by-side comparison.
  - The user picks the offer and applies with the lender themselves.
- **Reason:** Negotiation runs around the clock while the user stays in control of every message.

### D-104: Safety rules for loan negotiation
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C9 (extends D-046)
- **Decision:**
  - **Hard blocks:** outgoing messages containing an SSN, a full account or card number, or a date of birth are blocked.
  - **Placeholders:** Claude drafts and reads with placeholders, so it never sees names, addresses or account numbers.
  - **Credit checks:** soft-pull estimates are requested first, and hard pulls are kept inside a tracked 14-day rate-shopping window.
  - **Unsolicited offers** are flagged and never answered automatically.
  - **Mailbox credentials** are kept in Parameter Store.
- **Reason:** These messages carry highly sensitive data and go to outside parties.

### D-105: Refinance maths by code, and a pay-off-vs-invest check
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C9, C5, C8
- **Decision:**
  - **Calculations:** break-even, interest over the user's realistic horizon (including the cost of restarting the term), points vs rate, and cash-out.
  - **Alerts:** a P3 alert when a refinance clearly pays off (default for mortgages: at least about 0.75 percentage points below the user's rate, break-even shorter than the planned holding period, and lower total interest). Thresholds are settings.
  - **Pay off or invest:** for each loan, the guaranteed saving is compared with the expected after-tax return (a conservative setting). Highest-rate debt first, and this tells C5 how much of the surplus to put towards debt.
- **Reason:** Exact, explainable numbers, and paying off debt is often the best guaranteed "investment".

### D-106: Free, official rate sources only; no scraping of rate websites
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C9, C1
- **Decision:**
  - Rates come from FRED (Freddie Mac PMMS, prime, Treasury, Fed G.19 auto and card rates) and the published federal student-loan rates, pulled weekly.
  - Real quotes come from the negotiation.
  - Rate websites such as Bankrate are not scraped.
- **Reason:** Free, stable and allowed. The alert says "worth checking", and the quotes give the real numbers.

### D-107: The design phase is closed
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** All
- **Decision:**
  - All components C0–C10 are approved, and the design overview is marked complete.
  - The remaining open questions (Q7, Q9–Q12, Q14–Q17) are answered before or during the build, each before the component it blocks.
  - Later changes go through new decision entries, not edits to approved docs.
  - Next: the HLD and LLD documents, then a build plan with a testing strategy.
- **Reason:** Every component was agreed one by one with the owner.

### D-108: Live prices: stream 30 stocks, poll the rest every minute (amends D-022, C1)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C1, C3
- **Finding:** Alpaca's free plan streams live prices for at most 30 stocks (checked 2026-12-20).
- **Decision:**
  - The **30 most important stocks are streamed**, chosen automatically: P1-critical first, then the largest holdings across all users.
  - **Every other stock on the auto watch list is fetched every minute** with Alpaca's multi-stock request, within the free plan's call limit.
  - Price-shock detection on polled stocks may lag by up to about 1 minute.
  - The paid Alpaca plan ($99/month, unlimited streaming) is the upgrade path, as a setting (D-045).
- **Reason:** Keeps prices free, while the most important stocks get second-by-second speed.

### D-109: X stays at $15/month with about 20 curated accounts (amends D-044, D-095)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C1, C10
- **Finding:** X pay-per-use charges $0.005 per post read and $0.010 per profile read. Each post is charged once per UTC day, the cap is 3M posts/month, and a spending limit can be set. New accounts get $20 of credit after a first purchase. No pay-per-use price is listed for the filtered stream (checked 2026-12-20 on X's pricing page).
- **Decision:**
  - The cap stays $15/month, which is about 3,000 posts.
  - The curated list is about 20 high-value accounts, read by polling. The list size is a setting.
  - The $15 is enforced as a hard spending limit in the X developer console, and also by the budget guard.
  - The $20 new-account credit is a cushion.
  - **Review after 3 months** using the "which source was first" data (D-043).
  - Users' discovery lists (D-095) share this budget.
- **Reason:** Spending must earn its place. Expand only if the data shows X is first to report.

### D-110: AWS: use the new-account credits first, commit at go-live (refines D-069)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C0
- **Finding:** t4g.medium costs $24.53/month without a commitment, and about $14–17/month on a 1-year plan (sources disagree; verify in the AWS calculator). New accounts get $100 at sign-up plus up to $100 more for trying services, and the free plan ends after 6 months or when the credits run out (checked 2026-12-20).
- **Decision:**
  - Run without a commitment during build, testing and the paper period, using the new-account credits.
  - **Buy the 1-year plan when the system goes live.**
  - Until go-live, this stays a two-way door.
- **Reason:** No commitment before the system has proven itself, and the credits cover the early months.

### D-111: No WhatsApp groups (answers Q7)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C6
- **Finding:** The WhatsApp Groups API needs an Official Business Account (Meta's verified badge). Groups are capped at 8 participants, and interactive messages (buttons) aren't supported in groups.
- **Decision:** Each user gets alerts as direct messages on their own number (D-079). Groups are not used.
- **Reason:** Alerts depend on buttons, and the badge requirement doesn't fit a personal installation.

### D-112: Hosted voice for P1 calls, with the number bought at go-live (confirms D-062, answers Q14)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C6, C0
- **Finding:** A Twilio-type phone number costs about $1.15/month, and US outbound calls cost roughly 1–1.5¢/minute (to verify at sign-up). Meta's documentation says business-initiated WhatsApp calls are not available in the US.
- **Decision:**
  - Use a hosted voice service for P1 calls, at about $1.25–1.50/month, paid from the reserve.
  - **Buy the phone number only at go-live, after the paper test.**
  - Until then, P1 alerts use ntfy at maximum priority, WhatsApp and email.
- **Reason:** No running cost before it's needed. The calling feature can be switched on with a setting.

### D-113: Reddit: apply once, drop if refused (answers the Reddit part of Q11)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C1
- **Finding:** Reddit's Responsible Builder Policy requires approval for any Data API access, including personal, non-commercial use. According to secondary sources, new public requests may have closed in late 2026.
- **Decision:**
  - Apply for access once, before building the Reddit adapter.
  - If access is refused, drop Reddit and use Bluesky (free, open) together with X.
  - StockTwits stays in phase 2 (Q10).
- **Reason:** Social signals have zero weight in scores (D-085), so losing Reddit costs little.

### D-114: Claude cost settings (answers the price part of Q12)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C3, C10, C8, C9
- **Finding:** Prices as of 2026-12-20, per million tokens:
  - Claude Haiku 5.5: $0.10 input, $0.50 output (prompts up to 100K tokens).
  - Claude Opus 5.5: $4 input, $20 output.
  - Message Batches are 50% off, and cached prompt reads cost about a tenth.
  - Haiku 5.5 thinks by default, and thinking is billed as output.
- **Decision:**
  - Haiku classification runs with **thinking off, or low effort**.
  - Slow-path work goes through the **Message Batches API**: graph extraction, theme tagging, backfill, monthly jobs.
  - The fixed instructions are prompt-cached.
  - **Opus second looks only for stocks someone holds**, with a **daily cap** (a setting). Severe watchlist news uses the Haiku result.
  - Actual volume is measured in the first month (the rest of Q12).
- **Reason:** Keeps Claude comfortably within the $15 cap, while severe news on holdings still gets the strongest check.

### D-115: Claude through Anthropic's own API; Bedrock stays a switch for later
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C0, C3
- **Decision:**
  - Call Claude through the Anthropic API.
  - All calls go through the single LLM gateway module (LLD §3.6), so moving to Amazon Bedrock later is a configuration change.
  - AWS AgentCore is not used: our Claude calls are single requests, not hosted agents.
- **Reason:** The Anthropic API has every feature we need (including Message Batches and fallback models) at the lowest price. Bedrock lacks Message Batches and fallbacks, and AWS credits probably don't cover Claude there.

### D-116: Size positions for price gaps, not only for stops (amends D-051)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C5
- **Source:** jump-process models (Computational-Finance-Course, lectures 5 and 11). Stock prices jump, and a stop can't protect against a gap (risk R10).
- **Decision:**
  - New-buy size is the smallest of:
    - the stop-based size (1% of the portfolio lost if the stop is hit);
    - a **gap-based size**: the position loses at most **3% of the portfolio** (a setting, by risk level) in a historical worst-case gap. The worst case is the stock's 99th-percentile overnight or earnings-day drop over the last 3 years. With less history, use the sector's figure.
    - the caps.
  - The recommendation shows both figures, for example: "Stop loss −$400; a gap like the worst past earnings drop −$1,900."
  - The gap figure is measured from history in code, not from a textbook model.
- **Reason:** It covers the Nvidia-style 40% overnight drop that the stop rule alone doesn't.

### D-117: A steadier measure of "normal" volatility (refines the C3 price shock and the D-089 switch)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C3, C4, C5
- **Source:** robust statistics (median/MAD), EWMA/GARCH(1,1) and Kalman volatility tracking (Financial-Models-Numerical-Methods, notebooks 5.1 and 5.3; ideas only).
- **Decision:**
  - The C3 price/volume shock compares a move with a robust baseline: the median and median absolute deviation of same-time-of-day returns over the last 20–60 sessions.
  - The intraday high-volatility switch (D-089) and the volatility penalty in scores use a volatility estimate that updates every day (EWMA to start). GARCH(1,1) from `arch` is a plug-in that C4 can test against it.
  - Thresholds stay settings, so "4× normal" now means "4× a robust normal".
- **Reason:** With a plain average, one big shock raises the baseline, and the next shock then looks smaller and may not alert.

### D-118: Score moves against the market, using a beta that changes over time
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C3, C4, C5
- **Source:** Kalman-filter regression for beta (Financial-Models-Numerical-Methods, notebook 5.1; ideas only, own code).
- **Decision:**
  - Each stock gets a beta against its benchmark (QQQ or the S&P 500), updated daily with a Kalman filter that starts from a rolling least-squares beta.
  - C3 price shocks and C4 event studies use the **move relative to the market** (abnormal return = return − beta × market return).
  - C5 shows portfolio beta and "if the Nasdaq falls 10%, the portfolio is expected to lose about $X".
- **Reason:** A stock that falls with the whole market isn't company news. This cuts false alerts and makes the event-study weights cleaner.

### D-119: Stricter checks before approving backtest results
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4
- **Source:** the backtest validation guide in awesome-quant, and the methods for overfitting checks (deflated Sharpe ratio, probability of backtest overfitting, minimum track-record length).
- **Decision:**
  - Every variant tried is logged in `backtest_run`, including the ones we reject.
  - A proposal for new weights reports the **deflated Sharpe ratio**, which discounts the result for the number of variants tried, and the **probability that the backtest is overfit**. It goes to the owner only if both pass their thresholds (settings).
  - The paper test reports the **minimum track-record length**: how long it must run before its result can be told apart from luck.
- **Reason:** Trying many settings and keeping the best one makes luck look like skill.

### D-120: Use existing libraries for performance metrics and reports
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C4, C7
- **Decision:**
  - `empyrical-reloaded` (Apache-2.0) calculates the metrics: return, volatility, Sharpe, Sortino, maximum drawdown, Calmar, and alpha/beta against QQQ and the S&P 500.
  - `quantstats` (Apache-2.0) produces the HTML backtest and portfolio reports.
  - Our own backtest engine (D-086) stays. **vectorbt is excluded** (Apache 2.0 with Commons Clause, which is not open source). Backtrader (GPL-3, inactive) and Backtesting.py (AGPL, one stock only) don't fit.
- **Reason:** The metrics are standard, and well-tested libraries are less error-prone than our own versions.

### D-121: Use edgartools for SEC filings
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C1, C10
- **Decision:**
  - `edgartools` (MIT) is the SEC EDGAR client: filing lists, 8-K items, Form 4, 13D/13G, Exhibit 21 and XBRL financials.
  - Our adapter wraps it, so it can be replaced.
  - SEC fair-access limits and the dedicated contact email still apply. The library is reviewed before use, like all third-party code.
- **Reason:** It saves writing and maintaining our own EDGAR parser.

### D-122: Learning from the quant repos: licence rule and optional ideas
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** all
- **Decision:**
  - **Financial-Models-Numerical-Methods is AGPL-3.0.** We use its ideas only and never copy its code, because copying would put the whole app under AGPL, and our licence (Q16) is still open.
  - Computational-Finance-Course (BSD-3) is used as a reference. We use maintained libraries rather than its teaching code.
  - **Optional, not planned for now:**
    - streaming indicators (`talipp` MIT, or TA-Lib BSD) for the 30 streamed stocks;
    - the expected move implied by options prices before earnings (needs a check that options data is available).
  - Derivatives pricing (Heston, Fourier, PDE, exotic options) is out of scope unless we start using options.
- **Reason:** Keeps the open-source rule and the licence choice clean.

### D-123: Find "groups that move together" by correlation (defines the D-048 groups)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C5, C7
- **Source:** mean-variance and covariance ideas (Financial-Models-Numerical-Methods, notebook 7.1; ideas only), plus the portfolio libraries listed in awesome-quant.
- **Decision:**
  - D-048 already caps "groups of stocks that move together" at 35%, but didn't say how groups are found. Now:
    - Nightly, build the correlation matrix of one year of daily returns, shrunk with Ledoit-Wolf (`scikit-learn`, BSD-3).
    - Cluster the matrix hierarchically (`scipy`).
    - Holdings whose average correlation is **0.7 or more** (a setting) form a co-movement group.
  - The existing D-048 caps apply to these groups. No new cap is added.
  - The dashboard shows:
    - the groups;
    - each holding's **share of portfolio risk**;
    - a check that flags a group that crosses two or more themes, e.g. "NVDA, AMD, TSM and SMCI move as one group: 52% of the portfolio".
  - The ask-ticker reply and buy recommendations show how the stock would change portfolio volatility, e.g. "adding X raises portfolio volatility from 24% to 27%".
  - **No automatic weight optimisation:** optimisers are unstable with few stocks. The rules in C5 still decide.
- **Reason:** Theme labels can hide concentration. This puts a number on it with standard, explainable maths.

### D-124: Monte Carlo scenarios and stress tests (shown, never alerting)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C5, C7, C8
- **Source:** Monte Carlo simulation (Computational-Finance-Course, lecture 9). We resample real history instead of using bell-curve paths, which understate crashes.
- **Decision:**
  - **Weekly, per user and portfolio:**
    - Run 10,000 one-year paths by **block bootstrap** of historical daily returns (5-day blocks), which keeps fat tails and calm/volatile spells.
    - Results:
      - the 5th, 50th and 95th percentile outcomes;
      - the chance of a drawdown worse than 20% and worse than 35%;
      - **expected shortfall** (the average loss on the worst 5% of days and months).
  - **Stress replays:** apply 2008–09, February–March 2020 and 2022 to today's weights. Use each holding's own returns, or its sector ETF where the stock didn't exist then.
  - **C8:** project portfolio value for 1, 3 and 5 years, adding the monthly investable surplus (D-102) and showing the same percentile range. A savings-goals feature is **not** added; that would be a separate decision.
  - It runs as a slow-path batch job. Results appear on the dashboard and in the monthly report. They never trigger alerts or trades.
- **Reason:** It shows the range of outcomes and what a past crash would do to today's portfolio, which one volatility number can't.

### D-125: Starting values for the quant settings (confirms D-117 to D-119)
- **Date:** 2026-12-20 · **Status:** Accepted · **Component:** C3, C4
- **Decision:** these are the starting values. All are settings, so C4 can propose new values for owner approval, as for weights.
  - EWMA volatility factor: **0.94** (the RiskMetrics standard).
  - Baseline for "normal" volatility: **40 sessions** (allowed range 20–60).
  - A weight proposal needs a deflated Sharpe probability of **at least 0.95**, and a probability of backtest overfitting of **at most 0.25**.

### D-126: The AWS account uses the new sign-up experience, in us-east-2 (amends D-069)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C0
- **Finding:** the account was opened through AWS's new "projects" sign-up:
  - The project (named "Finance") is the AWS account.
  - It is owned by an AWS Builder ID, and there is no root user.
  - AWS manages its Organizations setup itself.
  - **The region is assigned automatically and can't be chosen: us-east-2 (Ohio).**
- **Checked 2026-12-21:** these are available in us-east-2: EC2 `t4g.medium` (all three zones; a test launch was approved), SSM Parameter Store, Secrets Manager, KMS, S3, and creating IAM roles.
- **Decision:**
  - Production runs in **us-east-2** instead of us-east-1. The latency difference (about 10–15 ms) and the price difference don't matter for our design.
  - **Owner access:** Builder ID login with an authenticator app. The CLI uses `aws login`, which gives short-lived credentials. No long-lived access keys exist.
  - **Claude's access:** an IAM role, `claude-readonly`, with AWS `ReadOnlyAccess` plus an explicit deny on reading secret values (Parameter Store values, Secrets Manager values, KMS decrypt). Only the owner's login can assume it. Changes are made only with the owner's login and approval.
  - **A monthly cost budget of $30**, counted before credits, emails the project mailbox at 50%, 80% and 100% of actual spend, and when the month is forecast to go over $30.
  - **Raised to $35 on 2026-12-22** (owner approved): the server stack costs about $31/month on demand (see `docs/runbooks/aws-setup.md`), so a $30 forecast alert would fire every month.
- **Reason:** AWS assigns the region in this account type. The access setup keeps the AI assistant unable to change resources or see secrets.

### D-127: The 1-year discount is unavailable in this account type, and the Free plan ends Jun 20, 2027 (amends D-110)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C0
- **Finding:**
  - AWS's managed rules for new-experience accounts **deny Reserved Instances and Savings Plans**.
  - The Free plan has $100 of credit and ends on **Jun 20, 2027**.
  - Switching to "advanced features" removes the restrictions but **can't be undone**.
- **Decision:**
  - Keep running on demand with the credits during build and paper testing, as in D-110.
  - **Before go-live, and no later than Jun 20, 2027:** move to the Paid plan (**done 2026-12-28, D-139**), then choose one of these:
    - stay on demand, at about $24.53/month for the server;
    - activate advanced features to buy the 1-year plan, at about $14–17/month.
  - Until then, do **not** activate advanced features.
- **Reason:** Keeps the irreversible choice until the system has proven itself, and the cost difference is about $8–10/month.

### D-128: Reddit is dropped (closes the Reddit part of Q11; amends D-031, D-113)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C1, C3
- **Finding:**
  - Reddit's API page says new Data API apps are for **valid moderation use cases**, and points other developers to its Developer Platform.
  - The Developer Platform (Devvit) is for apps that run inside Reddit.
  - Creating a self-service script app failed with "Max clients have been reached".
- **Decision:**
  - Reddit is removed from the phase-1 sources.
  - We don't apply under a moderation reason, because our use isn't moderation.
  - Social signals come from **X (curated, D-109) and Bluesky**.
- **Reason:** Social signals have zero weight in scores (D-085), so the loss is small, and misdescribing our use would break Reddit's terms.

### D-129: Infrastructure as code: a plain CloudFormation template
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C0
- **Decision:**
  - The AWS resources are defined in one CloudFormation YAML template: EC2, firewall, Elastic IP, encrypted disk, instance role and profile.
  - The template is checked with `cfn-lint` (MIT-0) in CI.
  - It is deployed by GitHub Actions through a GitHub OIDC role, so no AWS keys are stored in GitHub.
  - App updates (container images) are deployed separately from infrastructure changes.
  - **Checked 2026-12-21:** the account allows CloudFormation stacks, container repositories, the OIDC provider and SSM Run Command.
- **Reason:**
  - There are about 8–10 resources.
  - A single readable template needs no extra toolchain or bootstrap resources.
  - It suits self-installation by others through a "Launch stack" link (D-082).
  - CDK can import the same resources later if the setup grows.
- **Alternatives:**
  - AWS CDK in TypeScript or Python: needs Node.js and a bootstrap step, which is overkill for one server.
  - Terraform: excluded, because BSL is not open source.
  - OpenTofu: allowed, but more than we need.

### D-130: Build plan and way of working
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** all
- **Decision:**
  - Build in the phases and milestones in [build-plan.md](build-plan.md):
    - 0 Foundations;
    - 1a fast path;
    - 1b holdings and recommendations;
    - 1c learning and discovery;
    - 1d spending;
    - 1e loans;
    - then phase 2.
  - Each milestone has a "done when" test.
  - The assistant writes the code and tests. The owner reviews and merges each pull request.
  - Each pull request uses a temporary branch from `main` and is squash-merged; the branch is then deleted.
  - Paid accounts are opened only when their milestone starts.

### D-131: The paper period, the weekly report and the go-live criteria
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C4, C5, C6
- **Decision:**
  - The paper period runs **at least 8 weeks**, and longer until the minimum track-record length (D-119) is met.
  - **The weekly report also includes:**
    - hit rate and returns after recommendations (1/5/20 days);
    - **calibration** of the buy/hold/sell probabilities;
    - **agreement with analyst consensus** (Finnhub recommendation trends), and who was right when they disagreed.
  - **Go-live criteria:**
    - no missed P1 on a held stock;
    - 95% of P1/P2 alerts under 60 s;
    - the isolation tests clean;
    - a restore test passed;
    - 4 weeks within budget;
    - owner sign-off.
  - At go-live: the discount decision (D-127; the Paid plan was done early, D-139), the voice number (D-112), a real WhatsApp number, and the $1,000 real test (D-056).
- **Reason:** It measures whether the system adds value beyond what brokers already show (analyst consensus), and gates real money on measured evidence.

### D-132: Earnings signal in phase 1
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C1, C3, C5, C6
- **Decision:**
  - **Calendar:** the date and consensus EPS and revenue estimates for each held or watched company are stored daily, as known at that time (point in time). Comparisons always use the consensus **as it stood before the release**.
  - **Heads-up:** a **P3** in the morning digest on the day before a held company reports. It shows the historical worst earnings-day drop and the possible position loss (D-116). This is code only.
  - **Release (fast path):**
    - Sources: the Alpaca/Benzinga news stream, EDGAR 8-K Item 2.02 with the attached press release, and company press-release feeds.
    - Code reads standard headline patterns.
    - Haiku extracts adjusted and GAAP EPS, revenue and guidance from the press-release text. **Every number carries its exact quote**, and code checks that the quote and the number appear in the source. If a check fails, the field is left empty and never guessed.
    - Code computes the EPS and revenue surprise against the calendar consensus, comparing like with like (adjusted with adjusted). The Benzinga headline estimate is a cross-check, and a large disagreement is shown in the alert.
    - **Guidance direction** (raised, maintained, lowered or initiated):
      - When guidance **has numbers**, code compares the range midpoint with the next-quarter consensus if the calendar has it, otherwise with the company's previous guidance.
      - When guidance is **text only** (e.g. "expects low-single-digit growth", "reaffirms outlook"), Haiku labels the direction with the exact quote, and the alert marks it "guidance (text-based)".
    - Haiku also picks the press-release line that matches the consensus definition (usually non-GAAP diluted EPS), with its quote. Code cross-checks it against the Finnhub and headline estimates.
    - One-off items that Haiku notes, such as a legal charge, are shown as context only and never change the computed surprise.
    - The after-hours price shock (D-117, D-118) shows whether the market agrees.
  - **Alerts:**
    - Held stocks get **P2**, and **P1** on a large miss plus a guidance cut, or on a P1 price shock.
    - Watched stocks get P3.
    - Severe events always alert (D-088).
  - **Confirmation:**
    - Finnhub actuals are read later the same day.
    - The 10-Q/10-K XBRL figures are read by code when filed, and mismatches with the extracted values are flagged.
  - **Scoring:** a new plug-in, starting at **weight 0** (D-037). C4's event studies measure beats, misses and guidance changes, including drift after earnings, before any weight is proposed.
  - **Phase 2:** earnings-call transcripts and tone, if a free source is found.
- **Reason:** Beat/miss and guidance move stocks more than most news. The fast path doesn't depend on any provider's update speed, and no number is ever invented by the model.

### D-133: Finnhub free plan for earnings data (tested 2026-12-21)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C1
- **Finding:** tested with the owner's free key; the key was never shown or stored.
  - **Free:**
    - the earnings calendar: date, hour, quarter, consensus EPS and revenue estimates, and actuals after release, for all US companies;
    - EPS surprises for the last 4 quarters;
    - monthly analyst recommendation trends (strong buy to strong sell counts).
  - **Paid (403):** multi-period EPS and revenue estimate endpoints, and price targets.
  - The `hour` field (before or after market) was empty in the samples.
- **Decision:**
  - Use the free calendar (polled daily, stored point in time), the surprises and the recommendation trends.
  - Paid endpoints aren't used.
  - When `hour` is empty, the release time is taken from the release itself.
  - **Still to check before building the adapter:**
    - Finnhub's terms for personal use of the free plan;
    - whether its EPS estimates are adjusted or GAAP. The Benzinga cross-check covers this.

### D-134: XBRL tag mapper: AI proposes, the admin approves, code applies (refines D-121)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C1, C2, C7
- **Problem:**
  - Companies file the same concept under different XBRL tags, e.g. revenue as `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax` or `SalesRevenueNet`.
  - Companies also use their own custom tags, especially for segments.
- **Decision:**
  - **Code first:** a built-in alias list maps standard tags to our core concepts (revenue, EPS basic and diluted, operating income, net income, cash from operations, shares outstanding).
  - **AI only when code fails:** if a core concept can't be found for a company, or a company starts using new tags, Haiku receives that company's tag list with the **labels and definitions** that every XBRL filing carries. It proposes a mapping, with the label text as evidence. It runs through the Message Batches API, so it costs pennies.
  - **Checks before approval:** code tests the proposal against the filings. For example, mapped total revenue must match the 10-K total within tolerance, and segments must sum to the total. Failed checks are shown with the proposal.
  - **Approval:** the proposal goes to the **admin's review queue**. This is shared reference data, not one user's private data. Once approved, the mapping is stored and **code applies it to every later filing without AI**. Rejected proposals are kept so they aren't proposed again.
  - **Until a mapping is approved,** that metric is marked **missing** for the company. It is never guessed.
- **Reason:** AI is good at reading tag labels and definitions, and code is exact with numbers. Approval turns each AI suggestion into a permanent, testable rule.

### D-135: PostgreSQL 18 + Apache AGE 1.8.0, and Python 3.13 (amends D-018, D-020)
- **Date:** 2026-12-21 · **Status:** Accepted · **Component:** C2, all
- **Decision:**
  - **Database:** the official `apache/age:release_PG18_1.8.0` image (PostgreSQL 18.6 + AGE 1.8.0), pinned by its multi-arch digest in `deploy/compose.yml` and CI. It runs on the Mac and the `t4g` server (arm64) and in CI (amd64).
  - **Python:** 3.13, pinned in `.python-version` and `requires-python = ">=3.13,<3.14"`.
- **Reason:** PostgreSQL 18 and AGE 1.8.0 were the newest stable releases when the build started. Starting on them avoids a major upgrade in the first year. AGE publishes an image built for this exact pair, so the two versions stay pinned together, as C2 risk R1 requires. Python 3.13 is the newest version all our libraries support.
- **Checked:** the image ran a Cypher create-and-return query; `/health` reports both versions; the integration test asserts them.
- **Upgrades:** pinned versions change only through a PR that passes the integration tests.

### D-136: Server access through AWS Systems Manager Session Manager; no SSH (amends D-073)
- **Date:** 2026-12-22 · **Status:** Accepted · **Component:** C0
- **Decision:**
  - **Port 22 is closed** in the security group, and the server has **no SSH key pair**. The firewall opens only 443 (HTTPS) and 80 (redirect to HTTPS, and certificate checks).
  - The owner reaches a shell with `aws ssm start-session`, which uses their AWS login with multi-factor authentication. Nothing listens on the network for it: the SSM agent on the server connects out to AWS.
  - Deploys use SSM Run Command the same way (D-129), so CI never needs a network path to the server either.
  - **Network:** the account's default VPC with a public IP and the strict firewall above. No private subnet or NAT gateway, which would cost about $32/month and adds nothing for one server.
  - **The server's IAM role lives in the bootstrap stack** that only the owner deploys, not in the server template (refines D-129). CloudFormation, when run from GitHub Actions, can't create or edit any IAM role; it can only hand this one to the server. So no change to the server template can widen what the server, or anyone else, may do with it.
- **Reason:**
  - The SSH door was the most-probed part of the design, and the owner's home IP changes, which would mean editing the firewall.
  - Session Manager costs nothing, ties access to the AWS login, MFA and IAM, and was confirmed allowed in this account (D-126).
- **Two-way door:** opening SSH again is a security-group rule and a key pair.

### D-137: DNS: free DuckDNS subdomain (deSEC dedyn.io registrations suspended 2026-09-21) (amends D-074)
- **Date:** 2026-12-22 · **Status:** Accepted · **Component:** C0
- **Finding:** deSEC has suspended new dedyn.io registrations (since 2026-09-21), so the planned free deSEC subdomain isn't available.
- **Decision:**
  - The web address is a **free DuckDNS subdomain** (`<name>.duckdns.org`), registered by the owner with the project email.
  - The name itself stays out of the repository. The server receives it as the `domain` secret, and the DuckDNS update token as `duckdns_token` (Parameter Store, D-071).
  - HTTPS is unchanged: Caddy gets a free Let's Encrypt certificate for the subdomain over port 80 and serves everything over 443. DuckDNS only answers "which IP is this name"; it never sees the traffic.
- **Risk:** DuckDNS is a free service run by volunteers, with no guarantees. An outage affects incoming webhooks and the dashboard, not outgoing alerts (same as the deSEC risk in C0).
- **Two-way door:** moving to deSEC (if it reopens) or our own domain (D-074) means pointing the new name at the Elastic IP and changing the `domain` value.

### D-138: The bootstrap stack runs under its own CloudFormation role, created by hand (amends D-129)
- **Date:** 2026-12-28 · **Status:** Accepted · **Component:** C0
- **Finding:** Deploying `finance-bootstrap` with the owner's `aws login` session failed: CloudFormation couldn't use those session credentials to create the IAM roles, the OIDC provider and the image repository ("The security token included in the request is invalid"), and the stack rolled back.
- **Decision:**
  - The bootstrap stack runs under a dedicated role, **`finance-bootstrap-deployer`**. Only CloudFormation can assume it (trust: `cloudformation.amazonaws.com`).
  - Its permissions cover only what the bootstrap stack manages: **exactly the four roles the template creates** (never itself or any other name), the server's instance profile (with `AmazonSSMManagedInstanceCore` as the only attachable managed policy), the GitHub OIDC provider and the `finance-api` image repository.
  - The real gate is `iam:PassRole`: only a principal allowed to pass this role can make CloudFormation use it, and today that is only the owner. No role in the templates may pass a wildcard of roles; a unit test enforces both this and the exact role list.
  - It is the one role created outside a template: a stack can't create the role it runs under. The owner creates it once by hand, from the trust and permissions files in `deploy/aws/bootstrap-deployer/` (runbook step 1).
  - Every later change to the bootstrap stack is a change set applied with `--role-arn` to this role, so the owner reviews the effect before it happens.
- **Why not the owner's credentials:** they don't work through CloudFormation with `aws login`. A dedicated, narrowly scoped role is also reusable for later bootstrap changes, as with the OIDC subject change on 2026-12-28.
- **Two-way door:** if CloudFormation later accepts `aws login` credentials, the stack can be deployed without `--role-arn`, and the role deleted.

### D-139: The account moved to the Paid plan early, with a $40 hard spend limit (amends D-127)
- **Date:** 2026-12-28 · **Status:** Accepted · **Component:** C0
- **Finding:** The first launch of the server stack failed: the Free plan allows only "free-tier eligible" instance types, and `t4g.medium` isn't one of them. The eligible arm64 types have 1–2 GB of memory, below the ~3.2 GB the server needs (LLD 2.1); the larger eligible types are x86 and cost about 2–2.5× as much.
- **Decision:**
  - The account moved to the **Paid plan** on 2026-12-28, instead of before go-live as D-127 planned. The owner upgraded it by hand in the console, so the remaining credit was kept: **$120.00** (not the $100 D-127 recorded). Charges come out of the credit first. **Plan on it lasting until Jun 20, 2027**, the date the console showed while on the Free plan. AWS's documentation says unused credits stay usable for up to 12 months from sign-up (about Dec 2027), but this account type isn't confirmed; check the console's Credits page before relying on the later date.
  - **Hard spend limit of $40/month** for the Finance project: if spending reaches it, AWS pauses the project. This brings back the Free plan's "can't overspend" protection. It is set above the ~$31 expected for a 24/7 month and above the $35 budget alert (D-126), so the warnings fire first. We assume it counts usage before credits.
  - **Reaching the limit stops the server**, the same non-backfillable gap the pause controls below are turned off to avoid. It is a last-resort guard against a runaway cost (a mistake or a compromise), not a routine control. When the 75% ($30) or 90% ($36) alert fires: find the cause in Cost Explorer, then fix it, or raise the limit if the spend is expected.
  - **Before planned extra spend, raise the limit first.** A server rebuild runs two servers for a while, and "stop new resource launches" acts on the forecast about 7 days early, so it could block the new server partway through a stack update. Raise the limit (for example to $60) for the rebuild, then set it back.
  - **Cost controls:** "stop new resource launches" is on: about 7 days before the limit, nothing new can be created, and everything running keeps running. "Pause idle resources" and "pause top cost drivers" are **off**: the quiet server could count as idle, and it is the top cost driver, so either would stop the 24/7 data collection that can't be backfilled.
  - **Alerts:** AWS emails at 50%, 75% and 90% of the limit and when the month is forecast to go over, plus a text message at 90%. The $35 budget alerts from D-126 stay as they are.
- **Unchanged from D-127:** "advanced features" (which can't be undone) stay off. On demand vs the 1-year plan is still decided at go-live.
- **Two-way door:** the limit and the cost controls can be changed at any time in the billing settings. The Paid plan itself is a one-way step, but going back to the Free plan would only bring back its restrictions.

### D-140: Ingestion core: what 1a.1a built beyond the LLD (watch list early, sources alarm, health columns)
- **Date:** 2026-12-29 · **Status:** Accepted · **Component:** C1, C2
- **Agreed with the owner when milestone 1a.1 started:**
  - **The watch list table comes now**, not with holdings in 1b. `portfolio.watchlist` (private per user, row-level security) feeds `market.auto_watchlist()`, which returns the listings anyone watches as ids only, so the stream process never learns who watches what (D-022). Holdings join that list in 1b.
  - **The silent-source alarm is recorded, logged and pinged out.** A job runs every minute, stores each source's status in `events.source_health` and pings a fourth healthchecks.io check, `healthchecks_sources_url`: success while no source is silent, `/fail` while any is. healthchecks.io emails the owner; phone delivery comes with alerting (1a.3). The URL is optional: without it, health is still judged and stored.
  - **Two new secrets for the next PRs:** `openfigi_key` (company master, 1a.1b) and `sec_contact_email` (the project email, sent to the SEC as its required contact, 1a.1d). The owner stores them with `put-secret.sh`.
- **Shapes the LLD left open:**
  - `events.source_health` gains `window_start` (one-hour tumbling counters), `lag_baseline_ms` (slowly moving usual lag, so "slow" means slow for that source) and `status_since`. Silence counts only inside a source's active window (regular hours, extended hours, weekdays or always), from the later of the last item and the window's opening, so overnight quiet doesn't trip the alarm at 09:30.
  - `events.event_cluster` gains `company_id`, `last_received_at` and `sources`; `events.event_company` records how each link was made (`ticker`, `cik`, `alias`, `trigram`, `user`).
  - Company names are matched with PostgreSQL's `pg_trgm` extension (trusted, part of PostgreSQL). Trigram matches go to review unless the owner lowers `ingest.match_link_threshold` (D-027).
  - Deduplication: a different figure of the same kind (money, percent, count, per share) or a different named company means a different story, whatever the text similarity; a copy that only adds figures is an update. Texts under 12 words never merge on similarity, and on an exact match only if their links also match.
  - `ref.xbrl_concept_map` (D-134) moves to milestone 1a.2, where it is first used.
- **Two-way door:** the thresholds are settings or constants in one module each, and the columns are additions.

### D-141: Company master from the SEC list and OpenFIGI; a CLI for users and watch lists
- **Date:** 2026-12-29 · **Status:** Accepted · **Component:** C1, C2
- **Sources and schedule:**
  - The SEC's `company_tickers_exchange.json` (one file a day, at 06:30 UTC) fills `ref.company`, `ref.listing`, the CIK identifier and `sec` aliases. Requests name the project email (`sec_contact_email`), as the SEC requires, and stay under its 10 per second.
  - OpenFIGI (at 07:00 UTC) adds `figi_composite` and `figi_share_class` identifiers, and `openfigi` aliases. It looks up every listing of every watched company, plus up to `ref.openfigi_unmapped_per_run` (1,000) companies that have no FIGI yet, picked at random so ones OpenFIGI can't map don't block the rest.
  - Lookups use the **US composite** (`exchCode: US`), not the venue: OpenFIGI files Nasdaq stocks under segment codes (XNGS, ...), so a lookup by XNAS finds nothing. No venue-level FIGI is stored.
- **Exchanges:**
  - Nasdaq → XNAS, NYSE → XNYS, Cboe → BATS.
  - **OTC, unnamed and newer venues (TXSE) are skipped** and counted: about 2,700 of 10,300 rows on 2026-12-29. They aren't what the owner trades, and their names would add many ambiguous aliases. Adding a venue is one line in the mapping.
- **Point in time (D-021):**
  - The CIK is a company's identity.
  - A listing that disappears, or whose ticker moves to another company or exchange, is closed (`valid_to` = the day we noticed) and the new one opened. `valid_from` is the day we first saw a listing, not its real listing date.
  - A company with no listing left becomes `delisted`, and `active` again if one returns.
  - Renames keep the old aliases, because old names still appear in news.
  - FIGIs are closed only when every listing of the company was looked up successfully.
  - Nothing is deleted.
- **Watched listings that close:** the refresh runs without a user scope, so row-level security stops it from moving users' watch-list rows onto a new listing. It counts and logs them instead (`watched_closed`); `watch list` marks them "listing closed", and `watch remove` works on closed listings. **Follow-up:** a migration with a narrow SECURITY DEFINER function that moves watch-list rows from a closed listing to the company's new one (same ticker, new exchange), run by the refresh.
- **Safety guard:** a refresh that would keep fewer than `ref.sec_min_keep_ratio` (90%) of the listings we hold is refused and counted as a source error, instead of delisting half the market after a truncated download. The SEC refresh is a monitored source (`sec_tickers`, silent after 26 hours).
- **Tickers** use the dot form for share classes ("BRK.B"), as Alpaca and cashtags do; the SEC's "BRK-B" is converted.
- **Alias confidence:**
  - The full name: 1.0.
  - The name without legal words ("Inc", "Corp", "Holdings", "/DE/"): 0.95 if it has several words.
  - A single word: 0.8 ("apple", "target"); 4 letters or fewer: 0.5 ("visa", "meta").
  - With the default link threshold of 0.85, single-word names go to review (D-027). Most news is still linked by the tickers in its payload.
- **Owner CLI** (`python -m finance.cli`):
  - `user add` asks for the name and email instead of taking them as arguments, so they stay out of shell history. It encrypts both under the new user's own key, stores the email's blind index, and writes a `user.created` audit entry.
  - `watch add|remove|list` runs in that user's own row-level-security scope.
  - Users are named by id: under row-level security there's no lookup by email without a new database function, which can come with the dashboard (C7).
  - `refresh sec|openfigi` runs the jobs by hand.
- **Two-way door:** the mappings, thresholds and schedule are constants or settings; dropped rows can be added back by changing the mapping.

### D-142: Alpaca ingestion: one `stream` container holds the keys; the news poll covers every watched stock
- **Date:** 2026-12-29 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - **Everything that talks to Alpaca runs in the `stream` container** (`python -m finance.ingest.stream`, 250 MB): the live news socket, the minute news poll and daily bars. It is the only container given `ALPACA_KEY` / `ALPACA_SECRET`; the job worker never sees them. The poll and bars run as loops in that process, not as queue jobs, so no second process needs the keys.
  - **News arrives under one source name, `alpaca_news`, by both paths.** An Alpaca item has the same id however it comes, so the second copy is a no-op. So the **poll covers every watched stock every minute, streamed ones included**, as a safety net while the socket is down. The socket (D-108's 30 stocks, setting `alpaca.news_stream_max_symbols`) only makes the top stocks seconds-fast.
  - **Tickers:** Alpaca writes share classes with a dot (`BRK.B`), and `ref.listing` uses the SEC dash (`BRK-B`). Requests convert one way and stored events the other, so matching links them. A watch-list row pointing at a listing the SEC refresh has closed follows its company's current listing; a company with none is skipped, with a log line.
  - **Which stocks are streamed:** `market.auto_watchlist()` shows no counts or owners (D-140), so until holdings arrive (1b, largest holdings first per D-108) the first 30 tickers in alphabetical order are streamed. The ranking is one replaceable function.
  - **The poll cursor follows the last successful poll** (minus 5 minutes of overlap). A poll is successful only when every page was read and every item stored; otherwise the same window is read again. At start-up the cursor resumes from the poll's own health record, never more than 24 hours back. Socket items don't move it, so news for polled-only stocks can't be skipped. An item is remembered as handled only once stored, so a failed insert is retried.
  - **Daily bars** for watched listings are fetched after 18:00 New York on trading days (NYSE calendar; holidays and weekends skipped), for the last 5 trading days, and upserted; a missed day is filled by the next run, and a restart on a weekend fills the last session. Prices are stored **unadjusted** (`adj_close` NULL); splits and dividends come as corporate actions. Feed: setting `alpaca.bars_feed`, `iex` on the free plan.
  - **Health, three sources** (`ingest/sources.py`):
    - `alpaca_news` (the poll): any time, silent after 10 minutes, i.e. ten failed polls.
    - `alpaca_news_stream` (the socket): 04:00–20:00 New York on trading days, silent after 5 minutes. It reports life every 2 minutes while connected.
    - `alpaca_bars_daily`: any time, silent after 100 hours, which covers the longest market closure (Thursday close to Monday close over Good Friday) without a false alarm.
    - A successful call that finds nothing counts as life (`health.record_alive`), so a quiet news day or an empty watch list isn't "silent". It also counts as one successful attempt in `items_1h`, so the error rate compares failures with all calls.
  - **Reconnects:** exponential backoff from 1 s up to 60 s, with jitter. It resets only after a session has stayed up for a minute, not at login. Alpaca's "connection limit" error (406, e.g. the old container still connected during a deploy) waits 60 s. Errors that a retry won't fix wait 5 minutes: bad request (400), not authenticated (401), bad keys (402), feed not in the plan (409), bad action (410).
  - **Deploy rollback** brings back every service of the commit rolled back to (except `migrate`) and removes the services it doesn't have, so `stream` can't keep running a rejected image.
  - **Missing keys don't block a deploy.** The keys are optional in compose; without them the stream idles and records an error, and the silent-source alarm tells the owner.
  - **Libraries:** httpx (BSD) for REST and `websockets` (BSD), not alpaca-py: alpaca-py's REST client is synchronous and its stream runs its own event loop, which doesn't fit our reconnect and health rules.
- **Finding to check later:** Alpaca's docs show the news socket accepting a `*` wildcard (all news). The 30-stock cap in D-108 is a *price* stream limit. If the free plan allows the wildcard for news, the socket could carry every watched stock and the poll could slow down. This is not tried yet, because it would stream far more items than we watch.
- **Two-way door:** the stream cap, the feed and the timings are settings or constants; moving the poll into the worker means giving the worker the keys.

### D-143: SEC filings from EDGAR's latest-filings feed; halts from Nasdaq Trader; both polled by the worker (amends D-121 for polling)
- **Date:** 2026-12-29 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - **Filings come from EDGAR's "current filings" Atom feed**, read directly with our SEC client (the contact-email User-Agent, at most 10 requests a second). One request a minute covers every company, newest first; polling each watched company through edgartools would cost one request per company per minute. edgartools stays the client for filing *contents* (XBRL in 1a.2, Form 4 details, 13D/G and Exhibit 21 for C10), so D-121 still holds there.
  - **Every form filed by or about a watched company is stored**, not only 8-K and Form 4: 10-Q, 10-K, S-1, 13D/G and the rest are cheap to keep, and C3 decides what matters. A filing that appears more than once in the feed (a Form 4 for the issuer and for the insider, a 13D for the subject and the filer) is one event. Its CIKs are only those of the company it is *about* (the filer, issuer or subject role), so matching links it to that company. Reporting owners and filers-by are kept in the body and in `raw`, but a fund's 13G about another company is not stored as its own news; holdings are C10's job. 8-K items come from the feed's summary.
  - **Paging:** each poll reads back to five minutes before the last successful poll (after a restart, 30 minutes before the last stored item in source health, at most 24 hours back), at most 10 pages (1,000 entries). A busier stretch is logged and counted as a source error, because filings may be missing. On start, each poller loads the ids its source stored recently (two days for filings, a week for halts), so a restart doesn't pass them through the pipeline again.
  - **A failed store is retried on the next polls, at most three times,** then logged and recorded as a source error and skipped, so one bad item can't stop the source from reporting life.
  - **Halts come from Nasdaq Trader's halts RSS**, which names the venue of each halt and covers US listings on every market, NYSE included; **to confirm during the soak run** that NYSE-listed halts appear (the overnight feed seen on 2026-12-29 held Nasdaq halts only). If they don't, NYSE's halts feed is added as a second source. Each halt and each resumption is its own event; a re-halt the same day is a new one. A halt is keyed by symbol and start time, so a reason code updated in place (T1 to T2) is the same halt. Nasdaq posts a scheduled resumption time in advance, so a resumption is only stored once that time has passed. Reason codes are stored and spelled out.
  - **Only watched companies' filings and halts are stored.**
  - **Distinct filings and halts never merge as duplicates.** Each event names its own id as an entity (`SEC:<accession>`, `HALT:<id>`), and dedupe treats differing entities as different stories (D-140). Halts also have no link, so the short-text rule keeps them apart.
  - **Both run in the job worker** as minute tasks on the `poll` queue: neither needs a key, and the worker already has the SEC contact email. A lock per task stops a slow poll overlapping the next. Running apart from the `stream` process (where Alpaca, Finnhub and the press feeds share one pipeline) costs nothing for clustering. Each process keeps its own in-memory index, so a reworded copy across processes isn't merged, but filings and halts are never meant to merge with anything: each carries its own id as an entity (below), and a news story about an 8-K is a different item from the filing, linked to it later by company and time. Exact copies are still caught through the database. The first-reporter stats compare news sources, which all live in `stream`.
  - **Schedules and alarms.** EDGAR is polled every minute while it accepts filings (06:00–22:00 New York, weekdays) and every 10 minutes otherwise; silent after 30 minutes at any hour. Halts are polled every minute from 04:00 to 20:00 on trading days and every 10 minutes otherwise (corporate-action halts are posted in the evening); silent after 10 minutes, judged only in those trading hours. Both report life after every successful poll, so a quiet day never raises the alarm.
- **Two-way door:** the feed readers are one module each; schedules and limits are constants.

### D-144: Finnhub news and earnings calendar, press-release wires and first-reporter stats, all in the `stream` process
- **Date:** 2026-12-29 · **Status:** Accepted · **Component:** C1
- **Decision:**
  - **Placement: the Finnhub and press polls run as loops in the `stream` process** (D-142), sharing its one ingest pipeline and lock with Alpaca. Near-duplicate clustering keeps its index in memory per process, and only exact fingerprints are caught across processes. So one process is what lets an Alpaca story, a Finnhub item and the company's own release land in one cluster, and first-reporter stats depend on that. The cost: `stream` also gets `FINNHUB_KEY` (optional, like the Alpaca keys; without it the Finnhub loops don't start and both sources book an error). No other container gets any source key (tested).
  - **Finnhub company news** (source `finnhub_news`, kind `news`):
    - The key goes in the `X-Finnhub-Token` header, never in `?token=`, so it can't reach a logged URL. Error bodies are masked before they are logged, and a test checks the key never shows up in logs or errors.
    - The free plan allows 60 calls a minute. We use at most `finnhub.calls_per_minute` (50) per one-minute round, going round-robin over the watched tickers in alphabetical order. The robin keeps its place when the list changes, so with more than 50 stocks each is read every ⌈n/50⌉ minutes. A 429 ends the round early and the unread symbols go first next minute. A single symbol that fails another way (a 403 for a stock the plan doesn't cover, a timeout) is skipped, but three failures in one round end it, with the rest handed back. Whatever was read is always stored before the error is booked.
    - The endpoint takes dates, not times, so we ask for yesterday to today (UTC) and drop items more than 24 hours old. Items with no date are kept.
    - The same article comes back once per symbol with the same id. Within a round, copies are merged by id and their `related` tickers combined. Across rounds, the first stored copy wins, so a ticker only named in a later round's copy isn't linked. That is a known, small gap.
  - **Earnings calendar (D-133)** into `market.earnings_calendar` (source `finnhub_earnings`): read every 15 minutes, from 7 days back to `finnhub.calendar_days_ahead` (60) ahead. One call returns every company, and only watched listings are kept. **Point in time:** a new row (with `known_at` = now) is written only when something differs from that quarter's latest row, so a date moved or an actual reported adds a row and the history stays. Values are rounded to the column precision before the comparison, so a float that comes back slightly different doesn't add a row every 15 minutes. A value too big for its column is stored as unknown, so one bad value can't stop the whole calendar. An unknown report hour is stored as `''`.
  - **Surprises and recommendation trends (D-133) are deferred.** Each needs its own table, and a migration was not justified in this PR. They are a follow-up.
  - **Press releases** (kind `press_release`), read every minute with `feedparser` from three free wire RSS feeds, each its own source: `press_globenewswire` (public-company releases), `press_prnewswire` (all releases) and `press_businesswire` (home feed). The list is setting `press.feeds`. Accesswire (404) and Newsfile (empty answer) were tried and dropped.
    - Requests are conditional (`ETag` / `Last-Modified`); a 304 counts as life.
    - The feeds list only their latest 16–20 items. When a read shares no item with the previous one, releases may have been missed, and a warning is logged. There is no backfill from RSS.
    - A feed whose newest item is more than 48 hours old is treated as broken (stale), not quiet. This applies on a 304 too, using the newest item seen before, so a frozen feed that keeps answering "not modified" still raises the alarm.
    - Every release is stored, not only watched ones: relevance is decided later (C3), and the wires are small. Tickers come from GlobeNewswire's US-exchange tags (`NYSE:`, `NASDAQ:`, `NYSE American:`, ...); other releases are linked by C1's normal ticker and name matching.
    - `feedref` (Business Wire) is added to the URL tracking parameters that are stripped.
  - **Health rules** (`ingest/sources.py`, next to the others; every poll reports life after a successful read, so "silent" means failing reads, not no news):
    - `finnhub_news`: any time, silent after 10 minutes, i.e. ten failed rounds.
    - `finnhub_earnings`: any time, silent after 2 hours, i.e. eight failed reads.
    - Each press wire: judged on weekdays, silent after 30 minutes. Releases are a weekday business, and shorter blips are not outages.
    - Each feed is booked under its own source. A bug outside the per-feed handling is booked under `press_feeds`, which has no rule: it is visible in the health table but doesn't page.
  - **First-reporter stats are a query, not a table** (`ingest/stats.py`, `python -m finance.cli stats sources [--days N]`). For each source: how many clusters it was in, how many it shared with another source, how often it was first, and the median and p90 lag behind the first source in shared clusters it didn't lead. It is computed from `events.event` and `events.event_cluster`, so no migration (0005 is not used).
  - **Loops:** the shared loop helpers (`run_every`, `report`, `wait_or_stop`) moved from `stream.py` to `ingest/loops.py`, so any in-process poll can use them.
  - **Library:** `feedparser` 6 (BSD-2-Clause) and its dependency `feedparser-sgmllib` (PSF-2.0); both are OSI-approved.
- **Still open:** D-133's check of Finnhub's terms for personal storage of news and calendar data. Do it before Finnhub data appears in anything shared.
- **Two-way door:** rates, windows and the feed list are settings or constants. Moving the polls to their own container means giving that container the key and accepting cross-source clusters only for exact copies, or moving the cluster index into the database.

### D-145: Soak fixes: same-headline merges across sources, filings and halts never merge with each other, stricter fuzzy company matching, no lag alarm for Finnhub news
- **Date:** 2026-12-31 · **Status:** Accepted · **Component:** C1
- **Context:** two days of the 1a.1e soak on the server (2,890 items) showed:
  - not one story combined two sources: 16 headlines arrived word for word from Finnhub and a press wire and stayed apart, because a news summary and the full release share a headline but not a body;
  - 69 different `BofA Finance LLC filed 424B2` filings were merged into one story, because their text is the same;
  - the trigram step added about 20 "review" company links per item (up to 208), 13,934 in all;
  - `finnhub_news` flipped to degraded and back four times on lag, which is Finnhub's own publishing delay (hours, varying), not a fault in our feed.
- **Decision:**
  - **Same headline, different source, one story.** A headline of at least 8 words that another source carried in the last 48 hours joins that story, whatever the bodies say, if the item's company matches every company already in the story (an unknown company on either side is fine) and the facts don't conflict (the D-033 test). The story keeps the company it started with. The newest matching story wins, so a headline repeated daily joins today's story, not yesterday's. A source repeating its own headline ("Most Active Stocks") is not a copy. Headlines are kept per story in the in-memory index and rebuilt from `events.event` at startup, so no migration.
  - **Records never merge with each other.** Items from `sec_edgar` and `nasdaq_halts` (`DISTINCT_ITEM_SOURCES` in `ingest/sources.py`) are each their own record: two of them are never one story, whether directly or through another source's copy, in the in-memory index or in the cross-process exact-copy check. Such an item may still join a story another source started, and other sources may join theirs.
  - **Fuzzy company matching:** setting `ingest.match_trigram_min` goes from 0.6 to 0.75, and only the 3 closest companies from the trigram step are kept. Stated tickers, CIKs and exact aliases are unchanged.
  - **Lag alarm per source:** `HeartbeatRule.lag_alarm` (default on). Off for `finnhub_news`; silence and error-rate alarms are unchanged for it.
- **Not changed:** stored events and stories are add-only, so the 69-filing story from before this fix stays as it was. The Business Wire feed we read (the home feed, about 5 items) went quiet because Business Wire posted nothing to it; a fuller feed is a separate follow-up.
- **Two-way door:** the headline length, the trigram floor and the cap are constants or a setting; the distinct-item list is one set.

### D-146: A read-only database account for the owner's SQL client, reached through an SSM tunnel
- **Date:** 2026-12-31 · **Status:** Accepted · **Component:** C0 (with C2)
- **Context:** the owner wants to browse the stored data with a desktop SQL client (DBeaver Community, Apache-2.0). The database had no port outside the server, and its only accounts (`finance`, `app_migrate`, `app_rw`) can change data.
- **Decision:**
  - **Role `app_ro`: the shared data only.** `SELECT` on the tables in `events`, `ref` and `market` that have no row-level security, now and later (default privileges). Nothing else: no privilege on `auth`, `crypto`, `portfolio`, `ops` or `procrastinate`, or on any table with row security. Row-level security alone is not enough, because the policies trust `app.user_id`, which any role can set; so each run also takes back any privilege `app_ro` holds outside that set (review finding). `default_transaction_read_only = on`, no temp tables, a 60-second statement timeout, a 10-minute idle-in-transaction timeout, and at most 3 connections.
  - **Its password is the owner's:** `app_ro_password` in Parameter Store, made with `put-secret.sh --generate` (D-071; Claude never sees it). It is optional: without it, `app_ro` exists but can't log in. Deleting it and redeploying locks the account again.
  - **Kept in step by every deploy:** `deploy.sh` sends `deploy/postgres/03-readonly.sql` to Postgres as the superuser after a healthy deploy, with the password as a session setting on stdin (never in a command line or a log). It creates the role if missing, sets or locks its login, and refreshes grants. Errors are terse and the statement isn't logged, so a failure can't echo the password. A failure is a warning, not a rollback. The same file runs once when a new data volume is created.
  - **Access path:** Postgres is published on the server's loopback only (`127.0.0.1:5432`, as in development). The security group opens nothing new. The owner runs `deploy/scripts/db-tunnel.sh` on the Mac, an SSM port-forwarding session with their own AWS login, then connects to `localhost:15432`.
- **Not chosen:** a public port with an IP allowlist (the owner's IP changes, and it puts the database on the internet); SSH (D-136: no SSH); handing out the superuser or `app_rw` (one wrong query could change or delete data).
- **Two-way door:** stopping the tunnel or removing the password closes access; removing the `ports` line makes the database unpublished again.

### D-147: ETFs join the watch list by lookup when watched, identified by their SEC series
- **Date:** 2026-12-31 · **Status:** Accepted · **Component:** C1, C2 (amends D-141)
- **Context:** the owner's watch list has four ETFs (NLR, NUKZ, URA, VOO) that the SEC company list doesn't have: it covers operating companies and about 50 Cboe ETFs. The SEC fund file (`company_tickers_mf.json`, about 28,700 share classes, mostly mutual funds) gives only a trust CIK, a series id, a class id and the ticker: no name, no exchange. The trust CIK is shared by many funds (Vanguard Index Funds holds VOO and dozens more), so it can't be a fund's identity.
- **Decision:**
  - **Looked up when watched, not loaded in bulk.** `watch add` checks each ticker the company master doesn't have (a ticker a company lists is never looked up as a fund) against the SEC fund file, then asks OpenFIGI for its name and type. Only exchange-traded funds (OpenFIGI `ETP`) are accepted; mutual funds (`Open-End Fund`) and unknown tickers are refused with the reason, and nothing is added. All lookups happen before anything is written.
  - **A fund is a `ref.company` row identified by `sec_series`** (plus `sec_class`, `figi_composite` and `figi_share_class`), with its OpenFIGI name, `openfigi` aliases from that name, and one listing for the ticker. The trust CIK is not stored, so trust filings (which cover many funds at once) aren't linked to one fund.
  - **Exchange:** neither source gives it. New ETFs are filed under NYSE Arca (`ARCX`), where most US ETFs list; `watch add --exchange` overrides it, and for an ETF already on file it moves the listing (the old one is closed), so a fund never has two current listings. It is informational: matching, the news stream, bars and halts go by ticker.
  - **The nightly SEC refresh manages companies it knows by CIK and leaves fund listings alone, with one exception: the company list wins.** If it gives a company the exchange and ticker a fund holds, the fund's listing is closed and the company's opened (`taken_over`, logged), since only one current listing may hold a pair.
  - **Fund listings close when the fund file drops them.** The same nightly job reads the fund file and closes any fund listing whose ticker it no longer gives to that series (a closed fund or a ticker change; `funds_closed`). A file with fewer than 10,000 tickers is treated as truncated and closes nothing. As with companies (D-141), a closed watched listing must be re-added.
  - Everything downstream already works by ticker: the Alpaca news stream and poll, daily bars, matching, and the nightly OpenFIGI fill (which maps every watched listing).
- **Not chosen:** loading the whole fund file nightly (about 28,700 OpenFIGI lookups for mostly untradable mutual funds, and thousands of fund names added to news matching, raising false matches).
- **Later:** scoring an ETF from its holdings (SEC N-PORT, D-058) builds on the `sec_series` identifier.
- **Two-way door:** funds are ordinary company rows; the accepted OpenFIGI types and the default exchange are constants.

### D-148: Fuzzy (trigram) company matches never link; source lag counts only newly stored items
- **Date:** 2027-01-01 · **Status:** Accepted · **Component:** C1 (amends D-027, D-140)
- **Context:** the 1a.1e soak re-check after D-145 found two problems.
  - **Every trigram match that linked was wrong** (15 of 15 since D-145, for example "Regal… Popcorn Day" → Star Holdings, "Flex Water Bottle Bag" → Flex Ltd, "Car-Mart… delisting from Nasdaq" → Nasdaq Inc). A one-word company name gets 0.8 on the exact-alias step, so it goes to review (D-141); but the same word scores similarity 1.0 on the trigram step, × 0.9 = 0.90, above the 0.85 link threshold. One wrong link also kept a same-headline story apart (D-145 keeps stories about different companies separate).
  - **The press feeds went `degraded` after every deploy.** After a restart a feed is read again from the top; the copies already stored (hours old) counted toward the source's median lag, which jumped from minutes to many hours, past 3× the usual.
- **Decision:**
  - **A trigram match is always `review`, whatever its score and the threshold.** Links come from stated tickers and CIKs, tickers written in the text, and exact names. Migration 0005 moves the trigram matches stored as `linked` to `review`, and gives each story the company its first item is now linked to (or none).
  - **A story's company is read from current links when the index loads**, not from `event_cluster.company_id` (which keeps what ingest chose at the time), so a match moved to review stops deciding which copies merge. At start, each process also moves any trigram link still `linked` among the last day's events to review: during a deploy the previous version keeps ingesting for a few seconds after the migration (review finding).
  - **Source lag is measured only on items stored in that batch.** Redelivered copies still count as items (the source is alive), but not toward lag.
  - **Lag baselines are harder to knock off course:** a single window of re-reads had lifted PR Newswire's baseline from about 3 minutes to 1.5 hours, which would have hidden real slowdowns for days.
    - After the first, a window moves the baseline at most as far as the alarm level (3× the baseline, so up to 40% an hour).
    - The first baseline needs a window with at least 10 lag samples; until then there is no lag alarm.
    - A baseline below 1 minute counts as 1 minute, for the cap and the alarm.
    - Migration 0006 clears the inflated baselines and restarts the current window; each source relearns from its next clean window.
- **Two-way door:** the trigram rule is one condition in the matcher; a confirmed trigram match can still be linked by the owner (`user`) later.
