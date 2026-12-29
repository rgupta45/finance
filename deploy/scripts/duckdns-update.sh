#!/usr/bin/env bash
# Point the DuckDNS subdomain (DOMAIN = <sub>.duckdns.org) at this server's public IPv4.
# HTTPS only. The token travels in the request URL, so the URL is given to curl through a
# config on stdin (not the command line, so not in the process list) and is never logged.
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
load_env
[[ -n "${DUCKDNS_TOKEN:-}" ]] || die "duckdns_token missing from Parameter Store"
[[ "${DOMAIN:-}" =~ ^([a-z0-9-]+)\.duckdns\.org$ ]] || die "domain must look like <name>.duckdns.org"
sub=${BASH_REMATCH[1]}
[[ "$DUCKDNS_TOKEN" =~ ^[A-Za-z0-9-]+$ ]] || die "duckdns_token has unexpected characters"

# Public IP from the instance metadata service (IMDSv2: token first).
imds=$(curl -fsS -m 5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)
ip=$(curl -fsS -m 5 -H "X-aws-ec2-metadata-token: $imds" http://169.254.169.254/latest/meta-data/public-ipv4)
[[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "could not read the public IPv4"

result=$(curl --fail --proto =https --tlsv1.2 -sS -m 15 -K - \
	<<<"url = \"https://www.duckdns.org/update?domains=$sub&token=$DUCKDNS_TOKEN&ip=$ip\"" 2>/dev/null) ||
	die "DuckDNS request failed (network or HTTP error)"
[[ "$result" == "OK" ]] || die "DuckDNS rejected the update (wrong token or subdomain?)"
# The name stays out of logs: deploy output is copied into the public Actions log (D-137).
log "DuckDNS: updated -> $ip"
