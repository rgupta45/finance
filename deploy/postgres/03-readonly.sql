-- The read-only role for the owner's SQL client (D-146). Idempotent; plain SQL.
--
-- Runs once when the data volume is first created (after 02-roles.sh), and as the
-- superuser on every deploy (deploy.sh), which first sends
--     SET finance.ro_password TO '<app_ro_password from Parameter Store>';
-- With no password set, app_ro exists but can't log in.
--
--   app_ro  SELECT on every table app_migrate owns, now and later; read-only transactions;
--           no BYPASSRLS, so per-user rows (watch lists, spend, ...) stay hidden.
DO $$
DECLARE
  pw text := nullif(current_setting('finance.ro_password', true), '');
  s record;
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
  -- Belt and braces: grants already forbid writes; this also stops temp tables and
  -- anything a future grant might let through.
  ALTER ROLE app_ro SET default_transaction_read_only = on;
  ALTER ROLE app_ro SET statement_timeout = '60s';
  ALTER ROLE app_ro SET idle_in_transaction_session_timeout = '10min';
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO app_ro', current_database());
  EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM app_ro', current_database());
  FOR s IN
    SELECT nspname FROM pg_namespace
    WHERE nspowner = 'app_migrate'::regrole OR nspname = 'public'
  LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO app_ro', s.nspname);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO app_ro', s.nspname);
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE app_migrate IN SCHEMA %I GRANT SELECT ON TABLES TO app_ro',
      s.nspname);
  END LOOP;
END $$;
RESET finance.ro_password;
