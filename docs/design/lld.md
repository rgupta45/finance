# Personal Finance Platform: Low-Level Design (LLD)

| | |
|---|---|
| **Parent HLD** | [hld.md](hld.md) |
| **Author** | Project owner |
| **Status** | Draft (follows the approved component designs; open for review before build) |
| **Last updated** | 2026-12-20 |
| **Tech stack** | Python 3.13 (D-135), uv, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async) + psycopg 3, Alembic, Procrastinate, PostgreSQL 18 + Apache AGE 1.8 (D-135), DuckDB/Parquet, React + TypeScript + Vite, Docker Compose on ARM64 |

**Scope of this document:**
- **Full detail** for the phase-1 fast path: **C0, C2, C1, C3, C5, C6, C7** (holdings and fast alerts).
- **Module and table level** only for **C4, C8, C9, C10** (§12). Their full LLD sections are written before each is built.

The component docs and [decisions.md](decisions.md) are the source of truth for behaviour. This document fixes **how** that behaviour is implemented.

**Conventions:**
- All times are `timestamptz` in UTC. Market time zones are applied only in the calendar module.
- Money and quantities use `NUMERIC`, never floats. Amounts in USD cents are `BIGINT` only where noted.
- IDs are `UUID`, generated with `gen_random_uuid()`.
- "Setting" means a value from the typed settings registry (§3.3), never a constant in code (D-045).

---

## 1. Repository and module structure

```
finance/                         # repo root (existing python-starter layout)
├── pyproject.toml               # uv project; ruff; pytest
├── src/finance/
│   ├── core/                    # cross-cutting, no business logic
│   │   ├── config.py            # env + Parameter Store loader (SecretsProvider)
│   │   ├── settings.py          # typed settings registry, scopes, change log
│   │   ├── db.py                # async engine, session factory, RLS session binding
│   │   ├── crypto.py            # envelope encryption, blind indexes
│   │   ├── budget.py            # BudgetGuard (single checkpoint for paid calls)
│   │   ├── llm.py               # LLMGateway (Claude), PublicText / AnonymizedContext types
│   │   ├── calendar.py          # exchange calendars, quiet-time windows
│   │   ├── logging.py           # JSON logs, correlation ids, RedactionFilter
│   │   ├── queue.py             # Procrastinate app, queue names, defer helpers
│   │   └── errors.py            # domain exception hierarchy
│   ├── store/                   # C2: ORM models + repositories (one module per schema)
│   │   ├── models/{ref,market,events,signals,portfolio,alerts,auth,ops,crypto}.py
│   │   ├── repos/...            # query functions; all private-data repos require UserScope
│   │   ├── graph.py             # Apache AGE access (openCypher via SQL)
│   │   └── snapshots.py         # nightly Parquet export
│   ├── ingest/                  # C1
│   │   ├── base.py              # SourceAdapter protocol, RawItem, NormalizedEvent
│   │   ├── normalize.py         # text cleanup, number/entity extraction
│   │   ├── dedupe.py            # fingerprints, MinHash LSH, cluster assignment
│   │   ├── matching.py          # company matching (aliases, tickers, confidence)
│   │   ├── health.py            # heartbeats, lag, first-reporter stats
│   │   ├── watchlist.py         # auto watch list → price subscriptions
│   │   └── adapters/            # alpaca_news.py, alpaca_bars.py, edgar_latest.py (edgartools, D-121), halts.py,
│   │                            # press_rss.py, finnhub.py, x_curated.py, finnhub_earnings.py (D-133),
│   │                            # bluesky.py, gdelt.py, fred.py, edgar_xbrl.py, xbrl_mapper.py (D-134), openfigi.py, ...
│   ├── quant/                   # shared maths, pure functions on arrays (D-116 to D-119)
│   │   ├── volatility.py        # robust baseline (median/MAD), EWMA; GARCH(1,1) plug-in via `arch`
│   │   ├── beta.py              # Kalman-filter beta, abnormal returns
│   │   ├── gaps.py              # overnight/earnings gap distribution, percentile
│   │   ├── validation.py        # deflated Sharpe, PBO (CSCV), minimum track-record length
│   │   ├── correlation.py       # Ledoit-Wolf correlation, hierarchical clusters, risk contribution (D-123)
│   │   └── scenarios.py         # block-bootstrap Monte Carlo, expected shortfall, stress replays (D-124)
│   ├── signals/                 # C3
│   │   ├── registry.py          # SignalPlugin protocol + registration
│   │   ├── plugins/             # news_severity.py, price_shock.py, filing.py, halt.py,
│   │   │                        # social_surge.py, corroboration.py, earnings.py (D-132)
│   │   ├── classify_rules.py    # stage-1 rules
│   │   ├── classify_llm.py      # stage-2 Haiku/Opus refinement
│   │   ├── propagate.py         # graph propagation
│   │   └── score.py             # p_buy/p_hold/p_sell
│   ├── risk/                    # C5
│   │   ├── holdings.py          # ledger → lots → positions (decrypting per user)
│   │   ├── exposure.py          # stock / sector / theme / co-movement groups (D-123)
│   │   ├── scenarios.py         # weekly per-portfolio scenario + stress job (D-124)
│   │   ├── rules.py             # holding style, caps, glide path, dip-buying
│   │   ├── sizing.py            # ATR stop, target, ratio, size (stop cap and gap cap, D-116)
│   │   ├── tax.py               # lots, ST/LT, wash-sale checks
│   │   ├── recommend.py         # RecommendationEngine
│   │   ├── portfolios.py        # main / real test / paper benchmark
│   │   ├── reconcile.py         # monthly broker CSV vs ledger
│   │   ├── brokers/             # CSV parsers per broker (plug-ins)
│   │   └── ask.py               # ask-about-ticker orchestration
│   ├── alerts/                  # C6
│   │   ├── router.py            # level, dedupe, cooldown, rate limit, quiet time
│   │   ├── compose.py           # message building + numeric verification
│   │   ├── escalation.py        # ack timers, repeat, second call
│   │   ├── channels/            # base.py, ntfy.py, whatsapp.py, voice.py, email.py
│   │   ├── inbound.py           # WhatsApp inbound dispatcher
│   │   ├── trade_parser.py      # rules grammar + LLM fallback
│   │   └── digests.py           # morning digest, weekly/monthly reports
│   ├── api/                     # C7 backend
│   │   ├── app.py               # FastAPI factory, middleware
│   │   ├── deps.py              # current_user, UserScope, admin guard
│   │   ├── auth/                # webauthn.py, password_totp.py, sessions.py
│   │   ├── routes/              # portfolios.py, ledger.py, alerts.py, review.py, settings.py,
│   │   │                        # approvals.py, ask.py, system.py, webhooks.py
│   │   └── schemas/             # Pydantic request/response models
│   ├── jobs/                    # Procrastinate task definitions (thin wrappers → services)
│   ├── regime/  backtest/       # C4   (§12)
│   ├── graphintel/              # C10  (§12)
│   ├── spend/                   # C8   (§12)
│   └── loans/                   # C9   (§12)
├── web/                         # React + TypeScript + Vite PWA (C7 frontend)
├── migrations/                  # Alembic (expand/contract)
├── deploy/
│   ├── compose.yml              # all services, memory limits
│   ├── Caddyfile
│   └── scripts/                 # deploy.sh, backup.sh, restore_test.sh
└── tests/
    ├── unit/  adapters/fixtures/  integration/  isolation/  e2e/
```

**Dependency rule:** `core` ← `store` ← (`ingest`, `signals`, `risk`, `alerts`, …) ← (`jobs`, `api`). `quant` depends only on `core` (and numpy/scipy) and may be used by `signals`, `risk`, `regime` and `backtest`.
- Component packages never import each other's internals. They communicate only through repositories and queued jobs.
- A test (`tests/unit/test_import_boundaries.py`) enforces this rule.

---

## 2. Runtime topology

### 2.1 Containers (one `deploy/compose.yml`)
| Service | Command | Memory limit | Notes |
|---|---|---|---|
| `postgres` | PostgreSQL 18 + AGE 1.8.0 (image pinned by digest, D-135) | 1,200 MB | `shared_buffers=384MB`, `max_connections=60`. Only on the internal network |
| `api` | `uvicorn finance.api.app:create_app --workers 2` | 300 MB | Serves `/api/v1`, `/webhooks/*`, and the built PWA static files |
| `stream` | `python -m finance.ingest.stream` | 250 MB | Long-lived sockets: Alpaca news, 1-min bars for up to 30 stocks (free-plan cap, D-108; the rest is polled every minute by `poll`), Bluesky. X is polled (D-109) |
| `worker-fast` | `python -m finance.jobs.worker --queues fast,inbound,alert` | 300 MB | Concurrency 8. Latency-critical. Until slow and periodic jobs exist, a single `worker` service runs all queues (0.2c) |
| `worker-slow` | `python -m finance.jobs.worker --queues llm,poll,slow,batch` | 450 MB | Concurrency 4. LLM calls, polling, nightly jobs |
| `scheduler` | `procrastinate worker -q none --periodic` | 120 MB | Periodic tasks only (one instance) |
| `ntfy` | ntfy server | 64 MB | Behind Caddy |
| `caddy` | Caddy | 64 MB | TLS, routing, security headers |
| `firefly`, `firefly-importer` | Firefly III images | 450 MB | Its own database inside the `postgres` instance (C8) |
| **Total** | | **~3.2 GB** | Leaves headroom on 4 GB. Memory alerts at 85% |

