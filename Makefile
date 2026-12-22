# Dev commands. Run `make help` for the list.
COMPOSE := docker compose --env-file .env -f deploy/compose.yml

.PHONY: help setup lint fmt typecheck test test-integration check up down logs ps psql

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

test-integration: ## Integration tests against the local stack (run `make up` first)
	uv run --env-file .env pytest -m integration

check: lint typecheck test ## Everything CI runs except integration tests

up:              ## Build and start Postgres + AGE and the API
	@test -f .env || (echo "Copy .env.example to .env and set POSTGRES_PASSWORD first." && exit 1)
	$(COMPOSE) up -d --build --wait

down:            ## Stop the stack (data volume is kept)
	$(COMPOSE) down

logs:            ## Follow container logs
	$(COMPOSE) logs -f

ps:              ## Show container status
	$(COMPOSE) ps

psql:            ## Open psql in the database container
	$(COMPOSE) exec postgres psql -U finance -d finance
