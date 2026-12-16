.PHONY: setup test lint fmt
setup: ; uv sync
test:  ; uv run pytest
lint:  ; uv run ruff check .
fmt:   ; uv run ruff format . && uv run ruff check --fix .
