"""Ingestion core (milestone 1a.1, C1/C2): reference data, market data, events, watch list.

LLD 4.1 (ref), 4.2 (market), 4.3 (events) and the watch list from 4.5, pulled forward so
prices can follow a watch list before holdings exist (D-140).

Shared tables (ref, market, events) hold public market data only, so they have no
row-level security. The watch list is private and follows the standard policy; the
stream process reads it only through market.auto_watchlist(), which returns listing ids
and never who watches what.

Changes from the LLD text (D-140):
  - events.source_health gains window_start and lag_baseline_ms, so the error rate and the
    "lag above 3x normal" rule can be computed from the row alone (LLD 7.2).
  - market.price_1min partitions are created by market.ensure_price_1min_partitions(),
    callable by app_rw, so a daily job can create them without owning the table.
  - ref.xbrl_concept_map is left for milestone 1a.2, where it is used (D-134).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-29
"""

from collections.abc import Sequence

from alembic import op

from finance.store.rls import private_table_sql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _run(statements: list[str]) -> None:
    for sql in statements:
        op.execute(sql)


_REF = [
    # Trusted extension: app_migrate may create it (CREATE on the database). Trigram
    # similarity for company-name matching (LLD 5.1, CompanyMatcher).
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE SCHEMA IF NOT EXISTS ref",
    """
    CREATE TABLE ref.company (
      company_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      name       TEXT NOT NULL,
      is_public  BOOLEAN NOT NULL DEFAULT TRUE,
      country    CHAR(2),
      sector     TEXT,
      industry   TEXT,
      status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'delisted', 'merged')),
      created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    # Point in time (D-021): valid_* is when it was true in the world, known_* when we
    # learned it. A row is never deleted; a change closes it and opens a new one.
    """
    CREATE TABLE ref.listing (
      listing_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      company_id UUID NOT NULL REFERENCES ref.company,
      ticker     TEXT NOT NULL,
      exchange   TEXT NOT NULL,
      currency   CHAR(3) NOT NULL,
      valid_from DATE NOT NULL,
      valid_to   DATE,
      known_from TIMESTAMPTZ NOT NULL DEFAULT now(),
      known_to   TIMESTAMPTZ,
      CHECK (valid_to IS NULL OR valid_to >= valid_from),
      CHECK (known_to IS NULL OR known_to >= known_from)
    )
    """,
    # At most one current listing per (exchange, ticker).
    "CREATE UNIQUE INDEX ix_listing_ticker_current ON ref.listing (exchange, ticker) "
    "WHERE valid_to IS NULL AND known_to IS NULL",
    "CREATE INDEX ix_listing_company ON ref.listing (company_id)",
    """
    CREATE TABLE ref.identifier (
      company_id UUID NOT NULL REFERENCES ref.company,
      scheme     TEXT NOT NULL,
      value      TEXT NOT NULL,
      valid_from DATE NOT NULL,
      valid_to   DATE,
      known_from TIMESTAMPTZ NOT NULL DEFAULT now(),
      known_to   TIMESTAMPTZ,
      PRIMARY KEY (scheme, value, valid_from, known_from)
    )
    """,
    "CREATE INDEX ix_identifier_current ON ref.identifier (scheme, value) "
    "WHERE valid_to IS NULL AND known_to IS NULL",
    "CREATE INDEX ix_identifier_company ON ref.identifier (company_id)",
    """
    CREATE TABLE ref.alias (
      alias_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      company_id UUID NOT NULL REFERENCES ref.company,
      text_norm  TEXT NOT NULL,
      source     TEXT NOT NULL CHECK (source IN ('seed', 'sec', 'openfigi', 'wikidata',
                                                 'user_correction')),
      confidence NUMERIC(3, 2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
      UNIQUE (company_id, text_norm, source)
    )
    """,
    "CREATE INDEX ix_alias_exact ON ref.alias (text_norm)",
    "CREATE INDEX ix_alias_trgm ON ref.alias USING gin (text_norm gin_trgm_ops)",
]

_MARKET = [
    "CREATE SCHEMA IF NOT EXISTS market",
    """
    CREATE TABLE market.price_daily (
      listing_id UUID NOT NULL REFERENCES ref.listing,
      d          DATE NOT NULL,
      open NUMERIC(18, 6), high NUMERIC(18, 6), low NUMERIC(18, 6), close NUMERIC(18, 6),
      adj_close  NUMERIC(18, 6),
      volume     BIGINT,
      known_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
      PRIMARY KEY (listing_id, d)
    )
    """,
    # IEX-only volume (C1 R4). Monthly partitions; see ensure_price_1min_partitions below.
    """
    CREATE TABLE market.price_1min (
      listing_id UUID NOT NULL,
      ts         TIMESTAMPTZ NOT NULL,
      o NUMERIC(18, 6), h NUMERIC(18, 6), l NUMERIC(18, 6), c NUMERIC(18, 6),
      v BIGINT,
      PRIMARY KEY (listing_id, ts)
    ) PARTITION BY RANGE (ts)
    """,
    # Point in time (D-132, D-133): one row per fetch that changed values.
    """
    CREATE TABLE market.earnings_calendar (
      listing_id       UUID NOT NULL REFERENCES ref.listing,
      fiscal_year      INT NOT NULL,
      fiscal_quarter   INT NOT NULL CHECK (fiscal_quarter BETWEEN 1 AND 4),
      report_date      DATE,
      report_hour      TEXT CHECK (report_hour IN ('bmo', 'amc', 'dmh', '')),
      eps_estimate     NUMERIC(18, 6), revenue_estimate NUMERIC(24, 2),
      eps_actual       NUMERIC(18, 6), revenue_actual   NUMERIC(24, 2),
      source           TEXT NOT NULL DEFAULT 'finnhub',
      known_at         TIMESTAMPTZ NOT NULL,
      PRIMARY KEY (listing_id, fiscal_year, fiscal_quarter, known_at)
    )
    """,
    """
    CREATE TABLE market.corporate_action (
      action_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      listing_id UUID NOT NULL REFERENCES ref.listing,
      kind       TEXT NOT NULL CHECK (kind IN ('split', 'cash_dividend', 'symbol_change')),
      ex_date    DATE NOT NULL,
      ratio      NUMERIC(18, 8),
      amount     NUMERIC(18, 6),
      source     TEXT NOT NULL,
      UNIQUE (listing_id, kind, ex_date)
    )
    """,
    # Creates the monthly partitions of price_1min from the month of p_from for p_months
    # months. Idempotent. Runs as the table owner, so app_rw can call it from a daily job
    # without being able to create or drop anything else.
    """
    CREATE FUNCTION market.ensure_price_1min_partitions(p_from DATE, p_months INT)
    RETURNS INT
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
    DECLARE
      m DATE := date_trunc('month', p_from)::date;
      created INT := 0;
      part TEXT;
    BEGIN
      IF p_months < 1 OR p_months > 24 THEN
        RAISE EXCEPTION 'p_months must be between 1 and 24';
      END IF;
      FOR i IN 0 .. p_months - 1 LOOP
        part := 'price_1min_' || to_char(m, 'YYYYMM');
        IF to_regclass('market.' || part) IS NULL THEN
          -- Bounds carry an explicit +00 offset: month boundaries in UTC whatever the
          -- session's time zone.
          EXECUTE format(
            'CREATE TABLE market.%I PARTITION OF market.price_1min '
            'FOR VALUES FROM (%L) TO (%L)',
            part, to_char(m, 'YYYY-MM-DD') || ' 00:00:00+00',
            to_char(m + interval '1 month', 'YYYY-MM-DD') || ' 00:00:00+00');
          created := created + 1;
        END IF;
        m := (m + interval '1 month')::date;
      END LOOP;
      RETURN created;
    END
    $$
    """,
    "REVOKE ALL ON FUNCTION market.ensure_price_1min_partitions(DATE, INT) FROM PUBLIC",
    # This month and the next two, so ingestion works from the first deploy.
    "SELECT market.ensure_price_1min_partitions(current_date, 3)",
]

_EVENTS = [
    "CREATE SCHEMA IF NOT EXISTS events",
    """
    CREATE TYPE events.kind AS ENUM ('news', 'filing', 'halt', 'social', 'price_bar',
                                     'fundamental', 'macro', 'corporate_action',
                                     'press_release', 'earnings')
    """,
    """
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
      numbers         JSONB NOT NULL DEFAULT '[]',
      entities        JSONB NOT NULL DEFAULT '[]',
      raw             JSONB NOT NULL,
      fingerprint     BYTEA NOT NULL CHECK (octet_length(fingerprint) = 32),
      url_fingerprint BYTEA CHECK (url_fingerprint IS NULL OR octet_length(url_fingerprint) = 32),
      cluster_id      UUID NOT NULL,
      is_update       BOOLEAN NOT NULL DEFAULT FALSE,
      correlation_id  UUID NOT NULL,
      CONSTRAINT uq_event_source_item UNIQUE (source, source_item_id)
    )
    """,
    "CREATE INDEX ix_event_fingerprint ON events.event (fingerprint)",
    "CREATE INDEX ix_event_url_fingerprint ON events.event (url_fingerprint) "
    "WHERE url_fingerprint IS NOT NULL",
    "CREATE INDEX ix_event_cluster ON events.event (cluster_id, received_at)",
    "CREATE INDEX ix_event_received ON events.event (received_at DESC)",
    """
    CREATE TABLE events.event_company (
      event_id   UUID NOT NULL REFERENCES events.event,
      company_id UUID NOT NULL REFERENCES ref.company,
      confidence NUMERIC(3, 2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
      method     TEXT NOT NULL CHECK (method IN ('ticker', 'cik', 'alias', 'trigram', 'user')),
      status     TEXT NOT NULL CHECK (status IN ('linked', 'unconfirmed', 'review')),
      PRIMARY KEY (event_id, company_id)
    )
    """,
    "CREATE INDEX ix_event_company_company ON events.event_company (company_id, event_id)",
    """
    CREATE TABLE events.event_cluster (
      cluster_id        UUID PRIMARY KEY,
      company_id        UUID REFERENCES ref.company,
      first_event_id    UUID NOT NULL,
      first_source      TEXT NOT NULL,
      first_received_at TIMESTAMPTZ NOT NULL,
      last_received_at  TIMESTAMPTZ NOT NULL,
      source_count      INT NOT NULL DEFAULT 1 CHECK (source_count >= 1),
      sources           TEXT[] NOT NULL,
      minhash           BYTEA NOT NULL
    )
    """,
    "CREATE INDEX ix_cluster_recent ON events.event_cluster (last_received_at DESC)",
    # LLD 7.2, plus window_start and lag_baseline_ms (see module docstring).
    """
    CREATE TABLE events.source_health (
      source          TEXT PRIMARY KEY,
      last_item_at    TIMESTAMPTZ,
      last_error_at   TIMESTAMPTZ,
      last_error      TEXT,
      window_start    TIMESTAMPTZ NOT NULL DEFAULT now(),
      items_1h        INT NOT NULL DEFAULT 0,
      errors_1h       INT NOT NULL DEFAULT 0,
      lag_samples_1h  INT NOT NULL DEFAULT 0,
      p50_lag_ms      INT,
      lag_baseline_ms INT,
      status          TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'degraded', 'silent')),
      status_since    TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
]

