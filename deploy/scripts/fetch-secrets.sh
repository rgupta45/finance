#!/usr/bin/env bash
# Read the app's secrets from SSM Parameter Store (/finance/prod/<name>, SecureString) with
# the instance role, and write them to a root-only env file on tmpfs (D-071, LLD 3.1).
#
#   fetch-secrets.sh               always refresh
#   fetch-secrets.sh --if-missing  only if the file doesn't exist yet
#
# Each parameter <name> becomes NAME='value' (upper-cased). Values are never printed.
set -euo pipefail
# shellcheck source=deploy/scripts/lib.sh
. "$(dirname "$0")/lib.sh"

PREFIX=${FINANCE_SSM_PREFIX:-/finance/prod/}
REQUIRED=(postgres_password app_migrate_password app_rw_password master_kek blind_index_key domain)

if [[ "${1:-}" == "--if-missing" && -s "$FINANCE_ENV_FILE" ]]; then
	exit 0
fi

umask 077
dir=$(dirname "$FINANCE_ENV_FILE")
mkdir -p "$dir"
chmod 700 "$dir"
raw=$(mktemp "$dir/.raw.XXXXXX")
out=$(mktemp "$dir/.env.XXXXXX")
trap 'rm -f "$raw" "$out"' EXIT

# Text output: one "name<TAB>value" line per parameter. The CLI paginates for us.
aws ssm get-parameters-by-path --path "$PREFIX" --with-decryption \
	--query 'Parameters[].[Name,Value]' --output text >"$raw" ||
	die "could not read $PREFIX from Parameter Store (instance role? region $AWS_REGION?)"

seen=" "
count=0
while IFS= read -r line || [[ -n "$line" ]]; do
	[[ -z "$line" ]] && continue
	# A line without a tab means a value spanned lines. Never print it: it is secret text.
	[[ "$line" == *$'\t'* ]] || die "a parameter under $PREFIX has a multi-line value; store it on one line"
	name=${line%%$'\t'*}
	value=${line#*$'\t'}
	key=${name#"$PREFIX"}
	# Don't print the name either: with a multi-line value it could be part of a secret.
	[[ "$key" =~ ^[a-z0-9_]+$ ]] || die "unexpected parameter name under $PREFIX (not shown)"
	# Values go inside single quotes, which compose and bash both read literally.
	[[ "$value" != *"'"* ]] || die "parameter $key contains a single quote; regenerate it"
	printf "%s='%s'\n" "$(tr '[:lower:]' '[:upper:]' <<<"$key")" "$value" >>"$out"
	seen="$seen$key "
	count=$((count + 1))
done <"$raw"

missing=()
for key in "${REQUIRED[@]}"; do
	[[ "$seen" == *" $key "* ]] || missing+=("$key")
done
((${#missing[@]} == 0)) || die "missing required parameters: ${missing[*]} (put them with the put-secret script)"

echo "APP_ENV='prod'" >>"$out"
chmod 600 "$out"
mv -f "$out" "$FINANCE_ENV_FILE"
log "wrote $FINANCE_ENV_FILE with $count parameters"
