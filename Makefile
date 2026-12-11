# Tracer on the VM: run from the repo root.   `make` lists the commands.
# Uses docker-compose.yml + deploy/docker-compose.prod.yml (domain, HTTPS cookie, PUBLIC_HOSTS). Steps: deploy/README.md
#
#   make up                 build + start everything, wait until the API answers
#   make logs s=api         follow one service's logs (s= works for logs, restart, stop, start)
#   make DOCKER="sudo docker" up      if your user is not in the docker group

DOMAIN  := trace.devfagoon.online
DOCKER  ?= docker
COMPOSE := $(DOCKER) compose -f docker-compose.yml -f deploy/docker-compose.prod.yml
s       ?=

.DEFAULT_GOAL := help
.PHONY: help check up update build stop start restart down ps logs health nginx cert-test user admin cli shell db backup prune

help: ## list the commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  make %-10s %s\n", $$1, $$2}'

# ---------- run ----------

check: ## are the env files and data folders ready?
	@test -f research_app/.env || { echo "research_app/.env is missing: cp research_app/.env.example research_app/.env and add the API keys"; exit 1; }
	@grep -q '^POSTGRES_PASSWORD=.' .env 2>/dev/null || { echo "./.env has no POSTGRES_PASSWORD: cp deploy/compose.env.example .env and set it"; exit 1; }
	@! grep -q '^POSTGRES_PASSWORD=change-me' .env || { echo "./.env still has the example POSTGRES_PASSWORD: set a real one"; exit 1; }
	@grep -q '^WEB_PORT=3015' .env || { echo "./.env has no WEB_PORT=3015 (nginx sends the site there; 8080 is taken on the VM): echo WEB_PORT=3015 >> .env"; exit 1; }
	@mkdir -p research_app/data/files research_app/data/models
	@[ "$$(stat -c %u research_app/data)" = 1000 ] || echo "note: research_app/data is not owned by uid 1000 (the containers' user); if uploads fail: sudo chown -R 1000:1000 research_app/data"

up: check ## build + start everything (the site goes live), then wait for the API
	$(COMPOSE) up -d --build
	@echo "waiting for the API (the first start downloads the models: a few minutes)..."
	@for i in $$(seq 100); do \
		curl -fs -o /dev/null http://127.0.0.1:8010/api/health && { echo "live: https://$(DOMAIN)  (API docs: https://$(DOMAIN)/docs)"; exit 0; }; \
		sleep 3; \
	done; echo "the API is not answering yet: make logs s=api"; exit 1

update: ## git pull, then rebuild and restart what changed
	git pull --ff-only
	$(MAKE) up

build: ## build the images only
	$(COMPOSE) build

stop: ## stop the containers (kept; `make start` resumes them)
	$(COMPOSE) stop $(s)

start: ## start stopped containers again
	$(COMPOSE) start $(s)

restart: ## restart everything, or one service: make restart s=api
	$(COMPOSE) restart $(s)

down: ## remove the containers (the database and files are kept)
	$(COMPOSE) down

# ---------- look ----------

ps: ## what is running
	$(COMPOSE) ps

logs: ## follow the logs: make logs, or make logs s=api
	$(COMPOSE) logs -f --tail=100 $(s)

health: ## check the live site from this machine
	@curl -fsS https://$(DOMAIN)/api/health && echo
	@curl -fsS -o /dev/null -w "web: HTTP %{http_code}\n" https://$(DOMAIN)/
	@curl -fsS -o /dev/null -w "docs: HTTP %{http_code}\n" https://$(DOMAIN)/docs

# ---------- server setup ----------

nginx: ## install the nginx site + HTTPS certificate: make nginx EMAIL=you@example.com
	@test -n "$(EMAIL)" || { echo "usage: make nginx EMAIL=you@example.com"; exit 1; }
	sudo bash deploy/nginx-setup.sh $(EMAIL)

cert-test: ## check that the certificate renews by itself
	sudo certbot renew --dry-run

# ---------- app ----------

user: ## create a login (asks for the password): make user EMAIL=someone@example.com
	@test -n "$(EMAIL)" || { echo "usage: make user EMAIL=someone@example.com"; exit 1; }
	$(COMPOSE) exec api python -m app.cli users add $(EMAIL)

admin: ## create an admin for /admin, in THIS stack's database (asks for the password): make admin EMAIL=you@example.com
	@test -n "$(EMAIL)" || { echo "usage: make admin EMAIL=you@example.com"; exit 1; }
	$(COMPOSE) exec api python -m app.cli admin create $(EMAIL)

cli: ## run the app's CLI: make cli args="llm status"
	$(COMPOSE) exec api python -m app.cli $(args)

shell: ## a shell inside the API container
	$(COMPOSE) exec api bash

db: ## psql on the database
	$(COMPOSE) exec db psql -U tracer -d tracer

backup: ## dump the database to research_app/data/backups/
	@mkdir -p research_app/data/backups
	$(COMPOSE) exec -T db pg_dump -U tracer tracer | gzip > research_app/data/backups/tracer-$$(date +%Y%m%d-%H%M%S).sql.gz
	@ls -lh research_app/data/backups | tail -1

prune: ## free disk space: remove old images left by rebuilds
	$(DOCKER) image prune -f
