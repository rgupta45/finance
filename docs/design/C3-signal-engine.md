# C3: Signal engine

Status: **Approved** (2026-12-16) · **Amended 2026-12-21 by D-132 (earnings signal)** · **Amended 2026-12-20 by D-117 (robust "normal" volatility) and D-118 (moves measured against the market with a time-varying beta)** · Related decisions: D-025, D-027, D-037 to D-043, D-046

## 1. Purpose
C3 turns events from C1 into **scored signals** and keeps each company's **buy/hold/sell score** up to date. That includes effects that spread through the relationship graph.

C3 does **not** decide whether to alert, or how urgently; that is C5 and C6. It also does not set the owner's risk rules (C5) or learn signal weights from backtests (C4).

## 2. Requirements

**Functional**
- Produce signals of five types (section 4). New signal types can be added as plug-ins without changing existing code.
- Classify each news story by category, severity (1–5), direction (good or bad for the company), and a one-line summary.
- Spread signal effects through the relationship graph (section 6).
- Keep buy/hold/sell scores current, with an explanation of what drove each one (section 7).

**Non-functional**
- **Rule stage:** under 1 second from receiving an event to producing a provisional signal.
- **Language-model refinement:** within about 10 seconds.
- **The fast path never waits for the language model.** The provisional signal goes on immediately, and the refined one follows as an update.
- Only **public text** (news, filings, posts) is sent to the language model. Holdings, positions and personal data are never sent.
- Spending stays within its cap (D-043).

## 3. Signal plug-in interface (D-037)
Every signal type is a module with the same interface:

| Part | Meaning |
|---|---|
| `consumes` | Which event kinds it reads (news, filing, price_bar, social, …) |
| `produce(event) → signal(s)` | The function that turns an event into signals |
| **Signal record** | signal_type, company_id, strength (0–1), direction (+/−), confidence (0–1), half-life (how fast it fades), explanation, the events it came from |

- A new signal type is added by writing a module and registering it.
- **New signal types start with weight 0** in buy/hold/sell. They are recorded and shown to the owner, but they only affect scores once C4's backtests show they work.

## 4. Phase-1 signal types
| Signal | Detects | Method |
|---|---|---|
| **News severity** | Scandal, fraud, executive exit, lawsuit, guidance cut, major deal, recall, regulatory action | Two-stage classification (section 5) |
| **Price/volume shock** | An abnormal move, even before any news exists | The current return over 1 and 5 minutes is compared with the stock's normal volatility (e.g. more than 4× normal); volume uses relative change (R4). Fires on price alone |
| **Filing signals** | Material SEC events | 8-K item codes map to severity, e.g. 4.02 (financials can't be relied on) is critical, 5.02 (officer change) is high, 1.01 (material agreement) is a possible deal. Several Form 4 insider sales within days are flagged |
| **Trading halt** | An exchange halting a stock | From the halt feeds added to C1 (D-042). Always high severity; often the first sign of news |
| **Social surge** | A sudden rise in mentions | The current mention rate compared with normal, plus tone. Uses Bluesky and X within the X budget (D-044); Reddit dropped (D-128) |
| **Earnings** (D-132) | Beat or miss against the consensus as it stood before the release, guidance raised, maintained, lowered or initiated, and the market's reaction | Code reads the calendar consensus and standard headline patterns. Haiku extracts EPS, revenue and guidance from the press release, each with an exact quote that code verifies. Code computes the surprise and the guidance change. XBRL confirms later. Starts at weight 0 |
| **Corroboration** | How much to trust a story | Independent sources in the duplicate cluster (D-033). A filing or wire story counts more than social posts |

The initial **category list** and **severity scale** are settings, so categories can be added without code changes.

## 5. News classification: two stages (D-038)
1. **Rules (instant):** keywords, SEC item codes and halt codes give a provisional category, severity and direction in milliseconds. That result goes straight to C5.
2. **Language model refinement:** **Claude Haiku 5.5** reads the story and returns a structured result: category, severity, direction, one-line summary, confidence.
   - Stories rated **severity 4–5** get a second look from **Claude Opus 5.5** before the final result.
   - The refined result is published as an update to the provisional one.
   - The models are called through the **Claude API**, a separate pay-per-use account. The owner's Claude Pro subscription doesn't cover automated use.
   - **If the API is down or its monthly cap is reached**, the rules result stands and is marked "not refined".

## 6. Spreading effects through the graph (D-039)
- When company B gets a signal, its effect flows along links to connected companies, **at most 2 links away**.
- The effect at the next company is the signal's strength × the link's impact weight. It is **halved at each link**, and effects below a minimum strength are dropped.
- **Each link type has its own rule**, which is a setting:
  - A shock to a supplier passes the same direction on to its customers.
  - Competitor links **reverse the direction**: bad news for a competitor can be good for the company.
  - New link types get a default rule that the owner can change.
- The resulting signals are recorded with the full path they came through, e.g. "TSMC → Nvidia (supplier, 0.7)", so the explanation shows the chain.

## 7. Buy/hold/sell scores, phase 1 (D-040)
1. Recent signals are combined into one net score per company. Each signal is weighted by its type's weight and its confidence, and fades according to its half-life.
2. The net score becomes `p_buy`, `p_hold` and `p_sell` (summing to 1).
3. A **wide hold zone** in the middle stops small noise from flipping a recommendation.
4. The score is adjusted for the company's risk level (D-026). Exact parameters are defined in C5.
5. Every score update stores its explanation: the top signals that drove it and their paths. Scores are stored in C2 with full history.
6. Phase-1 weights are fixed settings. C4 later replaces them with weights learned from backtests, separately for each market phase.

## 8. Company-name matching threshold (D-041)
| Match confidence | Result |
|---|---|
| ≥ 0.85 | Linked to the company. Can drive signals and alerts |
| 0.6–0.85 and severity 4–5 | Alerts anyway, clearly marked **"unconfirmed company match"** |
| Below the cases above | Held in the owner's review queue. The owner's correction is saved as a new alias |

The threshold values are settings.

## 9. Technology choices
| Need | Choice | License / type | Why |
|---|---|---|---|
| Signal modules | Python plug-ins in a signal registry | — | Matches C1 and makes signal types easy to add |
| Language model | Claude Haiku 5.5, plus Claude Opus 5.5 for severity 4–5, via the official `anthropic` Python SDK | SDK: MIT. API: a paid third-party service | Good classification quality at about $15/month. Self-hosting an open model on a small server is too slow and too weak |
| Structured output | The API's structured-output mode | — | A reliable category/severity format |
| Graph traversal | Apache AGE queries (openCypher) | Apache 2.0 | The graph already lives there (D-020) |

## 10. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R7 | The language model misjudges severity | Rules run first, Opus gives a second look on severe stories, the owner can correct results, and corrections are kept for evaluation | C3 |
| R8 | Phase-1 fixed weights are guesses | New signals start at weight 0, and C4 calibrates the weights | C4 |
| R9 | Graph propagation amplifies noise | 2-link limit, halving at each link, minimum strength, and corroboration | C3 |
| Q12 | Confirm current Claude API prices, and estimate actual story volume in the first month | Measure after launch, within the budget guard (D-043) | C3 |

## 11. Decisions made
D-037 to D-043. See [decisions.md](decisions.md).