### 2.2 Queues
| Queue | Tasks | Target latency |
|---|---|---|
| `fast` | `signal.process_event`, `risk.evaluate_company`, `signal.propagate` | Start < 200 ms after enqueue (LISTEN/NOTIFY) |
| `alert` | `alert.dispatch`, `alert.escalate` | Start < 200 ms |
| `inbound` | `inbound.handle_whatsapp`, `inbound.handle_voice` | < 1 s |
| `llm` | `signal.refine_with_llm`, `alert.write_explanation`, `ask.answer` | Best effort, ~10 s |
| `poll` | One periodic task per polled source | Per-source interval |
| `slow` / `batch` | Nightly and monthly jobs (prices, XBRL, snapshots, backups, reports) | Off-hours |

**Job conventions:**
- Every task is **idempotent**. Its arguments are IDs, never payloads.
- Tasks carry a `correlation_id` and use Procrastinate `queueing_lock`/`lock` keys to avoid duplicate concurrent work (e.g. `lock=f"risk:{company_id}"`).

---

## 3. Cross-cutting modules (C0)

### 3.1 Secrets and configuration (`core/config.py`)
```python
class SecretsProvider(Protocol):
    def get(self, name: str) -> str: ...            # raises SecretMissingError

class ParameterStoreSecrets(SecretsProvider):
    """Reads /finance/<env>/<name> SecureStrings via boto3 using the EC2 instance role.
    Caches in memory for 15 min; never logs values."""

class EnvFileSecrets(SecretsProvider):
    """Development only (Mac / Colima): reads a git-ignored .env."""
```
- **Names:** `db_url`, `master_kek`, `blind_index_key`, `anthropic_api_key`, `alpaca_key`, `alpaca_secret`, `x_bearer`, `whatsapp_token`, `whatsapp_app_secret`, `voice_*`, `smtp_*`, `sec_contact_email`, `ntfy_admin_token`, `simplefin_*` (per user, stored encrypted in the DB rather than in Parameter Store).
- The process **refuses to start** in production if `EnvFileSecrets` is selected.

### 3.2 Database sessions and user scoping (`core/db.py`)
```python
@dataclass(frozen=True)
class UserScope:
    user_id: UUID
    acting_as: Literal["self", "shared_view", "system"]   # system = worker acting for that user

async def scoped_session(scope: UserScope) -> AsyncIterator[AsyncSession]:
    """Opens a transaction and runs SET LOCAL app.user_id = :uid and app.mode = :acting_as.
    Row-level security policies read these values. A session without scope can access shared
    schemas only (ref, market, events, signals, graph)."""
```
- **Two database roles:**
  - `app_rw`: used by the API and workers. Subject to RLS.
  - `app_migrate`: owns the tables and runs migrations. Never used at runtime.
- **There is no `BYPASSRLS` role at runtime.** Workers that serve many users (e.g. alert routing) loop over users and open one scoped session per user.

### 3.3 Settings registry (`core/settings.py`)
```python
class SettingDef(BaseModel):
    key: str                      # e.g. "risk.single_stock_cap"
    type_: type                   # pydantic-validated
    default: Any
    scopes: set[Literal["installation", "user", "company"]]
    description: str

REGISTRY: dict[str, SettingDef]   # populated at import time by each component

async def get_setting(key: str, scope: UserScope | None = None,
                      company_id: UUID | None = None) -> Any:
    """Resolution order: company → user → installation → default."""
```
- **Storage:** values live in `ops.setting`. Every change appends a row to `ops.setting_change`, which records who, old and new values, and when.
- **Key defaults** (from the approved docs):

| Key | Default | Source |
|---|---|---|
| `match.auto_link_threshold` | 0.85 | D-041 |
| `match.unconfirmed_alert_floor` | 0.60 | D-041 |
| `dedupe.minhash_threshold` / `window_hours` | 0.8 / 48 | D-033 |
| `shock.sigma_multiple` | 4.0 (× robust MAD-based normal, on abnormal returns) | C3 §4, D-117, D-118 |
| `shock.baseline_sessions` | 40 (allowed 20–60) | D-117, D-125 |
| `vol.estimator` / `vol.ewma_lambda` | `ewma` / 0.94 | D-117, D-125 |
| `beta.benchmark_default` / `beta.state_noise` | QQQ / tuned in C4 | D-118 |
| `propagate.max_hops` / `decay` / `min_strength` | 2 / 0.5 / 0.05 | D-039 |
| `risk.single_stock_cap` | 0.15 | D-049 |
| `risk.theme_cap_base` / `theme_cap_bonus_max` | 0.35 / 0.25 | D-048 |
| `risk.max_loss_per_trade` | 0.01 | D-051 |
| `risk.max_gap_loss` / `gap_percentile` / `gap_lookback_years` | 0.03 / 0.99 / 3 | D-116 |
| `earnings.p1_eps_miss_pct` / `earnings.p1_requires_guidance_cut` | -10 / true (starting values) | D-132 |
| `earnings.consensus_disagreement_pct` | 5 (flag when Finnhub and headline estimates differ by more) | D-132 |
| `xbrl.revenue_check_tolerance_pct` | 1 (mapped revenue vs 10-K total) | D-134 |
| `risk.review_drawdown_longterm` | 0.25 | D-047 |
| `risk.dip_stages` | [-0.10, -0.20, -0.30] | D-050 |
| `risk.early_ideas_cap` / `per_position` | 0.10 / 0.03 | D-094 |
| `alerts.cooldown_minutes` / `p2_per_hour` / `p1_ack_minutes` | 30 / 5 / 10 | D-060, D-062 |
| `alerts.quiet_start_et` / `quiet_end_et` | 20:00 / 04:00 | D-061 |
| `budget.total_monthly_usd` / `per_user_monthly_usd` | 64 / 10 | D-070, D-081 |
| `backtest.min_deflated_sharpe` / `max_pbo` | 0.95 / 0.25 | D-119, D-125 |
| `risk.comove_threshold` / `comove_lookback_days` | 0.7 / 252 | D-123 |
| `scenario.paths` / `block_days` / `horizon_days` | 10000 / 5 / 252 | D-124 |
| `scenario.drawdown_levels` / `es_level` | [0.20, 0.35] / 0.95 | D-124 |

### 3.4 Encryption (`core/crypto.py`)
- **Envelope scheme (D-072, D-080):**
  - **KEK:** a 256-bit master key in Parameter Store (`master_kek`).
  - **DEK:** a random 256-bit key per user, stored wrapped as `AESGCM(KEK).encrypt(nonce, DEK, aad=b"dek:"+user_id)` in `crypto.user_key`.
  - **Field encryption:** `AESGCM(DEK).encrypt(nonce96, plaintext, aad)`, where `aad = f"{table}:{column}:{row_id}:{user_id}"`. Binding the AAD to the row stops a ciphertext from being copied to another row or user.
  - **Stored format:** `version(1B) | key_version(2B) | nonce(12B) | ciphertext+tag`.
- **Blind index** for lookups on encrypted values (phone numbers, emails): `HMAC-SHA256(blind_index_key, normalize(value))`, stored as `BYTEA` with a unique index.

```python
class CryptoService:
    async def encrypt(self, session, user_id: UUID, aad: str, plaintext: bytes) -> bytes: ...
    async def decrypt(self, session, user_id: UUID, aad: str, blob: bytes) -> bytes: ...  # raises DecryptError
    def blind_index(self, kind: str, value: str) -> bytes: ...  # kinds: email, phone
    async def rotate_user_key(self, session, user_id: UUID) -> int: ...  # new key_version; rows re-encrypted lazily by a batch job
```
- **As built (0.2b), refining the above:**
  - **Every method takes the caller's session.** DEKs are loaded through it, so `crypto.user_key`'s row-level security decides whose key a session may use. A session can't decrypt another user's data, even through a bug elsewhere.
  - **The DEK cache is per session** (one request or one job step), bounded to 64 keys. A process-wide cache would hand out keys without that RLS check.
  - **Authenticated data:** the 3-byte blob header is authenticated together with the caller's AAD, so a blob can't be relabelled with another key version. A wrapped DEK's AAD is `b"dek:" + user_id + key_version`, not just the user id.
  - **Shared view (D-080):** `crypto.user_key` has a `shared_read` policy. In `shared_view` mode a viewer can load an owner's key while the owner has any unrevoked grant to them. The data tables still limit *which rows* are visible by scope, so **every private data table must use the standard policy with its share scope** (`private_table_sql`). Per-purpose keys (one DEK per share scope) are a possible later hardening.
  - **Key rows are never deleted or overwritten.** `app_rw` may only set `retired_at`. The first key is created on first use, under a per-user advisory lock.
  - **Blind index normalization:** emails are trimmed and lower-cased. Phones become E.164 digits without the `+` and must include the country code (8–15 digits).
  - **Startup:** the API refuses to start with malformed keys, and in prod with missing ones. Master-key (KEK) rotation is not built yet.
- **What is encrypted:**
  - ledger quantities, prices and fees
  - account labels and broker names
  - thesis text
  - phone numbers and emails
  - spending amounts, descriptions and merchants
  - loan terms
  - mailbox and SimpleFIN tokens
- **What stays in clear for routing:** `user_id`, `listing_id`/`company_id`, timestamps and enums. *Trade-off:* someone with database access can see *which* companies a user holds, but not how much.

