#!/bin/bash
# Runs once, when the data volume is first created (after 01-extensions.sql).
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v migrate_pw="$APP_MIGRATE_PASSWORD" -v rw_pw="$APP_RW_PASSWORD" \
  -f /docker-entrypoint-initdb.d/roles.psql
