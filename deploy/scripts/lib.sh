#!/usr/bin/env bash
# Shared helpers for the server scripts. Source it; don't run it.
# Every path and command can be overridden by environment variables, so the scripts can
# be tested on a laptop against a throwaway compose project.

FINANCE_ROOT=${FINANCE_ROOT:-/opt/finance}
FINANCE_ENV_FILE=${FINANCE_ENV_FILE:-/run/finance/app.env}
FINANCE_STATE_DIR=${FINANCE_STATE_DIR:-/var/lib/finance}
FINANCE_PROJECT=${FINANCE_PROJECT:-finance}
# Colon-separated compose files, relative to FINANCE_ROOT.
FINANCE_COMPOSE_FILES=${FINANCE_COMPOSE_FILES:-deploy/compose.yml:deploy/compose.prod.yml}
export AWS_REGION=${AWS_REGION:-us-east-2}

# Pinned like everything else (multi-arch digest).
RESTIC_IMAGE=${RESTIC_IMAGE:-restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a}

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

# docker compose for this project with the production files and secrets.
# compose.prod.yml requires FINANCE_IMAGE for every command (even exec/ps), so outside
# deploy.sh it comes from the last deploy; before any deploy a placeholder lets
# postgres-only commands (backup, psql) work. Only deploy.sh ever runs `up` with it.
dc() {
	if [[ -z "${FINANCE_IMAGE:-}" ]]; then
		FINANCE_IMAGE=$(cat "$FINANCE_STATE_DIR/deployed_image" 2>/dev/null || echo "not-deployed/finance-api:none")
		export FINANCE_IMAGE
	fi
	local args=(-p "$FINANCE_PROJECT" --env-file "$FINANCE_ENV_FILE") f
	local IFS=:
	for f in $FINANCE_COMPOSE_FILES; do args+=(-f "$FINANCE_ROOT/$f"); done
	unset IFS
	docker compose "${args[@]}" "$@"
}

# Load the secrets env file (KEY='value' lines written by fetch-secrets.sh).
load_env() {
	[[ -r "$FINANCE_ENV_FILE" ]] || die "secrets file $FINANCE_ENV_FILE missing; run fetch-secrets.sh"
	set -a
	# shellcheck source=/dev/null
	. "$FINANCE_ENV_FILE"
	set +a
}

# Ping healthchecks.io. $1 = check URL (may be empty: then skipped), $2 = "" | start | fail,
# $3 = optional short message body (never put secrets in it).
hc_ping() {
	local url=$1 suffix=${2:-} body=${3:-}
	[[ -n "$url" ]] || { log "healthchecks URL not set; skipping ping ${suffix:-success}"; return 0; }
	curl -fsS -m 10 --retry 3 -o /dev/null --data-raw "$body" "$url${suffix:+/$suffix}" ||
		log "healthchecks ping ${suffix:-success} failed (continuing)"
}

# App health through Caddy's container to the api on the internal network: plain HTTP, so
# it works before a TLS certificate exists (first deploy, new IP). Proves both containers
# are up and talking. TLS is checked separately with tls_ok.
app_ok() {
	dc exec -T caddy wget -q -T 5 -O /dev/null http://api:8000/health >/dev/null 2>&1
}

# The public HTTPS endpoint with a valid certificate, resolved to this machine.
tls_ok() {
	curl -fsS -m 10 -o /dev/null --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/health" 2>/dev/null
}