### 3.5 Budget guard (`core/budget.py`)
```python
class BudgetGuard:
    async def reserve(self, service: Service, user_id: UUID | None, est_usd: Decimal) -> Reservation:
        """In one transaction: SELECT ... FOR UPDATE on ops.budget_cap rows for
        (service), (service,user), (total), (total,user); sum month-to-date spend from
        ops.budget_ledger + open reservations; raise BudgetExceeded if est would cross any cap.
        Emits a System alert once per month per cap when spend crosses 80%."""
    async def settle(self, r: Reservation, actual_usd: Decimal, units: dict) -> None: ...
    async def release(self, r: Reservation) -> None: ...  # call failed, no charge
```
- **As built (0.2c):**
  - **Caps** come from the settings registry (`budget.total_monthly_usd`, `budget.per_user_monthly_usd`, `budget.service_monthly_usd`, `budget.warn_fraction`). A row in `ops.budget_cap`, which only the admin path can write, overrides a setting for one service and/or user.
  - **Serialization:** one transaction-level advisory lock covers every reservation, instead of `FOR UPDATE` on cap rows. Calls are few per minute, so a single lock costs nothing, and the cap check plus the insert become atomic.
  - **Other users' spend:** RLS hides other users' ledger rows. Totals come from `ops.budget_month_spend(month, service)`, a `SECURITY DEFINER` function that returns only sums, never rows: everyone's total, the service total, and the session user's own figures.
  - **Shared costs** (`user_id` NULL, e.g. X polling for everyone) are visible to all users, but only unscoped system jobs may write them.
  - **The 80% warning** is returned on the reservation and logged. C6 turns it into a System alert.
  - **Stale reservations:** a reservation still open after 15 minutes (a crashed or killed call) stops counting toward caps.
  - **Failed calls:** an error status from the API releases the reservation. A timeout or an unusable answer is settled at the estimate, because the server may already have billed it.
- **Use:** `async with guard.charge(Service.CLAUDE, user_id, est) as r:` wraps every paid call.
- **On `BudgetExceeded`,** callers take their documented fallback:
  - rules-only classification
  - ntfy instead of WhatsApp
  - X paused for the rest of the month

### 3.6 LLM gateway (`core/llm.py`)
```python
class PublicText(str): ...                 # only constructible from events.event public fields
class AnonymizedContext(BaseModel):        # percentages, flags, enums only — validator rejects
    ...                                    # currency amounts, names, account ids, emails, phones

class LLMGateway:
    async def classify_news(self, text: PublicText, model: Model) -> NewsClassification: ...
    async def write_explanation(self, facts: AnonymizedContext, template_id: str) -> str: ...
    async def parse_trade_text(self, text_with_placeholders: str) -> ParsedTrade: ...
    async def extract_links(self, text: PublicText) -> list[ExtractedLink]: ...    # C10
```
- **Models:** `claude-haiku-5-5` by default, with thinking off or low effort for classification (D-114); `claude-opus-5-5` for the severity 4–5 second look on **held stocks only**, under a daily cap (D-114).
- **Provider:** the Anthropic API (D-115). Slow-path work (C10 extraction, theme tagging, backfill) goes through the Message Batches API at 50% off, and fixed instructions are prompt-cached.
- **Output format:** the API's structured output, with Pydantic schemas.
- **Timeouts and retries:** a 20 s timeout and 2 retries on 429/5xx (§10).
- **Pre-send check:** a `PIIGuard` scan (SSN, card numbers passing the Luhn check, account-like digit runs, emails, phone numbers) runs on every prompt. If it matches, the call raises `PIIBlockedError` and is never sent.
- **Every call** goes through `BudgetGuard` and is logged with tokens and cost, never with the prompt body.

### 3.7 Calendar (`core/calendar.py`)
- Uses `exchange_calendars` (XNYS; XNSE for India watchlists).
- **API:**
  - `is_quiet(now, user) -> bool`
  - `next_quiet_end(now) -> datetime` (04:00 ET on the next trading day)
  - `session(now) -> Literal["pre","regular","post","closed"]`

### 3.8 Logging (`core/logging.py`)
- JSON lines with these fields: `ts`, `level`, `logger`, `msg`, `correlation_id`, `user_ref` (a hashed user id), `component`.
- **`RedactionFilter`** masks:
  - `Authorization`/`Bearer` values
  - `https://user:pass@` URLs
  - emails
  - E.164 phone numbers
  - digit runs of 9 or more (account and card numbers)
  - SSN patterns
  - SimpleFIN access URLs
- Kept 30 days (Docker log rotation, `max-size=50m`, `max-file=10`, plus the daily file sink).

---

## 4. Database schema (DDL and indexes)

The DDL below is representative. Alembic migrations are the source of truth. Every private table:
- has `user_id UUID NOT NULL`
- has RLS enabled with the standard policy (§4.8)
- has `UPDATE`/`DELETE` revoked where it is add-only

### 4.1 Reference data (`ref`, shared, point in time)
```sql
CREATE SCHEMA ref;

CREATE TABLE ref.company (
  company_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name         TEXT NOT NULL,
  is_public    BOOLEAN NOT NULL DEFAULT TRUE,          -- private companies allowed (D-093)
  country      CHAR(2),
  sector       TEXT,
  industry     TEXT,
  status       TEXT NOT NULL DEFAULT 'active',         -- active | delisted | merged
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ref.listing (
  listing_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id   UUID NOT NULL REFERENCES ref.company,
  ticker       TEXT NOT NULL,
  exchange     TEXT NOT NULL,                          -- XNAS, XNYS, XNSE ...
  currency     CHAR(3) NOT NULL,
  valid_from   DATE NOT NULL,
  valid_to     DATE,                                   -- NULL = current
  known_from   TIMESTAMPTZ NOT NULL DEFAULT now(),
  known_to     TIMESTAMPTZ
);
CREATE INDEX ix_listing_ticker_current ON ref.listing (exchange, ticker) WHERE valid_to IS NULL AND known_to IS NULL;
CREATE INDEX ix_listing_company ON ref.listing (company_id);

CREATE TABLE ref.identifier (
  company_id UUID NOT NULL REFERENCES ref.company,
  scheme     TEXT NOT NULL,                            -- CIK, ISIN, CUSIP, FIGI, NSE ...
  value      TEXT NOT NULL,
  valid_from DATE NOT NULL, valid_to DATE,
  known_from TIMESTAMPTZ NOT NULL DEFAULT now(), known_to TIMESTAMPTZ,
  PRIMARY KEY (scheme, value, valid_from, known_from)
);

CREATE TABLE ref.alias (
  alias_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES ref.company,
  text_norm  TEXT NOT NULL,                            -- lowercased, punctuation stripped
  source     TEXT NOT NULL,                            -- seed | sec | wikidata | user_correction
  confidence NUMERIC(3,2) NOT NULL
);
CREATE INDEX ix_alias_trgm ON ref.alias USING gin (text_norm gin_trgm_ops);  -- pg_trgm

-- XBRL tag -> core concept mappings (D-134). Shared reference data; admin approves AI proposals.
CREATE TABLE ref.xbrl_concept_map (
  map_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id   UUID REFERENCES ref.company,               -- NULL = applies to all companies (built-in alias)
  concept      TEXT NOT NULL,                             -- revenue | eps_diluted | operating_income | ...
  xbrl_tag     TEXT NOT NULL,                             -- e.g. us-gaap:Revenues, nvda:...
  origin       TEXT NOT NULL,                             -- builtin | ai_proposal | admin
  status       TEXT NOT NULL,                             -- proposed | approved | rejected
  evidence     JSONB NOT NULL,                            -- tag label/definition text, check results
  decided_by   UUID, decided_at TIMESTAMPTZ,
  UNIQUE (company_id, concept, xbrl_tag)
);
```

### 4.2 Market data (`market`, shared)
```sql
CREATE TABLE market.price_daily (
  listing_id UUID NOT NULL REFERENCES ref.listing,
  d          DATE NOT NULL,
  open NUMERIC(18,6), high NUMERIC(18,6), low NUMERIC(18,6), close NUMERIC(18,6),
  adj_close  NUMERIC(18,6),
  volume     BIGINT,
  known_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (listing_id, d)
);

CREATE TABLE market.price_1min (
  listing_id UUID NOT NULL,
  ts         TIMESTAMPTZ NOT NULL,
  o NUMERIC(18,6), h NUMERIC(18,6), l NUMERIC(18,6), c NUMERIC(18,6),
  v BIGINT,                                            -- IEX-only volume (C1 R4)
  PRIMARY KEY (listing_id, ts)
) PARTITION BY RANGE (ts);                             -- monthly partitions created by a batch job

-- Earnings calendar and consensus, point in time (D-132, D-133): one row per fetch that changed values.
CREATE TABLE market.earnings_calendar (
  listing_id      UUID NOT NULL REFERENCES ref.listing,
  fiscal_year     INT NOT NULL, fiscal_quarter INT NOT NULL,
  report_date     DATE, report_hour TEXT,                 -- bmo | amc | '' (unknown)
  eps_estimate    NUMERIC(18,6), revenue_estimate NUMERIC(24,2),
  eps_actual      NUMERIC(18,6), revenue_actual   NUMERIC(24,2),
  source          TEXT NOT NULL DEFAULT 'finnhub',
  known_at        TIMESTAMPTZ NOT NULL,                   -- when we fetched these values
  PRIMARY KEY (listing_id, fiscal_year, fiscal_quarter, known_at)
);

CREATE TABLE market.corporate_action (
  action_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  listing_id UUID NOT NULL REFERENCES ref.listing,
  kind       TEXT NOT NULL,                            -- split | cash_dividend | symbol_change
  ex_date    DATE NOT NULL,
  ratio      NUMERIC(18,8), amount NUMERIC(18,6),
  source     TEXT NOT NULL,
  UNIQUE (listing_id, kind, ex_date)
);

-- Auto watch list (D-022) as a view over all users' holdings + watchlists (SECURITY DEFINER
-- function returning listing_id only, so no per-user detail leaks to the stream process).
CREATE FUNCTION market.auto_watchlist() RETURNS TABLE(listing_id UUID) ...;
```

