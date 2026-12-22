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

step=dump
dc exec -T postgres pg_dump -U finance -d finance -Fc >"$work/finance.dump"
step=manifest
dc exec -T postgres psql -X -At -v ON_ERROR_STOP=1 -U finance -d finance -f - \
	<"$(dirname "$0")/row_counts.sql" >"$work/row_counts.tsv"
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
