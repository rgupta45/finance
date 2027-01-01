# Server operations runbook

For the production server (EC2 `t4g.medium`, us-east-2, Elastic IP). There is **no SSH**: you
reach the server with **AWS Session Manager** through your AWS login (D-136). Everything
below runs as root on the server unless it says otherwise.

| Path | What |
|---|---|
| `/opt/finance` | Git checkout at the deployed commit (compose files, scripts) |
| `/run/finance/app.env` | Secrets from Parameter Store, root-only, on tmpfs (gone after reboot; reloaded at boot) |
| `/var/lib/finance/deployed_sha`, `deployed_image` | The commit and image that are live |
| `/var/lib/finance/tls_ok` | Exists once HTTPS has worked; after that, HTTPS failures alert |
| `/var/lib/finance/restic-cache` | restic cache (no secrets) |

All scripts live in `/opt/finance/deploy/scripts/`.

## Web address (DuckDNS) and HTTPS

- The app is at `https://<name>.duckdns.org`. The name is the `domain` secret; it isn't in git.
- `duckdns-update.sh` points it at the server's public IP. It runs from the bootstrap, before
  every deploy, at boot and daily (`finance-dns.timer`). It talks to DuckDNS over HTTPS only
  and never logs the token.
- **Caddy** gets a free Let's Encrypt certificate by itself and redirects every `http://`
  request to `https://`. HSTS tells browsers to use HTTPS only from then on. Port 80 stays
  open only for the certificate challenge and that redirect.
- If the DuckDNS token is ever exposed, regenerate it on duckdns.org, put the new one with the
  put-secret script (name `duckdns_token`), then run `systemctl start finance-dns.service`.

## Open a shell on the server

On your Mac (needs the Session Manager plugin: `brew install --cask session-manager-plugin`):

```bash
aws ssm start-session --profile finance-owner --target <instance-id>
sudo -i
```

The instance id is an output of the CloudFormation stack.

For the commands below, set this up once per shell:

```bash
cd /opt/finance
export FINANCE_IMAGE=$(cat /var/lib/finance/deployed_image)
C="docker compose -p finance --env-file /run/finance/app.env -f deploy/compose.yml -f deploy/compose.prod.yml"
```

## Deploy

Normally GitHub Actions does this after CI passes: it pushes `finance-api:<full sha>` to ECR
and runs `deploy.sh <sha>` through SSM Run Command. By hand:

```bash
/opt/finance/deploy/scripts/deploy.sh <git-sha>
```

It checks out the commit, refreshes secrets, updates DNS, pulls the image and runs
`compose up --wait` (migrations first). Then it checks `/health` from the Caddy container to
the api over the internal network. That check works before a certificate exists. If it
fails, the script rolls back to the previous commit by itself and exits non-zero, then
removes the failed image. A missing or invalid HTTPS certificate is reported as a warning,
never a rollback.

The server keeps a shallow clone (latest commit only). For any other commit, give the
**full 40-character id**: the script fetches that one commit from GitHub. Its image must
already be in ECR (every deploy from `main` pushes one).

Docker reads ECR credentials through AWS's credential helper, so no registry token is
stored on disk. A server built before the helper existed warns "docker-credential-ecr-login
missing" and falls back to `docker login`; run `/opt/finance/deploy/scripts/server-bootstrap.sh`
once to install it.

## Roll back

```bash
cat /var/lib/finance/deployed_sha          # what's live now
# Pick an earlier commit on GitHub (the server's clone is shallow), full 40-character id:
#   gh run list --workflow deploy.yml --json headSha,conclusion   (on your Mac)
/opt/finance/deploy/scripts/deploy.sh <earlier-full-sha>
```

Migrations are expand/contract (LLD §1), so an older image runs against a newer schema.
Never run `alembic downgrade` in production without a fresh backup.

## Look at logs and status

```bash
$C ps
$C logs --since 1h api worker caddy
journalctl -u finance-backup.service --since yesterday
systemctl list-timers 'finance-*'
```

App logs are JSON with secrets redacted. Caddy logs drop query strings and mask client IPs.

## Watch list

In a server shell (set up as above), with your user id in `FINANCE_USER`:

```bash
$C exec -e FINANCE_USER worker python -m finance.cli watch list
$C exec -e FINANCE_USER worker python -m finance.cli watch add NVDA VOO
$C exec -e FINANCE_USER worker python -m finance.cli watch remove VOO
```

A ticker that isn't in the SEC company list is looked up as an ETF (D-147): the SEC fund
list says which fund it is, and OpenFIGI gives its name and whether it trades on an
exchange. Mutual funds are refused. New ETFs are filed under NYSE Arca (`ARCX`); pass
`--exchange XNAS` (or another MIC) for one that lists elsewhere. News and prices go by
ticker either way. The stream picks up new tickers within about 2 minutes.

## Browse the database from your Mac (DBeaver)

A read-only account, `app_ro`, lets a SQL client look at the shared data and change
nothing (D-146): news, filings and stories (`events`), companies and tickers (`ref`), and
prices and the earnings calendar (`market`). It can't see anything per-user (users, watch
lists, spending, keys) or the job queue; use the app or the CLI for those.

**Once:** create its password on your Mac, then redeploy so the server picks it up.

```bash
deploy/scripts/put-secret.sh --generate app_ro_password
```

To read the password back when DBeaver asks for it (it is printed in your own Terminal
only):

```bash
aws ssm get-parameter --name /finance/prod/app_ro_password --with-decryption \
  --query Parameter.Value --output text --profile finance-owner --region us-east-2
```

**Each time:** open the tunnel and leave that Terminal window open while you browse
(Ctrl-C closes it).

```bash
deploy/scripts/db-tunnel.sh
```

