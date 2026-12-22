#!/usr/bin/env bash
# Deploy one commit on the server. Run as root through SSM Run Command (no SSH, D-136):
#
#   deploy.sh <git-sha>
#
# 1. Check out that commit in /opt/finance (compose files and scripts come from it).
# 2. Refresh secrets, log in to ECR, pull finance-api:<full sha>.
# 3. `compose up --wait` (migrate runs first, then api/worker, then caddy).
# 4. Check /health through Caddy on this machine. On failure, roll back to the last
#    good commit. Migrations are expand/contract (LLD 1), so the previous image still
#    works against the newer schema.
# The image tag is the full 40-character commit sha (IMAGE_TAG overrides it).
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"

[[ $# -eq 1 && "$1" =~ ^[0-9a-f]{7,40}$ ]] || die "usage: deploy.sh <git-sha>"
requested=$1
deployed_file=$FINANCE_STATE_DIR/deployed_sha
mkdir -p "$FINANCE_STATE_DIR"
chmod 700 "$FINANCE_STATE_DIR"
exec 9>"$FINANCE_STATE_DIR/deploy.lock"
flock -n 9 || die "another deploy is running"

git_() { git -c safe.directory="$FINANCE_ROOT" -C "$FINANCE_ROOT" "$@"; }

registry() {
	local account
	account=$(aws sts get-caller-identity --query Account --output text)
	echo "$account.dkr.ecr.$AWS_REGION.amazonaws.com"
}

health_ok() {
	# Through Caddy and TLS on this machine, independent of DNS. -k because the
	# certificate may still be pending on a first deploy; validity is checked separately.
	local i
	for i in $(seq 1 30); do
		if curl -fsSk -m 5 -o /dev/null --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/health"; then
			return 0
		fi
		sleep 2
	done
	return 1
}

up_commit() {
	# Called from `if`, where `set -e` is off: every step must fail explicitly.
	local sha=$1 reg
	git_ fetch --quiet origin || return 1
	git_ checkout --quiet --detach "$sha" || return 1
	"$FINANCE_ROOT/deploy/scripts/fetch-secrets.sh" || return 1
	load_env || return 1
	reg=$(registry) || return 1
	aws ecr get-login-password | docker login --username AWS --password-stdin "$reg" >/dev/null || return 1
	export FINANCE_IMAGE="$reg/finance-api:${IMAGE_TAG:-$sha}"
	log "deploying $sha ($FINANCE_IMAGE)"
	docker pull --quiet "$FINANCE_IMAGE" >/dev/null || return 1
	dc up -d --wait --remove-orphans || return 1
	health_ok
}

git_ fetch --quiet origin
full=$(git_ rev-parse --verify --quiet "$requested^{commit}") || die "unknown commit $requested"
previous=$(cat "$deployed_file" 2>/dev/null || true)

if up_commit "$full"; then
	echo "$full" >"$deployed_file"
	log "deployed $full"
	# A valid certificate needs DNS pointing here; report it, but it's not a reason to roll back.
	curl -fsS -m 10 -o /dev/null "https://$DOMAIN/health" ||
		log "WARNING: https://$DOMAIN/health not reachable with a valid certificate yet (DNS or certificate pending?)"
	exit 0
fi

log "deploy of $full failed"
dc ps || true
if [[ -n "$previous" && "$previous" != "$full" ]]; then
	log "rolling back to $previous"
	IMAGE_TAG='' up_commit "$previous" || die "rollback to $previous ALSO failed; investigate now (runbook: server-ops.md)"
	log "rolled back to $previous"
fi
exit 1
