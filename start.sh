#!/usr/bin/env bash
# Start Tracer in ONE terminal (WSL): the API, the two workers and the web app.
# Every log line is labelled [api] / [worker] / [uploads] / [web]. Ctrl+C stops them all.
#   ./start.sh            (from /mnt/c/Users/Dell/Desktop/LLM)
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"

# Postgres and Redis start with WSL; say so clearly if one of them isn't up
pg_isready -q -p 5433 || echo "WARNING: Postgres (port 5433) is not running: sudo service postgresql start"
redis-cli ping >/dev/null 2>&1 || echo "WARNING: Redis is not running: sudo service redis-server start"

# run NAME COLOR COMMAND...: start it in the background, each output line prefixed with its coloured name
run() {
  local label; label=$(printf '\033[%sm[%s]\033[0m ' "$2" "$1"); shift 2
  ( "$@" 2>&1 | sed -u "s/^/$label/" ) &
}
trap 'trap - INT TERM EXIT; echo; echo "stopping Tracer..."; kill 0' INT TERM EXIT    # Ctrl+C: stop every child (once)

source ~/.venvs/research_app/bin/activate
cd "$ROOT/research_app"
# --proxy-headers: behind the Vite proxy and the ngrok tunnel (both connect from 127.0.0.1), take the real client IP
# from X-Forwarded-For, so the per-IP login limits count each visitor, not the proxy
run api 34 uvicorn app.main:app --port 8010 --proxy-headers --forwarded-allow-ips=127.0.0.1
run worker 35 arq app.worker.WorkerSettings            # research, analyze, prepare, draft jobs
run uploads 33 arq app.worker.UploadWorkerSettings     # uploaded PDFs + OCR: own queue, own concurrency
cd "$ROOT/research_web"
run web 32 npm run dev

echo "Tracer is starting: open http://localhost:5173 (Ctrl+C stops everything)"
wait