### 4.3 Events (`events`, shared, add-only)
```sql
CREATE TYPE events.kind AS ENUM ('news','filing','halt','social','price_bar','fundamental',
                                 'macro','corporate_action','press_release');

CREATE TABLE events.event (
  event_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source          TEXT NOT NULL,
  source_item_id  TEXT NOT NULL,
  kind            events.kind NOT NULL,
  published_at    TIMESTAMPTZ,
  received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  title           TEXT,
  body            TEXT,
  url             TEXT,
  numbers         JSONB NOT NULL DEFAULT '[]',          -- extracted figures for dedupe/C3
  entities        JSONB NOT NULL DEFAULT '[]',
  raw             JSONB NOT NULL,                       -- untouched payload (D-023)
  fingerprint     BYTEA NOT NULL,                       -- SHA-256 (D-033)
  url_fingerprint BYTEA,
  cluster_id      UUID NOT NULL,
  is_update       BOOLEAN NOT NULL DEFAULT FALSE,       -- adds new facts to its cluster
  correlation_id  UUID NOT NULL,
  CONSTRAINT uq_event_source_item UNIQUE (source, source_item_id)   -- idempotent ingest
);
CREATE INDEX ix_event_fingerprint ON events.event (fingerprint);
CREATE INDEX ix_event_cluster ON events.event (cluster_id, received_at);
CREATE INDEX ix_event_received ON events.event (received_at DESC);

CREATE TABLE events.event_company (
  event_id   UUID NOT NULL REFERENCES events.event,
  company_id UUID NOT NULL REFERENCES ref.company,
  confidence NUMERIC(3,2) NOT NULL,
  status     TEXT NOT NULL,                             -- linked | unconfirmed | review
  PRIMARY KEY (event_id, company_id)
);
CREATE INDEX ix_event_company_company ON events.event_company (company_id, event_id);

CREATE TABLE events.event_cluster (
  cluster_id        UUID PRIMARY KEY,
  first_event_id    UUID NOT NULL,
  first_source      TEXT NOT NULL,
  first_received_at TIMESTAMPTZ NOT NULL,
  source_count      INT NOT NULL DEFAULT 1,
  minhash           BYTEA NOT NULL                      -- serialized datasketch MinHash
);

CREATE TABLE events.source_health (
  source TEXT PRIMARY KEY,
  last_item_at TIMESTAMPTZ, last_error_at TIMESTAMPTZ, last_error TEXT,
  items_1h INT NOT NULL DEFAULT 0, errors_1h INT NOT NULL DEFAULT 0,
  p50_lag_ms INT, status TEXT NOT NULL DEFAULT 'ok'      -- ok | degraded | silent
);

REVOKE UPDATE, DELETE ON events.event FROM app_rw;
```

### 4.4 Signals and scores (`signals`, shared)
```sql
CREATE TABLE signals.signal (
  signal_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  signal_type   TEXT NOT NULL,                          -- plugin name
  company_id    UUID NOT NULL REFERENCES ref.company,
  strength      NUMERIC(4,3) NOT NULL CHECK (strength BETWEEN 0 AND 1),
  direction     SMALLINT NOT NULL CHECK (direction IN (-1, 1)),
  confidence    NUMERIC(4,3) NOT NULL,
  severity      SMALLINT,                               -- 1..5 for news/filing/halt
  half_life_min INT NOT NULL,
  stage         TEXT NOT NULL,                          -- rules | refined | not_refined
  supersedes    UUID REFERENCES signals.signal,          -- refined version of a provisional one
  path          JSONB NOT NULL DEFAULT '[]',            -- propagation path (D-039)
  explanation   TEXT NOT NULL,
  source_events UUID[] NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_signal_company_time ON signals.signal (company_id, created_at DESC);

-- One row per earnings release (D-132). Extracted values carry their source quote.
CREATE TABLE signals.earnings_event (
  earnings_event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id        UUID NOT NULL, fiscal_year INT NOT NULL, fiscal_quarter INT NOT NULL,
  released_at       TIMESTAMPTZ NOT NULL, source_event_ids UUID[] NOT NULL,
  eps_adjusted      NUMERIC(18,6), eps_gaap NUMERIC(18,6), revenue NUMERIC(24,2),
  eps_consensus     NUMERIC(18,6), revenue_consensus NUMERIC(24,2),  -- as known before release
  eps_surprise_pct  NUMERIC(9,4), revenue_surprise_pct NUMERIC(9,4),
  guidance_change   TEXT,                                   -- raised | maintained | lowered | initiated | none
  guidance_basis    TEXT,                                   -- numeric | text (Haiku label, D-132)
  quotes            JSONB NOT NULL,                         -- field -> exact source quote
  xbrl_confirmed    BOOLEAN NOT NULL DEFAULT false, mismatch JSONB,
  UNIQUE (company_id, fiscal_year, fiscal_quarter)
);

CREATE TABLE signals.company_score (
  company_id  UUID NOT NULL REFERENCES ref.company,
  as_of       TIMESTAMPTZ NOT NULL,
  net_score   NUMERIC(6,4) NOT NULL,
  p_buy NUMERIC(4,3) NOT NULL, p_hold NUMERIC(4,3) NOT NULL, p_sell NUMERIC(4,3) NOT NULL,
  regime      TEXT,
  explanation JSONB NOT NULL,                           -- top signals + paths
  CHECK (abs(p_buy + p_hold + p_sell - 1) < 0.001),
  PRIMARY KEY (company_id, as_of)
);

CREATE TABLE signals.signal_weight_active (
  signal_type TEXT NOT NULL, regime TEXT NOT NULL,
  weight NUMERIC(5,4) NOT NULL,
  valid_from TIMESTAMPTZ NOT NULL, valid_to TIMESTAMPTZ,
  approved_by UUID, proposal_id UUID,
  PRIMARY KEY (signal_type, regime, valid_from)
);
```

### 4.5 Portfolio (`portfolio`, private)
```sql
CREATE TYPE portfolio.kind AS ENUM ('main','real_test','paper_benchmark');
CREATE TYPE portfolio.entry_type AS ENUM ('opening','buy','sell','split','dividend','correction');
CREATE TYPE portfolio.entry_source AS ENUM ('csv','whatsapp_text','whatsapp_button','dashboard','system');

CREATE TABLE portfolio.portfolio (
  portfolio_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      UUID NOT NULL REFERENCES auth.app_user,
  kind         portfolio.kind NOT NULL,
  enc_label    BYTEA NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, kind)
);

CREATE TABLE portfolio.account (
  account_id    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       UUID NOT NULL,
  portfolio_id  UUID NOT NULL REFERENCES portfolio.portfolio,
  enc_broker    BYTEA NOT NULL,                         -- broker name + account label
  jurisdiction  CHAR(2) NOT NULL DEFAULT 'US',          -- D-083
  currency      CHAR(3) NOT NULL DEFAULT 'USD',
  tax_treatment TEXT NOT NULL DEFAULT 'taxable'         -- taxable | ira | roth ...
);

CREATE TABLE portfolio.ledger_entry (
  entry_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           UUID NOT NULL,
  account_id        UUID NOT NULL REFERENCES portfolio.account,
  listing_id        UUID NOT NULL REFERENCES ref.listing,
  entry_type        portfolio.entry_type NOT NULL,
  trade_time        TIMESTAMPTZ NOT NULL,
  enc_payload       BYTEA NOT NULL,                     -- {qty, price, fees, lot_ref, note}
  key_version       SMALLINT NOT NULL,
  source            portfolio.entry_source NOT NULL,
  recommendation_id UUID,
  corrects_entry_id UUID REFERENCES portfolio.ledger_entry,
  idempotency_key   TEXT NOT NULL,                      -- e.g. wa message id, csv row hash
  recorded_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, idempotency_key)
);
CREATE INDEX ix_ledger_user_listing ON portfolio.ledger_entry (user_id, listing_id, trade_time);
REVOKE UPDATE, DELETE ON portfolio.ledger_entry FROM app_rw;

CREATE TABLE portfolio.thesis (
  thesis_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL, listing_id UUID NOT NULL,
  enc_text BYTEA NOT NULL, status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE portfolio.risk_profile (
  user_id UUID NOT NULL,
  company_id UUID,                                      -- NULL = portfolio default
  portfolio_kind portfolio.kind NOT NULL DEFAULT 'main',
  level NUMERIC(3,2) NOT NULL CHECK (level BETWEEN 0 AND 1),   -- 0.2 / 0.5 / 0.8 / custom
  holding_style TEXT NOT NULL DEFAULT 'long_term',      -- long_term | trade
  valid_from TIMESTAMPTZ NOT NULL DEFAULT now(), valid_to TIMESTAMPTZ
);

CREATE TABLE portfolio.recommendation (
  rec_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       UUID NOT NULL,
  portfolio_kind portfolio.kind NOT NULL,
  listing_id    UUID NOT NULL,
  action        TEXT NOT NULL,                          -- buy | add | hold | trim | sell | review
  enc_figures   BYTEA NOT NULL,                         -- qty, stop, target, ratio, tax impact
  p_buy NUMERIC(4,3), p_hold NUMERIC(4,3), p_sell NUMERIC(4,3),
  reasons       JSONB NOT NULL,                         -- signal ids, rule ids (no amounts)
  status        TEXT NOT NULL DEFAULT 'open',           -- open | done | done_differently | skipped | expired | superseded
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at    TIMESTAMPTZ
);
CREATE INDEX ix_rec_user_open ON portfolio.recommendation (user_id, status, created_at DESC);

CREATE TABLE portfolio.reconciliation (
  recon_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL, account_id UUID NOT NULL,
  as_of DATE NOT NULL, enc_differences BYTEA NOT NULL,
  status TEXT NOT NULL,                                 -- matched | differences | resolved
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE portfolio.watchlist (
  user_id UUID NOT NULL, listing_id UUID NOT NULL,
  added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, listing_id)
);
```

