#!/usr/bin/env bash
# Every minute (D-073): check the app, its HTTPS endpoint, disk and memory, then
# ping healthchecks.io. A missed ping (server down) or a /fail ping raises the watchdog
# alert (LLD 10.4: heartbeat, memory above 85%, disk above 80%).
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
# A deploy recreates containers; checking mid-deploy would page for a healthy deploy.
# Take the lock only for an instant so a deploy is never blocked by the heartbeat.
mkdir -p "$FINANCE_STATE_DIR"
flock -n "$FINANCE_STATE_DIR/deploy.lock" true || { log "heartbeat: deploy or backup running; skipped"; exit 0; }
"$(dirname "$0")/fetch-secrets.sh" --if-missing
load_env
HC=${HEALTHCHECKS_HEARTBEAT_URL:-}

problems=()
app_ok || problems+=("app health check failed")
# HTTPS counts only once a certificate has worked here, so a first start or a pending
# certificate doesn't page; after that an expired or broken certificate does.
tls_marker=$FINANCE_STATE_DIR/tls_ok
if tls_ok; then
	touch "$tls_marker"
elif [[ -e "$tls_marker" ]]; then
	problems+=("https://$DOMAIN/health failed (certificate or DNS)")
fi
disk=$(df --output=pcent / | tail -1 | tr -dc '0-9')
((disk <= ${DISK_MAX_PCT:-80})) || problems+=("disk ${disk}% used")
mem_total=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
mem_avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
mem=$(((mem_total - mem_avail) * 100 / mem_total))
((mem <= ${MEM_MAX_PCT:-85})) || problems+=("memory ${mem}% used")

if ((${#problems[@]} == 0)); then
	hc_ping "$HC" "" "ok disk=${disk}% mem=${mem}%"
else
	log "heartbeat: ${problems[*]}"
	hc_ping "$HC" fail "${problems[*]}"
fi
