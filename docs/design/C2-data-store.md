# C2: Data store and reference data

Status: **Approved** (2026-12-16) · **Amended 2026-12-19 by D-079 (multi-user: per-user data) and D-080 (per-user encryption keys); 2026-12-31 by D-147 (ETFs identified by SEC series)** · Related decisions: D-017, D-018 to D-030, D-079, D-080, D-083

## 1. Purpose
C2 is the single place where all platform data lives. It covers the company master list, prices, point-in-time fundamentals, the event log, the trade ledger, the relationship graph, scores and risk settings.

C2 stores data and enforces how data is written: add-only and point-in-time. It does **not** contain scoring logic (C3, C4), risk rules (C5) or ingestion (C1).

## 2. Requirements

**Functional**
- Resolve any ticker, listing, identifier or name variant to a single internal company ID.
- Answer "what did we know at time T?" for any fact. Backtests depend on this.
- Rebuild current holdings exactly from the trade ledger.
- Store a relationship graph that can grow new link types without schema changes.
- Store buy/hold/sell scores and risk settings per company, keeping their history.

**Non-functional**
- **Scale:** one user, about 500 tickers on 1-minute prices, a few thousand companies in the master list and graph, and thousands of events a day.
- **Latency:** the fast path reads its data in under 100 ms. Writes never block ingestion.
- **Durability:** nightly backups. The ledger and event log are never edited in place.
- **Licensing:** open source only (D-007).

## 3. Inputs and outputs

| Direction | Counterpart | What |
|---|---|---|
| In | C1 ingestion | Raw and normalized events, prices, fundamentals, filings |
| In | C6 messaging | Trade confirmations from WhatsApp, written to the trade ledger |
| In | C5 / owner | Risk-level settings, monthly CSV uploads for comparison |
| In | C3 / C4 / C10 | Scores, impact weights, graph links |
| Out | C3, C5, C6 | Watch lists, holdings, company lookup, latest scores |
| Out | C4, C10 | Point-in-time history and Parquet snapshots for research |
| Out | C7 | Everything the dashboard reads |

## 4. Data model (logical)

### 4.1 Company master list (D-019)
| Table | Key fields |
|---|---|
| `company` | `company_id` (internal, permanent), name, country, sector, industry, status |
| `listing` | `listing_id`, `company_id`, ticker, exchange, currency, valid dates |
| `identifier` | `company_id`, scheme (ISIN, CIK, CUSIP, NSE code, …), value, valid dates |
| `alias` | `company_id`, text (e.g. "Jensen Huang's company"), source, confidence. Used to match names in news |

### 4.2 Point-in-time facts (D-021)
Every fact table carries two dates:
- `valid_from` / `valid_to`: when the fact was true in the world.
- `known_from` / `known_to`: when we recorded it.

A correction closes the old row and inserts a new one. A query "as of T" filters on `known_from <= T < known_to`.

This applies to fundamentals, the company master list, graph links, impact weights and scores.

### 4.3 Prices (D-022)
| Table | Coverage |
|---|---|
| `price_daily` | All tracked listings, full history, adjusted and unadjusted |
| `price_1min` | Only listings on the **auto watch list**. Partitioned by month |
| `corporate_action` | Splits and dividends, used to adjust prices and to update the ledger automatically (D-017) |

**Auto watch list:** the 1-minute list is computed, never maintained by hand. A listing is on it when either:
- it is currently held, or
- it was fully sold fewer than 30 days ago,
- or it is on the owner's manual watchlist.

### 4.4 Event log (D-023)
`event` table: event_id, source, received_at, published_at, raw payload, normalized payload, linked company IDs, and a hash for deduplication.

Rows are add-only. Re-scoring an event writes a new score row and never changes the event itself.

### 4.5 Trade ledger (D-017, D-023)
`ledger_entry` table: entry_id, account, listing, type, qty, price, fees, trade_time, source, references.
- **Type** is one of: opening, buy, sell, split, dividend, correction.
- **Source** is one of: CSV, WhatsApp message, WhatsApp button, system.
- **References** point to the recommendation it answered, or to the entry it corrects.

