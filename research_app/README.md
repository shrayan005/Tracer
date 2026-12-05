# Research Paper Assistant

Type a topic → find the best 5–10 papers → summarise them (from the free full text where possible,
with quotes as evidence) → judge their quality → connect them (agree / contradict / mixed, and why)
→ find what the evidence is missing → cited report → **ask questions** answered only from those papers,
every sentence citing a passage whose quote code checked. Multi-user web app (login, background jobs,
per-user budgets) with a React UI in `../research_web`, plus a CLI and an evaluation harness.
A layered **modular monolith**: Presentation → Service → Repository / Integration.

## Environment
Code lives here on Windows; everything **runs in WSL (Ubuntu)**.

| Component | Where |
|---|---|
| Code + `.env` | `C:\Users\Dell\Desktop\LLM\research_app` (= `/mnt/c/Users/Dell/Desktop/LLM/research_app`) |
| Python venv | `~/.venvs/research_app` (inside WSL) |
| Postgres 18 + pgvector 0.8 | WSL, **port 5433** (Windows Postgres uses 5432); password in `~/.pgpass` |
| Redis | WSL, port 6379: job queue, login sessions, failed-login counters, "no full text" memory |
| Downloaded full texts | `data/files/<aa>/<bb>/<sha256>.pdf\|xml` (git-ignored, named by fingerprint) |
| Reports | `reports/<topic id>-<topic>.md` (git-ignored) |
| API server | **port 8010** (8000 is taken by another app) · web app (dev): port 5173 |

## Run it
Easiest: `../start.sh` (or `../start-tracer.bat` on Windows) starts all four below in one terminal.
For claude.ai / ChatGPT over MCP also run `ngrok http 8010` (docs/mcp_server.md).

By hand, four WSL terminals (each keeps running):
```bash
# 1: the API
cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate
WATCHFILES_FORCE_POLLING=true uvicorn app.main:app --port 8010 --reload \
    --proxy-headers --forwarded-allow-ips 127.0.0.1                        # → http://localhost:8010/docs

# 2: the main worker (research, analyse, "prepare for questions" and draft jobs)
cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate
arq app.worker.WorkerSettings

# 2b: the uploads worker (reading uploaded PDFs, OCR): its own queue, so a slow OCR never blocks a research run
cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate
arq app.worker.UploadWorkerSettings          # without it, uploads stay 'queued'

# 3: the web app → http://localhost:5173  (see ../research_web/README.md)
cd /mnt/c/Users/Dell/Desktop/LLM/research_web && npm run dev
```
First time: `python -m app.cli users set-password local@localhost` lets you log in to the web app as the
user who owns the topics made with the CLI (setting a password also logs out that user's existing sessions).

**Client IPs behind a proxy.** Failed logins and sign-ups are limited per client IP. Behind nginx (or any
proxy) every request comes from the proxy's address, so without the two flags above one stranger's bad
logins would block everyone. `--proxy-headers --forwarded-allow-ips <proxy IP>` makes uvicorn take the real
IP from `X-Forwarded-For`, but ONLY from that proxy (never `*` on a public port: anyone could fake it). The
proxy must send the header (nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). The Vite
dev proxy doesn't send it, so in dev every request counts as 127.0.0.1 (fine on your own machine).
A public deployment should also set `REGISTRATION_OPEN=false` and `COOKIE_SECURE=true` (see `.env.example`).

## Command line
```bash
python -m app.cli health --deep          # check DB, Redis, LLM, with details (GET /api/health: ok/down only)
python -m app.cli research "topic"       # full pipeline in this terminal → reports/<id>-<topic>.md
python -m app.cli report 57              # rebuild topic 57's report from the DB (no LLM calls)
python -m app.cli fetch 57 [--retry]     # download + extract free full texts of topic 57's papers
python -m app.cli analyze 57 [--refresh] # claims, quality, connections, gaps
python -m app.cli index 57 [--refresh]   # prepare topic 57's papers for questions (passages + embeddings)
python -m app.cli paper 57 3             # detailed page for the paper ranked 3
python -m app.cli jobs submit research "topic" | analyze 57 | index 57   # the same, as background jobs
python -m app.cli jobs status 42 · jobs list · jobs retry 42 · jobs usage
python -m app.cli jobs timeline 42           # where a finished job spent its time (docs/job_timeline.md)
python -m app.mcp_server                     # Tracer as an MCP server over stdio (HTTP: /mcp, docs/mcp_server.md)
python -m app.cli oauth list · oauth revoke <client id> · oauth cleanup   # apps connected to /mcp through OAuth
python -m app.cli models fetch && python -m app.cli reindex   # local embeddings: download once, embed papers again (docs/local_models.md)
python -m app.cli users add you@example.com --name You · users set-password <email>
python -m app.cli usage                  # recent LLM calls + total cost
python -m app.cli llm status             # LLM providers: ok, or blocked (daily / per-minute limit, bad key or
                                         # removed model) and until when; GET /api/llm/status, sidebar warning
python -m app.cli llm unblock [groq]     # forget a block now (a new API key or model is never blocked anyway)

python -m app.evals run <suite>          # evaluation (see app/evals/__main__.py): smoke, stability, grounding,
                                         #   judge-check, appraisal, screening, search-recall, connections, ask,
                                         #   ask-multi, ask-agent, reading, reading-batch, embeddings
                                         #   (SCREEN_MODE=criteria ... switches a setting for one run)

python -m pytest                         # unit tests (no LLM tokens, no network)
python -m pytest -m integration          # real Postgres + Redis
alembic revision --autogenerate -m "…" && alembic upgrade head    # after editing repositories/models.py
```

## The pipeline
```
plan (LLM) → search (OpenAlex, Europe PMC, arXiv, Semantic Scholar) → merge + save
→ prefilter (keywords) → screen (LLM, 20 at a time, stops early) → study type checked against index tags
→ trust (field rules) → select (score + MMR diversity) → full text (find → safe download → extract)
→ read (ONE LLM call per paper: summary + claims + appraisal, every quote checked; reused by later topics)
   ‖ at the same time: prepare for questions (passages ~1,000 chars → local embeddings → pgvector)
→ quality (code) → connect (LLM groups; CODE decides agree/contradict/mixed) → gaps (CODE counts) → save → report

ask:  question → meaning search (pgvector) + keyword search (Postgres full text) → merged (RRF), ≤3 per paper
      → LLM answers from 8 passages only → CODE checks each sentence's passage, quote and numbers → saved chat

ideas (on request, docs/research_ideas.md): numbered evidence (CODE: gaps, disagreements, single-study results,
      authors' future-work sentences) → ONE LLM call proposes studies citing evidence ids → CODE checks ids/numbers,
      merges duplicates → OpenAlex + local cross-encoder: similar published work → CODE builds the how-to guide
```
A research job takes ~1.5–2 min, ready for questions included (measured 3 Dec 2026: 95–102 s on new topics;
`cli jobs timeline <id>` shows where the time went). Embeddings run on this machine's CPU (FastEmbed
bge-small, docs/local_models.md), so there is no embedding quota. Everything per paper is stored once and
reused by every topic and user.

