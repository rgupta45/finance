# C9: Loan refinance assistant

Status: **Approved** (2026-12-20) · Related decisions: D-003, D-009, D-046, D-079, D-080, D-083, D-102, D-103 to D-106

## 1. Purpose
C9 tracks each user's loans and watches interest rates. It works out with code whether refinancing or paying down debt makes sense. When the user asks, it runs a negotiation over email with lenders through a dedicated mailbox.

**Every outgoing message needs the user's approval (D-003).** The user makes the final choice and signs with the lender themselves.

**Out of scope:**
- Applying for loans, signing, or sharing identity documents. The user does these directly through the lender's secure portal.
- Indian loans, which wait for India phase 2 (D-083).

## 2. Requirements
- **Functional**
  - Keep a list of each user's loans: mortgage, auto, student, personal, HELOC, and card balances that carry interest.
  - Watch market rates from free, official sources.
  - Calculate break-even, interest over the user's realistic horizon, points vs rate, and cash-out. Raise a P3 alert when a refinance clearly pays off.
  - Check whether paying off debt or investing is better, using the investable surplus (D-102).
  - Negotiate by email: request Loan Estimates, compare offers side by side, draft counter-offers. The user approves every message.
- **Non-functional**
  - **Safety:** hard blocks in code on sensitive data in outgoing messages, and minimal data sent to Claude.
  - **Cost:** under about $1/month in Claude calls. The mailbox is free.

## 3. Inputs and outputs
**Inputs**
- **From C8:** loan account balances and payments (from SimpleFIN), and the investable surplus.
- **Entered by the user, or extracted from an uploaded loan statement or closing disclosure:**
  - rate, fixed or variable, term remaining
  - early-payoff penalty, escrow
  - how long they plan to keep the property or car
- **Rates (FRED, free):** Freddie Mac PMMS weekly mortgage rates (MORTGAGE30US, MORTGAGE15US), the prime rate, Treasury yields, the Fed G.19 auto-loan and card rates, and the published federal student-loan rates.
- **The dedicated refinance mailbox:** lender replies and Loan Estimate PDFs.
- **The NMLS Consumer Access registry** (free, public): checks each lender's licence.

**Outputs**
- **To C6:** P3 refinance-opportunity alerts, and approval requests for messages (WhatsApp buttons and the dashboard).
- **To C5:** pay-off-vs-invest guidance (which debt to pay first, and how much of the surplus).
- **To C7:** the loan list, refinance calculations, the offer comparison, and the negotiation timeline.

## 4. Data model (owned by C9, stored in C2, encrypted per user)
| Table | Key fields |
|---|---|
| `loan` | user_id, fin_account (C8), type, lender, balance, rate, fixed/variable, term remaining, prepayment penalty, escrow, planned holding period |
| `rate_series` | series id (FRED), date, value. Shared across users |
| `refi_analysis` | loan, scenario (rate, points, costs, term, cash-out), monthly saving, break-even months, interest over horizon, recommendation, created_at |
| `lender_contact` | user_id, lender, NMLS id, licence check result, approved_by_user, email |
| `negotiation` | user_id, loan, status, rate-shopping window start/end |
| `negotiation_message` | negotiation, direction (out/in), draft text (with placeholders), final text hash, status (draft / approved / sent / blocked / received), approved_by, approved_at, block reason |
| `loan_offer` | negotiation, lender, rate, APR, points, closing costs, lock period, source (Loan Estimate / email), evidence |

## 5. Design
### 5.1 Loans and rates
- **Loan list:** loans are linked to C8 accounts, so balances update daily.
  - Terms are entered by the user, or extracted with code from uploaded documents.
  - A Loan Estimate or Closing Disclosure is a standard CFPB form with a fixed layout, so code can read it.
- **Rate watching:** a weekly job pulls FRED series into `rate_series`.
- **No scraping of rate websites:** their terms forbid it, and it breaks easily. Real quotes come from the negotiation flow.

### 5.2 Refinance maths and alerts (D-105)
**All calculations are done by code, with no AI (D-046).**
- **Break-even:** total closing costs ÷ monthly saving, compared with the planned holding period.
- **Interest over the realistic horizon:** the current loan vs the new loan. This shows the cost of **restarting a 30-year term**.
- **Points vs rate:** the break-even point for buying points.
- **Cash-out:** the effective cost of the extra cash.

**Opportunity alert**
- A **P3 alert** is sent when all of these hold:
  - market rates are clearly below the user's rate (default: at least about 0.75 percentage points for mortgages)
  - break-even is shorter than the planned holding period, with a margin
  - total interest over the horizon falls
- These thresholds are settings.
- For variable-rate loans, the alert also covers upcoming rate resets.