### 4.6 Alerts and messaging (`alerts`, private)
```sql
CREATE TYPE alerts.level AS ENUM ('P1','P2','P3','SYSTEM');
CREATE TYPE alerts.state AS ENUM ('created','held','sent','acked','escalated','unacked','superseded','expired');

CREATE TABLE alerts.alert (
  alert_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      UUID NOT NULL,
  level        alerts.level NOT NULL,
  state        alerts.state NOT NULL DEFAULT 'created',
  dedupe_key   TEXT NOT NULL,                           -- f"{company_id}:{cluster_id}" or system key
  company_id   UUID,
  rec_id       UUID REFERENCES portfolio.recommendation,
  enc_body     BYTEA NOT NULL,                          -- rendered text per channel
  version      INT NOT NULL DEFAULT 1,                  -- bumps on update / escalation
  hold_until   TIMESTAMPTZ,                             -- quiet time
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  sent_at      TIMESTAMPTZ, acked_at TIMESTAMPTZ,
  correlation_id UUID NOT NULL,
  UNIQUE (user_id, dedupe_key)
);
CREATE INDEX ix_alert_user_time ON alerts.alert (user_id, created_at DESC);
CREATE INDEX ix_alert_pending_ack ON alerts.alert (state, sent_at) WHERE state IN ('sent','escalated');

CREATE TABLE alerts.delivery (
  delivery_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id UUID NOT NULL REFERENCES alerts.alert, user_id UUID NOT NULL,
  channel TEXT NOT NULL,                                -- ntfy | whatsapp | voice | email
  alert_version INT NOT NULL,
  provider_msg_id TEXT,
  status TEXT NOT NULL,                                 -- queued | sent | delivered | failed | blocked_budget
  error TEXT, attempted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE alerts.inbound_message (
  inbound_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID,                                         -- NULL when sender unknown (logged, ignored)
  channel TEXT NOT NULL, provider_msg_id TEXT NOT NULL,
  enc_body BYTEA, kind TEXT,                            -- trade | button | ask | thesis | command | unknown
  received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  handled_at TIMESTAMPTZ, result JSONB,
  UNIQUE (channel, provider_msg_id)                     -- webhook retries are idempotent
);

CREATE TABLE alerts.mute (
  user_id UUID NOT NULL, company_id UUID NOT NULL, until_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (user_id, company_id)
);
```

### 4.7 Auth and operations (`auth`, `ops`, `crypto`)
```sql
CREATE TABLE auth.app_user (
  user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  role TEXT NOT NULL CHECK (role IN ('admin','member')),
  enc_display_name BYTEA NOT NULL,
  email_bidx BYTEA UNIQUE, enc_email BYTEA,
  phone_bidx BYTEA UNIQUE, enc_phone BYTEA,             -- E.164; blind index for webhook lookup
  household_id UUID,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- app_rw may UPDATE only the profile columns (enc_*, *_bidx); role, status and household are
-- changed by admin functions, so a member can't promote themselves. Users are never deleted.
CREATE TABLE auth.webauthn_credential (cred_id BYTEA PRIMARY KEY, user_id UUID NOT NULL,
  public_key BYTEA NOT NULL, sign_count BIGINT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE auth.password_totp (user_id UUID PRIMARY KEY, argon2_hash TEXT NOT NULL,
  enc_totp_secret BYTEA NOT NULL, enabled BOOLEAN NOT NULL DEFAULT TRUE);
CREATE TABLE auth.session (session_hash BYTEA PRIMARY KEY, user_id UUID NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ, ip_hash BYTEA);
CREATE TABLE auth.share_grant (owner_id UUID NOT NULL, viewer_id UUID NOT NULL,
  scope TEXT NOT NULL CHECK (scope IN ('portfolio_read','alerts_read','spend_read')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ,
  PRIMARY KEY (owner_id, viewer_id, scope));
CREATE TABLE auth.audit_log (id BIGSERIAL PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_id UUID, subject_user_id UUID, action TEXT NOT NULL, detail JSONB NOT NULL DEFAULT '{}');

CREATE TABLE crypto.user_key (user_id UUID NOT NULL, key_version SMALLINT NOT NULL,
  wrapped_dek BYTEA NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), retired_at TIMESTAMPTZ,
  PRIMARY KEY (user_id, key_version));

CREATE TABLE ops.setting (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope TEXT NOT NULL, scope_id UUID, key TEXT NOT NULL, value JSONB NOT NULL,
  UNIQUE NULLS NOT DISTINCT (scope, scope_id, key));   -- scope_id is NULL for installation scope
CREATE TABLE ops.setting_change (id BIGSERIAL PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_id UUID, scope TEXT, scope_id UUID, key TEXT, old_value JSONB, new_value JSONB);
CREATE TABLE ops.budget_cap (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  service TEXT NOT NULL, user_id UUID, monthly_usd NUMERIC(10,2) NOT NULL,
  UNIQUE NULLS NOT DISTINCT (service, user_id));       -- service 'total' for overall caps
CREATE TABLE ops.budget_ledger (id BIGSERIAL PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now(),
  service TEXT NOT NULL, user_id UUID, month DATE NOT NULL, usd NUMERIC(10,4) NOT NULL,
  units JSONB NOT NULL, status TEXT NOT NULL,            -- reserved | settled | released
  est_usd NUMERIC(10,4) NOT NULL, settled_at TIMESTAMPTZ);
CREATE INDEX ix_budget_month ON ops.budget_ledger (month, service, user_id);
```

### 4.8 Row-level security (standard policy)
```sql
-- Applied by a migration helper to every private table T:
ALTER TABLE T ENABLE ROW LEVEL SECURITY;
ALTER TABLE T FORCE ROW LEVEL SECURITY;

CREATE POLICY own_rows ON T
  USING      (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid)
  WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), '')::uuid);

-- Read-only sharing (D-080): SELECT only, only for the shared scope, never for admin by role.
CREATE POLICY shared_read ON T FOR SELECT
  USING (current_setting('app.mode', true) = 'shared_view'
         AND EXISTS (SELECT 1 FROM auth.share_grant g
                     WHERE g.owner_id = T.user_id
                       AND g.viewer_id = NULLIF(current_setting('app.user_id', true), '')::uuid
                       AND g.scope = '<scope for T>' AND g.revoked_at IS NULL));
```
- **A missing `app.user_id`** makes `current_setting` return NULL, so no rows match. Unscoped sessions see nothing private.
- **Why `NULLIF`:** once a transaction-local value has been reset at commit, `current_setting` returns `''` rather than NULL on that pooled connection, and `''::uuid` would raise an error. `NULLIF` turns both cases into NULL.
- The policy SQL is generated by `store/rls.py::private_table_sql`, which both the migrations and the isolation tests use.

---

## 5. Core interfaces and class signatures

### 5.1 C1 Ingestion
```python
class RawItem(BaseModel):
    source: str
    source_item_id: str
    payload: dict
    received_at: datetime

class NormalizedEvent(BaseModel):
    source: str; source_item_id: str; kind: EventKind
    published_at: datetime | None; received_at: datetime
    title: str | None; body: str | None; url: str | None
    numbers: list[ExtractedNumber]; entities: list[str]
    raw: dict

class SourceAdapter(Protocol):
    name: str
    mode: Literal["stream", "poll", "batch"]
    expected_heartbeat: HeartbeatRule            # e.g. 30 min during regular session

    async def fetch(self, since: datetime | None) -> AsyncIterator[RawItem]: ...  # poll/batch
    async def stream(self) -> AsyncIterator[RawItem]: ...                         # stream
    def normalize(self, item: RawItem) -> list[NormalizedEvent]: ...             # pure, unit-tested

class IngestPipeline:
    async def ingest(self, ev: NormalizedEvent) -> IngestResult:
        """match companies → fingerprint → dedupe/cluster → insert (idempotent) →
        defer signal.process_event if new or is_update. Returns IngestResult(event_id,
        cluster_id, status: new|duplicate|update)."""

class CompanyMatcher:
    async def match(self, ev: NormalizedEvent) -> list[CompanyMatch]:  # (company_id, confidence, method)
        """Order: explicit tickers/CIK in payload (1.0) → exact alias (0.95) →
        trigram alias similarity (scaled) → none."""

class Deduper:
    def fingerprint(self, ev: NormalizedEvent, company_id: UUID | None) -> bytes:
        """SHA-256 over normalize(title)|normalize(body)|company_id|published date."""
    async def assign_cluster(self, ev, fp: bytes, companies) -> ClusterDecision:
        """exact fp hit → duplicate; else MinHash LSH (datasketch, num_perm=128) over
        5-word shingles among clusters of the same company in the last 48 h; merge only if
        jaccard ≥ 0.8 AND numbers/entities match; if new numbers/entities → update.
        Texts < 12 tokens never merge on similarity."""
```
- **The LSH index** lives in memory in `stream` and `worker-fast`. It is rebuilt at startup from the clusters of the last 48 h, which stay small (thousands of entries).

