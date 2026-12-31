#!/usr/bin/env bash
# Store one production secret in AWS Parameter Store as /finance/prod/<name> (D-071).
#
# Run by the OWNER on their Mac with their own AWS login (never by CI or Claude):
#   AWS_PROFILE=finance-owner deploy/scripts/put-secret.sh <name>              # you type it
#   AWS_PROFILE=finance-owner deploy/scripts/put-secret.sh --generate <name>   # random value
#   add --overwrite to replace an existing value.
#
# The value is read with hidden input (or generated here) and never printed, logged, or passed
# as a command-line argument. It does touch disk briefly: the AWS CLI can only read
# --cli-input-json from a real file (not a pipe), so the request is written to a 0600 file in a
# private temp directory and deleted on exit. A hard kill or power cut in that moment could
# leave it in $TMPDIR, which only your user can read and FileVault encrypts.
set -euo pipefail

REGION="${AWS_REGION:-us-east-2}"
PREFIX="/finance/prod"

# Names the server reads. Keep in step with deploy/scripts/fetch-secrets.sh.
ALLOWED=(
  postgres_password app_migrate_password app_rw_password app_ro_password master_kek blind_index_key
  anthropic_api_key alpaca_key alpaca_secret finnhub_key fred_key x_bearer
  bluesky_app_password restic_password r2_access_key_id r2_secret_access_key
  r2_bucket_url healthchecks_backup_url healthchecks_heartbeat_url healthchecks_restore_url
  healthchecks_sources_url openfigi_key sec_contact_email duckdns_token domain
)
# Values this script can generate, and how.
generate() {
  case "$1" in
    postgres_password | app_migrate_password | app_rw_password | app_ro_password)
      python3 -c 'import secrets; print(secrets.token_urlsafe(24), end="")' ;;
    restic_password)
      python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' ;;
    master_kek | blind_index_key)
      python3 -c 'import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode(), end="")' ;;
    *) echo "error: $1 can't be generated; it comes from a provider, so type it in." >&2; return 1 ;;
  esac
}

usage() { echo "usage: $0 [--generate] [--overwrite] <name>" >&2; echo "names: ${ALLOWED[*]}" >&2; exit 2; }

gen=false overwrite=false name=""
for arg in "$@"; do
  case "$arg" in
    --generate) gen=true ;;
    --overwrite) overwrite=true ;;
    -h | --help) usage ;;
    -*) usage ;;
    *) [ -z "$name" ] || usage; name="$arg" ;;
  esac
done
[ -n "$name" ] || usage
allowed=false
for n in "${ALLOWED[@]}"; do [ "$n" = "$name" ] && allowed=true; done
$allowed || { echo "error: '$name' is not an allowed secret name." >&2; usage; }

command -v aws >/dev/null || { echo "error: the aws CLI is not installed." >&2; exit 1; }
if [ "${AWS_PROFILE:-}" = "finance-readonly" ]; then
  echo "error: finance-readonly can't write secrets; use your owner login (finance-owner)." >&2
  exit 1
fi

if $overwrite && { [ "$name" = master_kek ] || [ "$name" = blind_index_key ]; }; then
  echo "WARNING: replacing $name makes every value encrypted with the old key unreadable" >&2
  echo "unless you re-encrypt first. Type the name again to continue:" >&2
  IFS= read -r again
  [ "$again" = "$name" ] || { echo "Cancelled; nothing saved." >&2; exit 1; }
fi

if $gen; then
  value="$(generate "$name")"
else
  printf 'Value for %s (input hidden): ' "$name" >&2
  IFS= read -rs value
  echo >&2
  printf 'Again, to confirm: ' >&2
  IFS= read -rs confirm
  echo >&2
  [ "$value" = "$confirm" ] || { echo "error: the two entries differ; nothing saved." >&2; exit 1; }
  unset confirm
fi
[ -n "$value" ] || { echo "error: empty value; nothing saved." >&2; exit 1; }

# Build the request as JSON in a private temp file so the value never appears in `ps` or shell
# history. (AWS CLI 2.x can't read --cli-input-json from file:///dev/stdin: "Invalid JSON received".)
# The file is mode 0600 inside a mode-0700 directory, and is removed on any exit.
umask 077
req_dir=$(mktemp -d)
trap 'rm -rf "$req_dir"' EXIT
printf '%s' "$value" | python3 -c '
import json, sys
print(json.dumps({"Name": sys.argv[1], "Value": sys.stdin.read(), "Type": "SecureString",
                  "Tier": "Standard", "Overwrite": sys.argv[2] == "true"}))
' "$PREFIX/$name" "$overwrite" > "$req_dir/request.json"
unset value
aws ssm put-parameter --region "$REGION" --cli-input-json "file://$req_dir/request.json" \
  --query Version --output text > /dev/null
rm -rf "$req_dir"
echo "Saved $PREFIX/$name (SecureString, encrypted with the aws/ssm key)."

case "$name" in
  master_kek | restic_password)
    cat >&2 <<EOF

IMPORTANT: copy $name into Bitwarden now. If it is lost, encrypted data (master_kek) or
backups (restic_password) can never be recovered (D-071). To read it once, with your
owner login, in your own terminal:
  aws ssm get-parameter --region $REGION --with-decryption --name $PREFIX/$name \\
    --query Parameter.Value --output text | pbcopy
Paste it into Bitwarden, then clear the clipboard.
EOF
    ;;
esac
