# C1: Data ingestion

Status: **Approved** (2026-12-16) · Amended 2026-12-16 by D-042 (trading halts), D-044 (X cap $15, which supersedes D-036) and D-058 (on-demand backfill, ETF holdings) · **Amended 2026-12-20 by D-108 (stream 30 stocks, poll the rest every minute) and D-109 (X: about 20 accounts within $15) and D-121 (edgartools as the SEC client); 2026-12-21 by D-128 (Reddit dropped) and D-133 (Finnhub free earnings calendar, surprises and recommendation trends), D-134 (XBRL tag mapper); 2026-12-29 by D-140 (watch list early, sources healthchecks ping, source-health columns) and D-141 (company master from SEC and OpenFIGI, OTC skipped, owner CLI) and D-142 (Alpaca: one stream container holds the keys, the poll covers every watched stock), D-143 (EDGAR latest-filings feed and Nasdaq halts, polled by the worker) and D-144 (Finnhub news and earnings calendar, press wires, first-reporter stats, all in the stream process); 2026-12-31 by D-145 (soak fixes: same-headline merges across sources, filings and halts kept apart, stricter fuzzy matching, no Finnhub lag alarm) and D-147 (ETFs added by lookup when watched); 2027-01-01 by D-148 (trigram matches never link, lag only on new items)** · Related decisions: D-004, D-009, D-014, D-022, D-027, D-031 to D-035, D-042 to D-044

## 1. Purpose
C1 brings every external data source into the platform. It turns each source's data into one standard event shape, removes duplicates, and publishes the result to the event queue and the C2 store. It also watches its own sources, so a broken feed never goes unnoticed.

C1 does **not** score, interpret or alert on content. That is C3 and C6. The only alert C1 raises is about the health of its own sources.

## 2. Requirements

**Functional**
- Ingest news, prices, filings, fundamentals, social posts, macro data and identifiers (section 4).
- Normalize everything into the standard event shape (section 5).
- Remove duplicates without ever hiding a genuinely new story (section 6).
- Keep the 1-minute price subscriptions in step with the automatic watch list (D-022).

**Non-functional**
- **Fast path:** a news item reaches the queue within 5 seconds of arriving from a live stream, and within one polling interval for polled sources.
- Every event records both the source's publish time and our receive time, in UTC.
- Respect each source's rate limits and terms of service. No scraping where a source forbids it.
- Hard spending cap on paid sources (D-043, D-044).
- Record **which source reported each story first**, and by how many minutes, for the 3-month budget review (D-043).

## 3. Ingestion modes
| Mode | Used for | Notes |
|---|---|---|
| **Live stream** | Alpaca news, Alpaca 1-min prices, Bluesky, X filtered stream (if available, Q9) | Long-lived connection. Reconnects automatically with backoff |
| **Polling** | EDGAR latest filings (1 min), press-release feeds and Finnhub (1–2 min), Bluesky, GDELT (15 min) | Interval set per source, within rate limits |
| **Nightly batch** | Daily prices, EDGAR XBRL fundamentals, 13F, FRED, SEC ticker list, OpenFIGI, NSE/BSE end-of-day files | Runs off-hours. Writes point-in-time rows (D-021) |

There is one **adapter per source**, and every adapter follows the same interface: connect or fetch, normalize, deduplicate, publish. Adding a source means writing one new adapter.