**Pay off debt or invest?**
- For each loan, the guaranteed saving from paying it down (its rate, after any tax deduction) is compared with the expected after-tax investment return. That expected return is a setting, conservative by default.
- The highest-rate debt comes first, starting with card debt.
- This advice tells C5 how much of the investable surplus to put towards debt before new buys.

### 5.3 Negotiation over email (D-103)
**Starting a negotiation**
- The user starts one from the dashboard for a specific loan.
- The user approves the list of lenders and brokers, and each one's licence is checked on NMLS first.

**Drafting**
- The assistant drafts a request for a **Loan Estimate**, which allows a like-for-like comparison.
- It also drafts a "can you match this?" request to the current lender.

**Approve, then send**
- Each draft is shown on WhatsApp (with Approve, Edit and Reject buttons) and on the dashboard.
- Only an **approved** message is sent, from the user's **dedicated refinance mailbox**, through the Gmail API, which is free.
- The exact approved text is stored (as a hash), so nothing can change between approval and sending.

**Watching replies**
- A job checks the mailbox every few minutes, 24/7.
- Loan Estimate PDFs are read by code. Free-text replies are read by Claude Haiku with placeholders (D-104).
- Offers are added to the **side-by-side comparison**, which shows rate, APR, points, costs, break-even and interest over the horizon.

**Next move**
- The assistant drafts a counter-offer, e.g. "*Lender B offered 6.1% with $3k costs. Can you beat it?*"
- This is again sent only after approval.

**Finish**
- The user picks the offer and completes the application with the lender themselves.
- The negotiation is closed, and its result is logged.

### 5.4 Safety rules (D-104)
**Hard blocks**
- An outgoing message is **blocked** if it contains:
  - something that looks like a Social Security number
  - a full account or card number
  - a date of birth
- Blocked messages are logged and the user is told. These details go only through the lender's secure portal, entered by the user.

**Placeholders**
- Claude drafts and reads using placeholders such as {{NAME}}, {{ADDRESS}}, {{PROPERTY}} and {{LOAN_NO_LAST4}}.
- The real values are filled in on our server just before sending, and replaced with placeholders in incoming text before Claude reads it.
- Claude sees rates and amounts, but never names, addresses or account numbers.

**Credit checks**
- **Soft-pull estimates are requested first.**
- When hard pulls are needed, all applications go inside a **14-day rate-shopping window**, which the system tracks and shows. Credit-scoring models then count them as one inquiry.

**Unsolicited offers**
- Offers from senders the user didn't approve are flagged as possible scams.
- They're never answered automatically.

**Mailbox credentials**
- These are kept in Parameter Store (D-071), with access limited to that one mailbox.
- The system never has access to the user's personal email.

### 5.5 Family and failures
- **Per user:** each user has their own mailbox, loans and negotiations, all private (D-080).
- **If the Gmail API is unavailable:** approved messages stay queued and are retried, and the user is told if one is delayed more than an hour.
- **If an approval isn't given:** nothing is sent. Drafts expire after a set time.

## 6. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Rates | FRED API (Freddie Mac PMMS, prime, Treasury, G.19) | Public data | Free, official |
| Lender licence check | NMLS Consumer Access | Public data | Free |
| Mailbox | A dedicated Gmail account per user, through the Gmail API (`google-api-python-client`) | Apache 2.0; the service is free | Free, reliable, with read and send access to that mailbox only |
| Loan Estimate and statement extraction | pdfplumber (fixed-layout forms) | MIT | Exact, no AI needed |
| Drafting and reading replies | Claude Haiku 5.5, with placeholders | API: paid service | Under about $1/month |
| Financial maths | Our own code (numpy-financial) | BSD-3 | Exact, testable |
| Sensitive-data blocking | Our own pattern checks (SSN, account and card numbers with a Luhn check, dates of birth) | Ours | Hard block before sending |

## 7. Risks and open questions
| # | Item | Owner |
|---|---|---|
| R1 | Lenders may prefer phone calls to email. The assistant can prepare a call script and the comparison; the user makes the call. | C9 |
| R2 | Pattern blocking could miss sensitive data written in an unusual format. Mitigated by the user approving the exact text, plus conservative patterns. | C9 |
| R3 | Gmail may limit or flag automated access on a new account. Keep the volume low; AWS SES or another mailbox is the fallback. | C9 |
| R4 | Free rate data is national averages, not personal quotes. The alert says "worth checking", and real quotes come from the negotiation. | C9 |
| R5 | This isn't financial or legal advice. Messages and recommendations are labelled as assistant output, and the user decides. | C9 |

## 8. Decisions made
D-103 (dedicated mailbox, approve each message, 24/7 watching), D-104 (safety rules), D-105 (refinance maths and pay-off-vs-invest), D-106 (rate sources). Earlier: D-003, D-009, D-046, D-079, D-080, D-083, D-102. See [decisions.md](decisions.md).
