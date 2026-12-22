# finance

A personal and family finance platform: a trader analyst portal (market-event alerts,
risk/reward, buy/hold/sell suggestions that the owner acts on by hand) plus spend tracking
and a loan-refinance assistant.

Design docs are in [`docs/design/`](docs/design/). Start with the
[overview](docs/design/00-overview.md) and the [build plan](docs/design/build-plan.md).

## Dev quickstart (macOS)

Needs [uv](https://docs.astral.sh/uv/) and a Docker engine
([Colima](https://github.com/abiosoft/colima) works: `colima start --cpu 4 --memory 6`).

    make setup                 # Python 3.13 deps + git hooks
    cp .env.example .env       # then set POSTGRES_PASSWORD to a long random string
    make up                    # Postgres 18 + Apache AGE, and the API
    curl localhost:8000/health

`.env` is git-ignored. Never put real secrets in any tracked file: the repository is public.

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