## 4. Phase-1 sources (D-031)
| Category | Source | Mode | Typical delay |
|---|---|---|---|
| Breaking news | **Alpaca news stream** (Benzinga wire) | Stream | Seconds |
| Breaking news | Company press-release feeds, Finnhub company news | Poll 1–2 min | 1–2 min |
| Prices (1-min) | Alpaca free market data (from the IEX exchange: price moves are accurate, volume is partial) | Stream | Real-time |
| Daily prices | Alpaca historical data | Batch | Daily |
| SEC filings | EDGAR latest filings: 8-K, Form 4 | Poll 1 min | 1–10 min |
| Trading halts | Nasdaq and NYSE trading-halt feeds (D-042) | Poll 1 min | ~1 min |
| Fundamentals | EDGAR XBRL financial data, with filing dates (D-028). Tags are mapped to our concepts by code; unmapped tags get an AI proposal that the admin approves (D-134) | Batch | Daily |
| **Earnings calendar and consensus** | Finnhub free earnings calendar: date, hour, consensus EPS and revenue estimates, actuals after release, stored point in time (D-132, D-133) | Batch, plus polling on report days | Daily; minutes on report days |
| Earnings surprises and analyst consensus | Finnhub: EPS surprises (last 4 quarters), monthly recommendation trends (D-133) | Batch | Daily / monthly |
| Fund holdings | EDGAR 13F | Batch | Quarterly |
| ETF holdings | EDGAR N-PORT (D-058) | Batch, and on demand | Quarterly |
| **On-demand backfill** | For a ticker the owner asks about: recent daily prices, Alpaca news history, recent EDGAR filings (D-058) | On request | ~1 min |
| Social | **X/Twitter**: 40–60 curated accounts (holdings' official and executive accounts, top journalists, regulators), $15/month cap, extra reading when a holding has an event. Broad cashtag monitoring is a setting, off for now (D-044) | Poll 1–2 min, or stream if available (Q9) | Seconds to minutes |
| Social | Bluesky (Reddit dropped, D-128) | Poll / stream | Minutes |
| Global news | GDELT | Poll 15 min | 15 min |
| Macro | FRED | Batch | Daily |
| Identifiers | SEC ticker list, OpenFIGI | Batch | Daily |
| India (watchlist only) | NSE/BSE end-of-day files and corporate announcements | Batch | Daily |

**Not in phase 1:** StockTwits, because API access for new sign-ups needs checking (Q10). Also paid news wires (e.g. Dow Jones), per D-014.

## 5. Standard event shape
| Field | Meaning |
|---|---|
| `event_id` | Internal ID |
| `source`, `source_item_id` | Where the item came from, and the source's own ID for it |
| `kind` | news, filing, social, price_bar, fundamental, macro, corporate_action, … |
| `published_at` / `received_at` | The source's time and our time, both UTC. Their difference measures each source's real delay |
| `company_ids` + match confidence | Filled by name matching against C2. Matches below the threshold are held for owner review (D-027) |
| `title`, `body`, `url`, `numbers`, `entities` | Normalized content. Key figures and names are extracted, both for deduplication and for C3 |
| `raw` | The original payload, kept untouched (D-023) |
| `fingerprint`, `cluster_id` | Deduplication (section 6) |

## 6. Deduplication (D-033)

**Exact duplicates**
1. Normalize the text: lowercase, strip punctuation, extra spaces, tracking parameters in links, and boilerplate like "(Reuters) -".
2. Compute a **SHA-256** fingerprint over the normalized headline, the body, the company ID and the date. Compute a separate fingerprint of the cleaned-up link.
   - A real SHA-256 collision is not a practical risk.
   - Including the company and date stops identical short headlines from different days or companies being merged.
   - Very short texts are never merged on the fingerprint alone.

**Near-duplicates.** These are compared with **MinHash** over overlapping word groups (`datasketch`, MIT license). Two items are merged only when **all** of these hold:
- similarity ≥ 0.8
- within the same 48-hour window
- about the same company
- their extracted key numbers and names match ("$2B" is never merged with "$20B")

**Safety rules**
- *When unsure, don't merge.* A missed merge only means a duplicate alert; a wrong merge could hide a story.
- A merge only links events into a cluster. Nothing is deleted, and the owner can split a wrong merge.
- The cluster keeps the **first arrival**. Each additional independent source raises its confidence.
- If a later copy adds new facts (new numbers or names), it is published as an **update** that can re-alert.

## 7. Reliability (D-034)
- **Silent-source alarm:** each source has an expected heartbeat. An example rule: no Alpaca news for 30 minutes during market hours sends an ntfy alert to the owner. Thresholds are set per source and know about trading hours.
- Automatic reconnect with exponential backoff. Missed items are backfilled through REST after a reconnect, where the source supports it.
- Rate limits are respected per source. Respecting them takes priority over speed.
- Each adapter records its health (last item seen, error rate, average delay) for the C7 dashboard.

## 8. Secrets and identity (D-035)
- The SEC requires a contact email on every request. The system uses a **dedicated project email address**, never the owner's personal one.
- That address, and all API keys (Alpaca, X, Finnhub, FRED, OpenFIGI, Bluesky), live in secret configuration on the VM. They are never in the git repository. Secret handling itself is designed in C0.

## 9. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Adapter runtime | Python 3.13 with asyncio (D-135) | PSF | Matches the repo, and handles many concurrent connections |
| HTTP and WebSocket clients | httpx, websockets | BSD | Async, widely used |
| Feed parsing | feedparser | BSD-2 | RSS and Atom |
| Near-duplicate detection | datasketch (MinHash) | MIT | Proven library |
| Queue | Postgres queue table behind an interface (D-004) | PostgreSQL | No extra system to run |

Licenses are re-checked when dependencies are added.

## 10. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R4 | The free price feed covers one exchange only (IEX), so volume figures are partial | Volume anomalies use relative changes and are confirmed with daily prices. A paid price feed is the upgrade path (D-014) | C3 |
| R5 | X pricing and terms change often | Hard budget cap (D-044). Each X feature is checked in the Developer Console before building | C1 |
| R6 | A source changes its format or terms without warning | One adapter per source, the silent-source alarm, and per-adapter tests built from saved sample data | C1 |
| Q9 | Is X's live filtered stream available on pay-per-use, and what is the real read cap? | Check in the X Developer Console | C1 |
| Q10 | Is StockTwits API access open to new sign-ups? | Check before phase 2 | C1 |
| Q11 | Do the terms of the Alpaca free news feed and the Reddit API allow personal, non-commercial use like ours? | Answered: Alpaca yes (D-108); Reddit no, dropped (D-128) | C1 |

## 11. Decisions made
D-031 to D-036. See [decisions.md](decisions.md).
