"""
Application settings, read once from research_app/.env (or real environment variables).

Every other module asks get_settings() instead of reading os.environ itself,
so all configuration lives in one typed, validated place.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent  # research_app/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    # --- Infrastructure ---
    database_url: str
    redis_url: str = "redis://localhost:6379/0"
    # Postgres cancels any ONE query running longer than this, so a runaway query can't hold a pooled connection
    # (0 = no limit, Postgres's own default). Generous on purpose: the app's queries take well under a second.
    # Migrations are not limited (alembic builds its own engine).
    db_statement_timeout_ms: int = 60_000

    # --- Login (step 7.3) ---
    session_days: int = 14                       # a session lasts this long after its LAST use ...
    session_max_days: int = 30                   # ... but never longer than this after the login
    session_cookie_name: str = "rpa_session"
    cookie_secure: bool = False                  # True in production (HTTPS only); False for http://localhost
    registration_open: bool = True              # False: only the admin creates accounts (CLI: users add)
    register_max_per_ip_per_hour: int = 10       # sign-up attempts per client IP per hour (0 = no limit)
    login_max_failures_per_email: int = 5        # from ONE IP: then that email is locked for that IP for
                                                 # login_lock_base_seconds,
    login_lock_base_seconds: int = 30            # doubling with each further failure, up to
    login_lock_max_minutes: int = 15             # this; the lock always expires by itself
    login_max_failures_per_ip: int = 20          # per IP in the window below (the REAL IP: README, proxies)
    login_max_failures_per_email_all_ips: int = 50  # one email, all IPs, in the window: then it waits (0 = off)
    login_failure_window_minutes: int = 15
    # --- The admin panel (11 Dec 2026): separate admin accounts, own login and cookie (services/admin_auth.py) ---
    admin_cookie_name: str = "rpa_admin"         # sent ONLY to /api/admin (cookie path), SameSite=strict
    admin_idle_minutes: int = 60                 # an admin session ends after this long unused ...
    admin_session_hours: int = 12                # ... and always this long after the login
    admin_login_per_ip_per_hour: int = 10        # admin login attempts per client IP (token bucket)
    admin_login_per_email_per_hour: int = 5      # ... and per admin email: slow guessing, never a lockout for good
    # Log in with Google (9 Dec 2026): both set = the button shows. Google Cloud console -> APIs & Services ->
    # Credentials -> OAuth client ID (Web application), authorized redirect URI: <WEB_BASE_URL>/api/auth/google/callback
    google_client_id: str | None = None
    google_client_secret: str | None = None

    # --- Email: login codes, sign-up codes, password reset (9 Dec 2026) ---
    # All three need SMTP. Without SMTP_HOST they are off: login and sign-up work as before (password only) and
    # "Forgot password?" is hidden. Gmail: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, SMTP_USERNAME=<the address>,
    # SMTP_PASSWORD=<an App Password: Google account -> Security -> 2-Step Verification -> App passwords>.
    smtp_host: str | None = None
    smtp_port: int = 587                         # 587 = STARTTLS; 465 = TLS from the start
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None                 # e.g. "Tracer <you@gmail.com>"; default: SMTP_USERNAME
    login_code: bool = True                      # with email set up: a 6-digit code after every password login
    signup_code: bool = True                     # with email set up: sign-up proves the address with a code first
    code_minutes: int = 10                       # a code works this long ...
    code_max_tries: int = 5                      # ... for this many wrong guesses, then a new login is needed
    code_resend_seconds: int = 60                # "send a new code" waits this long between sends
    code_max_sends: int = 5                      # codes per login / sign-up attempt (the first one included)
    reset_link_minutes: int = 30                 # a password-reset link works once, for this long
    reset_max_per_ip_per_hour: int = 10          # reset requests per client IP (429 above it)
    reset_max_per_email_per_hour: int = 3        # reset emails per address (more are silently not sent)
    web_base_url: str = "http://localhost:5173"  # where the browser opens the web app (Vite dev; Docker: :8080)

    # --- MCP over HTTP (3 Dec 2026): POST /mcp on the web server; clients get a token through the OAuth login ---
    mcp_http_enabled: bool = True                # False: no /mcp or OAuth routes (stdio `python -m app.mcp_server` still works)
    public_base_url: str = "http://localhost:8010"   # how clients reach this server: the OAuth issuer, /mcp under it
    # The two MCP tools that spend LLM tokens (9 Dec 2026): off, the agent doesn't even see them. An agent left to
    # itself started research runs and ate the free-tier quota; the read tools (list_topics, get_report,
    # search_passages, get_research_ideas, job_status) make no LLM call. Research is started in the web app.
    mcp_start_research: bool = False             # start_research: a whole run (~20 LLM requests)
    mcp_ask: bool = False                        # ask: 1 request ("short") up to several ("agent")
    # Host names served the WHOLE app like localhost (the web API still needs a login), e.g. a deployed domain
    # (deploy/README.md): ["trace.devfagoon.online"]. Empty: other hosts only reach MCP + OAuth (public_gate.py).
    public_hosts: list[str] = []
    oauth_access_token_minutes: int = 60         # short: a leaked access token stops working soon
    oauth_refresh_token_days: int = 30           # the client renews access tokens with it, without a new login

    # --- Background jobs (milestone 7) ---
    worker_max_jobs: int = 2                     # jobs one worker runs at the same time
    job_timeout_minutes: int = 15                # a job running longer is stopped and marked failed
    # LLM tokens one user may use per day (UTC); 0 = no limit. Checked when a job is submitted AND before every
    # LLM call (10 Dec 2026), so a running job stops when it runs out.
    # Measured: a research ~40-60k tokens, an analysis ~60k (7.1). The free tiers are shared by all users.
    daily_token_budget: int = 250_000
    # ...and ALL users together (CLI and evals included): open sign-up must not drain the shared keys. 0 = no limit
    global_daily_token_budget: int = 2_000_000
    max_active_uploads_per_user: int = 2         # uploaded PDFs queued/being read at once per user (409 above it)
    log_level: str = "INFO"

    # --- Rate limits and daily budgets (10 Dec 2026): one kind of each, app/integrations/limits/ ---
    # RATE = how fast: a token bucket per name, shared by every process through Redis. The table is
    # DEFAULT_RATE_LIMITS (bottom of this file); RATE_LIMITS only overrides names, e.g.
    #   RATE_LIMITS={"llm:gemini":"30/min burst 5","src:core":"off"}
    rate_limits: dict[str, str] = {}
    # BUDGET = how much per UTC day, checked before every call (running jobs stop when one runs out).
    # In tokens: daily_token_budget / global_daily_token_budget above. In US dollars per provider, for PAID keys
    # (chat + embeddings; needs the provider's prices below). 0 or missing = no dollar budget.
    llm_daily_usd_budgets: dict[str, float] = {"gemini": 1.0}
    budget_cache_seconds: float = 5              # re-read today's spend from llm_calls at most this often
    # Gemini is a PAID key: its prices make the dollar budget work (USD per 1M tokens; thinking is billed as
    # output). From third-party price lists on 10 Dec 2026 for gemini-3.5-flash-lite: CHECK ai.google.dev/pricing
    # and your Google Cloud billing page, and set a budget alert there too (it works even if this code has a bug).
    gemini_price_input_per_m: float | None = 0.30
    gemini_price_output_per_m: float | None = 2.50
    gemini_embed_price_per_m: float | None = 0.15     # gemini-embedding-001 input tokens (also: check)

    # --- LLM providers (a provider without a key is simply skipped) ---
    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    openrouter_api_key: str | None = None

    # Order to try providers in; the gateway falls back left to right.
    # In .env write it as JSON, e.g. LLM_PROVIDER_ORDER=["groq","gemini"]
    llm_provider_order: list[str] = ["groq", "gemini", "openrouter"]
    groq_model: str = "openai/gpt-oss-120b"
    gemini_model: str = "gemini-3.5-flash-lite"
    # 5 Dec 2026: inclusionai/ling-3.2-flash:free was removed (404). Of 4 free models tried with a JSON task this
    # one answered correctly (3.9 s); gemma-4-31b/26b were busy (429/timeout), ernie-5.5-flash gave no JSON.
    # Free models come and go: a 404 now blocks the provider ("dead") instead of failing every call.
    openrouter_model: str = "nvidia/nemotron-3.5-super-vl:free"
    # Per-task provider order: these are tried FIRST for that purpose, then llm_provider_order.
    # Spreads work over several free-tier limits. In .env as JSON, e.g.
    #   LLM_ROUTES={"summarize":["gemini"],"screen":["groq"]}
    # "connect" reasons across ~30 claims at once: the bigger reasoning model (groq) does it far better
    llm_routes: dict[str, list[str]] = {"summarize": ["gemini"], "analyze": ["gemini"], "read": ["gemini"],
                                        "connect": ["groq"], "gaps": ["gemini"], "chat": ["gemini"],
                                        "synthesis": ["groq"],    # connect + gaps in one call: connect's model
                                        "draft": ["gemini"], "draft_light": ["groq"],
                                        "ideas": ["groq"]}   # reasons across the whole evidence list, like connect

    # --- LLM reliability ---
    llm_timeout_seconds: float = 60
    # Prompt + answer text is saved in llm_calls only for these steps (to read what an agent saw and said).
    # Kept short on purpose: text takes space, and chat questions are the user's own words (not traced).
    llm_trace_purposes: list[str] = ["plan"]
    llm_trace_max_chars: int = 20000               # longer prompts/answers are cut (start and end kept)
    # job timelines (app/common/tracing.py): every job's stages, LLM calls and waits saved in job_spans
    tracing_enabled: bool = True
    llm_max_retries: int = 3       # retries per provider on temporary errors (429, 5xx, timeouts)
    llm_backoff_base_seconds: float = 1.0
    llm_backoff_max_seconds: float = 30.0
    # A provider asks to wait longer than this (e.g. Groq's free-tier 429 "retry after 18s")?
    # Try the next provider now instead; the waiting one stays as a last resort.
    llm_switch_after_seconds: float = 5.0
    # ...except tasks whose quality depends on the routed model: wait up to this long for it first.
    # connect = one call per topic, and a smaller model finds far fewer connections (measured 6.6)
    llm_wait_for: dict[str, float] = {"connect": 60.0, "synthesis": 60.0}
    # Circuit breaker (5 Dec 2026, app/integrations/llm/health.py): providers that hit a limit waiting won't fix
    # soon are BLOCKED (shared in Redis by the API and the worker) and skipped without a try. 4 Dec, before it:
    # 209 failed Gemini attempts, 409 failed Groq attempts, 13 calls to a removed OpenRouter model.
    llm_circuit_breaker: bool = True
    # The longest one call waits for a busy provider. Every provider blocked for longer -> the call fails AT ONCE
    # (AllProvidersBusy: "...free again in about 14 min"), and a job stops with that message.
    llm_max_wait_seconds: float = 60.0
    llm_day_block_seconds: float = 3600.0    # a daily quota whose reset the provider didn't name (Gemini): then
                                             # ONE call tries again; still used up -> blocked again
    llm_dead_block_seconds: float = 21600.0  # 401/403/404: bad key or removed model (a NEW key or model isn't blocked)
    llm_busy_block_seconds: float = 60.0     # still failing (429 / 5xx) after every retry

    # --- Academic sources ---
    # On/off switch: only these sources are used. In .env write it as JSON, e.g.
    #   ENABLED_SOURCES=["openalex","arxiv"]
    # Europe PMC is off by default (23 Nov 2026): it kept failing (HTTP 503, 20 s timeouts) and OpenAlex
    # already lists the same PubMed papers. Add "europepmc" back to search it again.
    # (semantic_scholar additionally needs SEMANTIC_SCHOLAR_API_KEY)
    enabled_sources: list[str] = ["openalex", "arxiv", "semantic_scholar"]
    openalex_api_key: str | None = None          # free key = bigger daily budget
    semantic_scholar_api_key: str | None = None  # optional; that source is skipped without it
    source_timeout_seconds: float = 30
    results_per_query: int = 15                  # papers requested per query, per source
    search_timeout_seconds: float = 20          # time budget for ONE search; slower ones are skipped
    search_total_budget_seconds: float = 30      # deadline for ALL searches together
    # (A search agent that added up to 2 rounds of reworded queries was removed on 8 Dec 2026: on the 6 dev recall
    # cases gold found was 0.61 with and without it, it added ~220 candidates and ~11 s a run. Citation chasing,
    # added after it, finds what the reworded queries used to catch.)

    # --- Selection (milestone 3) ---
    prefilter_keep: int = 60                     # most candidates that MAY be screened by the LLM (40 -> 60, 30 Nov
                                                 # 2026: 40 kept 10 of the 14 creatine gold papers found, 60 kept 13)
    screen_first: int = 20                       # adaptive screening: first round; stop if enough are relevant
    screen_step: int = 10                        # papers per extra round when the first wasn't enough (10: the
                                                 # yield stop below can end a thin topic one batch earlier)
    reports_dir: str = "reports"                 # where `research` writes the Markdown reports
    select_max: int = 10                         # most papers in the final selection
    fulltext_shortlist: int = 12                 # best papers whose full text is tried; the final pick
                                                 # prefers those we could read (measured: ~40-60% have one)
    # Full-text pool (1 Dec 2026, offline replay of the 4 runs with a stored pool, see selection.prefer_full_text):
    # papers just below the shortlist are looked up too, and one with a readable full text may take an abstract-
    # only paper's place if its score is at most fulltext_swap_margin lower. Only pool papers that could still
    # pass the margin are looked up (0 extra lookups when the 10 already have full text), at most this many.
    fulltext_pool_extra: int = 4                 # 0 = the old shortlist only
    fulltext_swap_margin: float = 0.04           # most score a swap may cost (0.04 = one trust level, or 0.8 of
                                                 # one 0-10 relevance point); 1.0 = full text always wins (old)
    fulltext_keep_top_share: float = 0.5         # this share of the final places (best first) is never swapped
    select_min: int = 5                          # fewer than this -> relax the gate + warn
    summary_max_parallel: int = 2                # summary LLM calls at the same time (free tier: keep low)
    # Read v2 (4 Dec 2026): abstract-only papers read per LLM call (1 = one call each). Full texts: always one each.
    # Measured (reading-batch eval, 12 papers): 3 per call -> 12 calls become 4, every quote still found in its own
    # paper, facts agree 0.91 (single vs single 0.94), but ~20% FEWER claims (23 vs 28 / 33: results get merged
    # even when told not to). Fewer claims = less evidence for connections and drafts, so off.
    read_abstract_batch: int = 1
    # Batch only SHORT abstracts (8 Dec 2026): with READ_ABSTRACT_BATCH > 1, only abstracts of at most this many
    # characters share a call; longer ones (several results to merge) are read alone. 0 = batch every abstract.
    # Measured 8 Dec 2026 (reading-batch, 12 papers, 2 runs, limit 1896 = median: 6 of 12 batched, 3 per call):
    # calls 12 -> 8, quotes found 1.0, claim overlap with one-per-paper 0.82 / 0.79 (one-per-paper again: 0.83 /
    # 0.75; batching all: 0.57 / 0.44), facts agree 0.91 / 0.91. Claims 30 / 23 vs 31 / 31 (again: 30 / 26; all:
    # 25 / 20). Much better than batching all, but run 2 still lost claims: not settled, so off.
    read_abstract_batch_max_chars: int = 0
    # Abstract fallback (9 Dec 2026, reading_service.py): a FULL-TEXT reading that returns no claims is read once more
    # from the abstract alone; its claims replace the empty list (appraisal and summary stay the full text's) and the
    # analysis gets the flag "claims from the abstract: the full-text reading found none". Quotes are checked as usual.
    # Why: Docker topic 8 (remittances and household consumption in Nepal): the top paper, full text, got NO claim
    # although its abstract states the finding. The reading context (results 5,000 chars, trimmed from the start)
    # held only the first-stage logit of a 28k-char Results section; its methods sat under "Introduction".
    # Cost: one extra LLM call, only for full-text readings with no claims and an abstract of >= MIN_ABSTRACT_CHARS.
    # Not in ANALYSIS_VERSION: stored zero-claim readings are not redone when switched on (refresh does). Not measured.
    read_abstract_fallback: bool = False
    # Findings of non-experimental papers (9 Dec 2026): the reading prompt also asks surveys, policy analyses,
    # qualitative and descriptive papers for their findings as claims (direction "other" when none is stated).
    # Why: topic "india nepal trade relationship" (Docker, topic 7): 7 of 10 papers got NO claim ("no result of its
    # own reported"), so no connections, no shared limitations, and ideas built on 3 generic gaps. Changes
    # ANALYSIS_VERSION when on (every paper is read again once). Measure: python -m app.evals.findings_eval
    # Measured 9 Dec 2026 (findings_eval, abstracts only, local DB, 2 runs): non-experimental papers with claims
    # 3 -> 5 and 3 -> 4 of 8, quotes found 1.00 both ways; 4 surveys/reviews still got none (their abstracts state
    # few results). Experiments: claims 8 -> 7 / 7 -> 8, overlap with OFF 0.88-1.00 vs OFF-again 1.00. Small gain on
    # 8 papers, NOT yet measured on full texts or on topic 7's trade papers: off until it is.
    reading_descriptive_findings: bool = False
    # Flow pipeline (8 Dec 2026, services/flow_pipeline.py): full text + reading PER PAPER as each is ready, instead
    # of "all full texts, then all readings". Only papers certain to be in the final pick are read early, so the
    # saved results are the same. Uses DOWNLOAD_MAX_PARALLEL and SUMMARY_MAX_PARALLEL as its limits.
    # Offline fake timing (python -m app.evals.flow_timing): full text + reading 89 -> 50 s. Real runs 2026-12-08, one
    # fresh topic each (not a fair pair): staged 5/10 full texts, full text+summaries 64+96 s; flow 2/10 full texts,
    # 27+102 s. Inconclusive: most picks are abstract-only, so they still wait for the pick, and readings under Groq
    # 429s dominate. 8 Dec 2026, 4 fresh cs topics (8-10/10 full texts), order staged-flow-flow-staged, Groq at its
    # day limit in all 4 (reads on Gemini): full text + summaries staged 161+33 / 127+46 s, flow 142+0 / 56+1 s
    # (all 10 read early, the reading hides under the downloads); wall staged 363 / 298 s, flow 308 / 252 s (-15%).
    # Helps when most picks have full text; different topics, so download time is noise. Turned on 8 Dec 2026 by the
    # user's choice (FLOW_PIPELINE=false for the old staged path).
    flow_pipeline: bool = True

    # --- Users (milestone 4; real login in milestone 7) ---
    default_user_email: str = "local@localhost"   # the CLI's user; same email as the 4.1b migration

    # --- File storage (milestone 4) ---
    files_dir: str = str(ROOT_DIR / "data" / "files")   # original PDFs/XML, named by SHA-256
    # Where those originals live: "local" = files_dir on this machine; "s3" = a PRIVATE bucket on any
    # S3-compatible service (Backblaze B2, Cloudflare R2, MinIO, AWS). Before switching to s3, copy the local
    # files over (`python -m app.cli storage copy`), or older papers lose their PDFs. Check: `cli storage check`.
    storage_backend: Literal["local", "s3"] = "local"
    s3_endpoint_url: str | None = None            # e.g. https://s3.us-east-005.backblazeb2.com (None = AWS)
    s3_region: str | None = None                  # e.g. us-east-005 (the part of the B2 endpoint after "s3.")
    s3_bucket: str | None = None
    s3_access_key_id: str | None = None           # B2: the application key's keyID (limit the key to this bucket)
    s3_secret_access_key: str | None = None       # B2: the applicationKey (shown once when the key is made)
    # PDF viewer with s3 storage: > 0 = the browser gets a signed bucket link valid this many seconds (a 307 from
    # /api/documents/{id}/pdf, after the access check) instead of the API downloading the file from the bucket and
    # passing it on, once per pdf.js range request. Anyone holding a link can fetch that one file until it expires,
    # so keep it short. Needs a CORS rule on the bucket for the site's origin: `python -m app.cli storage cors`.
    # 0 = the API serves the bytes (always the case with local storage).
    pdf_direct_link_seconds: int = 0
    unpaywall_email: str | None = None            # required by Unpaywall; without it, Unpaywall is skipped
    fulltext_lookup_timeout_seconds: float = 10   # per source, per paper; slow sources are skipped
    ncbi_pmc_fulltext: bool = True                # NCBI PubMed Central XML full texts (free, no key, reliable)
    europepmc_fulltext: bool = False              # Europe PMC XML full texts: best quality, but the service was
                                                  # often down (only 3 of 29 stored full texts came from it)
    # More legal free full texts (1 Dec 2026). fulltext_lookup_timeout_seconds is now per REQUEST: each lookup gets
    # one retry after a timeout / network error / HTTP 5xx, so a paper's lookup may take ~2x it plus a 2 s pause.
    openalex_fulltext: bool = True                # OpenAlex's open-access copies of a work (repositories, Europe
                                                  # PMC...) as extra links: one request per paper, free, no key
    core_api_key: str | None = None               # CORE (core.ac.uk) repository full texts; free key from
                                                  # https://core.ac.uk/services/api ; without it, CORE is skipped
    download_read_timeout_seconds: float = 20     # longest wait to connect / for the next bytes of a download
                                                  # (was httpx's 5 s: slow repository pages hit ReadTimeout)
    download_max_mb: int = 50                     # bigger files are refused while streaming
    download_timeout_seconds: float = 60          # whole download, redirects included
    download_max_parallel: int = 3                # downloads at the same time (be polite to publishers)
    extract_max_pages: int = 100                  # longer PDFs are refused (theses, books)
    upload_max_mb: int = 25                       # user uploads: bigger files are refused while reading (413)
    upload_max_per_user: int = 50                 # files one user may have uploaded (409 above it)
    ocr_enabled: bool = True                      # read scanned uploads with OCRmyPDF (if it is installed)
    ocr_language: str = "eng"                     # Tesseract languages, e.g. "eng+deu" (install the language pack)
    ocr_timeout_seconds: float = 600              # a scan taking longer is stopped (100 pages ~ 2-5 min)
    fulltext_enabled: bool = True                 # research: get free full texts for the selected papers
    fulltext_miss_ttl_hours: float = 24           # don't retry papers with no full text for this long
    analysis_enabled: bool = True                 # research: claims, quality, connections, gaps (milestone 5)
    # Connections + the gap write-up in ONE call (8 Dec 2026, services/synthesis_call.py): 2 calls per topic -> 1,
    # same prompts and checks. Measured 8 Dec 2026 (synthesis-one-call, creatine + triceps gold, 3 runs x 2):
    # gap write-up equal (kept 1.0 both ways), but connections worse: pair recall 0.95 -> 0.49 (connections task
    # first) / 0.78 (gaps task first, kept), gold groups found 0.86-1.0 -> 0.61 / 0.83. Connections matter more than
    # one request per topic, so off.
    synthesis_one_call: bool = False

    # --- Research ideas (4 Dec 2026): new studies the papers point to + a how-to guide, made on request ---
    ideas_max: int = 5                            # ideas asked for (one LLM call, purpose "ideas")
    ideas_novelty_enabled: bool = True            # search OpenAlex per idea: was this study already done?
    ideas_novelty_results: int = 10               # works compared per idea (local cross-encoder, no LLM)
    # Cross-encoder score (RERANK_MODEL, idea question vs title + abstract). Measured 4 Dec 2026 on topic 9594
    # (3 ideas x 10 works, labelled by eye): bge-small cosine gave EVERY on-topic paper 0.84-0.91, so it can't tell
    # "same topic" from "same study"; the cross-encoder gave the studies that really did idea 1 3.9-6.7, the one
    # idea nobody did at most 1.5, but a false hit 5.6 (strength in women vs a time trial in women). Second run
    # (+ topic 10294, 8 ideas): close work scored 7.0-8.6 (a caffeine race study in male AND female cyclists for a
    # "female cyclists" idea; a meta-analysis in adults >= 50), reviews that only DISCUSS the question 6.2-6.8.
    # So: >= 2 shown as related work, >= 7 flagged "close published work" (a hint to read it first, not a verdict).
    ideas_similar_show: float = 2.0
    ideas_possibly_done: float = 7.0

    # --- Questions over your papers (step 7.6) ---
    index_enabled: bool = True                    # research/analyze also prepare passages for questions
    embedding_model: str = "gemini-embedding-001" # Gemini's embedding API (uses GEMINI_API_KEY)
    # the vector size is fixed by the database column (EMBEDDING_DIMENSIONS in models.py): 768
    # Local models (1 Dec 2026, app/integrations/embeddings/local.py): FastEmbed on this machine's CPU, no quota.
    # gemini = the API (90 texts/minute on the free tier); local = local_embedding_model. Switching re-indexes
    # papers (their index_version names the model) and needs the screening gate thresholds of that model.
    # Default local since 1 Dec 2026 (the user's choice after the benchmark: meaning MRR 0.75 vs Gemini's 0.83, but
    # no quota: preparing a topic for questions no longer waits ~2 min, and nothing stops at the daily limit).
    # Re-indexed then: 136 papers / 4,657 passages; a live question gave the same papers and quotes as Gemini.
    embedding_provider: Literal["gemini", "local"] = "local"
    # the screening gate + semantic ranking (topic vs paper: their own vectors, not the passages): None = the same
    # as embedding_provider. Benchmark 1 Dec 2026 (evals/results/*-embeddings.md): Gemini searches passages better
    # (meaning MRR 0.83 vs bge-small 0.75), but these research-run steps are the quota-bound ones (job 2582 slept
    # 2.5 min of 3.6 on them): local here, Gemini for questions.
    # search-recall eval, back to back (evals/results/20261201-0830*): selected recall 0.205 local vs 0.226 Gemini
    # (Gemini's own runs today: 0.192 and 0.226: within run-to-run noise), 204 s vs 297 s, 15% fewer papers sent to
    # the LLM. Needs `python -m app.cli models fetch` once; a missing model falls back like an API outage.
    screening_embedding_provider: Literal["gemini", "local"] | None = "local"
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    local_embedding_dimensions: int = 384
    local_model_dir: str = "data/models"          # downloaded once: python -m app.cli models fetch
    local_model_threads: int | None = None        # ONNX Runtime threads (None = all cores)
    # Reranking: a cross-encoder re-orders the best rerank_candidates passages of an Ask search before the answer.
    # ON since 4 Dec 2026: the 1 Dec benchmark saw no gain because it only checked the right PAPER; checked by the
    # fact itself (ask eval), the fact reached the LLM in 0.83 -> 0.93 of questions (docs/retrieval_experiments.md)
    rerank_enabled: bool = True
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    rerank_candidates: int = 15       # 30 -> 15 (4 Dec): the facts still all reach the LLM, search ~1.7 s -> ~0.7 s on CPU
    rerank_reorder: bool = True        # False: the reranker only scores (dynamic k), the fused order stays
    # Passages for an answer (4 Dec 2026, measured with the ask eval's fact checks: docs/retrieval_experiments.md).
    # Ask eval, 29 questions with facts: today's fixed 8 -> facts correct 0.79 at 2,500 tokens a question; k=12 0.76
    # at 3,030; dynamic k + neighbours (the defaults below) 0.93 at 2,540.
    per_paper_refill: bool = True      # fill the places the 3-per-paper cap leaves empty (one named paper: 3 -> 8)
    dynamic_k: bool = True             # Ask sends as many passages as the reranker finds relevant (needs RERANK_ENABLED;
                                       # without its scores: the fixed k)
    dynamic_k_min: int = 3             # ... never fewer than this
    dynamic_k_max: int = 12            # ... never more (Short answers; Detailed keeps its 15 if that is more)
    dynamic_k_min_relevance: float = 0.1   # reranker relevance 0..1 a passage needs: 0.1 kept 48 of 50 passages holding
                                           # the fact and dropped half the others; 0.5 lost facts
    neighbor_passages: int = 1         # small-to-big: passages before/after each of the best hits joined to it (0 = off)
    neighbor_top: int = 3              # ... for this many of the best hits
    # Embedding cache (30 Nov 2026): vectors kept in embedding_cache, so the same text (a paper for the screening
    # gate, a question for Ask) is embedded once, not once per run. Chunk indexing doesn't use it (paper_chunks
    # already keeps those vectors). memory_items: an in-process LRU in front of the database (~3 KB each).
    embedding_cache_enabled: bool = True
    embedding_cache_memory_items: int = 5000

    # --- Evaluation (milestone 6) ---
    # The judge must not be the model whose work it judges (analysis runs on gemini), and it must not
    # quietly fall back to it: it gets its own gateway with ONLY this provider, which waits when rate-limited.
    judge_provider: str = "groq"
    judge_max_retries: int = 6

    # --- Other APIs ---
    tavily_api_key: str | None = None

    # --- Worker queues + PDF parsing limits ---
    # Uploads (extract + OCR, slow and CPU-heavy) run on their OWN queue with their own concurrency, so one
    # user's long OCR never holds up other users' research/analyze/draft/prepare jobs (worker.py).
    upload_queue_name: str = "arq:queue:uploads"   # the main queue keeps arq's default name, "arq:queue"
    upload_worker_max_jobs: int = 2                 # upload/OCR jobs at the same time (OCR itself uses several cores)
    # Each PDF parse (PyMuPDF) runs in a child process that is killed after this long / above this memory
    # (Linux rlimit on address space): a malformed PDF or a PDF bomb fails its job instead of hanging the worker.
    pdf_parse_timeout_seconds: float = 120
    pdf_parse_memory_mb: int = 2048

    # --- Fewer LLM calls in search + screening (30 Nov 2026) ---
    # Screening embedding gate: cosine similarity (gemini-embedding-001, 768 dims) of a paper's title + abstract
    # to the brief. Set from the screening eval's 60 labelled papers (30 Nov 2026): no relevant paper scored
    # below 0.644, no "not relevant" one above 0.715. >= include: relevant without an LLM call (needs an abstract
    # and a design code can name); < exclude: not relevant without an LLM call. They belong to THIS embedding
    # model: re-measure (scratch sweep on the screening gold) before changing EMBEDDING_MODEL.
    screen_gate_enabled: bool = True
    # Screen v2 (4 Dec 2026): "score" = the LLM gives each paper 0-10; "criteria" = the brief becomes 2-3 explicit
    # criteria (one extra small call per run) and the LLM answers each per paper; code turns them into 0-10.
    # Measured (screening eval, 60 labelled papers): criteria recall 1.0 in 4 of 4 runs (score 0.871 / 0.968), but
    # precision 0.71-0.78 (score 0.84-0.86): it lets in "same topic, other question" papers at 10/10. End to end
    # (search-recall) it selected 29 gold papers, nDCG 0.55: the bottom of score mode's 29-34 / 0.51-0.67. Off.
    screen_mode: Literal["score", "criteria"] = "score"
    screen_include_at: float = 0.75
    screen_exclude_below: float = 0.62
    # The same three for EMBEDDING_PROVIDER=local (local_embedding_model's own similarity scale), set by the same rule
    # with `python -m app.evals.embedding_eval` (its "gate" table). None = that part of the gate is off.
    # bge-small-en-v1.5 on the 60 labelled papers (1 Dec 2026): relevant >= 0.693, not relevant <= 0.794 -> 0.824 /
    # 0.673 decide 30% of them without an LLM call (Gemini's 0.75 / 0.62: 32%; the same rule reproduces those).
    local_screen_include_at: float | None = 0.824
    local_screen_exclude_below: float | None = 0.673
    local_screen_borderline_sim: float | None = 0.748
    # Borderline screening (30 Nov 2026): an LLM 5/10 with similarity >= this counts as relevant (6/10). Measured on
    # the dev cases (every kept paper LLM-screened twice): triceps gold marked relevant 10 -> 12 of 12, labelled false
    # positives 2/2 -> 3/2 (one animal study at 0.71), creatine unchanged; free (the gate's similarities). None = off.
    screen_borderline_sim: float | None = 0.70

    # --- Screening budget (search quality, 30 Nov 2026) ---
    # Adaptive screening stops at screen_enough_factor x the shortlist relevant papers (was 1x: on a rich topic
    # it stopped after 20 papers, and "marked relevant" recall never passed 0.207), or when a round after the
    # first finds fewer than screen_min_yield of its papers relevant (a thin topic stops where the relevant
    # papers run out). Measured on saved verdicts: creatine 20 -> 50 papers screened, gold marked relevant
    # 7 -> 12 of 29; triceps 40 -> 40 papers (unchanged cost). The embedding gate decides most papers of a rich
    # topic without an LLM call (creatine: 16 of 20 labelled papers scored >= screen_include_at).
    screen_enough_factor: int = 3
    screen_min_yield: float = 0.3

    # --- Semantic prefilter (prefilter.rank_for_screening, 30 Nov 2026) ---
    # Before the prefilter cut, the word score's best semantic_rank_pool candidates are embedded (title + abstract,
    # the screening gate's text: the gate then finds them in the cache) and ranked by word score + semantic_rank_weight
    # x similarity to the brief (both standardised within the run); screening goes in that order. A failure or
    # timeout falls back to the word prefilter. Measured on creatine (the one dev case with every candidate embedded;
    # the Gemini free tier allows 1,000 embedded TEXTS a day, and it ran out): gold in the top 20 7 -> 9, top 60
    # 21 -> 23 of 25 found; 39 of the first 40 screened relevant (words: 36 of 40). Weight 0.5-2 all +2; pool 150
    # = 300 there (gold beyond the word top 150: 4 of 87 on all dev cases). COST: each embedded text counts against
    # that 1,000/day quota (a batch of 90 is 90, not 1): ~150 a new topic, ~0 for a topic seen before (cache).
    semantic_rank_enabled: bool = True
    semantic_rank_weight: float = 1.0
    semantic_rank_pool: int = 150                 # candidates embedded at most (word order below them)
    semantic_rank_timeout_seconds: float = 180    # free tier paces 90 texts a minute: 150 uncached take ~70 s

    # --- Missing abstracts from PubMed (30 Nov 2026) ---
    # After the prefilter, kept papers without an abstract (or one shorter than pubmed_min_abstract_chars) get
    # PubMed's abstract and publication types ("Randomized Controlled Trial" ...): one efetch per 200 PMIDs; papers
    # without a PMID but with a DOI look it up first (one esearch per 20 DOIs, at most pubmed_doi_lookup_max DOIs).
    # Stored on the paper, so later runs reuse it. Never fatal: a failure leaves the papers as they were.
    pubmed_abstracts_enabled: bool = True
    pubmed_min_abstract_chars: int = 200          # shorter "abstracts" (a sentence, a journal blurb) count as missing
    pubmed_doi_lookup: bool = True
    pubmed_doi_lookup_max: int = 60
    pubmed_timeout_seconds: float = 20
    pubmed_miss_ttl_days: float = 30              # "PubMed has no abstract for this PMID / no PMID for this DOI"
    ncbi_api_key: str | None = None               # optional: 10 NCBI requests a second instead of 3
    # Second source for missing abstracts (9 Dec 2026): papers still without one after PubMed, with a DOI, are looked
    # up in Semantic Scholar's batch endpoint (ONE request for all of them; SEMANTIC_SCHOLAR_API_KEY used if set, else
    # keyless: the shared pool sometimes answers 429, which only skips this step). Misses are remembered like PubMed's
    # (pubmed_miss_ttl_days). Why: Docker topic 8 (remittances in Nepal) said "10 of 60 papers had no abstract: 0
    # filled in (0 from PubMed)": economics is not in PubMed and OpenAlex drops Elsevier abstracts; one such paper
    # (World Development 2018) was selected at rank 8 and could not be read. S2 had its abstract (checked by hand).
    # Not an eval-measured technique: it fills an EMPTY field the same way PubMed does, so on (screening and reading
    # get an abstract instead of a title). Only runs when the PubMed filler is on (pubmed_abstracts_enabled).
    semantic_scholar_abstracts: bool = True

    # --- Citation chasing (snowball.py, 30 Nov 2026) ---
    # After the keyword rounds: the best papers found (reviews first) become seeds; the works they cite and the works
    # citing them join the candidates. Measured on the 6 dev search-recall cases (stored queries, prefilter keeps 60):
    # gold found 0.37 -> 0.60, kept by the prefilter 0.32 -> 0.49; +5 OpenAlex requests, ~3-4 s and ~200-250 more
    # candidates a run. The seeds never include an eval's gold-source review (search_only's exclude_seeds).
    # PubMed as a search source (ENABLED_SOURCES += "pubmed", biomedical plans only) was measured too: +1 gold found
    # on creatine/triceps but the prefilter kept 5 fewer (more off-topic candidates) for 2 NCBI requests a query: off.
    snowball_enabled: bool = True
    snowball_seeds: int = 12                      # seed papers (from the prefilter's top 40, title names the core term)
    snowball_seed_reviews: int = 12               # ...reviews picked first: their reference lists are the best source
    snowball_max_references: int = 150            # new referenced works looked up (most seeds citing them first)
    snowball_citing: int = 50                     # works citing the seeds (one request; 0 = backward only)
    # PubMed's similar articles of the seeds with a PMID (one elink + one efetch, 3 Dec 2026): the new papers most
    # seeds list are added, at most this many (0 = off); every seed listing a paper counts as a seed link.
    # OFF: measured on the 6 dev recall cases (same queries): gold found 87 -> 100 of 146 (fasting 6 -> 10), but
    # kept by the prefilter 77 -> 73 (76 when only new papers get votes, 78 with every candidate embedded for the
    # ranking): the new papers miss the query words and the ones that pass push other gold papers out of the 60.
    # Live eval: selected 34 -> 30. It pays only with a deeper screening (top 80: 80 -> 87), i.e. more LLM calls.
    snowball_similar: int = 0
    snowball_similar_per_seed: int = 50           # similar articles read per seed (PubMed's best first)

    # --- Draft writer v2 (docs/draft_writer_v2_plan.md) ---
    # Sections written by ONE writer call, each shown with its own excerpts (checks stay per section). Measured
    # 3 Dec 2026 (docs/draft_eval_baseline.md): a writer call is ~2.4-3.3k input tokens (the excerpts) and only
    # 80-400 output tokens, and 5 of a quick short draft's 7 calls were writers; 2 per call = 3 writer calls
    # instead of 5 (requests per minute are the scarce free-tier limit, not tokens). 1 = one call per section.
    draft_sections_per_call: int = 2
    # A section with fewer kept sentences than its length asks for, or with outline points no sentence covers,
    # gets ONE more writer call after a code-only search for those points over ALL the topic's papers. At most
    # this many such calls per draft (each is one more request on the "draft" route). 0 = off.
    # Off by default (measured 3 Dec, 2 topics, quick short): with 2 refills a draft took 8 calls and 28k tokens
    # and the judge called 83% of claims supported; with 0 it took 5.5 calls, 18k tokens, 96% supported, and
    # outline points covered rose anyway (0.48 -> 0.88) thanks to the gaps/outline fixes. Turn on to experiment.
    draft_max_refills: int = 0
    # The cross-encoder (rerank_model, Ask's reranker) re-orders the best rerank_candidates passages of EVERY draft
    # search (section, point, perspective question, refill), as Ask does; the draft keeps its fixed k (no dynamic
    # k). ~0.7 s per search on CPU, about 25 searches a draft. Needs RERANK_ENABLED (else the fused order stays).
    # 5 Dec 2026: ColBERT (LateOn) tied it at 67 ms but needs per-token vectors stored (app/evals/colbert_eval.py).
    # OFF: measured 5 Dec, draft eval quick/short, 2 topics x 2 runs each, off/on alternated (results
    # 20261205-021105/-021329/-021710/-021954): sentences passing the quote check first time 0.98 -> 0.88 (fewer in
    # all 4 matched drafts), so every reranked draft needed a rewrite call (5.25 -> 6 calls, tokens +20%); judge
    # supported 0.95 -> 0.94, points covered 0.56 -> 0.50, search time +5 s a draft. The reranker pulls in
    # Discussion passages that report OTHER studies' results, which the writer then cites wrongly.
    draft_rerank: bool = False
    # The small steps (perspective plan, outline, polish) use purpose "draft_light", routed to groq above, so they
    # use another free-tier quota than the section writers ("draft" -> gemini, which answered 429 after ~20 draft
    # calls in 35 s in the baseline).

    # --- Full paper drafts (brief.length "full", app/services/draft_longform.py) ---
    # The words a full draft aims for, shared out over its sections (each section asks for at least
    # FULL_MIN_SECTION_WORDS). One writer call per section, so about 9-10 writer calls on the "draft" route.
    draft_full_words: int = 8000
    # A paragraph whose local embedding (bge-small) is at least this close to an EARLIER paragraph of another
    # section is dropped as a repeat (never a section's only paragraph). 1.0 = off.
    draft_full_repeat_similarity: float = 0.93

    # --- Support check (draft writer v2) ---
    # A local NLI model (app/services/support_check.py) reads each cited quote + sentence: does the quote really
    # say this? off = not run; flag = "contradicted" goes to the rewrite, "unclear" is kept with a soft note;
    # strict = "unclear" is a failure too. Downloaded into local_model_dir on first use (~85 MB quantized).
    # Measured 3 Dec 2026 (`python -m app.evals run support-check`, docs/draft_writer_v2_plan.md "5a results"):
    # contradiction is the reliable signal (0 of 18 labelled-supported claims called contradicted; the labelled
    # "opposite" item and 15 of 18 planted flipped-direction claims caught); entailment is NOT: about half of real,
    # code-checked draft sentences come out "unclear" (the small model wants every detail of the sentence in the
    # quote), so "strict" would fail about half the sentences. Model comparison (xsmall fp32, small,
    # base-mnli-fever-anli): xsmall quantized caught the most flipped claims and was fastest; base said
    # "supported" more often but also passed all 8 doubtful labelled items.
    support_check: Literal["off", "flag", "strict"] = "flag"
    support_model: str = "Xenova/nli-deberta-v3-xsmall"
    support_model_file: str = "onnx/model_quantized.onnx"   # same accuracy as onnx/model.onnx, ~2x faster
    support_max_tokens: int = 256                 # premise + sentence; a longer premise is cut at its end
    # 0.5: no false alarm on the labelled-supported claims at any value 0.3-0.9; the labelled "opposite" scores
    # 0.70 (missed at 0.8). On 513 real draft sentences 0.5 calls 7 "contradicted" (5 a real problem on reading
    # them), 0.8 calls 6 (drops one false alarm at 0.75).
    support_contradict_threshold: float = 0.5     # P(contradiction) >= this -> "contradicted"
    support_entail_threshold: float = 0.5         # else P(entailment) >= this -> "supported", else "unclear"


    def rate_table(self) -> dict[str, str]:
        """DEFAULT_RATE_LIMITS with RATE_LIMITS on top ("off" = no limit for that name)."""
        table = {**DEFAULT_RATE_LIMITS, **self.rate_limits}
        if self.ncbi_api_key and "src:ncbi" not in self.rate_limits:
            table["src:ncbi"] = table.pop("src:ncbi_keyed")
        table.pop("src:ncbi_keyed", None)
        return table


# Every rate limit in one place (10 Dec 2026). "N/s|min|h burst B": N calls per unit, B of them allowed at once
# (default 1 = evenly spaced). A provider that counts "per minute" sees at most B + N in any minute, so B + N
# stays under its real limit. Names: llm:<provider> (requests), embed:gemini (TEXTS: a batch of 90 costs 90),
# src:<source> (HTTP requests to that API, matched by host in limits/http.py). A name not here is not limited.
DEFAULT_RATE_LIMITS: dict[str, str] = {
    "llm:groq": "20/min burst 5",            # free tier: 30 requests a minute
    "llm:gemini": "60/min burst 10",         # PAID: caps how fast money can go (the dollar budget caps how much)
    "llm:openrouter": "15/min burst 3",      # free models: 20 requests a minute
    "embed:gemini": "60/min burst 30",       # free tier was 100 texts a minute: at most 90 in any minute
    "src:openalex": "8/s burst 4",           # OpenAlex allows 10 a second
    "src:europepmc": "8/s burst 4",
    "src:unpaywall": "8/s burst 4",          # 100k a day; no published per-second limit
    "src:semantic_scholar": "50/min burst 1",   # keyed: about 1 a second (429s measured above that)
    "src:arxiv": "20/min burst 1",           # arXiv asks for 3 seconds between requests
    "src:core": "25/min burst 5",            # CORE free API: about 5 requests per 10 seconds
    "src:ncbi": "3/s burst 1",               # NCBI (PubMed + PMC together): 3 a second without a key ...
    "src:ncbi_keyed": "9/s burst 1",         # ... 10 with NCBI_API_KEY (used instead when the key is set)
}


@lru_cache
def get_settings() -> Settings:
    """Load settings once and reuse them (cached)."""
    return Settings()
