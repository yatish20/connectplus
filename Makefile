COMPOSE = docker compose -f infra/docker-compose.yml

.PHONY: help install up up-full infra down nuke logs ps test lint fmt web smoke

help:          ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install:       ## Install Python (uv) and JS (pnpm) dependencies
	uv sync
	pnpm install

up:            ## Start core stack: Postgres, Redis, auth-svc x2, Kong
	$(COMPOSE) up -d --build

up-full:       ## Core stack + ScyllaDB, Redpanda, RabbitMQ, MinIO
	$(COMPOSE) --profile full up -d --build

infra:         ## Only Postgres + Redis (for running services and tests on your machine)
	$(COMPOSE) up -d postgres redis

down:          ## Stop containers, keep data
	$(COMPOSE) --profile full down

nuke:          ## Stop containers and delete all data volumes
	$(COMPOSE) --profile full down -v

logs:          ## Follow logs (make logs s=auth)
	$(COMPOSE) logs -f $(s)

ps:            ## List running containers
	$(COMPOSE) ps

test:          ## Run Python tests (needs `make infra` for Redis)
	uv run pytest -q

lint:          ## Lint and format-check Python
	uv run ruff check .
	uv run ruff format --check .

fmt:           ## Auto-format Python
	uv run ruff check --fix .
	uv run ruff format .

web:           ## Run the web app on http://localhost:3000
	pnpm --filter web dev

smoke:         ## Register, log in and hit /me through the gateway
	./scripts/smoke.sh
