# C7: Dashboard (web app)

Status: **Approved** (2026-12-19) · **Amended 2026-12-20 by D-123 (co-movement groups and risk share) and D-124 (scenarios and stress tests); 2026-12-21 by D-134 (XBRL tag-mapping proposals in the admin review queue)** · Related decisions: D-012, D-045, D-055, D-066, D-075 to D-083

## 1. Purpose
C7 is the web app where each user **sees their data, works their review queue, and changes their settings**. Urgent alerts still go to the phone through C6; the dashboard is for looking deeper and adjusting.

From day one it serves **several users** (the owner, then spouse, siblings and parents) with private profiles (D-079, D-080). It is built as a **reusable product** that others could install (D-082).

## 2. Architecture (D-078)
- **API-first backend:** Python **FastAPI** (MIT) exposes every capability as a documented JSON API (OpenAPI). **All business logic stays in the backend.**
- **Frontend:** **React + TypeScript** (MIT), built with **Vite** (MIT). Charts use **Apache ECharts** (Apache 2.0) and **TradingView Lightweight Charts** (Apache 2.0) for prices.
- **Installable on phones** as a PWA (D-012), with a mobile-first layout.
- Live sections refresh about every 30 seconds.
- Served behind Caddy (D-074).

Because the backend is API-first, the frontend can be replaced later without backend changes, and a native app could reuse the same API.

## 3. Users, login and roles (D-075, D-079)
- **Login:** a **passkey** (Face ID or Touch ID) **or** a password plus a 6-digit authenticator code. Sessions expire, failed logins are rate-limited, and every login is logged.
- **Roles:**
  - **Admin** runs the installation: users, system health, platform settings. Admin **cannot view other users' financial data** (D-080).
  - **Member** has their own portfolios, settings, alerts and review queue.
- **Households:** users can be grouped, e.g. spouses. Each user chooses what to **share** with others in their household: read-only portfolio view, alerts, or nothing.
- Each user has their own **phone number for WhatsApp and calls, quiet-time settings, risk levels, caps, buy reasons, watchlist and paper and test portfolios**.

## 4. Pages, first version (D-077)
| Page | Shows (for the signed-in user) |
|---|---|
| **Home** | Alert feed (P1–P3 and acknowledgement status), portfolio value and today's change, biggest movers, budget used |
| **Portfolio** | Holdings, weights, gains, tax lots (long-term or short-term), exposure against caps (single stock and themes with their current cap), glide-path progress |
| **Alerts** | History, what the user did with each (done or skipped), and how recommendations turned out |
| **Review queue** | Unconfirmed company matches, monthly CSV differences, classification corrections, missing buy reasons; for the admin also XBRL tag-mapping proposals (D-134) |
| **Test portfolios** | Paper benchmark vs real $1,000 test vs QQQ and the S&P 500 (D-055) |
| **Settings** | The user's settings (risk levels, caps, quiet time, muted tickers, watchlist, sharing), with a record of every change |
| **System** (admin only) | Data-source health, "which source was first" statistics, spending per service and per user, users and households |

**Later:** a company page with price chart, buy/hold/sell history with reasons, signal timeline, news, buy reason, and the C10 graph neighbourhood.

**Spending (C8):** links to Firefly III at first. A per-user setup in Firefly is to be designed in C8.

## 5. Ghostfolio (D-076)
Not adopted for now. Our pages are mostly custom, Ghostfolio would need Redis and about +1 GB of memory (an 8 GB server), and it would keep a second copy of each portfolio. It remains possible later.

## 6. Requirements
- Every API call is **scoped to the signed-in user**. Cross-user access is only possible through explicit sharing, and it is tested.
- The pages work well on a phone screen.
- No personal configuration is in the code. Everything is per installation or per user (D-082).

## 7. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R20 | A bug lets one user see another user's data | Every query is scoped by user, automated tests check isolation, and data is encrypted per user (D-080) | C7/C2 |
| R21 | Two languages to maintain (Python and TypeScript) | All logic stays in Python, and the frontend stays thin | C7 |
| Q16 | License for our own code before any public release | Decide before release (D-082) | Owner |

## 8. Decisions made
D-075 to D-083. See [decisions.md](decisions.md).
