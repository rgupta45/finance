# C8: Spend tracking

Status: **Approved** (2026-12-20) · **Amended 2026-12-20 by D-124 (1/3/5-year projection with the investable surplus)** · Related decisions: D-009, D-065, D-079, D-080, D-081, D-083, D-097 to D-102

## 1. Purpose
C8 tracks spending from start to finish across every card and bank account, for each user. It produces clean, deduplicated and categorized transactions, and checks the cards themselves. It compares spending with common personal-finance guidelines, and gives C5 and C9 the numbers they need: how much can be invested, and loan details.

**Out of scope:**
- **No payments or transfers.** Access is read-only (D-009).
- **No tax filing.**
- **Indian cards and banks** wait for India phase 2 (D-083).
- **Loan negotiation** belongs to C9.

## 2. Requirements
- **Functional**
  - Daily automatic import from all of a user's cards and bank accounts, plus a monthly statement check that must reconcile to the cent.
  - Remove duplicates, recognize card payments and internal transfers, and match refunds.
  - Categorize transactions with rules first, then a local model, then (merchant name only) Claude Haiku.
  - Card intelligence: due dates, interest and fees, utilization, best card per category, subscriptions, unusual charges, annual fees.
  - A spending health check against common guidelines, with a monthly report and alerts.
  - A monthly investable surplus and emergency-fund status for C5; loan data for C9.