### 5.2 C3 Signals
```python
class Signal(BaseModel):
    signal_type: str; company_id: UUID
    strength: confloat(ge=0, le=1); direction: Literal[-1, 1]
    confidence: confloat(ge=0, le=1); severity: int | None
    half_life_min: int; stage: Literal["rules", "refined", "not_refined"]
    explanation: str; source_events: list[UUID]; path: list[PathHop] = []

class SignalPlugin(Protocol):
    name: str
    consumes: set[EventKind]
    def produce(self, event: EventView, ctx: SignalContext) -> list[Signal]: ...   # pure; no I/O

class RuleClassifier:
    def classify(self, event: EventView) -> NewsClassification: ...
    # keyword tables + 8-K item map (4.02→5, 5.02→4, 1.01→3 …) + halt codes; all in settings

class Propagator:
    async def propagate(self, sig: Signal) -> list[Signal]:
        """openCypher via AGE: neighbors up to max_hops; strength' = strength * impact_weight
        * decay^hop; competitor edges flip direction; drop below min_strength; attach path."""

class ScoreEngine:
    async def rescore(self, company_id: UUID, now: datetime) -> CompanyScore:
        """net = Σ weight(type, regime) * confidence * strength * direction * 0.5^(age/half_life)
        p_* via a logistic mapping with a hold band; persists signals.company_score."""
```

### 5.3 C5 Risk
```python
class Position(BaseModel):
    listing_id: UUID; qty: Decimal; avg_cost: Decimal
    lots: list[TaxLot]; account_id: UUID

class HoldingsService:
    async def positions(self, scope: UserScope, kind: PortfolioKind) -> list[Position]:
        """Decrypt ledger rows, replay in trade_time order (splits from corporate_action),
        FIFO lot assignment by default. Cached per user for 60 s; invalidated on ledger insert."""

class RecommendationEngine:
    async def evaluate(self, scope: UserScope, company_id: UUID, trigger: Trigger) -> Recommendation | None:
        """1) load position, exposure, thesis, risk profile, regime, surplus, early-ideas usage
           2) severity override (D-088) → review/sell suggestion regardless of weights
           3) holding-style rules (D-047): review alert at peak-25% for long-term
           4) caps & glide path (D-048/D-049), dip stages (D-050)
           5) sizing (D-051) via Sizer; tax via TaxChecker (D-052)
           6) emergency-fund gate (D-102) for buys
           returns Recommendation with exact figures, or None if no action."""

class Sizer:
    def plan(self, price: Decimal, atr14: Decimal, level: Decimal, target: Decimal,
             portfolio_value: Decimal, caps: CapState, gap_drop: Decimal) -> SizingPlan | Rejection:
        """stop = price - k(level)*ATR; ratio = (target-price)/(price-stop);
        reject if ratio < min_ratio(level);
        gap_drop = 99th-percentile overnight/earnings drop (quant.gaps, D-116; sector figure if history is short);
        qty = min(max_loss/(price-stop), max_gap_loss*portfolio_value/(price*gap_drop), cap_room/price).
        SizingPlan carries both the stop loss and the gap loss in dollars for the message."""

class TaxChecker:
    def assess_sell(self, lots: list[TaxLot], qty: Decimal, now: date) -> TaxAssessment: ...
    async def wash_sale_risk(self, scope: UserScope, listing_id: UUID, on: date) -> bool: ...  # across all accounts
```

### 5.4 C6 Alerts
```python
class AlertRequest(BaseModel):
    user_id: UUID; level: Level; dedupe_key: str; company_id: UUID | None
    rec_id: UUID | None; facts: AnonymizedContext; figures: dict; correlation_id: UUID

class AlertRouter:
    async def submit(self, req: AlertRequest) -> AlertDecision:
        """upsert by (user_id, dedupe_key): new → create; existing & same/lower level → update
        (version+1, 'now confirmed by …'); higher level → escalate. Apply mute (never P1),
        cooldown, P2 token bucket (5/h → bundle), quiet time (P2 → held until next_quiet_end;
        P3 → digest). Defer alert.dispatch."""

class Channel(Protocol):
    name: str
    async def send(self, user: UserContact, msg: RenderedMessage) -> DeliveryResult: ...

class Composer:
    async def render(self, alert: Alert, channel: str) -> RenderedMessage:
        """Template with code figures; optional LLM explanation (LLMGateway.write_explanation);
        verify_numbers(): every number in LLM text must appear in figures/facts (±rounding) —
        otherwise fall back to template-only text."""

class EscalationService:
    async def check(self, alert_id: UUID) -> None:
        """Scheduled at sent_at + p1_ack_minutes: if not acked → state escalated,
        repeat ntfy + second voice call + email 'unacknowledged'."""
```

### 5.5 C7 API dependencies
```python
async def current_user(request) -> AuthUser: ...           # session cookie → user; 401 otherwise
async def user_scope(user = Depends(current_user)) -> UserScope: ...
async def shared_scope(owner_id: UUID, user = Depends(current_user)) -> UserScope: ...  # 403 if no grant
def require_admin(user = Depends(current_user)) -> AuthUser: ...  # admin endpoints never touch private schemas
```

---

## 6. Detailed execution flows

### 6.1 Severe news on a held stock (fast path)
```mermaid
sequenceDiagram
  autonumber
  participant ST as stream (Alpaca news)
  participant IP as IngestPipeline
  participant PG as Postgres
  participant SP as worker-fast: signal.process_event
  participant RK as worker-fast: risk.evaluate_company
  participant AR as AlertRouter + dispatch
  participant CH as Channels

  ST->>IP: RawItem (t0)
  IP->>IP: normalize → match (≥0.85) → fingerprint → cluster (new)
  IP->>PG: INSERT event ON CONFLICT DO NOTHING; defer signal.process_event(event_id)
  PG-->>SP: NOTIFY (t0+~0.3s)
  SP->>SP: RuleClassifier → severity 5, direction −1 (provisional)
  SP->>PG: insert signal; ScoreEngine.rescore; defer propagate, refine_with_llm (llm queue)
  SP->>PG: users_affected(company) via SECURITY DEFINER fn (holders + watchers, ids only)
  SP->>PG: defer risk.evaluate_company(company_id, user_id) per user
  RK->>RK: scoped session → positions, caps, tax, thesis → Recommendation
  RK->>AR: submit(AlertRequest level=P1)
  AR->>PG: upsert alert (user_id, dedupe_key) → state created → defer alert.dispatch
  AR->>CH: in parallel: voice.call, ntfy(priority=5), whatsapp(template+3 buttons), email
  CH-->>AR: DeliveryResults → alert.state=sent; schedule escalation.check(+10 min)
```

**Latency budget (target ≤ 60 s end to end; expected ≈ 3–6 s):**

| Step | Budget |
|---|---|
| Stream to event row | ≤ 500 ms |
| Queue pickup | ≤ 200 ms |
| Rules, score and the "users affected" lookup | ≤ 500 ms |
| Risk evaluation per user (decrypt and replay the ledger, cached) | ≤ 1 s |
| Composition (template only; the LLM explanation arrives as an update) | ≤ 200 ms |
| Channel APIs in parallel (ntfy ~0.3 s, WhatsApp ~1–2 s, voice call start ~2 s) | ≤ 5 s |

### 6.2 LLM refinement (slow, never blocks)
1. `signal.refine_with_llm(signal_id)` checks the budget with `BudgetGuard.reserve(CLAUDE, None, est)`.
   - If the budget is exhausted, the signal is marked `not_refined` and the job ends.
2. It calls Haiku with `PublicText(title + body)` and gets a `NewsClassification`.
3. **If the refined severity is ≥ 4**, Opus is called for a second look, and the Opus result is final.
4. It inserts the refined signal (`supersedes = provisional`) and rescores.
   - **If the severity or direction changed materially,** `risk.evaluate_company` is re-run for the affected users.
   - The router then **updates** or **escalates** the same alert, or posts an "update: lower severity" message. It never creates a duplicate.

### 6.3 WhatsApp inbound (trade confirmation)
1. `POST /webhooks/whatsapp`:
   - Verify `X-Hub-Signature-256` (HMAC-SHA256 of the raw body with `whatsapp_app_secret`, constant-time compare). If it fails, return 401.
   - Parse the sender (E.164) and compute `phone_bidx`. **If no user matches**, store an `inbound_message` with `user_id NULL`, return 200, and do nothing else.
   - `INSERT inbound_message ... ON CONFLICT (channel, provider_msg_id) DO NOTHING`, defer `inbound.handle_whatsapp`, and **return 200 within 1 s**.
2. The handler opens a scoped session for the user and classifies the message:
   - **button** (payload carries `rec_id` + action)
   - **command** (`status`, `budget`, `mute X 1d`, `more`)
   - **ask** (`what about AMD?`)
   - **trade** (free text)
   - **thesis** (a reply to a buy-reason prompt)
3. **Trade text:**
   - `TradeGrammar` (regex/PEG) parses the common forms: `bought|sold <qty> <ticker> at|@ <price> [in <account alias>]`.
   - If that fails, account aliases are replaced with placeholders and `LLMGateway.parse_trade_text` is called.
   - The result is validated: the ticker resolves to a listing, qty > 0, and the price is within ±20% of the last price, otherwise it asks back.
