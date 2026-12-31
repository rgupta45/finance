#!/usr/bin/env bash
# Open a private tunnel from this computer to the server's database (D-146), for a SQL
# client such as DBeaver. Run it on your Mac, leave it running while you browse, and
# press Ctrl-C to close it.
#
#   deploy/scripts/db-tunnel.sh            then connect to localhost:15432
#   LOCAL_PORT=5433 deploy/scripts/db-tunnel.sh
#
# It goes through AWS Session Manager with your own AWS login (no SSH, no open port):
# the database is published only on the server's loopback. Connect as app_ro, whose
# password you set with `put-secret.sh --generate app_ro_password`.
# Needs the AWS CLI and its Session Manager plugin.
set -euo pipefail

export AWS_PROFILE=${AWS_PROFILE:-finance-owner}
export AWS_REGION=${AWS_REGION:-us-east-2}
LOCAL_PORT=${LOCAL_PORT:-15432}

die() { echo "error: $*" >&2; exit 1; }

command -v aws >/dev/null || die "the AWS CLI is not installed"
command -v session-manager-plugin >/dev/null ||
	die "the Session Manager plugin is not installed (brew install --cask session-manager-plugin)"

# Same lookup as the deploy workflow: the one running server tagged Project=finance, Name=finance.
instance=$(aws ec2 describe-instances \
	--filters Name=tag:Project,Values=finance Name=tag:Name,Values=finance \
	Name=instance-state-name,Values=running \
	--query 'Reservations[].Instances[].InstanceId' --output text) ||
	die "could not look up the server (AWS login expired? run: aws login --profile $AWS_PROFILE)"
[[ $(wc -w <<<"$instance") -eq 1 ]] || die "expected one running finance server, found: '${instance}'"

echo "Tunnel open: connect your SQL client to localhost:$LOCAL_PORT, database finance, user app_ro."
echo "Press Ctrl-C to close it."
exec aws ssm start-session --target "$instance" \
	--document-name AWS-StartPortForwardingSession \
	--parameters "portNumber=5432,localPortNumber=$LOCAL_PORT"