**DBeaver:** New Database Connection, PostgreSQL. Host `localhost`, port `15432`, database
`finance`, username `app_ro`, password as above. Tick "Save password" if you like (DBeaver
keeps it on your Mac). Connection settings, General: tick "Read-only connection" too.

Starter queries:

```sql
-- Source health right now
SELECT source, status, last_item_at, items_1h, errors_1h FROM events.source_health ORDER BY 1;

-- Latest news for one stock
SELECT e.received_at, e.source, e.title, e.url
FROM events.event e
JOIN events.event_company ec ON ec.event_id = e.event_id AND ec.status = 'linked'
JOIN ref.listing l ON l.company_id = ec.company_id AND l.valid_to IS NULL
WHERE l.ticker = 'NVDA'
ORDER BY e.received_at DESC LIMIT 50;

-- Stories carried by more than one source, and who had them first
SELECT first_source, sources, source_count, first_received_at
FROM events.event_cluster WHERE source_count > 1 ORDER BY first_received_at DESC LIMIT 50;

-- Items per source per day
SELECT received_at::date AS day, source, count(*) FROM events.event GROUP BY 1, 2 ORDER BY 1 DESC, 2;
```

To lock the account again, delete the parameter (`aws ssm delete-parameter --name
/finance/prod/app_ro_password ...`) and redeploy: with no password, `app_ro` can't log in.

## Rotate a secret

1. On your Mac, put the new value with the put-secret script (hidden input). Claude never
   sees it.
2. On the server, reload the secrets file: `deploy/scripts/fetch-secrets.sh`.
3. **`app_ro_password`** needs nothing more: the next deploy sets it (step 4).
   **Other database passwords** (`app_migrate_password`, `app_rw_password`): change the roles in
   Postgres **before** restarting the app, or the app can't log in.
   ```bash
   $C up -d postgres          # recreate it so it sees the new values (data is kept)
   $C exec -T postgres sh -c 'psql -U finance -d finance -v migrate_pw="$APP_MIGRATE_PASSWORD" -v rw_pw="$APP_RW_PASSWORD" -f /docker-entrypoint-initdb.d/roles.psql'
   ```
   For `postgres_password` (the `finance` superuser), run `$C exec postgres psql -U finance`
   and type `\password finance`. It asks for the new value without showing it.
4. Restart the app on the live commit: `deploy/scripts/deploy.sh "$(cat /var/lib/finance/deployed_sha)"`.
5. **Never rotate `master_kek` this way.** Changing it makes every encrypted value
   unreadable. Master-key rotation needs a re-wrap job that isn't built yet.

## OS security updates

`finance-os-update.timer` installs security updates weekly (Sunday 05:00 New York time).
Amazon Linux 2023 locks packages to the release the server launched with, so the timer uses
`dnf upgrade --releasever=latest --security`. Kernel updates need a reboot.
`journalctl -u finance-os-update.service` says when one is needed. Reboot in a quiet hour:
the containers, secrets, DNS and timers all come back by themselves.

## Backups

- Nightly at 02:30 New York time (`finance-backup.timer`): `pg_dump` plus a row-count
  manifest, both from the same database snapshot, encrypted by restic and stored in
  Cloudflare R2. Keeps 14 daily, 8 weekly and 12 monthly. `restic check` on Sundays.
- Monthly restore test on the 2nd (`finance-restore-test.timer`). It restores into a
  throwaway container with no network and compares every table's row count.
- Both report to healthchecks.io. A missed or failed backup emails you. A failed restore
  test emails too: through its own check if you set `healthchecks_restore_url`, otherwise
  through the backup check.
- Run either by hand: `systemctl start finance-backup.service`, then
  `journalctl -u finance-backup.service -f`.

## Disaster recovery: rebuild on a fresh server

Use this if the server or its disk is lost. You need: the AWS login, the secrets still in
Parameter Store (they survive the instance), and the R2 bucket.

1. Recreate the stack from the CloudFormation template (0.3a). UserData installs Docker,
   clones the repo and runs `server-bootstrap.sh`. That installs the timers, updates DNS and
   deploys the commit at the head of `main`.
2. Open a shell (above). Stop the app but keep Postgres up:
   ```bash
   $C stop api worker caddy
   ```
3. Restore the latest backup over the fresh, empty database:
   ```bash
   . deploy/scripts/lib.sh && load_env
   export RESTIC_REPOSITORY="s3:$R2_BUCKET_URL" RESTIC_PASSWORD
   . deploy/scripts/restic.sh
   restic_ snapshots                                  # pick one, or use 'latest'
   $C exec -T postgres dropdb -U finance --force finance
   $C exec -T postgres createdb -U finance -T template0 finance
   restic_ dump latest /backup/finance.dump | $C exec -T postgres pg_restore -U finance -d finance --exit-on-error
   ```
4. Re-apply roles and grants (idempotent), then start everything:
   ```bash
   $C exec -T postgres sh -c 'psql -U finance -d finance -v migrate_pw="$APP_MIGRATE_PASSWORD" -v rw_pw="$APP_RW_PASSWORD" -f /docker-entrypoint-initdb.d/roles.psql'
   deploy/scripts/deploy.sh "$(git rev-parse HEAD)"
   ```
5. Check the row counts against the backup's manifest:
   ```bash
   restic_ dump latest /backup/row_counts.tsv > /tmp/expected.tsv
   $C exec -T postgres psql -X -At -U finance -d finance -f - < deploy/scripts/row_counts.sql | diff /tmp/expected.tsv -
   ```

Encrypted data is readable again only if `master_kek` in Parameter Store is the same key the
data was encrypted with. **Keep a copy of it in Bitwarden.**

## Restore drills

The monthly timer proves the backups restore. Before any Postgres or AGE version upgrade
(D-073), also run `restore_test.sh` by hand against the latest backup.
