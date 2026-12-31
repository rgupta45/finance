#!/usr/bin/env bash
# Deploy one commit on the server. Run as root through SSM Run Command (no SSH, D-136):
#
#   deploy.sh <git-sha>
#
# 1. Check out that commit in /opt/finance (compose files and scripts come from it).
# 2. Refresh secrets, log in to ECR, pull finance-api:<full sha>.
# 3. `compose up --wait` (migrate runs first, then api/worker, then caddy).
# 4. Check /health from the Caddy container to the api (plain HTTP on the internal
#    network, so it works before a certificate exists). On failure, roll back to the last
#    good commit. The public HTTPS check is reported but never causes a rollback. Migrations are expand/contract (LLD 1), so the previous image still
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
# Wait a little: the nightly backup holds this lock so no migration overlaps its snapshot.
flock -w 300 9 || die "another deploy or the backup is running"

git_() { git -c safe.directory="$FINANCE_ROOT" -C "$FINANCE_ROOT" "$@"; }

registry() {
	local account
	account=$(aws sts get-caller-identity --query Account --output text)
	echo "$account.dkr.ecr.$AWS_REGION.amazonaws.com"
}

health_ok() {
	local _
	for _ in $(seq 1 30); do
		app_ok && return 0
		sleep 2
	done
	return 1
}

# Docker gets ECR credentials from AWS's credential helper (short-lived, from the server's
# role) rather than `docker login`, which stores a 12-hour token in plain text. Writing the
# config also drops any token an earlier `docker login` left behind.
ecr_auth() {
	local reg=$1 dir=${DOCKER_CONFIG:-~/.docker} helper=${ECR_CREDENTIAL_HELPER:-docker-credential-ecr-login}
	# A server set up before the helper was added lacks it. The deploy runs as root, so
	# install it here rather than store a registry password on disk.
	# Time-limited: a dnf busy elsewhere (e.g. the weekly OS update) must not hold up a
	# deploy, which runs under the deploy lock; on timeout it falls back to docker login.
	if ! command -v "$helper" >/dev/null && command -v dnf >/dev/null; then
		log "installing the ECR credential helper"
		local -a limit=()
		command -v timeout >/dev/null && limit=(timeout 120)
		${limit[@]+"${limit[@]}"} dnf install -y -q amazon-ecr-credential-helper >/dev/null 2>&1 ||
			log "WARNING: could not install the ECR credential helper"
	fi
	if command -v "$helper" >/dev/null; then
		install -d -m 700 "$dir"
		printf '{"credHelpers": {"%s": "ecr-login"}}\n' "$reg" >"$dir/config.json.tmp" &&
			chmod 600 "$dir/config.json.tmp" && mv "$dir/config.json.tmp" "$dir/config.json"
		return
	fi
	log "WARNING: docker-credential-ecr-login missing (run server-bootstrap.sh); using docker login"
	aws ecr get-login-password | docker login --username AWS --password-stdin "$reg" >/dev/null
}
up_commit() {
	# Called from `if`, where `set -e` is off: every step must fail explicitly.
	# mode "rollback" skips the migrate service: the older image doesn't know the newer
	# migration revision, so `alembic upgrade head` would fail and keep the app down.
	# Expand/contract migrations (LLD 1) mean the older code runs on the newer schema.
	local sha=$1 mode=${2:-deploy} reg services
	git_ fetch --quiet origin || return 1
	git_ checkout --quiet --detach "$sha" || return 1
	"$FINANCE_ROOT/deploy/scripts/fetch-secrets.sh" || return 1
	load_env || return 1
	reg=$(registry) || return 1
	ecr_auth "$reg" || return 1
	export FINANCE_IMAGE="$reg/finance-api:${IMAGE_TAG:-$sha}"
	log "deploying $sha ($FINANCE_IMAGE)"
	docker pull --quiet "$FINANCE_IMAGE" >/dev/null || return 1
	if [[ "$mode" == rollback ]]; then
		# Every service of the commit rolled back to, except migrate, so a service added
		# later (like `stream`) can't keep running the rejected image. Orphans (services
		# that commit doesn't have) are removed.
		services=$(dc config --services) || return 1
		services=$(printf '%s\n' "$services" | grep -vx migrate) || return 1
		# shellcheck disable=SC2086 # one service name per word, by construction
		dc up -d --wait --no-deps --remove-orphans $services || return 1
	else
		dc up -d --wait --remove-orphans || return 1
	fi
	health_ok
}

# The owner's read-only database role (D-146): create it if missing, set its password
# from Parameter Store (or lock it if there is none), refresh its grants. Values never
# reach the log; failure is a warning, not a reason to roll back a healthy deploy.
readonly_role() {
	{
		# An error must not echo the password: terse messages, no statement in the server
		# log, and psql's own output goes nowhere.
		printf '%s\n' '\set VERBOSITY terse' "SET log_min_error_statement = 'panic';" \
			"SET log_error_verbosity = 'terse';"
		[[ -z "${APP_RO_PASSWORD:-}" ]] || printf "SET finance.ro_password TO '%s';\n" "$APP_RO_PASSWORD"
		cat "$FINANCE_ROOT/deploy/postgres/03-readonly.sql"
	} | dc exec -T postgres psql -X -q -v ON_ERROR_STOP=1 -U finance -d finance >/dev/null 2>&1
}

prune_images() {
	# Keep the live image and the previous one (rollback needs it); remove older ones so
	# deploys don't slowly fill the disk.
	local live=$1 keep=$2 repo img
	repo=${live%:*}
	docker image ls --format '{{.Repository}}:{{.Tag}}' "$repo" | while read -r img; do
		[[ "$img" == "$live" || "$img" == "$repo:$keep" ]] && continue
		docker image rm "$img" >/dev/null 2>&1 || log "could not remove $img (in use?)"
	done
}

git_ fetch --quiet origin
# The server keeps a shallow clone, so an older commit may be missing: fetch it by its id.
if ! full=$(git_ rev-parse --verify --quiet "$requested^{commit}"); then
	((${#requested} == 40)) || die "unknown commit $requested (give the full 40-character id to fetch it)"
	git_ fetch --quiet --depth 1 origin "$requested" || die "commit $requested is not on origin"
	full=$(git_ rev-parse --verify --quiet "$requested^{commit}") || die "unknown commit $requested"
fi
previous=$(cat "$deployed_file" 2>/dev/null || true)

# Keep DNS right before deploying (the Elastic IP is stable; this is a safety net).
"$FINANCE_ROOT/deploy/scripts/duckdns-update.sh" || log "WARNING: DuckDNS update failed; continuing"

if up_commit "$full"; then
	echo "$full" >"$deployed_file"
	echo "$FINANCE_IMAGE" >"$FINANCE_STATE_DIR/deployed_image"
	log "deployed $full"
	prune_images "$FINANCE_IMAGE" "${previous:-none}"
	readonly_role || log "WARNING: could not update the read-only database role (D-146)"
	tls_ok || log "WARNING: /health has no valid certificate yet (DNS or Let's Encrypt pending?)"
	exit 0
fi

log "deploy of $full failed"
dc ps || true
if [[ -n "$previous" && "$previous" != "$full" ]]; then
	log "rolling back to $previous"
	# The rollback skips migrate, so its stopped container would keep the failed image in use.
	dc rm -f -s migrate >/dev/null 2>&1 || true
	IMAGE_TAG='' up_commit "$previous" rollback || die "rollback to $previous ALSO failed; investigate now (runbook: server-ops.md)"
	log "rolled back to $previous"
	prune_images "$FINANCE_IMAGE" none
fi
exit 1
