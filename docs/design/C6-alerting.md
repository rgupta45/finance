# C6: Alerting and messaging

Status: **Approved** (2026-12-16) · **Amended 2026-12-19 by D-079 (per-user routing; registered users' numbers replace owner-only) and D-081 (per-user budget caps); 2026-12-20 by D-111 (no groups) and D-112 (voice number bought at go-live); 2026-12-21 by D-132 (earnings: P2, P1 on a big miss plus a guidance cut, day-before heads-up in the digest)** · Related decisions: D-012, D-017, D-034, D-041, D-043, D-046, D-055, D-058, D-059 to D-064

## 1. Purpose
C6 decides **how urgently, through which channel, and how often** the owner is told about something. It delivers messages and handles everything the owner sends back.

**Outgoing:** alerts, digests, reports. **Incoming:** trade confirmations, button replies, questions about a ticker, buy reasons, commands.

C6 does not decide what is important (C3 does) or what to recommend (C5 does). It turns their output into messages, and it routes the owner's replies back.

## 2. Requirements
- A P1 alert reaches the phone within **60 seconds** of C5 producing it, at any hour.
- No alert floods: one alert per story per company, with updates going to the same alert.
- Every alert, delivery attempt, acknowledgement and reply is stored in C2, for C7 and for measuring performance.
- Each channel stays within its budget cap (D-043), and falls back to another channel when it can't send.
- **Only messages from the owner's phone number are accepted.**

## 3. Urgency levels (D-059)
| Level | Triggers (from C3/C5) | Channels | Timing |
|---|---|---|---|
| **P1 Critical** | Severity 5 news on a holding; trading halt; price shock; review level reached (25% below peak); severe story with an unconfirmed company match (D-041) | **Phone call** (D-062) + ntfy at max priority (breaks through Do Not Disturb) + WhatsApp with buttons + email | Any time |
| **P2 High** | Severity 4 news; a cap exceeded; a buy opportunity that meets the rules; news threatening the buy reason; actions for the real $1,000 test | ntfy high + WhatsApp | Held during quiet time (D-061) |
| **P3 Info** | Severity 1–3 news, watchlist news, social buzz without a price move | Morning email digest | Batched |
| **System** | A data source gone silent (D-034); budget at 80% (D-043); an error that needs the owner's attention | ntfy normal | Any time |

The mapping from triggers to levels is a setting (D-045).

## 4. Keeping the volume down (D-060)
- **One alert per story cluster per company.** More sources and new facts become **updates** to the same alert ("now confirmed by Reuters").
- **Escalation is always allowed:** a P3 or P2 that becomes more serious re-alerts at the higher level.
- **Cooldown:** alerts of the same type on the same company within 30 minutes are merged.
- **P2 limit:** about 5 an hour. Anything beyond that is bundled into one summary message.
- **Mute command:** e.g. "mute NVDA 1 day". It never silences P1.

## 5. Quiet time follows the market (D-061)
- Quiet time is when the owner **can't trade**:
  - US overnight, 8:00 pm–4:00 am ET
  - weekends
  - exchange holidays
- An open-source exchange calendar handles holidays and half-days.
- Held P2 alerts are delivered when **pre-market opens at 4:00 am ET**.
- **P1 always breaks through.**
- India watchlist items follow NSE trading hours in the same way.

## 6. Message content
Each alert contains:
1. Level, ticker, category, severity, and the number of sources.
2. What happened, in one or two lines, with links to the sources.
3. The price move so far, including pre-market or after-hours.
4. **Personal context:** % of portfolio, gain or loss %, long-term or short-term status, and whether the buy reason is affected.
5. **Suggested action** with exact figures: shares, tax effect, caps. The code calculates these, and Claude writes the explanation from that data only (D-046).
6. Buttons: **[Done as suggested] [Done differently] [Skipped]**. WhatsApp allows at most 3. The owner can reply "more" for detail.

If the numbers in Claude's text don't match the code's figures, the message falls back to plain template text.

## 7. WhatsApp handling (D-063)
- **The 24-hour rule:** WhatsApp lets a business freely message someone only within 24 hours of their last message. Outside that window, alerts use **pre-approved message templates** with fill-in values, a small set of general templates, each billed per message.
- **Fallback:** if WhatsApp fails or its $5 cap is reached, the alert goes through ntfy and email.
- **Groups (Q7):** to be verified. Alerts go to the owner's own number first.
- **Incoming messages:**
  - Trade confirmations in free text, which Claude Haiku turns into a structured record. The bot always confirms back (D-017).
  - Button replies.
  - Questions about a ticker (D-058).
  - Buy reasons (D-053).
  - Commands: `status`, `budget`, `mute <ticker> <period>`, `more`.
- **Security:** messages from any number other than the owner's are ignored and logged.

## 8. Phone calls and acknowledgement (D-062)
- **P1 only.** A **hosted voice service** calls the owner's phone and reads the alert with text-to-speech, e.g. "Critical alert on NVDA… Press 1 to acknowledge."
- **Pressing 1 is the acknowledgement.** So is any button press or reply on WhatsApp or ntfy.
- **If a P1 isn't acknowledged within 10 minutes,** it repeats once through ntfy and a second call, plus an email marked "unacknowledged".
- **Cost:** a phone number at about $1–2/month plus a few cents per call, paid from the reserve (D-043). The prices are to be confirmed.
- WhatsApp calling was not used: business-initiated calls are reportedly blocked for US business numbers, and the call permission lapses after unanswered calls.

## 9. Scheduled messages (D-064)
- **Morning digest email,** before pre-market opens: P3 items, overnight developments, today's earnings dates for holdings, and the status of positions over caps.
- **Earnings heads-up (D-132):** on the day before a held company reports, the digest shows the date, the consensus, the historical worst earnings-day drop and the possible position loss. Earnings results on held stocks are **P2**, and **P1** on a large miss plus a guidance cut or a P1 price shock.
- **Weekly performance email** (D-055), with a detailed monthly report.

## 10. Technology choices
| Need | Choice | License / type | Why |
|---|---|---|---|
| Push notifications | ntfy (self-hosted on the VM) | Apache 2.0 / GPLv2 | Open source, with priority levels that break through Do Not Disturb |
| WhatsApp | Meta WhatsApp Business Cloud API | Paid third-party service | The official route (D-012) |
| Phone calls | Hosted voice API (a Twilio-type service) | Paid third-party service | Simple and reliable. Our code stays open source |
| Email | SMTP through the dedicated project mailbox (D-035) | — | Free |
| Market calendar | An exchange-calendar library (e.g. `exchange_calendars`, Apache 2.0) | Open source | Holidays and half-days |

## 11. Risks and open questions
| # | Item | Mitigation / next step | Owner |
|---|---|---|---|
| R14 | Alert fatigue: too many alerts and the owner starts ignoring them | One alert per story, cooldown, the P2 limit, digests. Acknowledgement rates are reviewed monthly | C6 |
| R15 | A channel outage during a P1 | Four channels in parallel, plus the repeat and the second call | C6 |
| R16 | WhatsApp template approval or pricing changes | A small set of general templates, with ntfy and email as fallback | C6 |
| Q7 | Can the WhatsApp Cloud API post to groups? | Verify during setup | C6 |
| Q14 | Confirm voice-service and phone-number prices, and whether US business WhatsApp calling changes | Check before building | C6 |

## 12. Decisions made
D-059 to D-064. See [decisions.md](decisions.md).
