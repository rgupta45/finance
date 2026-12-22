# Dev commands. Run `make help` for the list.
COMPOSE := docker compose --env-file .env -f deploy/compose.yml

.PHONY: help setup lint fmt typecheck test test-integration check up down logs ps psql \
        db-bootstrap migrate db-reset worker

help:            ## Show this list
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-17s %s\n", $$1, $$2}'

setup:           ## Install Python deps and the git hooks
	uv sync
	uv run pre-commit install

lint:            ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

fmt:             ## Format and auto-fix
	uv run ruff format .
	uv run ruff check --fix .

typecheck:       ## Strict type check
	uv run mypy

test:            ## Unit tests (no database needed)
	uv run pytest

test-integration: ## Integration + isolation tests against the local stack (run `make up` first)
	uv run --env-file .env pytest -m integration

check: lint typecheck test ## Everything CI runs except integration tests

up:              ## Start Postgres + AGE, ensure DB roles, run migrations, start the API
	@test -f .env || (echo "Copy .env.example to .env and fill in the *_PASSWORD values first." && exit 1)
	@grep -qE '^MASTER_KEK=.+' .env && grep -qE '^BLIND_INDEX_KEY=.+' .env || \
	  (echo "Set MASTER_KEK and BLIND_INDEX_KEY in .env (see .env.example for how to generate them)." && exit 1)
	$(COMPOSE) up -d --wait postgres
	@# Roles are created on first start; this also covers volumes made before they existed.
	@$(MAKE) --no-print-directory db-bootstrap >/dev/null
	$(COMPOSE) up -d --build --wait

down:            ## Stop the stack (data volume is kept)
	$(COMPOSE) down

logs:            ## Follow container logs
	$(COMPOSE) logs -f

ps:              ## Show container status
	$(COMPOSE) ps

psql:            ## Open psql in the database container
	$(COMPOSE) exec postgres psql -U finance -d finance

db-bootstrap:    ## Create or update the app_migrate and app_rw roles (idempotent)
	$(COMPOSE) exec -T postgres sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB" \
	  -v migrate_pw="$$APP_MIGRATE_PASSWORD" -v rw_pw="$$APP_RW_PASSWORD" -f /docker-entrypoint-initdb.d/roles.psql'

worker:          ## Run a job worker on the host (all queues)
	uv run --env-file .env python -m finance.jobs.worker

migrate:         ## Apply database migrations from the host
	uv run --env-file .env alembic upgrade head

db-reset:        ## DELETE the local database volume and start fresh
	@read -p "This deletes all local database data. Type 'reset' to continue: " ans && [ "$$ans" = reset ]
	$(COMPOSE) down -v
	$(MAKE) up
