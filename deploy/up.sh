#!/usr/bin/env bash
# Build and start Tracer with the production settings. From the repo root:
#   ./deploy/up.sh                  build + start everything in the background
#   ./deploy/up.sh logs -f api      any other docker compose command, with the same files
#   ./deploy/up.sh down             stop (the database volume is kept)
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f research_app/.env ] || { echo "research_app/.env is missing: cp research_app/.env.example research_app/.env and add the API keys"; exit 1; }
grep -q '^POSTGRES_PASSWORD=.' .env 2>/dev/null || { echo "./.env has no POSTGRES_PASSWORD: cp deploy/compose.env.example .env and set it"; exit 1; }
grep -q '^POSTGRES_PASSWORD=change-me' .env && { echo "./.env still has the example POSTGRES_PASSWORD: set a real one"; exit 1; }

# PDFs and the local models live here, outside the image; the containers run as uid 1000 and must write to it
mkdir -p research_app/data/files research_app/data/models
if [ "$(stat -c %u research_app/data)" != "1000" ]; then
    echo "note: research_app/data is not owned by uid 1000 (the containers' user); if uploads or model downloads"
    echo "      fail, run: sudo chown -R 1000:1000 research_app/data"
fi

[ $# -eq 0 ] && set -- up -d --build
exec docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml "$@"
