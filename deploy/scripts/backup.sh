#!/usr/bin/env bash
# Nightly backup (LLD 10.5): pg_dump of the app database plus a row-count manifest,
# encrypted by restic and stored in Cloudflare R2, then retention 14 daily / 8 weekly /
# 12 monthly. `restic check` runs on Sundays. Reports to healthchecks.io (start, success,
# fail), whose missed-ping alert replaces LLD's backup_last_success_ts rule.
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
load_env

HC=${HEALTHCHECKS_BACKUP_URL:-}
step=start
work=
on_exit() {
	local rc=$?
	[[ -n "$work" ]] && rm -rf "$work"
	if ((rc != 0)); then
		log "backup failed during: $step"
		hc_ping "$HC" fail "backup failed during: $step"
	fi
}
trap on_exit EXIT

: "${RESTIC_PASSWORD:?restic_password missing from Parameter Store}"
if [[ -z "${RESTIC_REPOSITORY:-}" ]]; then
	: "${R2_BUCKET_URL:?r2_bucket_url missing from Parameter Store}"
	RESTIC_REPOSITORY="s3:$R2_BUCKET_URL"
fi
export RESTIC_PASSWORD RESTIC_REPOSITORY

# shellcheck source=deploy/scripts/restic.sh
. "$(dirname "$0")/restic.sh"

hc_ping "$HC" start
chmod 700 "$FINANCE_STATE_DIR"
work=$(mktemp -d "$FINANCE_STATE_DIR/backup.XXXXXX")

# The dump and the row-count manifest must see the same data, or the restore test would
# flag a mismatch whenever a job wrote in between. So one psql session opens a REPEATABLE
# READ transaction and exports its snapshot; pg_dump uses that snapshot, and the counts run
# in the same transaction. Plain FIFOs keep it portable (no coproc).
# Hold the deploy lock for the whole backup: a migration that creates a table during the
# snapshot would put that table in the row-count manifest (pg_class isn't read through the
# exported snapshot) but not in the dump, and the next restore test would fail.
mkdir -p "$FINANCE_STATE_DIR"
exec 7>"$FINANCE_STATE_DIR/deploy.lock"
flock -w 900 7 || die "a deploy has held the lock for 15 minutes; backup skipped"
step=snapshot
mkfifo "$work/to_psql" "$work/from_psql"
dc exec -T postgres psql -X -q -At -v ON_ERROR_STOP=1 -U finance -d finance \
	<"$work/to_psql" >"$work/from_psql" &
psql_pid=$!
exec 3>"$work/to_psql" 4<"$work/from_psql"
echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();" >&3
read -r snapshot <&4 || die "could not export a snapshot"
[[ "$snapshot" =~ ^[0-9A-F-]+$ ]] || die "unexpected snapshot id"

step=dump
dc exec -T postgres pg_dump -U finance -d finance -Fc --snapshot="$snapshot" >"$work/finance.dump"

step=manifest
cat "$(dirname "$0")/row_counts.sql" >&3
echo "SELECT '__end__';" >&3
: >"$work/row_counts.tsv"
while IFS= read -r line <&4; do
	[[ "$line" == "__end__" ]] && break
	printf '%s\n' "$line" >>"$work/row_counts.tsv"
done
[[ "${line:-}" == "__end__" ]] || die "row counts incomplete"
echo "COMMIT;" >&3
exec 3>&- 4<&-
wait "$psql_pid" || die "psql session for the snapshot failed"
rm -f "$work/to_psql" "$work/from_psql"
if [[ -d "$FINANCE_STATE_DIR/snapshots" ]]; then  # Parquet snapshots, once they exist
	cp -a "$FINANCE_STATE_DIR/snapshots" "$work/snapshots"
fi

step=init
restic_ cat config >/dev/null 2>&1 || restic_ init
step=upload
RESTIC_MOUNTS="-v $work:/backup:ro" restic_ backup --quiet --host finance --tag nightly /backup
step=retention
restic_ forget --quiet --host finance --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune
if [[ "$(date -u +%u)" == 7 || -n "${FORCE_CHECK:-}" ]]; then
	step=check
	restic_ check --quiet
fi
step=finished
tables=$(wc -l <"$work/row_counts.tsv" | tr -d ' ')
log "backup complete: $tables tables"
hc_ping "$HC" "" "ok: $tables tables"
