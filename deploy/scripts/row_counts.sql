-- Prints "schema.table<TAB>rows" for every table, sorted. Run as the superuser (which
-- bypasses row-level security) with: psql -X -At -v ON_ERROR_STOP=1 -f row_counts.sql
-- backup.sh stores this next to the dump; restore_test.sh compares it after restoring.
SELECT format('SELECT %L || E''\t'' || count(*) FROM %I.%I;',
              n.nspname || '.' || c.relname, n.nspname, c.relname)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND c.relpersistence <> 't'  -- other sessions' temp tables can't be read
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY n.nspname, c.relname
\gexec