## Web API (all need a login except health and auth)
| | |
|---|---|
| `POST /api/auth/register · login · logout`, `GET /api/auth/me` | email + password; session in an httpOnly cookie |
| `POST /api/research` → job · `GET /api/jobs[/{id}]` · `POST /api/jobs/{id}/retry` · `GET /api/usage` | background work, live progress, daily budget |
| `GET /api/topics[/{id}]` · `/report.md` · `/papers/{rank}` · `POST /api/topics/{id}/analyze` | results |
| `POST /api/topics/{id}/ideas` → job · `GET /api/topics/{id}/ideas.md` | research ideas + how-to guides (the ideas come with the report) |
| `POST /api/topics/{id}/ask` · `GET /readiness` · `POST /prepare` · `GET/DELETE /api/chats[/{id}]` | questions + chats |
| `GET /api/search?q=` | passages across your papers (no LLM) |
| `POST /api/topics/{id}/ask/stream` · `GET /api/jobs/{id}/events` · `/uploads/events` | the same, live (Server-Sent Events) |
| `GET/POST /api/topics/{id}/uploads` · `DELETE …/uploads/{doc}` · `GET /api/documents/{id}/pdf` · `POST …/locate` | your own PDFs; the PDF viewer and citation highlights |
| `POST /api/topics/{id}/drafts` · `GET/DELETE /api/drafts/{id}` · `PUT/POST …/outline` · `POST …/write` · `…/export.md·docx` | the draft writer |
| `GET /api/jobs/{id}/details` · `/timeline` | LLM calls and where a job spent its time |
| `GET /api/connected-apps` · `DELETE /api/connected-apps/{client id}` | apps connected through OAuth (MCP) |
| `/mcp` + `/.well-known/oauth-*`, `/authorize`, `/token`, `/register`, `/revoke`, `/oauth/*` | MCP over HTTP with its own OAuth login (docs/mcp_server.md) |

