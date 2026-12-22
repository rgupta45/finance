# finance

A personal and family finance platform: a trader analyst portal (market-event alerts,
risk/reward, buy/hold/sell suggestions that the owner acts on by hand) plus spend tracking
and a loan-refinance assistant.

Design docs are in [`docs/design/`](docs/design/). Start with the
[overview](docs/design/00-overview.md) and the [build plan](docs/design/build-plan.md).

## Dev quickstart (macOS)

Needs [uv](https://docs.astral.sh/uv/) and a Docker engine
([Colima](https://github.com/abiosoft/colima) works: `colima start --cpu 4 --memory 6`).
The backup/restore tests also need `flock` (Linux has it; on macOS: `brew install flock`).

    make setup                 # Python 3.13 deps + git hooks
    cp .env.example .env       # then fill in the three *_PASSWORD values
    make up                    # Postgres 18 + Apache AGE, migrations, the API and a job worker
    curl localhost:8000/health

`.env` is git-ignored. Never put real secrets in any tracked file: the repository is public.

The app connects as `app_rw`, a role that row-level security always applies to: each user
sees only their own rows. Migrations run as `app_migrate`. The `finance` superuser is for
`make psql` and admin work only, and it bypasses row-level security.

## Common tasks

    make help              # list every target
    make check             # lint + type check + unit tests (what CI runs)
    make test-integration  # tests against the running database
    make fmt               # format and auto-fix
    make logs / make down  # follow logs / stop the stack (data is kept)

## Layout

`src/finance/` follows the LLD module layout: `core` (shared types and config), `store`
(database access), `quant` (pure maths), then the components (`ingest`, `signals`, `risk`,
`alerts`, ...), and the entry points `api` and `jobs`. A unit test enforces which packages
may import which.

## Production

The server runs the same images with `deploy/compose.prod.yml` on top (Caddy for HTTPS, no
other open ports). Deploys, backups (restic to Cloudflare R2), restore tests and heartbeats
are scripts in `deploy/scripts/` driven by systemd timers in `deploy/systemd/`. See the
[server operations runbook](docs/runbooks/server-ops.md).
