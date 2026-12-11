# CLAUDE.md

Guide for Claude Code working in this repo. Keep it short; details live in the READMEs and `research_app/docs/`.

## What this is

**Tracer**: a literature-research app built to learn AI engineering (not a product).
You give it a question; it plans searches, finds papers (OpenAlex, arXiv, ...), screens and reads them with LLMs,
and writes a report where every claim traces back to a passage. It also has Ask (chat over the papers), Write
(drafts), Ideas, a paper map, PDF uploads, and an MCP server.

- `research_app/`: Python backend (FastAPI, arq workers, Postgres + pgvector, Redis, alembic). See its README.
- `research_web/`: React + Vite + TypeScript UI. See its README.
- The older LLM-API learning course (`llm.py`, `notes.md` with the user's own notes, ...) was moved out of this
  repo to `C:\Users\Dell\Desktop\llm-course` on 11 Dec 2026. Don't rewrite `notes.md`.

## Running things: WSL only

Python and node run **in WSL**, not Windows. The node_modules folder is a WSL install, so Windows `npx` fails.
- Backend venv: `~/.venvs/research_app` (Python 3.14). From PowerShell:
  `wsl -e bash -c "cd /mnt/c/Users/Dell/Desktop/LLM/research_app && PYTHONPATH=. ~/.venvs/research_app/bin/python -m ..."`
- Whole stack: `./start.sh` (in WSL) or `start-tracer.bat`. It starts API :8010, both arq workers and Vite :5173.
  Postgres runs on :5433.
- Docker alternative: `docker compose up --build` (web :8080). The compose database starts empty.
- VM deploy (trace.devfagoon.online): root `Makefile` (`make up`, `make logs`, ...) + `deploy/` (host nginx +
  certbot). See deploy/README.md.
- Migrations: `alembic revision --autogenerate -m "..."`, then `alembic upgrade head`.
- CLI: `python -m app.cli ...` (health, research, ask, jobs, fulltext, models fetch, llm status|unblock, oauth,
  users add|list, admin create|set-password|disable|enable|list ...).
- Admin panel: separate admin accounts (`admin_accounts`, made only with the CLI), own login at `/admin/login`,
  own cookie (`rpa_admin`, path `/api/admin`). A research account is never an admin.

## Tests and checks

- Backend unit tests: `pytest tests/unit -q` (about 1,100 tests, about 35 s, no network or LLM).
  A plain `pytest` also runs `tests/integration`, which needs real Postgres. `-m live` tests call real APIs.
- Web: `npm test` (vitest, about 160 tests), `npm run typecheck`, `npm run lint`. Run all of them in WSL.
- No ruff, mypy or black is configured. Keep lines at about 120 characters and match the surrounding style.
- After a backend API change, first re-export `research_web/openapi.json` from `app.openapi()` (the command is in
  research_web/README.md), then run `npm run gen:api`. That step only turns `openapi.json` into
  `src/api/schema.d.ts`. Prefer generated types over hand-written ones in `api/types.ts`.

## Backend rules (research_app/app)

- **Layers:**
  - `presentation/` (controllers, SSE, MCP gate) calls `services/`.
  - `services/` call `repositories/` (SQLAlchemy, `session_scope()` unit of work) and `integrations/`
    (LLM, embeddings, sources, PDF extraction, storage).
  - Data shapes are Pydantic models in `domain/`, re-exported by `domain/schemas.py`.
  - Error types live in `domain/errors.py`; `main.py` maps them to HTTP codes.
- **Wiring:** `app/dependencies.py` is the only place that builds objects. It uses `get_*()` factories,
  `@lru_cache` singletons and FastAPI `Depends`. Tests use `dependency_overrides` and hand-written fakes from
  `tests/fakes.py`, not mocks.
- **Settings:** read them only through `get_settings()` (`app/config.py`), never `os.environ`.
- **Async everywhere.** The CLI and evals wrap work in `asyncio.run`.
- **LLM calls:** every call goes through `LlmGateway` with a `purpose=`. Routes are keyed by purpose, every call
  is logged in `llm_calls`, and the circuit breaker lives in `integrations/llm/health.py`.
- **Limits:** one kind of each, in `integrations/limits/`. Rate (how fast) = a Redis token bucket per name, table
  `DEFAULT_RATE_LIMITS` in `config.py`; outgoing source HTTP is limited by the shared client's hook, never in a
  client. Budget (how much per day) = `DailyBudget`, counted from `llm_calls`, checked before every LLM call.
- **The LLM extracts, code checks.** Quotes and numbers are verified in code, and failed checks are shown to the
  user, never hidden.
- **Multi-user:** user-owned rows are scoped by owner. Another user's resource raises `NotFoundError`.
- **AGPL:** PyMuPDF is imported only in `integrations/extraction/pdf.py`. Keep it that way.
- **Version bumps:**
  - Change `READING_VERSION` when the reading logic changes. `ANALYSIS_VERSION` is a hash and updates by itself.
  - Change `CHUNKER_VERSION` when chunking changes.

## How changes are made here

- **Measure before switching.** New techniques go in behind a setting that defaults to off, plus an eval.
  The setting's comment in `config.py` records the dated measurement (e.g. `draft_rerank` off: grounding
  0.98 -> 0.88).
- **Evals:**
  - `python -m app.evals run <suite>` (search-recall, ask, ask-retrieval, draft, screening, reading, ideas, ideas-backtest, ...).
  - Stand-alone modules: `python -m app.evals.embedding_eval | chunking_eval | colbert_eval | support_eval | flow_timing`.
  - Gold labels: `evals/gold/`. Scorecards: `evals/results/` (tracked in git).
  - Recall cases split into dev and holdout. Never tune on holdout (caffeine_cycling, vitd_depression, flipped_math).
- **Free-tier limits** (Gemini, Groq, OpenRouter, OpenAlex 429s) are normal. Check `python -m app.cli llm status`
  before blaming code. Run LLM-heavy evals sparingly. Recall numbers vary between runs, so run more than once.
- Embeddings and the reranker run locally (FastEmbed bge-small + ms-marco cross-encoder; models in `data/models`).
  The WSL machine has about 3.7 GB RAM and no GPU.

## Frontend rules (research_web/src)

- All server state goes through TanStack Query hooks in `api/queries.ts`. Components never call `fetch`.
- Requests use relative `/api/...` paths. Vite proxies them in dev, nginx in Docker. Auth is an httpOnly cookie.
- Styling: plain CSS with global classes and tokens in `styles/app.css`, plus per-view sheets. Icons: lucide-react.
- Design: a "research instrument" look. No chatbot persona, sparkles or option cards. Reading text uses
  `--font-read` (a serif).
- Pure helpers live in `lib/` with a colocated `.test.ts`. DOM tests start with `// @vitest-environment jsdom`.
- Exports are named only.

## Git

- Repo root is `C:\Users\Dell\Desktop\LLM`. The local branch is `master`; the remote's default branch is `main`.
- **Never add a `Co-Authored-By: Claude` trailer** to commits.
- Commit or push only when asked. Never commit `.env` or `.mcp.json`.