4. The handler writes a `ledger_entry` with `idempotency_key = wa:<provider_msg_id>`. It links the open recommendation if one matches (same listing and side, within 3 days), and sets that recommendation's status.
5. It **always replies** with a confirmation: "Recorded: BUY 10 NVDA @ 180.00 in Account B. Reply 'undo' within 24 h to correct." An `undo` writes a `correction` entry.

### 6.4 Monthly broker CSV reconciliation
1. Upload with `POST /portfolios/{id}/csv-uploads` (multipart).
   - The file is held in memory and encrypted if it has to be staged.
   - The broker parser plug-in is chosen by header signature.
2. Compute positions as of the statement date: `HoldingsService.positions(as_of=…)`.
3. Diff by listing and account: missing, extra, or quantity mismatch beyond a tolerance of 1e-6. Splits are applied first.
4. Write `reconciliation` (encrypted differences), and create a `review_item` for each difference.
5. When the user resolves an item, a `correction` ledger entry is written. Ledger rows are never edited.

---

## 7. State machines

### 7.1 Alert lifecycle
```mermaid
stateDiagram-v2
  [*] --> created
  created --> held: P2 during quiet time
  created --> sent: dispatch ok (≥1 channel)
  held --> sent: next_quiet_end (04:00 ET)
  created --> superseded: merged into existing alert (cooldown/bundle)
  sent --> acked: button / press 1 / reply / dashboard ack
  sent --> escalated: P1 not acked in 10 min (repeat ntfy + 2nd call + email)
  escalated --> acked
  escalated --> unacked: still no ack after escalation window
  sent --> sent: update (version+1) or level raise (re-dispatch)
  sent --> expired: P2/P3 after 24 h without action
  acked --> [*]
  unacked --> [*]
  expired --> [*]
```

### 7.2 Source health
`ok` → `degraded` when the error rate is above 20% over 15 min, or the lag is above 3× normal.

`ok`/`degraded` → `silent` when there's no item beyond `expected_heartbeat` during the source's active window. This raises a System alert once per transition.

`silent` → `ok` on the next item, with a "recovered" System message.