_WATCHLIST = [
    "CREATE SCHEMA IF NOT EXISTS portfolio",
    """
    CREATE TABLE portfolio.watchlist (
      user_id    UUID NOT NULL REFERENCES auth.app_user (user_id),
      listing_id UUID NOT NULL REFERENCES ref.listing,
      added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
      PRIMARY KEY (user_id, listing_id)
    )
    """,
]

# The auto watch list (D-022): every listing anyone watches, as ids only. It runs as the
# owner (app_migrate), which a dedicated policy lets read all rows; RLS is forced, so
# without that policy the owner would see nothing.
_AUTO_WATCHLIST = [
    "CREATE POLICY auto_watchlist_read ON portfolio.watchlist FOR SELECT TO app_migrate "
    "USING (true)",
    """
    CREATE FUNCTION market.auto_watchlist() RETURNS TABLE (listing_id UUID)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$ SELECT DISTINCT w.listing_id FROM portfolio.watchlist w $$
    """,
    "REVOKE ALL ON FUNCTION market.auto_watchlist() FROM PUBLIC",
]

_GRANTS = [
    "GRANT USAGE ON SCHEMA ref, market, events, portfolio TO app_rw",
    # Reference data: the company-master job inserts rows and closes old ones (known_to).
    "GRANT SELECT, INSERT, UPDATE ON ref.company, ref.listing, ref.identifier, ref.alias TO app_rw",
    "GRANT SELECT, INSERT, UPDATE ON market.price_daily, market.price_1min, "
    "market.corporate_action TO app_rw",
    "GRANT SELECT, INSERT ON market.earnings_calendar TO app_rw",
    "GRANT EXECUTE ON FUNCTION market.ensure_price_1min_partitions(DATE, INT) TO app_rw",
    "GRANT EXECUTE ON FUNCTION market.auto_watchlist() TO app_rw",
    # Events are add-only (D-023): never updated or deleted by the app.
    "GRANT SELECT, INSERT ON events.event TO app_rw",
    "REVOKE UPDATE, DELETE, TRUNCATE ON events.event FROM app_rw",
    "GRANT SELECT, INSERT ON events.event_company TO app_rw",
    "GRANT UPDATE (status) ON events.event_company TO app_rw",
    "GRANT SELECT, INSERT ON events.event_cluster TO app_rw",
    "GRANT UPDATE (last_received_at, source_count, sources, minhash) ON events.event_cluster "
    "TO app_rw",
    "GRANT SELECT, INSERT, UPDATE ON events.source_health TO app_rw",
]


def upgrade() -> None:
    _run(_REF)
    _run(_MARKET)
    _run(_EVENTS)
    _run(_WATCHLIST)
    _run(private_table_sql("portfolio.watchlist"))
    _run(_AUTO_WATCHLIST)
    _run(_GRANTS)


def downgrade() -> None:
    _run(
        [
            "DROP FUNCTION IF EXISTS market.auto_watchlist()",
            "DROP TABLE IF EXISTS portfolio.watchlist",
            "DROP SCHEMA IF EXISTS portfolio",
            "DROP SCHEMA IF EXISTS events CASCADE",
            "DROP SCHEMA IF EXISTS market CASCADE",
            "DROP SCHEMA IF EXISTS ref CASCADE",
        ]
    )