Errors are the same everywhere: 401 not logged in · 404 missing **or another user's** (indistinguishable) ·
409 not ready / conflict · 429 too many logins or daily budget used up (with `Retry-After`).

## Useful settings (`.env`)
| Setting | Default | What it does |
|---|---|---|
| `LLM_PROVIDER_ORDER` / `LLM_ROUTES` | groq → gemini → openrouter; summarize/analyze/gaps/chat → gemini, connect → groq | fallback order, per-task routes |
| `LLM_SWITCH_AFTER_SECONDS` / `LLM_WAIT_FOR` | 5 / `{"connect": 60}` | switch provider instead of waiting, except tasks whose quality depends on their model |
| `PREFILTER_KEEP` / `SCREEN_FIRST` / `SELECT_MAX` | 40 / 20 / 10 | how many papers are screened and selected |
| `SCREEN_MODE` / `READ_ABSTRACT_BATCH` | score / 1 | Screen v2 (`criteria`: answers per inclusion criterion) and Read v2 (abstract-only papers per call); both measured and off, see config.py |
| `FULLTEXT_SHORTLIST` | 12 | best papers whose free full text is tried; the final pick prefers the ones it could read |
| `FULLTEXT_ENABLED` · `ANALYSIS_ENABLED` · `INDEX_ENABLED` | true | the optional pipeline stages |
| `IDEAS_MAX` / `IDEAS_NOVELTY_ENABLED` / `IDEAS_POSSIBLY_DONE` | 5 / true / 7.0 | research ideas: studies asked for, similar-work search, cross-encoder score flagged "close published work" |
| `UNPAYWALL_EMAIL` | – | required to use Unpaywall (finds legal free copies) |
| `CORE_API_KEY` · `OPENALEX_FULLTEXT` | – · true | CORE repository full texts (free key from core.ac.uk); OpenAlex's open-access copies as extra links |
| `ENABLED_SOURCES` / `EUROPEPMC_FULLTEXT` | openalex, arxiv, semantic_scholar / false | search sources; Europe PMC is off (often down) |
| `EMBEDDING_PROVIDER` / `LOCAL_EMBEDDING_MODEL` | local / BAAI/bge-small-en-v1.5 | embeddings on this CPU (`gemini` = the API, 90 texts/minute); switching re-indexes (`cli reindex`) |
| `LOCAL_MODEL_THREADS` | all cores | ONNX Runtime threads for the local models |
| `MCP_HTTP_ENABLED` / `PUBLIC_BASE_URL` | true / http://localhost:8010 | /mcp + OAuth; behind ngrok set its https address (only MCP + login are public) |
| `DAILY_TOKEN_BUDGET` | 250000 | LLM tokens per user per UTC day (embeddings not counted); 0 = no limit |
| `GLOBAL_DAILY_TOKEN_BUDGET` | 2000000 | the same, for ALL users together (the keys are shared); 0 = no limit |
| `MAX_ACTIVE_UPLOADS_PER_USER` | 2 | uploaded PDFs queued or being read at once per user (409 above it) |
| `WORKER_MAX_JOBS` / `JOB_TIMEOUT_MINUTES` | 2 / 15 | the main worker (the time limit is per job, both queues) |
| `UPLOAD_WORKER_MAX_JOBS` / `UPLOAD_QUEUE_NAME` | 2 / arq:queue:uploads | the uploads worker (PDF reading + OCR) |
| `PDF_PARSE_TIMEOUT_SECONDS` / `PDF_PARSE_MEMORY_MB` | 120 / 2048 | each PDF parse runs in a child process, killed above these (a malformed PDF fails its job, the worker carries on) |
| `REGISTRATION_OPEN` / `COOKIE_SECURE` / `SESSION_DAYS` / `SESSION_MAX_DAYS` | true / false / 14 / 30 | login (public: `REGISTRATION_OPEN=false`, `COOKIE_SECURE=true` behind HTTPS) |
| `REGISTER_MAX_PER_IP_PER_HOUR` | 5 | sign-up attempts per client IP per hour |
| `LOGIN_MAX_FAILURES_PER_EMAIL` / `LOGIN_LOCK_BASE_SECONDS` / `LOGIN_LOCK_MAX_MINUTES` | 5 / 30 / 15 | then the email is locked 30 s, 60 s, ... up to 15 min; the lock always expires |

When the analysis prompt changes, raise `ANALYSIS_VERSION`; when chunking changes, `CHUNKER_VERSION`:
stored results made with another version are redone automatically when next needed.

