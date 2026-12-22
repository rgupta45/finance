#!/usr/bin/env bash
# One-time (and safe to re-run) server setup, called by the CloudFormation UserData after
# it has installed docker, the compose plugin, git and the AWS CLI and cloned the repo to
# /opt/finance. Installs the systemd units, turns on automatic security updates, points
# DNS at this server and runs the first deploy when the secrets are already in place.
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
((EUID == 0)) || die "run as root"

for cmd in docker git aws curl flock; do
	command -v "$cmd" >/dev/null || die "$cmd is not installed"
done
compose_version=$(docker compose version --short)
printf '%s\n2.24.0\n' "${compose_version#v}" | sort -V -C -r ||
	die "docker compose $compose_version is too old; 2.24+ is needed for compose.prod.yml"

install -d -m 700 "$FINANCE_STATE_DIR"

# Automatic security updates (D-073). Kernel updates take effect at the next reboot.
if command -v dnf >/dev/null; then
	dnf install -y -q dnf-automatic
	sed -i -e 's/^upgrade_type *=.*/upgrade_type = security/' \
		-e 's/^apply_updates *=.*/apply_updates = yes/' /etc/dnf/automatic.conf
	systemctl enable --now dnf-automatic.timer
fi

install -m 644 "$FINANCE_ROOT"/deploy/systemd/finance-*.service "$FINANCE_ROOT"/deploy/systemd/finance-*.timer \
	/etc/systemd/system/
systemctl daemon-reload
systemctl enable finance-secrets.service
systemctl enable --now finance-heartbeat.timer finance-backup.timer finance-restore-test.timer

if ! "$FINANCE_ROOT/deploy/scripts/fetch-secrets.sh"; then
	log "secrets not in Parameter Store yet: put them, then run deploy.sh <sha> (runbook: server-ops.md)"
	exit 0
fi
load_env
if [[ -n "${DESEC_TOKEN:-}" ]]; then
	"$FINANCE_ROOT/deploy/scripts/desec-update.sh" || log "deSEC update failed; DNS may be stale"
fi
if [[ ! -s "$FINANCE_STATE_DIR/deployed_sha" ]]; then
	sha=$(git -c safe.directory="$FINANCE_ROOT" -C "$FINANCE_ROOT" rev-parse HEAD)
	"$FINANCE_ROOT/deploy/scripts/deploy.sh" "$sha" ||
		log "first deploy failed (is finance-api:$sha in ECR yet?); deploy from GitHub Actions"
fi
