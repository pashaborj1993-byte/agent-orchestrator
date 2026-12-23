.PHONY: up down test lint fmt e2e attack backup restore

up:      ## Start the whole stack
	docker compose up --build

down:    ## Stop and remove containers (keeps the data)
	docker compose down

test:    ## Run backend and frontend tests
	cd backend && uv run pytest
	cd frontend && npm test

lint:    ## Lint, format check and type check
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy src
	cd frontend && npm run typecheck

fmt:     ## Auto-format
	cd backend && uv run ruff check --fix . && uv run ruff format .

e2e:     ## Check a running stack from the outside (start it with LLM_PROVIDERS=mock)
	python3 scripts/e2e.py

attack:  ## Try to break out of the running sandbox
	docker run --rm -u 1000:1000 -v agent-orchestrator_sandbox-socket:/run/sandbox:ro \
	  -v "$(CURDIR)/sandbox:/t:ro" python:3.13-slim python /t/test_attacks.py

backup:  ## Save the database to the backups folder
	./scripts/backup.sh

restore: ## Put a backup back, replacing the current data: make restore FILE=backups/x.dump
	./scripts/restore.sh "$(FILE)"
