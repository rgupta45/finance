#!/usr/bin/env bash
# Every minute (D-073): check the app end to end through Caddy, plus disk and memory, then
# ping healthchecks.io. A missed ping (server down) or a /fail ping raises the watchdog
# alert (LLD 10.4: heartbeat, memory above 85%, disk above 80%).
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
"$(dirname "$0")/fetch-secrets.sh" --if-missing
load_env
HC=${HEALTHCHECKS_HEARTBEAT_URL:-}

problems=()
curl -fsSk -m 5 -o /dev/null --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/health" ||
	problems+=("health check failed")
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
