-- The read-only role for the owner's SQL client (D-146). Idempotent; plain SQL.
--
-- Runs once when the data volume is first created (after 02-roles.sh), and as the
-- superuser on every deploy (deploy.sh), which first sends
--     SET finance.ro_password TO '<app_ro_password from Parameter Store>';
-- With no password set, app_ro exists but can't log in.
--
--   app_ro  SELECT on the shared data only: tables in events, ref and market that have no
--           row-level security. Nothing per-user, ever. Row-level security alone can't
--           hide those rows from it, because any role may set app.user_id; so app_ro gets
--           no privilege at all on auth, crypto, portfolio, ops, procrastinate, or on any
--           table with row security, and each run takes back whatever it finds there.
DO $$
DECLARE
  pw text := nullif(current_setting('finance.ro_password', true), '');
  shared text[] := ARRAY['events', 'ref', 'market'];
  s record;
  t record;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_ro') THEN
    CREATE ROLE app_ro NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
  END IF;
  IF pw IS NULL THEN
    ALTER ROLE app_ro NOLOGIN;
  ELSE
    EXECUTE format('ALTER ROLE app_ro LOGIN PASSWORD %L', pw);
  END IF;
  ALTER ROLE app_ro CONNECTION LIMIT 3;
  -- Belt and braces: grants already forbid writes.
  ALTER ROLE app_ro SET default_transaction_read_only = on;
  ALTER ROLE app_ro SET statement_timeout = '60s';
  ALTER ROLE app_ro SET idle_in_transaction_session_timeout = '10min';
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO app_ro', current_database());
  EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM app_ro', current_database());

  -- Everything outside the shared schemas: take back any privilege, now and for later tables.
  FOR s IN
    SELECT nspname FROM pg_namespace
    WHERE (nspowner = 'app_migrate'::regrole OR nspname = 'public')
      AND nspname <> ALL (shared)
  LOOP
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM app_ro', s.nspname);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM app_ro', s.nspname);
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE app_migrate IN SCHEMA %I REVOKE ALL ON TABLES FROM app_ro',
      s.nspname);
    IF s.nspname <> 'public' THEN
      EXECUTE format('REVOKE ALL ON SCHEMA %I FROM app_ro', s.nspname);
    END IF;
  END LOOP;

  -- The shared schemas: SELECT on tables without row security; none on those with it.
  FOR s IN SELECT nspname FROM pg_namespace WHERE nspname = ANY (shared) LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO app_ro', s.nspname);
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE app_migrate IN SCHEMA %I GRANT SELECT ON TABLES TO app_ro',
      s.nspname);
    FOR t IN
      SELECT c.oid::regclass AS rel, c.relrowsecurity AS rls
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = s.nspname AND c.relkind IN ('r', 'p', 'v', 'm')
    LOOP
      IF t.rls THEN
        EXECUTE format('REVOKE ALL ON %s FROM app_ro', t.rel);
      ELSE
        EXECUTE format('GRANT SELECT ON %s TO app_ro', t.rel);
      END IF;
    END LOOP;
  END LOOP;
END $$;
RESET finance.ro_password;
