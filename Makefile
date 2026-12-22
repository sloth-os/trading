# SlothQuant developer and operator tasks. `make help` lists the targets.
SHELL := /bin/sh
BACKEND := backend
FRONTEND := frontend
IMAGE ?= slothquant:latest
PORT ?= 8000
JOURNEYS ?=
BACKUP_DIR ?= backups

.DEFAULT_GOAL := help
.PHONY: help audit install dev dev-backend dev-frontend test test-backend test-frontend lint format build \
        generate check-generated e2e secret-key backup reset-password reencrypt-secrets docker-build docker-up docker-down docker-logs

help: ## list the targets
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | sort

install: ## install backend and web client dependencies from the lockfiles
	cd $(BACKEND) && uv sync --locked
	cd $(FRONTEND) && pnpm install --frozen-lockfile

dev: ## run the API (:$(PORT), auto reload) and the web client (:5173) together
	$(MAKE) -j2 dev-backend dev-frontend

dev-backend:
	cd $(BACKEND) && uv run uvicorn app.main:app --reload --port $(PORT)

dev-frontend:
	cd $(FRONTEND) && SQ_API_URL=http://localhost:$(PORT) pnpm dev

test: test-backend test-frontend ## run the backend and web client tests (offline)

test-backend:
	cd $(BACKEND) && uv run pytest -q -n auto --dist worksteal

test-frontend:
	cd $(FRONTEND) && pnpm test

lint: check-generated ## static checks: ruff, mypy, type check and lint of the web client, generated files
	cd $(BACKEND) && uv run ruff format --check app tests scripts && uv run ruff check app tests scripts && uv run mypy app
	cd $(FRONTEND) && pnpm typecheck && pnpm lint

format: ## format the backend sources
	cd $(BACKEND) && uv run ruff format app tests scripts && uv run ruff check --fix app tests scripts

generate: ## regenerate backend/openapi.json, .env.example and the function catalogue of the guide
	cd $(BACKEND) && uv run python scripts/export_openapi.py && uv run python scripts/env_example.py && uv run python scripts/strategy_reference.py

check-generated: ## fail when a generated file is out of date
	cd $(BACKEND) && uv run python scripts/export_openapi.py --check && uv run python scripts/env_example.py --check && uv run python scripts/strategy_reference.py --check

audit: ## look the locked dependencies up in the public vulnerability databases (needs the network)
	cd $(BACKEND) && uv audit --frozen --preview-features audit-command
	cd $(FRONTEND) && pnpm audit

build: ## build the web client into frontend/dist
	cd $(FRONTEND) && pnpm build

e2e: ## run the browser journeys (JOURNEYS="auth trading" selects some)
	node e2e/run.mjs $(JOURNEYS)

secret-key: ## print a new value for SQ_SECRET_KEY
	@cd $(BACKEND) && uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

backup: ## consistent copy of the SQLite database and key file into BACKUP_DIR (the server may run)
	cd $(BACKEND) && uv run python scripts/backup.py create $(abspath $(BACKUP_DIR))

reset-password: ## temporary password for USERNAME=<user name> (the server may run)
	@test -n "$(USERNAME)" || { echo "usage: make reset-password USERNAME=<user name>" >&2; exit 2; }
	@cd $(BACKEND) && uv run python scripts/reset_password.py "$(USERNAME)"

reencrypt-secrets: ## encrypt the stored model keys with the first key of SQ_SECRET_KEY (the server may run)
	@cd $(BACKEND) && uv run python scripts/reencrypt_secrets.py

docker-build: ## build the container image
	docker build --tag $(IMAGE) .

docker-up: ## start the service with docker compose (needs .env, see .env.example)
	docker compose up --detach --build

docker-down: ## stop the service (the data volume is kept)
	docker compose down

docker-logs: ## follow the service log
	docker compose logs --follow app