### 7.3 Recommendation
`open` moves to:
- `done` (Done as suggested)
- `done_differently` (the user's quantity or price is recorded)
- `skipped`
- `superseded` (a newer recommendation for the same listing)
- `expired` (after 3 trading days, a setting)

Every outcome is kept for the "how recommendations turned out" view and for C4's evaluation.

---

## 8. API design (C7 backend)

### 8.1 Conventions
- **Base path:** `/api/v1`. JSON only. **Authentication:** an HTTP-only, `Secure`, `SameSite=Strict` session cookie.
- **Protection:** CSRF double-submit token on unsafe methods. Rate limits: auth at 10/min per IP; others at 120/min per user.
- **Errors:** `{"error": {"code": "STRING_CODE", "message": "...", "correlation_id": "uuid"}}`.

### 8.2 Key endpoints
| Method and path | Request | Response | Notes |
|---|---|---|---|
| `POST /auth/passkey/register/options` / `.../verify` | WebAuthn options / attestation | 200 options / 201 | Uses `webauthn` (py_webauthn, BSD) |
| `POST /auth/passkey/login/options` / `.../verify` | assertion | 204 + cookie | |
| `POST /auth/login` | `{email, password}` | 200 `{totp_required: true}` | argon2id. Generic failure message |
| `POST /auth/totp/verify` | `{code}` | 204 + cookie | 6-digit, ±1 step |
| `GET /me` | — | `{user_id, role, households, shares}` | |
| `GET /portfolios` | — | `[{portfolio_id, kind, value, day_change}]` | Value computed from decrypted positions |
| `GET /portfolios/{id}/holdings` | — | `[{ticker, qty, avg_cost, weight, gain_pct, lots:[{term, qty}]}]` | |
| `GET /portfolios/{id}/exposure` | — | `{stocks:[…], themes:[{theme, pct, cap}], sectors:[…]}` | |
| `POST /portfolios/{id}/csv-uploads` | multipart file | 202 `{recon_id}` | Max 5 MB |
| `POST /ledger/entries` | `{account_id, ticker, type, qty, price, fees, trade_time, idempotency_key}` | 201 `{entry_id}` | Corrections only via `type=correction` |
| `GET /alerts?level=&cursor=` | — | paged `{items, next_cursor}` | |
| `POST /alerts/{id}/ack` | — | 204 | Idempotent |
| `POST /recommendations/{id}/outcome` | `{outcome, qty?, price?}` | 204 | Writes a ledger entry when done |
| `POST /ask` | `{ticker}` | 202 `{request_id}`, then `GET /ask/{request_id}` | Same flow as WhatsApp ask |
| `GET /review-items` / `POST /review-items/{id}/resolve` | `{resolution}` | 200 / 204 | |
| `GET /approvals` / `POST /approvals/{id}` | `{decision: approve|reject, note?}` | 200 / 204 | Weights, link strengths, refinance messages |
| `GET /settings` / `PATCH /settings` | `{key: value}` | 200 | Validated against the registry. Every change is logged |
| `POST /shares` / `DELETE /shares/{viewer_id}/{scope}` | `{viewer_id, scope}` | 201 / 204 | Audit logged |
| `GET /system/sources`, `/system/budget`, `/system/users` | — | 200 | Admin only. No private data |
| `POST /webhooks/whatsapp`, `GET` (verify) | Meta payload | 200 | Signature required |
| `POST /webhooks/voice` | provider payload (DTMF) | 200 + call script | Signature required. Digit `1` means acknowledge |

### 8.3 Exception-to-HTTP mapping
| Internal exception | Trigger | HTTP | Code | Side effect |
|---|---|---|---|---|
| `NotAuthenticated` | No or expired session | 401 | `AUTH_REQUIRED` | — |
| `Forbidden` | Not admin, or no share grant | 403 | `FORBIDDEN` | Audit log entry |
| `NotFound` | Missing, **or another user's row** (never reveal existence) | 404 | `NOT_FOUND` | — |
| `ValidationError` | Pydantic or setting validation | 422 | `INVALID_INPUT` | — |
| `IdempotencyConflict` | Same key, different body | 409 | `IDEMPOTENCY_CONFLICT` | — |
| `BudgetExceeded` | Ask-ticker over the cap | 429 | `BUDGET_EXCEEDED` | System alert at 80%/100% |
| `RateLimited` | Per-IP or per-user limit | 429 | `RATE_LIMITED` | — |
| `UpstreamUnavailable` | A dependency failed after retries | 503 | `UPSTREAM_UNAVAILABLE` | Correlation id logged |
| `WebhookSignatureInvalid` | Bad HMAC | 401 | — (empty body) | Counted. Alert if more than 10/h |
| Unhandled | Bug | 500 | `INTERNAL` | Error log + System alert (rate-limited) |

---

## 9. Channel specifics (C6)

| Channel | Implementation | Idempotency | Failure handling |
|---|---|---|---|
| **ntfy** | HTTP POST to the internal `ntfy` with a per-user topic (random 128-bit name) and an access token. Priority 5 for P1, 4 for P2, 3 for System | `X-Message-Id` = `alert_id:version` | Retry 3×. On failure, other channels continue |
| **WhatsApp** | Cloud API `/messages`. A **template** outside the 24 h window, free-form with interactive buttons inside it | `delivery` row per `(alert_id, version, channel)` | Treated as failed on 4xx/5xx or a budget block, and the ntfy + email fallback is ensured |
| **Voice (P1)** | Hosted voice API: create a call with a TwiML-like script; `<Gather numDigits=1>` posts to `/webhooks/voice` | One call per `(alert_id, attempt)` | No answer leads to escalation (§7.1) |
| **Email** | SMTP (project mailbox) with TLS. P1/P2 plain text; digests in HTML | `Message-ID` = `alert_id.version@domain` | Retry with backoff for up to 1 h |

---

## 10. Low-level operational details

### 10.1 Retry and timeout policy
| Dependency | Timeout | Retries | Retry on | Never retry |
|---|---|---|---|---|
| Source REST polls | 10 s | 3, full-jitter backoff (0.5 s base, 8 s max) | timeouts, 429 (respect `Retry-After`), 502/503/504 | 400, 401, 403, 404 |
| Streams | — | Reconnect forever, backoff 1 s to 60 s with jitter | Any disconnect | — (REST backfill after reconnect) |
| Claude API | 20 s | 2 | 429, 529, 5xx, timeouts | 400 (schema bug: alert), `PIIBlockedError` |
| WhatsApp / voice / SMTP | 10 s | 3 | 5xx, timeouts | 4xx except 429 |
| Parameter Store | 5 s | 5 | Throttling | AccessDenied (fail startup) |

### 10.2 Idempotency summary
| Write | Key |
|---|---|
| Events | `(source, source_item_id)` |
| Ledger | `(user_id, idempotency_key)` |
| Inbound messages | `(channel, provider_msg_id)` |
| Alerts | `(user_id, dedupe_key)` |
| Deliveries | `(alert_id, version, channel)` |
| Jobs | Procrastinate `queueing_lock` per logical unit |

### 10.3 Metrics (table `ops.metric_sample`, 1-min rollups; System page)
- **Ingestion:** `ingest_items_total{source}`, `ingest_lag_ms{source}`, `first_reporter_total{source}`
- **Queue:** `queue_depth{queue}`, `job_age_ms{queue}`, `job_failures_total{task}`
- **Alerts:** `alert_latency_ms{level,stage}` (event to send, send to ack), `alert_ack_rate{level}`
- **LLM:** `llm_calls_total{model,purpose}`, `llm_cost_usd{model}`
- **Budget:** `budget_spend_usd{service,user}`
- **API:** `api_latency_ms{route}` (p50/p95/p99), `api_errors_total{route,code}`
- **Platform:** `mem_used_pct{container}`, `disk_used_pct`, `backup_last_success_ts`

### 10.4 System alert rules
| Rule | Level |
|---|---|
| A source is `silent` | SYSTEM |
| `job_age_ms{fast}` above 30 s for 2 min | SYSTEM (high) |
| More than 5 job failures in 10 min | SYSTEM |
| `backup_last_success_ts` older than 26 h | SYSTEM |
| Memory above 85% or disk above 80% | SYSTEM |
| Budget at 80% or 100% | SYSTEM |
| Server down (heartbeat missing beyond 2 min) | Watchdog |

### 10.5 Backups
- **Nightly (02:30 ET):**
  1. `pg_dump -Fc` of the app and Firefly databases.
  2. The Parquet snapshots.
  3. `restic backup` to R2.
  4. `restic forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12`.
- **Monthly:** `restore_test.sh` restores into a temporary container and runs `tests/integration/test_restore_smoke.py`.

---

## 11. Required test cases (phase 1)

**Unit**
1. `test_fingerprint_stable_across_whitespace_and_tracking_params`
2. `test_minhash_does_not_merge_different_numbers` ("$2B" vs "$20B")
3. `test_short_texts_never_merge_on_similarity`
4. `test_update_event_published_when_new_facts_added`
5. `test_rule_classifier_8k_402_is_severity_5`
6. `test_propagation_competitor_flips_direction_and_halves`
7. `test_score_probabilities_sum_to_one_and_hold_band`
8. `test_sizer_rejects_below_min_ratio_for_level`
9. `test_sizer_caps_by_single_stock_and_theme`
10. `test_tax_lot_long_term_boundary_and_wait_suggestion`
11. `test_wash_sale_detected_across_accounts`
12. `test_severity5_overrides_glide_path_and_tax` (D-088)
13. `test_emergency_fund_gate_blocks_buys` (D-102)
14. `test_quiet_time_holds_p2_until_0400_et_and_p1_breaks_through`
15. `test_cooldown_merges_same_company_alerts_within_30_min`
16. `test_p2_rate_limit_bundles_after_5_per_hour`
17. `test_composer_falls_back_when_llm_numbers_mismatch`
18. `test_trade_grammar_parses_common_forms`
19. `test_pii_guard_blocks_ssn_card_and_account_numbers`
20. `test_redaction_filter_masks_tokens_phones_emails_urls`
21. `test_crypto_aad_binding_prevents_row_swap`
22. `test_budget_guard_blocks_at_cap_and_alerts_at_80pct`

**Adapters (recorded fixtures)**
23. `test_<adapter>_normalize_fixture` for each adapter
24. `test_stream_reconnect_triggers_backfill`

**Isolation (required in CI on every change)**
25. `test_every_private_table_has_rls_enabled_and_forced`: introspects `pg_class`.
26. `test_user_a_cannot_read_user_b_rows_sql`: for every private table, under RLS.
27. `test_every_api_route_returns_404_for_other_users_ids`: a generated test over the route table.
28. `test_admin_cannot_read_member_financial_data`
29. `test_shared_view_is_read_only_and_scope_limited`
30. `test_webhook_from_unregistered_number_is_ignored`

**Integration and end-to-end**
31. `test_ledger_replay_matches_csv_after_split`
32. `test_whatsapp_webhook_retry_is_idempotent`
33. `test_p1_escalation_after_10_minutes_without_ack`
34. `test_e2e_severe_news_to_p1_under_60s`: the full Compose stack, with fake channels recording timestamps.
35. `test_restore_smoke`: monthly.

**Quant maths (D-116 to D-119):**

36. `test_sizer_gap_cap_binds_when_gap_loss_exceeds_limit`
37. `test_robust_baseline_not_inflated_by_prior_shock`: after one 10σ day, the next 5σ move still fires.
38. `test_shock_uses_abnormal_return_market_wide_drop_does_not_fire`
39. `test_kalman_beta_tracks_synthetic_beta_change`
40. `test_deflated_sharpe_and_pbo_match_reference_values`: against values published in the original papers.
41. `test_backtest_logs_rejected_variants`
42. `test_comove_groups_found_across_theme_labels` (D-123)
43. `test_risk_contributions_sum_to_portfolio_volatility`
44. `test_block_bootstrap_is_seeded_and_reproducible` (D-124)
45. `test_stress_replay_uses_sector_proxy_for_missing_history`

**Earnings (D-132, D-133):**

46. `test_earnings_uses_consensus_known_before_release`
47. `test_earnings_extraction_rejects_numbers_missing_from_quote`
48. `test_earnings_compares_adjusted_with_adjusted`
49. `test_earnings_large_miss_and_guidance_cut_is_p1_for_holders`
50. `test_earnings_xbrl_mismatch_is_flagged`
51. `test_text_only_guidance_is_labelled_text_based`

**XBRL tag mapper (D-134):**

52. `test_unmapped_concept_is_missing_not_guessed`
53. `test_mapping_proposal_fails_when_revenue_does_not_match_10k`
54. `test_approved_mapping_applies_without_llm_call`

---

## 12. Slow-path components (module and table level)

Full LLD sections are written before each of these is built.

| Component | Modules | Tables (in C2) | Queues and schedule | Key interfaces |
|---|---|---|---|---|
| **C4** Market phase, weights, backtests ([doc](C4-regime-weights.md)) | `regime/rules.py`, `regime/intraday.py`, `regime/event_study.py`, `regime/proposals.py`, `backtest/engine.py`, `backtest/costs.py`, `backtest/reports.py` (quantstats HTML; metrics from empyrical-reloaded, D-120), `backtest/validation.py` (uses `quant.validation`, D-119) | `market.market_regime`, `signals.signal_event_study`, `signals.signal_weight_proposal`, `signals.signal_weight_active`, `graphmeta.link_strength_proposal/active`, `backtest.run` | Nightly phase; intraday check every 5 min in session (D-089); monthly studies; backtests on request (`batch`) | `RegimeDetector.compute(date) -> Regime`; `EventStudy.run(signal_type, period) -> Study` (abnormal returns use the Kalman beta, D-118); `BacktestEngine.run(strategy_cfg, universe, period) -> Result`, which **reuses `risk.*` rule code** and logs every variant tried; a weight proposal is created only if `min_deflated_sharpe` and `max_pbo` pass (D-119) |
| **C10** Graph and discovery ([doc](C10-relationship-graph.md)) | `graphintel/extract_structured.py` (edgartools for 13D/G and Exhibit 21, D-121), `graphintel/extract_text.py`, `graphintel/resolve.py`, `graphintel/upkeep.py`, `graphintel/themes.py`, `graphintel/discovery.py` | AGE graph `company_graph`; `graphmeta.link_evidence`, `link_review_item`, `link_edit_log`, `theme`, `theme_mention`, `discovery`, `x_watch_account` | New 8-K/news within minutes (`llm`); 10-K re-checks nightly; discovery scoring daily, digest weekly | `LinkExtractor.extract(doc) -> list[ExtractedLink]` (rejects links whose quote isn't in the source); `DiscoveryScorer.score(theme) -> DiscoveryScore` (≥ 2 independent source types) |
| **C8** Spend ([doc](C8-spend-tracking.md)) | `spend/simplefin.py`, `spend/statements.py`, `spend/clean.py`, `spend/categorize.py`, `spend/cards.py`, `spend/health.py`, `spend/surplus.py`, `spend/projection.py` (D-124), `spend/firefly_sync.py` | `spend.fin_account`, `raw_txn`, `txn`, `statement_check`, `merchant_rule`, `subscription`, `guideline_setting`, `spend_health_report`, `investable_surplus` | SimpleFIN daily; Firefly sync after each import; card checks daily; reports monthly | `Cleaner.run(user) -> CleanResult`; `Categorizer.categorize(txn) -> (category, source)`, where Haiku sees the merchant text only; `SurplusCalculator.month(user) -> Surplus` |
| **C9** Loans ([doc](C9-loan-refinance.md)) | `loans/rates.py`, `loans/maths.py`, `loans/negotiation.py`, `loans/mailbox.py`, `loans/le_parser.py`, `loans/guard.py` | `loans.loan`, `rate_series`, `refi_analysis`, `lender_contact`, `negotiation`, `negotiation_message`, `loan_offer` | FRED weekly; mailbox poll every 5 min (`poll`); analyses on change | `RefiMaths.analyze(loan, scenario) -> Analysis`; `OutboundGuard.check(text) -> ok or Blocked` (SSN, account numbers, date of birth); `Negotiation.send_approved(msg_id)` (verifies the hash of the approved text) |

---

## 13. Open items affecting this LLD
| Item | Effect |
|---|---|
| Q9 (X stream availability) | `x_curated` adapter mode: stream or poll |
| Q11 (Alpaca and Reddit terms) | Answered: Alpaca ships (D-108); no Reddit adapter (D-128) |
| Q7 (WhatsApp groups) | Whether `whatsapp.py` needs group recipients |
| Q14 (voice provider) | Concrete `VoiceChannel` implementation and webhook signature scheme |
| Q12 (Claude prices and volume) | `est_usd` constants in `BudgetGuard` callers; Opus usage threshold |
| Pinned versions | PostgreSQL 18 + AGE 1.8.0 pinned by digest in `deploy/compose.yml` (D-135); Firefly III image tags fixed when C8 is built |