## Layout
```
app/
  presentation/   api/ (auth, jobs, topics, ask, uploads, drafts, documents, oauth, connected apps, health),
                  public_gate.py (only MCP + login through a tunnel), report_markdown.py, paper_markdown.py
  services/       research pipeline (discovery … synthesis), jobs, auth, chunking + index (passages),
                  retrieval (meaning + keyword search), ask (checked answers, chats), study_type, grounding
  repositories/   models.py (tables), session.py, *_repository.py
  integrations/   llm/ (providers, gateway, run/user context), embeddings/ (local FastEmbed, Gemini, cache),
                  sources/, storage/,
                  extraction/, downloader.py, miss_cache.py
  evals/          frozen cases, gold labels, suites, scorecards (milestone 6 + 7.7)
  worker.py       arq workers (background jobs): main queue + uploads queue
  mcp_server.py   Tracer's tools for MCP clients (stdio + HTTP)
  config.py · dependencies.py (composition root) · cli.py · main.py
alembic/  evals/gold/ (labels, in git)  evals/cases/ + evals/results/ (git-ignored)  tests/
```

## Rules
- Controllers call services only; services hold business logic; repositories only touch the DB.
- All LLM calls go through `LlmGateway`; every call is logged with its job and its user (`llm_calls`).
- Every topic, job and chat belongs to a user; another user's looks exactly like a missing one.
- Passwords: argon2 only. Sessions: random tokens, Redis stores only their SHA-256, httpOnly + SameSite=Lax.
- Anything downloaded is untrusted: `SafeDownloader` (SSRF guard, size/time limits, type check), `defusedxml`.
- **The LLM extracts, code checks**: quotes and numbers verified against the text; checklist "yes" needs a
  quote; agree/contradict computed from stances; gaps counted by code; answers cite passages whose quotes
  are checked; a failed check is shown (⚠), never hidden.

## Measured quality (latest run of each suite, details in `evals/results/`)
| What | Result | Run | Notes |
|---|---|---|---|
| Search: gold papers found / selected | 60% / 23% | 1 Dec, dev | most are lost before screening; screened → shortlist loses the most after that |
| Screening: relevant kept / precision | 87–97% / 84–86% | 4 Dec | criteria mode: 100% / 71–78% (keeps every relevant paper, lets in more off-question ones) |
| Reading 3 abstracts per call vs one each | 12 → 4 calls, ~20% fewer claims | 4 Dec | quotes all found, facts 91% equal (one each vs itself: 94%) |
| Appraisal facts correct | 93–95% | 23 Nov | |
| Judge agrees with labels | 77% (85% supported-or-not) | 23 Nov | |
| Connections: gold groups found / link precision | 94% / 74% | 30 Nov | precision was 79–80% on 23 Nov: false links on creatine |
| Questions: right paper retrieved / answered correctly | 100% / 80% | 30 Nov | declines unanswerable ones 100% |
| Multi-part questions: all parts right, quick / agent | 71% / 86% | 26 Nov | |
| Meaning search (MRR), local bge-small vs Gemini | 0.75 / 0.83 | 1 Dec | the local model is a bit weaker, but has no quota |
| Research ideas: dropped by checks / on [R] or [F] evidence | 0 of 10 / 70% | 4 Dec | time travel: grounded 1/9 done later vs brief-only 0/10 (too few to call; docs/research_ideas.md) |

Grounding, appraisal and judge-check were last run before the merged reading call (30 Nov): re-run them.

Gold labels were written by Claude (an AI), marked `labeled_by: claude`, with uncertain ones flagged.

## Limits to know
- **Free tiers are the real capacity**: Groq 200k tokens/day (in the week to 3 Dec, 87% of Groq calls were
  refused, mostly that daily limit on eval days; the gateway then falls back to Gemini), Gemini's own limits
  (and a free tier can be withdrawn for a project: then a paid key is needed). The per-user budget shares
  them fairly but cannot add capacity.
- Full text is often missing (paywalls): 4–6 of 10 papers abstract-only (100 of 179 read in full, 3 Dec);
  reports and answers say so. Routes tried and why they fail: docs/fulltext_coverage.md.
- Gold sets are small (2 frozen topics, AI-written labels): numbers show direction, not precision.

## Licence note
PDF extraction uses **PyMuPDF (AGPL-3.0)**, only in `app/integrations/extraction/pdf.py`.
**With login (milestone 7) this app can now be used by others over a network: before that happens, replace it
(e.g. GROBID, Apache-2.0) or buy a commercial licence**, otherwise AGPL requires publishing the app's source.
Since 3 Dec 2026 the MCP part is reachable from the internet through ngrok (only MCP + its login): while you
are the only user this changes nothing, but it does the moment anyone else gets an account.