- **Non-functional**
  - **Freshness:** daily. SimpleFIN refreshes about once a day.
  - **Accuracy:** every month reconciles to the statement balance. Any difference is listed, never "plugged" with a made-up adjustment.
  - **Privacy:** data is encrypted per user (D-080). Only the last 4 card digits are stored.
  - **Cost:** about $15/year per user for SimpleFIN (counts towards that user's cap, D-081), plus a few cents a month on Claude.

## 3. Inputs and outputs
**Inputs**
- **SimpleFIN Bridge.** A read-only token per user, set up once by the user on SimpleFIN's site. We never see or store bank passwords.
- **Monthly statements (CSV, OFX or PDF), uploaded by the user.**
  - They're read by `statement-extract-and-prove`.
  - A scanned PDF needs text recognition first.
- **Owner and user corrections on the dashboard:** categories, splits, matches.
- **Card details entered by the user:** issuer, last 4 digits, credit limit, statement day, due day, annual fee, reward rates per category.

**Outputs**
- **To C2:** clean transactions (our own copy, encrypted per user).
- **To Firefly III, through its API:** categories, budgets and reports. These are viewed in Firefly, linked from the dashboard (D-077).
- **To C6:** alerts (P2 or P3 only; never phone calls).
- **To C5:** `investable_surplus` and `emergency_fund_status`.
- **To C9:** loan accounts, balances, rates, and interest paid.
- **To C7:** the monthly spending-health and card reports.

## 4. Data model (owned by C8, stored in C2, encrypted per user)
| Table | Key fields |
|---|---|
| `fin_account` | user_id, type (credit card / checking / savings / loan), issuer, last4, limit, statement_day, due_day, annual_fee, apr, reward_rates (JSON), currency, jurisdiction |
| `raw_txn` | source (simplefin / statement / manual), source id, account, posted/pending, date, amount, description, imported_at. Add-only |
| `txn` | the clean transaction: user_id, account, date, amount, merchant (normalized), category, kind (spend / income / transfer / card_payment / refund / fee / interest), split parent, matched raw_txn ids, category_source (rule / local model / haiku / user) |
| `statement_check` | account, period, opening and closing balance, result (tied / differences), list of differences |
| `merchant_rule` | pattern → category, created_by (user / learned) |
| `subscription` | merchant, amount, frequency, last seen, price-change history, status |
| `guideline_setting` | per user: guideline, target, enabled |
| `spend_health_report` | user, month, score per guideline (green/amber/red), top 3 actions |
| `investable_surplus` | user, month, income, spend, upcoming bills, emergency-fund top-up, surplus |

## 5. Design
### 5.1 Getting transactions in (D-097)
1. **Daily:** a scheduled job pulls each user's new transactions through SimpleFIN into `raw_txn`.
   - Firefly III's data importer supports SimpleFIN directly. We still pull through our own job, so our C2 copy comes first and Firefly can be replaced (D-065).
2. **Monthly:** the user uploads each statement. `statement-extract-and-prove` extracts it and proves that opening balance + transactions = closing balance.
   - Then our transactions for that period are **reconciled** against the statement.
   - Anything SimpleFIN missed is added.
   - Any remaining difference is listed for the user, never forced to balance.
3. **Backup path:** if SimpleFIN stops working for a bank, that account falls back to statements only, and a System alert is raised.

### 5.2 Cleaning (D-098)
- **Duplicates:**
  - A pending charge and its posted version are merged.
  - A transaction arriving from both SimpleFIN and a statement is merged, matched on account, amount and date within a few days, plus similar merchant text.
  - When unsure, the transactions are not merged and go to the review queue (the same principle as C1).
- **Card payments:** a payment from checking and the matching credit on the card are linked as a **card_payment** transfer, which doesn't count as spending.
- **Internal transfers:** these include moves between the user's own accounts and Zelle or Venmo to themselves. They're marked as transfers.
- **Refunds:** matched back to the original purchase, which reduces that category's spending.
- **Splits:** the user can split a transaction across categories, and the splits must add up to the original amount.

### 5.3 Categories (D-099)
1. **Rules first:** Firefly rules and our `merchant_rule` table. Every user correction becomes a rule.
2. **A local model** (scikit-learn, on our server) learns from each user's corrections.
3. **Claude Haiku as a last resort, sent only the merchant name text**, e.g. "SQ *BLUE BOTTLE".
   - It never sees amounts, dates, card details, account numbers or the user's name.
   - Results are cached per merchant, so each merchant is asked about only once.
4. Anything still uncertain goes to the review queue.

### 5.4 Card intelligence (D-100)
| Feature | What it does | Alert |
|---|---|---|
| Due dates and autopay | A few days before the due date, checks whether a payment is scheduled or made | P2 if no payment is seen |
| Interest and fees | Any interest charge or late fee | P2 immediately |
| Utilization | Per card and overall, before the statement date. Warns above 30% (setting; below 10% is ideal) | P3 |
| Best card per category | Uses each card's reward rates to recommend which card to use for each category, and estimates missed rewards each month | Monthly report |
| Subscriptions | Detects recurring charges, price increases, and ones that look forgotten (no related use, or a duplicate service) | P3 on new charges and price increases |
| Unusual charges | Duplicate charges, new unknown merchants with large amounts, amounts far above the user's usual for that merchant | P2 |
| Annual fees | A reminder before the fee, with whether the card's rewards and benefits still beat the fee | P3 |

### 5.5 Spending health check (D-101)
**Monthly report**
- Each user gets a report on the dashboard and by email, scored green, amber or red per guideline, with the **3 most useful actions**.
- Every target is a per-user setting and can be turned off.

| Guideline | Default target |
|---|---|
| 50/30/20 split of take-home pay | about 50% needs, 30% wants, 20% saving and investing |
| Savings rate | at least 15–20% of income |
| Emergency fund | 3–6 months of essential spending (default 6) |
| Housing cost | at most about 28–30% of gross income |
| Debt payments (debt-to-income) | at most about 36% of gross income |
| Credit utilization | below 30%; below 10% is ideal |
| Category benchmarks | compared with similar US households, using the free BLS Consumer Expenditure Survey |
| Trends | a category rising 3 months in a row; spending growing faster than income |

**Alerts**
- A **P3 alert** when a guideline turns red, or when a budget is at risk mid-month, e.g. "*dining is 40% over budget with 10 days left*".
- These alerts are never phone calls.

**Needs vs wants**
- Each category has a default "needs" or "wants" label, which the user can change.

### 5.6 Investable surplus (D-102)
**Each month:** surplus = income − spending − upcoming known bills − emergency-fund top-up (until the target is reached).

**How C5 uses it**
- It sets the cash available for staged dip-buying (C5 section 6) and the early-ideas bucket (D-094).
- If the emergency fund is below target, C5 **holds off new buys** and shows the reason: "*Emergency fund at 3.5 of 6 months*".

**Also**
- Loan balances, rates and interest paid go to C9.
- Shown on the dashboard home page as "available to invest this month".

### 5.7 Family, security and failures
- **Separate logins:** each user has their own Firefly III login and their own SimpleFIN token. A household view is available only through explicit sharing (D-080).
- **Encryption:** our copy is encrypted per user. Only the last 4 card digits are stored, and descriptions are masked in logs.
- **Statement files:** encrypted while being processed, and deleted from the server after they've been extracted and reconciled.
- **Failures:**
  - **SimpleFIN fails:** retried the next day. After 3 days a System alert is raised and the account falls back to statements.
  - **Firefly is unavailable:** our C2 copy keeps working, and items are re-sent to Firefly later.

## 6. Technology choices
| Need | Choice | License | Why |
|---|---|---|---|
| Budgets, rules, reports UI | Firefly III and its data importer | AGPL-3.0 | Reused (D-065). Self-hosted in our Docker Compose |
| Automatic daily feed | SimpleFIN Bridge | Paid service, $15/year per user | Read-only token, no passwords stored, supported by Firefly's importer |
| Statement extraction and proof | `statement-extract-and-prove` skill, pdfplumber; OCR (Tesseract) for scans | MIT / MIT / Apache 2.0 | Proves completeness by reconciling to the cent |
| Month-end checklist | `bookkeeping-close` skill method | MIT | A tested reconciliation workflow |
| Local categorizer | scikit-learn | BSD-3 | Learns from corrections on our server |
| Fallback categorizer | Claude Haiku 5.5 (merchant name only) | API: paid service | Better categories for unknown merchants |
| Category benchmarks | BLS Consumer Expenditure Survey | Public data | Free, official |

## 7. Risks and open questions
| # | Item | Owner |
|---|---|---|
| R1 | SimpleFIN may not support some of the user's cards (e.g. certain issuers). Check each card during setup, and use statements for any that fail (Q17). | C8 |
| R2 | Duplicates or missed transfers would distort spending. Mitigated by the monthly reconciliation, the review queue, and "when unsure, don't merge". | C8 |
| R3 | Firefly III is mostly maintained by one developer (reuse review). Mitigated by our own C2 copy, which keeps it replaceable. | C8 |
| R4 | Guideline defaults may not fit every family member, e.g. parents or students. All targets are per-user settings. | C8 |
| R5 | The investable surplus depends on income being recognized correctly. The user confirms the income sources at setup. | C8 |

## 8. Decisions made
D-097 (SimpleFIN plus the monthly statement check), D-098 (cleaning rules), D-099 (categories, with Haiku seeing merchant names only), D-100 (card intelligence), D-101 (spending health check), D-102 (investable surplus feeds C5). Earlier: D-009, D-065, D-079, D-080, D-081, D-083. See [decisions.md](decisions.md).
