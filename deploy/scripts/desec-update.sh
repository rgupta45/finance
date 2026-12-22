#!/usr/bin/env bash
# Point the deSEC subdomain (DOMAIN, e.g. x.dedyn.io) at this server's public IPv4, using
# deSEC's dynDNS endpoint. The token is sent in a curl config on stdin, never on the
# command line, so it doesn't show in the process list.
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"
load_env
[[ -n "${DESEC_TOKEN:-}" && -n "${DOMAIN:-}" ]] || die "DESEC_TOKEN and DOMAIN must be set"

# Public IP from the instance metadata service (IMDSv2).
token=$(curl -fsS -m 5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)
ip=$(curl -fsS -m 5 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
[[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "could not read the public IPv4"

result=$(curl -fsS -m 15 -K - "https://update.dedyn.io/?hostname=$DOMAIN&myipv4=$ip" <<<"user = \"$DOMAIN:$DESEC_TOKEN\"")
case "$result" in
	good* | nochg*) log "deSEC: $DOMAIN -> $ip ($result)" ;;
	*) die "deSEC update failed: $result" ;;
esac
