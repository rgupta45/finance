#!/usr/bin/env bash
# Monthly restore test (LLD 10.5): restore the latest backup into a throwaway Postgres
# container with no network, and check that the schema version exists and every table's
# row count matches the manifest taken at backup time. Reports to healthchecks.io (see HC
# below).
set -euo pipefail
here=$(dirname "$0")
# shellcheck source=deploy/scripts/lib.sh
. "$here/lib.sh"
# Reuse restic_ and the repository settings from backup.sh without running a backup.
load_env
: "${RESTIC_PASSWORD:?restic_password missing}"
if [[ -z "${RESTIC_REPOSITORY:-}" ]]; then
	: "${R2_BUCKET_URL:?r2_bucket_url missing}"
	RESTIC_REPOSITORY="s3:$R2_BUCKET_URL"
fi
export RESTIC_PASSWORD RESTIC_REPOSITORY
# shellcheck source=deploy/scripts/restic.sh
. "$here/restic.sh"

# A dedicated check (optional secret healthchecks_restore_url) gets start/success/fail.
# Without one, only a failure is reported, on the backup check, so it still alerts.
if [[ -n "${HEALTHCHECKS_RESTORE_URL:-}" ]]; then
	HC=$HEALTHCHECKS_RESTORE_URL
	HC_SUCCESS=$HC
else
	HC=${HEALTHCHECKS_BACKUP_URL:-}
	HC_SUCCESS=
fi
name=finance-restore-test-$$
work=$(mktemp -d "${TMPDIR:-/tmp}/restore.XXXXXX")
step=start
on_exit() {
	local rc=$?
	docker rm -f "$name" >/dev/null 2>&1 || true
	rm -rf "$work"
	if ((rc != 0)); then
		log "restore test FAILED during: $step"
		hc_ping "$HC" fail "restore test failed during: $step"
	fi
}
trap on_exit EXIT

hc_ping "$HC_SUCCESS" start

step=image
pg_image=${FINANCE_PG_IMAGE:-$(docker inspect --format '{{.Config.Image}}' "$(dc ps -q postgres)")}

step=start-postgres
docker run -d --rm --name "$name" --network none \
	-e POSTGRES_PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -d '/+=')" \
	-e POSTGRES_DB=finance "$pg_image" >/dev/null
for _ in $(seq 1 60); do
	docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres -d finance && break
	sleep 1
done
docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres -d finance

step=restore
# Restore into an empty database made from template0: the image's own init may already
# have created extensions (AGE) in the default database, which would clash with the dump.
docker exec "$name" dropdb -U postgres finance
docker exec "$name" createdb -U postgres -T template0 finance
# Policies and grants name the app roles (e.g. "... TO app_rw"), and --no-acl doesn't
# skip policies, so the roles must exist. NOLOGIN: nobody can connect as them here.
docker exec "$name" psql -X -q -U postgres -d finance -v ON_ERROR_STOP=1 \
	-c 'CREATE ROLE app_migrate NOLOGIN' -c 'CREATE ROLE app_rw NOLOGIN' \
	-c 'CREATE ROLE app_ro NOLOGIN'
restic_ dump latest /backup/finance.dump |
	docker exec -i "$name" pg_restore -U postgres -d finance --no-owner --no-acl --exit-on-error
restic_ dump latest /backup/row_counts.tsv >"$work/expected.tsv"

step=verify
version=$(docker exec "$name" psql -X -At -U postgres -d finance -c 'SELECT version_num FROM ops.alembic_version')
[[ -n "$version" ]] || { step="verify (no schema version)"; exit 1; }
docker exec -i "$name" psql -X -At -v ON_ERROR_STOP=1 -U postgres -d finance -f - \
	<"$here/row_counts.sql" >"$work/actual.tsv"
if ! diff -u "$work/expected.tsv" "$work/actual.tsv" >&2; then
	step="verify (row counts differ)"
	exit 1
fi
tables=$(wc -l <"$work/actual.tsv" | tr -d ' ')
step=finished
log "restore test passed: schema $version, $tables tables, row counts match"
hc_ping "$HC_SUCCESS" "" "ok: schema $version, $tables tables"
