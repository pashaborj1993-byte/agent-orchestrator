.PHONY: up down test lint fmt

up:      ## Start the whole stack
	docker compose up --build

down:    ## Stop and remove containers
	docker compose down

test:    ## Run backend tests
	cd backend && uv run pytest

lint:    ## Lint, format check and type check
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy src

fmt:     ## Auto-format
	cd backend && uv run ruff check --fix . && uv run ruff format .