Rows are add-only. Current holdings are calculated from the ledger.

`reconciliation` table: each monthly CSV comparison, with its list of differences and how each was resolved.

### 4.6 Relationship graph (D-020, D-025)
This is stored in **Apache AGE**, inside the same Postgres database.

| Element | Contents |
|---|---|
| Node `Company` | `company_id` (the same ID as the master list) |
| **Layer 1: link (fact)** | type (customer, supplier, partner, investor, … and open to new types), direction, strength (e.g. % of revenue), confidence, source, valid and known dates |
| **Layer 2: impact weight** | stored on the link: how strongly news about one company affects the other (0–1), and whether the effect is positive or negative. Point-in-time |

Node properties hold only identity. Scores live in relational tables, so they can be queried and their history kept.

### 4.7 Scores and risk settings (D-025, D-026)
| Table | Key fields |
|---|---|
| `company_score` | company_id, as_of, `p_buy`, `p_hold`, `p_sell` (these sum to 1), risk/reward, risk level used, explanation (which events and links drove the score). Add-only history |
| `risk_profile` | scope (portfolio default, or a company_id), level (safe 0.2 / balanced 0.5 / aggressive 0.8 / custom 0–1), valid dates |

The company-level setting overrides the portfolio default. What each level controls (minimum risk/reward, volatility penalty, position size, how tight the stop is) is defined in **C5**.

### 4.8 Retention (D-024)
- Keep everything.
- Raw social-media payloads are summarized after 90 days.

## 5. Design notes
- **One Postgres instance** holds the relational tables, the AGE graph, and the job queue table (D-004).
- **Research path:** a nightly export writes Parquet snapshots. DuckDB queries those snapshots for backtests and C4/C10 research, so research never loads the live database.
- **Migrations** are version-controlled.
- **Backups:** nightly, encrypted, and stored off the VM. See 7.1.
- **Score propagation** is defined in C3: news on company B flows along the links and their impact weights and updates A's score. C2 only stores the inputs and outputs.

## 6. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Main database | PostgreSQL | PostgreSQL (OSI) | Reliable, one system for everything |
| Graph | Apache AGE | Apache 2.0 | Graph queries inside Postgres; new link types need no schema change |
| Research queries | DuckDB + Parquet | MIT / Apache 2.0 | Fast scans of history, kept away from the live database |
| Time partitioning | Native Postgres partitioning | PostgreSQL | Avoids TimescaleDB's TSL-licensed features |

## 7. Risks and open questions
| # | Item | Mitigation | Owner |
|---|---|---|---|
| R1 | Keeping Apache AGE compatible with each Postgres major version | Pin the Postgres and AGE versions together. Before any upgrade, restore the latest backup to a test copy and run the test suite against it (**confirmed in C0, D-073**) | C0 |
| R2 | Matching companies in noisy news (aliases) has error rates | A confidence threshold; matches below it are held for owner review, and owner corrections become new aliases (D-027) | C1 / C3 |
| R3 | Free data lacks point-in-time history before we started collecting, so backtests can look too good | EDGAR filing dates, our own history from day one, a safety delay, keeping delisted companies, and quality labels on backtests (D-028) | C4 |
| Q8 | Where off-server backups are stored | **Answered:** restic, encrypted, to Cloudflare R2 (D-029) | C0 |

### 7.1 Backups (D-029)
- A nightly `pg_dump`, plus the Parquet snapshots, is backed up with **restic** (BSD license).
- restic encrypts the data on the server before upload.
- The destination is **Cloudflare R2**: free up to 10 GB, which should cover years at our volume, and no fee to download a restore.
- The restic password and the R2 keys are stored outside the VM as well, so a restore is possible even if the VM is lost.
- A restore is tested monthly.

## 8. Decisions made
D-017 to D-029. See [decisions.md](decisions.md).
