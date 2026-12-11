"""
Dependency injection: the ONE place where objects are built and wired together
(the "composition root"). Controllers ask for services with FastAPI's Depends();
tests replace any of these functions with fakes via app.dependency_overrides.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from functools import lru_cache

import httpx
import redis.asyncio as aioredis
from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.logging import get_logger
from app.config import get_settings
from app.domain.errors import AuthError
from app.domain.schemas import LlmCallRecord
from app.integrations.email_sender import EmailSender, SmtpEmailSender
from app.integrations.job_events import JobEvents
from app.integrations.llm.gateway import LlmGateway
from app.services.snowball import CitationChaser
from app.services.citation_map import CitationMap
from app.services.idea_backtest import IdeaBacktester
from app.services.idea_service import IdeaService
from app.integrations.llm.providers import build_providers
from app.integrations.sources.arxiv import ArxivClient
from app.integrations.sources.base import SourceClient
from app.integrations.sources.core import CoreClient
from app.integrations.sources.core import auth_headers as core_auth_headers
from app.integrations.sources.europepmc import EuropePmcClient
from app.integrations.sources.ncbi_pmc import NcbiPmcClient
from app.integrations.sources.pubmed import PubMedClient
from app.integrations.sources.openalex import OpenAlexClient
from app.integrations.sources.semantic_scholar import SemanticScholarClient
from app.integrations.sources.unpaywall import UnpaywallClient
from app.integrations.downloader import SafeDownloader
from app.integrations.google_oauth import GoogleOAuthClient
from app.integrations.embeddings.cached import CachedEmbedder, shared_memory
from app.integrations.embeddings.gemini import Embedder, GeminiEmbedder
from app.integrations.embeddings.local import LocalEmbedder, LocalReranker
from app.integrations.llm.health import ProviderHealth
from app.integrations.limits.budget import DailyBudget, DaySpend
from app.integrations.limits.http import source_rate_hook
from app.integrations.limits.rate_limiter import RateLimiter, RedisStore, parse_rates
from app.integrations.extraction.ocr import OcrMyPdf, find_ocr
from app.integrations.locate_cache import LocateCache
from app.integrations.miss_cache import MissCache
from app.integrations.storage.file_storage import FileStorage, LocalFileStorage, S3FileStorage
from app.repositories.llm_call_repository import LlmCallRepository
from app.repositories.models import EMBEDDING_DIMENSIONS
from app.repositories.session import get_engine, get_session_factory, session_scope
from app.repositories.user_repository import UserRepository
from app.services.admin_auth import AdminAuthService, AdminAuthSettings
from app.services.admin_service import AdminService
from app.services.abstract_service import NO_ABSTRACT_KEY, NO_EXTRA_KEY, NO_PMID_KEY, AbstractFiller
from app.services.analysis_service import AnalysisService
from app.services.ask_service import AskPassages, AskService
from app.services.auth_service import AuthService, AuthSettings
from app.services.google_login_service import GoogleLoginService
from app.services.oauth_provider import OAuthSettings, TracerOAuthProvider
from app.services.connection_service import ConnectionService
from app.services.gap_service import GapService
from app.services.synthesis_call import CombinedSynthesis
from app.services.synthesis_service import SynthesisService
from app.services.discovery_service import DiscoveryService
from app.services.draft_pipeline import DraftPipeline
from app.services.draft_service import DraftService
from app.services.support_check import SupportChecker
from app.services.extraction_service import ExtractionService
from app.services.fulltext_fetcher import FullTextFetcher
from app.services.fulltext_finder import FullTextFinder
from app.services.fulltext_refresh import DbStore, FullTextRefresher
from app.services.fulltext_service import FullTextService
from app.services.health_service import HealthService
from app.services.job_service import JobService
from app.services.index_service import IndexService
from app.services.pdf_view_service import PdfViewService
from app.services.planning_service import PlanningService
from app.services.prefilter import semantic_rank_options
from app.services.research_service import ResearchService
from app.services.retrieval_service import RetrievalService
from app.services.screening_service import ScreeningService
from app.services.reading_service import PaperReader, ReadingService
from app.services.summary_service import SummaryService
from app.services.upload_processor import UploadProcessor
from app.services.upload_service import UploadService

log = get_logger(__name__)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """One database session per HTTP request; committed at the end, rolled back on error."""
    async with session_scope() as session:
        yield session


@lru_cache
def get_redis() -> aioredis.Redis:
    """One shared async Redis client (it keeps its own connection pool)."""
    return aioredis.Redis.from_url(get_settings().redis_url, socket_timeout=3)


@lru_cache
def get_events_redis() -> aioredis.Redis:
    """Redis for job-change signals (SSE step 6). Its own client: a follower WAITS on its subscription for up
    to 15 s, which the 3 s socket_timeout above would cut off. health_check_interval notices a dead link."""
    return aioredis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=3, health_check_interval=30)


@lru_cache
def get_rate_limiter() -> RateLimiter:
    """Every rate limit of the app (limits/rate_limiter.py): one token bucket per name, in Redis so the API and both
    workers share one count; this process's memory while Redis is down. The table: config.DEFAULT_RATE_LIMITS."""
    return RateLimiter(parse_rates(get_settings().rate_table()), RedisStore(get_redis()))


async def spend_today(since) -> DaySpend:
    async with session_scope() as session:
        return DaySpend.from_rows(await LlmCallRepository(session).spend_since(since))


@lru_cache
def get_daily_budget() -> DailyBudget:
    """The daily budgets (limits/budget.py), checked before every LLM call: tokens (global, per user) and dollars
    per provider (paid keys)."""
    s = get_settings()
    return DailyBudget(spend_today, global_tokens=s.global_daily_token_budget, user_tokens=s.daily_token_budget,
                       provider_usd=s.llm_daily_usd_budgets, cache_s=s.budget_cache_seconds)


async def save_llm_call(record: LlmCallRecord) -> None:
    """Usage sink: every LLM attempt goes into llm_calls, in its own short transaction."""
    async with session_scope() as session:
        await LlmCallRepository(session).add(record)


async def get_current_user_id() -> int:
    """
    The default local user: who the CLI and the evals act as. The web API uses require_user_id (7.3).
    """
    async with session_scope() as session:
        user = await UserRepository(session).get_or_create(get_settings().default_user_email,
                                                           display_name="Local user")
        return user.id


@lru_cache
def get_judge_gateway() -> LlmGateway:
    """A SEPARATE gateway for the eval judge (milestone 6): only the judge provider, no fallback, so the
    judge can never quietly become the model whose work it is judging. Rate-limited -> it waits."""
    settings = get_settings()
    providers = [p for p in build_providers(settings) if p.name == settings.judge_provider]
    if not providers:
        raise RuntimeError(f"judge provider '{settings.judge_provider}' is not configured (missing API key?)")
    # the judge waits for its one provider (no max wait), but a daily limit or a dead key still fails it at once
    return LlmGateway(providers, usage_sink=save_llm_call, max_retries=settings.judge_max_retries,
                      backoff_base_s=settings.llm_backoff_base_seconds, backoff_max_s=settings.llm_backoff_max_seconds,
                      limiter=get_rate_limiter(), budget=get_daily_budget(),
                      **breaker_settings(settings, max_wait=False))


@lru_cache
def get_provider_health() -> ProviderHealth | None:
    """The circuit breaker's memory of blocked LLM providers, shared through Redis (None = breaker off)."""
    return ProviderHealth(get_redis()) if get_settings().llm_circuit_breaker else None


def breaker_settings(settings, max_wait: bool = True) -> dict:
    return dict(health=get_provider_health(),
                max_wait_s=settings.llm_max_wait_seconds if max_wait else None,
                day_block_s=settings.llm_day_block_seconds, dead_block_s=settings.llm_dead_block_seconds,
                busy_block_s=settings.llm_busy_block_seconds)


@lru_cache
def get_llm_gateway() -> LlmGateway:
    settings = get_settings()
    providers = build_providers(settings)
    log.info("LLM providers (in fallback order): %s", [p.name for p in providers])
    return LlmGateway(
        providers, usage_sink=save_llm_call, max_retries=settings.llm_max_retries,
        backoff_base_s=settings.llm_backoff_base_seconds, backoff_max_s=settings.llm_backoff_max_seconds,
        routes=settings.llm_routes, switch_after_s=settings.llm_switch_after_seconds,
        wait_for=settings.llm_wait_for,
        trace_purposes=set(settings.llm_trace_purposes), trace_max_chars=settings.llm_trace_max_chars,
        limiter=get_rate_limiter(), budget=get_daily_budget(),
        **breaker_settings(settings),
    )


def get_health_service() -> HealthService:
    return HealthService(get_session_factory(), get_redis(), get_llm_gateway())


# ---------- Milestone 2: academic sources + discovery ----------

@lru_cache
def get_http_client() -> httpx.AsyncClient:
    """ONE shared HTTP connection pool for all academic sources (closed in close_resources). Its request hook waits
    for each source's rate limit (limits/http.py): every source client is limited here, none limits itself."""
    return httpx.AsyncClient(follow_redirects=True, limits=httpx.Limits(max_connections=20),
                             event_hooks={"request": [source_rate_hook(get_rate_limiter())]})


KNOWN_SOURCES = ("openalex", "europepmc", "arxiv", "semantic_scholar", "pubmed")


@lru_cache
def get_source_clients() -> dict[str, SourceClient]:
    """
    The academic sources switched on in ENABLED_SOURCES (.env).
    Semantic Scholar also needs its key (it 429s without one).
    A source left out here is invisible to the discovery service: choose_sources skips it.
    """
    settings = get_settings()
    enabled = {name.strip().lower() for name in settings.enabled_sources}
    unknown = enabled - set(KNOWN_SOURCES)
    if unknown:
        log.warning("ENABLED_SOURCES has unknown names %s; known: %s", sorted(unknown), KNOWN_SOURCES)

    http = get_http_client()
    timeout = settings.source_timeout_seconds
    clients: dict[str, SourceClient] = {}
    if "openalex" in enabled:
        clients["openalex"] = OpenAlexClient(http, api_key=settings.openalex_api_key, timeout=timeout)
    if "europepmc" in enabled:
        clients["europepmc"] = EuropePmcClient(http, timeout=timeout)
    if "pubmed" in enabled:                  # off by default: measured, it did not help (config.py, snowball)
        clients["pubmed"] = PubMedClient(http, timeout=timeout, api_key=settings.ncbi_api_key)
    if "arxiv" in enabled:
        clients["arxiv"] = ArxivClient(http, timeout=timeout)
    if "semantic_scholar" in enabled:
        if settings.semantic_scholar_api_key:
            clients["semantic_scholar"] = SemanticScholarClient(
                http, api_key=settings.semantic_scholar_api_key, timeout=timeout)
        else:
            log.info("semantic_scholar is enabled but SEMANTIC_SCHOLAR_API_KEY is not set: skipped")
    log.info("academic sources enabled: %s", list(clients))
    return clients


def get_abstract_filler(store: bool = True) -> AbstractFiller | None:
    """Missing abstracts from PubMed after the prefilter (None when PUBMED_ABSTRACTS_ENABLED=false).
    store=False (evals): nothing read from or saved in the papers table, as for a brand-new topic."""
    s = get_settings()
    if not s.pubmed_abstracts_enabled:
        return None
    pubmed = PubMedClient(get_http_client(), timeout=s.pubmed_timeout_seconds, api_key=s.ncbi_api_key)
    ttl = int(s.pubmed_miss_ttl_days * 24 * 3600)
    extra = None
    if s.semantic_scholar_abstracts:
        # the search client when there is one (its lock spaces ALL Semantic Scholar requests), else a keyless one
        extra = get_source_clients().get("semantic_scholar") or SemanticScholarClient(
            get_http_client(), api_key=s.semantic_scholar_api_key, timeout=s.pubmed_timeout_seconds)
    return AbstractFiller(pubmed, session_scope if store else None,
                          no_abstract=MissCache(get_redis(), ttl_seconds=ttl, key=NO_ABSTRACT_KEY),
                          no_pmid=MissCache(get_redis(), ttl_seconds=ttl, key=NO_PMID_KEY),
                          min_chars=s.pubmed_min_abstract_chars, doi_lookup=s.pubmed_doi_lookup,
                          doi_lookup_max=s.pubmed_doi_lookup_max, extra=extra,
                          no_extra=MissCache(get_redis(), ttl_seconds=ttl,
                                             key=NO_EXTRA_KEY.format(source="semantic_scholar")) if extra else None)


def get_planning_service() -> PlanningService:
    return PlanningService(get_llm_gateway())


def get_discovery_service() -> DiscoveryService:
    settings = get_settings()
    return DiscoveryService(get_source_clients(), get_planning_service(), session_scope,
                            results_per_query=settings.results_per_query,
                            search_timeout_s=settings.search_timeout_seconds,
                            total_budget_s=settings.search_total_budget_seconds,
                            chaser=get_citation_chaser())


def get_citation_chaser() -> CitationChaser | None:
    """Citation chasing over OpenAlex (None when SNOWBALL_ENABLED=false or OpenAlex is not enabled)."""
    s = get_settings()
    openalex = get_source_clients().get("openalex")
    if not s.snowball_enabled or openalex is None:
        return None
    pubmed = (PubMedClient(get_http_client(), timeout=s.pubmed_timeout_seconds, api_key=s.ncbi_api_key)
              if s.snowball_similar > 0 else None)
    return CitationChaser(openalex, seeds=s.snowball_seeds, seed_reviews=s.snowball_seed_reviews,
                          max_references=s.snowball_max_references, citing=s.snowball_citing,
                          pubmed=pubmed, similar=s.snowball_similar,
                          similar_per_seed=s.snowball_similar_per_seed)


def get_citation_map() -> CitationMap:
    """Who cites whom among a topic's papers (the paper map): OpenAlex reference lists, cached in Redis."""
    return CitationMap(get_source_clients().get("openalex"), get_redis())


# ---------- Milestone 3: screening, summaries, research pipeline ----------

def get_screening_service() -> ScreeningService:
    """With the embedding gate (and an embedding model), clear-cut papers are decided without an LLM call. The
    thresholds belong to the embedding model (similarities are on each model's own scale): gate_thresholds()."""
    s = get_settings()
    if not (s.screen_gate_enabled and embeddings_available(s, screening_provider(s))):
        return ScreeningService(get_llm_gateway(), mode=s.screen_mode)
    include_at, exclude_below, borderline = gate_thresholds(s)
    return ScreeningService(get_llm_gateway(), embedder=get_embedder(screening_provider(s)), include_at=include_at,
                            exclude_below=exclude_below, borderline_sim=borderline, mode=s.screen_mode)


def embeddings_available(s, provider: str | None = None) -> bool:
    """A local model needs nothing else; Gemini needs its key."""
    return (provider or s.embedding_provider) == "local" or bool(s.gemini_api_key)


def gate_thresholds(s) -> tuple[float | None, float | None, float | None]:
    """(include_at, exclude_below, borderline_sim) for the model the screening gate uses."""
    if screening_provider(s) == "local":
        return s.local_screen_include_at, s.local_screen_exclude_below, s.local_screen_borderline_sim
    return s.screen_include_at, s.screen_exclude_below, s.screen_borderline_sim


def get_summary_service() -> SummaryService:
    return SummaryService(get_llm_gateway(), max_parallel=get_settings().summary_max_parallel)


def get_research_service() -> ResearchService:
    settings = get_settings()
    return ResearchService(get_discovery_service(), get_screening_service(),
                           PaperReader(get_reading_service(), session_scope),
                           session_scope, prefilter_keep=settings.prefilter_keep,
                           screen_first=settings.screen_first, screen_step=settings.screen_step,
                           select_max=settings.select_max, select_min=settings.select_min,
                           fulltext_shortlist=settings.fulltext_shortlist,
                           fulltext_pool_extra=settings.fulltext_pool_extra,
                           fulltext_swap_margin=settings.fulltext_swap_margin,
                           fulltext_keep_top_share=settings.fulltext_keep_top_share,
                           fulltext=get_fulltext_service() if settings.fulltext_enabled else None,
                           synthesis=get_synthesis_service() if settings.analysis_enabled else None,
                           indexer=get_index_service() if settings.index_enabled else None,
                           screen_enough_factor=settings.screen_enough_factor,
                           screen_min_yield=settings.screen_min_yield, abstracts=get_abstract_filler(),
                           semantic_rank=semantic_rank_options(settings),
                           flow_pipeline=settings.flow_pipeline, flow_fetch_parallel=settings.download_max_parallel,
                           flow_read_parallel=settings.summary_max_parallel)



def get_api_embedder(provider: str | None = None) -> Embedder:
    """The embedding model itself, no cache: the local one (loaded once per process) or Gemini's API (every call
    is an API call). provider: "local" | "gemini"; None = EMBEDDING_PROVIDER (passages and questions)."""
    s = get_settings()
    if (provider or s.embedding_provider) == "local":
        return get_local_embedder()
    if not s.gemini_api_key:
        raise RuntimeError("questions over papers need GEMINI_API_KEY (Gemini embeddings)")
    return GeminiEmbedder(get_http_client(), s.gemini_api_key, model=s.embedding_model,
                          dimensions=EMBEDDING_DIMENSIONS, usage_sink=save_llm_call, limiter=get_rate_limiter(),
                          budget=get_daily_budget(), price_per_m=s.gemini_embed_price_per_m)


def get_embedder(provider: str | None = None) -> Embedder:
    """Ask/retrieval (and, with a provider, the screening gate): behind the persistent embedding cache (unless
    EMBEDDING_CACHE_ENABLED=false). The cache keys name the model, so two models never mix."""
    s = get_settings()
    if not s.embedding_cache_enabled:
        return get_api_embedder(provider)
    return CachedEmbedder(get_api_embedder(provider), session_scope,
                          memory=shared_memory(s.embedding_cache_memory_items))


def screening_provider(s) -> str:
    """Which model compares papers with the topic (screening gate + semantic ranking): SCREENING_EMBEDDING_PROVIDER,
    else the same as EMBEDDING_PROVIDER. Separate on purpose: these are their own vectors (topic vs paper), not the
    passages questions search, so the heavy, quota-bound research run can use the local model while questions
    keep Gemini (embedding benchmark, 1 Dec 2026)."""
    return s.screening_embedding_provider or s.embedding_provider


def get_index_service() -> IndexService:
    # no cache: the passages' vectors are stored in paper_chunks, and a paper is embedded once per index version
    return IndexService(session_scope, get_api_embedder())


@lru_cache
def get_local_embedder() -> LocalEmbedder:
    """ONE per process: the model (~130 MB) loads on first use and stays (app/integrations/embeddings/local.py)."""
    s = get_settings()
    return LocalEmbedder(s.local_embedding_model, s.local_embedding_dimensions, cache_dir=s.local_model_dir,
                         threads=s.local_model_threads)


@lru_cache
def get_reranker() -> LocalReranker | None:
    """The cross-encoder that re-orders a search's best passages (RERANK_ENABLED), one per process; None = off."""
    s = get_settings()
    if not s.rerank_enabled:
        return None
    return LocalReranker(s.rerank_model, cache_dir=s.local_model_dir, threads=s.local_model_threads)


def get_retrieval_service() -> RetrievalService:
    s = get_settings()
    return RetrievalService(session_scope, get_embedder(), index_version=get_index_service().version,
                            reranker=get_reranker(), rerank_candidates=s.rerank_candidates,
                            rerank_reorder=s.rerank_reorder, refill=s.per_paper_refill,
                            dynamic_k=(s.dynamic_k_min, s.dynamic_k_max, s.dynamic_k_min_relevance) if s.dynamic_k else None)


def get_ask_service() -> AskService:
    s = get_settings()
    return AskService(session_scope, get_retrieval_service(), get_llm_gateway(),
                      passages=AskPassages(dynamic=s.dynamic_k,
                                           neighbor_top=s.neighbor_top, neighbor_window=s.neighbor_passages))


def get_synthesis_service() -> SynthesisService:
    combined = CombinedSynthesis(get_llm_gateway()) if get_settings().synthesis_one_call else None
    return SynthesisService(get_analysis_service(), get_connection_service(), get_gap_service(), session_scope,
                            combined=combined)


# ---------- Milestone 4: full text ----------

def get_fulltext_finder() -> FullTextFinder:
    """NCBI PubMed Central (unless NCBI_PMC_FULLTEXT=false) + Unpaywall (only if UNPAYWALL_EMAIL is set)
    + Europe PMC (only if EUROPEPMC_FULLTEXT=true) + OpenAlex open-access locations (unless OPENALEX_FULLTEXT=false)
    + CORE (only if CORE_API_KEY is set)."""
    settings = get_settings()
    http = get_http_client()
    timeout = settings.fulltext_lookup_timeout_seconds
    unpaywall = UnpaywallClient(http, settings.unpaywall_email, timeout=timeout) if settings.unpaywall_email else None
    europepmc = EuropePmcClient(http, timeout=timeout) if settings.europepmc_fulltext else None
    ncbi = NcbiPmcClient(http, timeout=timeout) if settings.ncbi_pmc_fulltext else None
    openalex = (OpenAlexClient(http, api_key=settings.openalex_api_key, timeout=timeout)
                if settings.openalex_fulltext else None)
    core = CoreClient(http, settings.core_api_key, timeout=timeout) if settings.core_api_key else None
    return FullTextFinder(europepmc, unpaywall, lookup_timeout_s=timeout, pmc_xml=settings.europepmc_fulltext,
                          ncbi=ncbi, openalex=openalex, core=core)


def get_file_storage() -> FileStorage:
    """Where original PDFs/XML live: a local folder, or an S3-compatible bucket (STORAGE_BACKEND=s3).
    Services only see the 4 FileStorage methods, so nothing else changes when this switches."""
    settings = get_settings()
    if settings.storage_backend == "s3":
        return S3FileStorage(get_s3_client(), settings.s3_bucket)
    return LocalFileStorage(settings.files_dir)


def get_local_file_storage() -> LocalFileStorage:
    """The local folder even when STORAGE_BACKEND=s3: the source of `cli storage copy`."""
    return LocalFileStorage(get_settings().files_dir)


@lru_cache
def get_s3_client():
    """One boto3 S3 client per process (building one is slow; a client is safe to share between threads)."""
    import boto3                                  # imported here: only needed when STORAGE_BACKEND=s3
    from botocore.config import Config

    settings = get_settings()
    missing = [name for name in ("s3_bucket", "s3_access_key_id", "s3_secret_access_key")
               if not getattr(settings, name)]
    if missing:
        raise RuntimeError(f"STORAGE_BACKEND=s3 needs {', '.join(n.upper() for n in missing)} in .env")
    config = Config(
        # boto3 >= 1.36 adds new checksum headers to every upload; Backblaze B2 (and some other S3-compatible
        # services) reject them, so they are only sent when an operation requires them
        request_checksum_calculation="when_required", response_checksum_validation="when_required",
        retries={"mode": "standard", "max_attempts": 3},   # retry throttling / 5xx a few times, then give up
        connect_timeout=10, read_timeout=60,
        max_pool_connections=20,                  # several downloads/jobs may use the bucket at once
    )
    return boto3.session.Session().client(
        "s3", endpoint_url=settings.s3_endpoint_url, region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id, aws_secret_access_key=settings.s3_secret_access_key,
        config=config)


def get_fulltext_fetcher() -> FullTextFetcher:
    settings = get_settings()
    downloader = SafeDownloader(get_http_client(), max_bytes=settings.download_max_mb * 1024 * 1024,
                                timeout_s=settings.download_timeout_seconds,
                                read_timeout_s=settings.download_read_timeout_seconds,
                                host_headers=core_auth_headers(settings.core_api_key) if settings.core_api_key
                                else None)                         # CORE's key goes to api.core.ac.uk only
    misses = MissCache(get_redis(), ttl_seconds=int(settings.fulltext_miss_ttl_hours * 3600))
    return FullTextFetcher(get_fulltext_finder(), downloader, get_file_storage(), session_scope,
                           max_parallel=settings.download_max_parallel, misses=misses)


def get_ocr() -> OcrMyPdf | None:
    """OCRmyPDF for scanned or garbled PDFs; None if disabled or not installed."""
    s = get_settings()
    return find_ocr(timeout_s=s.ocr_timeout_seconds, language=s.ocr_language) if s.ocr_enabled else None


def get_extraction_service() -> ExtractionService:
    s = get_settings()
    return ExtractionService(get_file_storage(), session_scope, max_pages=s.extract_max_pages, ocr=get_ocr(),
                             parse_timeout_s=s.pdf_parse_timeout_seconds, parse_memory_mb=s.pdf_parse_memory_mb)


def get_upload_service() -> UploadService:
    s = get_settings()
    return UploadService(get_file_storage(), session_scope, get_job_service(),
                         max_bytes=s.upload_max_mb * 1024 * 1024, max_per_user=s.upload_max_per_user)


def get_pdf_view_service() -> PdfViewService:
    """The citation viewer: serve a stored PDF, find a quote on its pages (cached in Redis)."""
    s = get_settings()
    return PdfViewService(session_scope, get_file_storage(), LocateCache(get_redis()),
                          memory_mb=min(s.pdf_parse_memory_mb, 1024), direct_link_seconds=s.pdf_direct_link_seconds)


def get_upload_processor() -> UploadProcessor:
    """The worker side of uploads: extract, metadata, private paper, index."""
    s = get_settings()
    indexer = get_index_service() if s.index_enabled else None
    extractor = get_extraction_service()
    return UploadProcessor(extractor, get_llm_gateway(), indexer, session_scope, ocr=extractor.ocr,
                           research=get_research_service())


def get_analysis_service() -> AnalysisService:
    s = get_settings()
    return AnalysisService(get_llm_gateway(), max_parallel=s.summary_max_parallel,
                           abstract_fallback=s.read_abstract_fallback)


def get_reading_service() -> ReadingService:
    s = get_settings()
    return ReadingService(get_llm_gateway(), max_parallel=s.summary_max_parallel, abstract_batch=s.read_abstract_batch,
                          batch_max_chars=s.read_abstract_batch_max_chars, abstract_fallback=s.read_abstract_fallback)



def get_connection_service() -> ConnectionService:
    return ConnectionService(get_llm_gateway())


@lru_cache
def get_idea_cross_encoder() -> LocalReranker:
    """The cross-encoder for research ideas when Ask's reranker is off: ONE per process (loaded on first use)."""
    s = get_settings()
    return LocalReranker(s.rerank_model, cache_dir=s.local_model_dir, threads=s.local_model_threads)


def get_idea_service() -> IdeaService:
    """Research ideas: one LLM call, then code checks; duplicates via the local embedder, similar published work
    via OpenAlex + the local cross-encoder (the Ask reranker's model, loaded even when RERANK_ENABLED=false)."""
    s = get_settings()
    search = get_source_clients().get("openalex") if s.ideas_novelty_enabled else None
    if search is None and s.ideas_novelty_enabled:      # OpenAlex not among the search sources: own client
        search = OpenAlexClient(get_http_client(), api_key=s.openalex_api_key, timeout=s.source_timeout_seconds)
    reranker = get_reranker() or get_idea_cross_encoder()
    return IdeaService(get_llm_gateway(), session_scope, get_research_service().load, get_local_embedder(), search,
                       reranker=reranker, max_ideas=s.ideas_max, novelty_results=s.ideas_novelty_results,
                       similar_show=s.ideas_similar_show, possibly_done=s.ideas_possibly_done)


def get_idea_backtester() -> IdeaBacktester:
    """The ideas backtest eval: the IdeaService's prompt + checks, OpenAlex with date filters (its own client, so it
    works even when OpenAlex is not a search source), the local cross-encoder."""
    s = get_settings()
    search = get_source_clients().get("openalex") or OpenAlexClient(get_http_client(), api_key=s.openalex_api_key,
                                                                     timeout=s.source_timeout_seconds)
    return IdeaBacktester(get_idea_service(), search, get_reranker() or get_idea_cross_encoder(),
                          local_line=s.ideas_possibly_done)


def get_gap_service() -> GapService:
    return GapService(get_llm_gateway())


def get_fulltext_service() -> FullTextService:
    return FullTextService(get_fulltext_fetcher(), get_extraction_service(), session_scope)


def get_fulltext_refresher() -> FullTextRefresher:
    """`cli fulltext refresh`: full text for existing topics' abstract-only papers, and their results updated."""
    research = get_research_service()
    return FullTextRefresher(get_fulltext_fetcher(), get_extraction_service(), research.reader,
                             DbStore(session_scope), load=research.load, synthesis=research.synthesis,
                             indexer=research.indexer)


# ---------- login (step 7.3) ----------

@lru_cache
def get_email_sender() -> EmailSender | None:
    """SMTP for login codes and reset links (9 Dec 2026); None without SMTP_HOST (those features are then off)."""
    s = get_settings()
    if not s.smtp_host:
        return None
    return SmtpEmailSender(s.smtp_host, s.smtp_port, s.smtp_username, s.smtp_password,
                           sender=s.smtp_from or s.smtp_username or "tracer@localhost")


def get_auth_service() -> AuthService:
    s = get_settings()
    return AuthService(session_scope, get_redis(), AuthSettings(
        session_days=s.session_days, max_failures_per_email=s.login_max_failures_per_email,
        max_failures_per_ip=s.login_max_failures_per_ip, failure_window_minutes=s.login_failure_window_minutes,
        max_failures_per_email_all_ips=s.login_max_failures_per_email_all_ips,
        registration_open=s.registration_open, session_max_days=s.session_max_days,
        lock_base_seconds=s.login_lock_base_seconds, lock_max_minutes=s.login_lock_max_minutes,
        register_max_per_ip=s.register_max_per_ip_per_hour,
        login_code=s.login_code, signup_code=s.signup_code, code_minutes=s.code_minutes,
        code_max_tries=s.code_max_tries, code_resend_seconds=s.code_resend_seconds, code_max_sends=s.code_max_sends,
        reset_link_minutes=s.reset_link_minutes, reset_max_per_ip=s.reset_max_per_ip_per_hour,
        reset_max_per_email=s.reset_max_per_email_per_hour, web_base_url=s.web_base_url),
        email=get_email_sender(), limiter=get_rate_limiter())


def get_google_login_service() -> GoogleLoginService:
    """Log in with Google (9 Dec 2026). Without GOOGLE_CLIENT_ID + _SECRET it's off (the page hides the button).
    The redirect URI is on the WEB origin, so Google's answer passes the Vite/nginx proxy and the cookie lands there."""
    s = get_settings()
    google = (GoogleOAuthClient(s.google_client_id, s.google_client_secret, get_http_client())
              if s.google_client_id and s.google_client_secret else None)
    return GoogleLoginService(google, get_auth_service(), get_redis(),
                              redirect_uri=s.web_base_url.rstrip("/") + "/api/auth/google/callback")


def get_oauth_provider() -> TracerOAuthProvider:
    """OAuth for MCP clients (3 Dec 2026): what the MCP SDK's /authorize, /token... call, and the consent page."""
    s = get_settings()
    base = s.public_base_url.rstrip("/")
    return TracerOAuthProvider(session_scope, get_redis(), OAuthSettings(
        issuer=base, consent_url=base + "/oauth/consent", access_minutes=s.oauth_access_token_minutes,
        refresh_days=s.oauth_refresh_token_days))


async def require_user_id(request: Request, auth: AuthService = Depends(get_auth_service)) -> int:
    """WHO is calling the web API: the user of the session cookie, or 401. (The CLI and the worker don't use
    this: the CLI acts as the default local user, the worker as the job's owner.)"""
    user_id = await auth.user_id_for(request.cookies.get(get_settings().session_cookie_name))
    if user_id is None:
        raise AuthError("not logged in")
    await auth.get_user(user_id)         # still exists and active? (a locked or deleted user's sessions stop)
    return user_id



# ---------- the admin panel (11 Dec 2026): separate admin accounts, own login ----------

def get_admin_auth_service() -> AdminAuthService:
    s = get_settings()
    return AdminAuthService(session_scope, get_redis(), AdminAuthSettings(
        idle_minutes=s.admin_idle_minutes, session_hours=s.admin_session_hours,
        login_per_ip_per_hour=s.admin_login_per_ip_per_hour,
        login_per_email_per_hour=s.admin_login_per_email_per_hour), limiter=get_rate_limiter())


def get_admin_service() -> AdminService:
    return AdminService(session_scope, auth=get_auth_service(), jobs=get_job_service(),
                        health=get_health_service(), gateway=get_llm_gateway(), budget=get_daily_budget(),
                        oauth=get_oauth_provider(), registration_open=get_settings().registration_open)


async def require_admin_id(request: Request, auth: AdminAuthService = Depends(get_admin_auth_service)) -> int:
    """WHO is calling an admin endpoint: the admin ACCOUNT of the admin cookie, or 401. A research user's session
    is never enough (it is a different cookie and a different table). Every /api/admin route but login uses this."""
    admin_id = await auth.admin_id_for(request.cookies.get(get_settings().admin_cookie_name))
    if admin_id is None:
        raise AuthError("admin login required")
    await auth.me(admin_id)              # still exists and active? (a disabled admin's sessions stop at once)
    return admin_id


# ---------- background jobs (step 7.1) ----------

_arq_pool: ArqRedis | None = None      # created on first use (it needs the running event loop)


async def get_arq_pool() -> ArqRedis:
    global _arq_pool
    if _arq_pool is None:
        _arq_pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    return _arq_pool


async def enqueue_job(job_id: int, defer_s: float = 0, queue: str = "main") -> None:
    """Put a job id on a worker queue (defer_s: run it no earlier than that many seconds from now).
    queue: "main" (arq's default queue) or "uploads" (UPLOAD_QUEUE_NAME): JobService picks it by job kind.
    The arq id 'job-<id>' stops the same job being queued twice."""
    queue_name = get_settings().upload_queue_name if queue == "uploads" else None   # None = arq's default
    await (await get_arq_pool()).enqueue_job("run_job", job_id, _job_id=f"job-{job_id}", _queue_name=queue_name,
                                             _defer_by=timedelta(seconds=defer_s) if defer_s > 0 else None)


def get_job_service() -> JobService:
    return JobService(session_scope, enqueue_job, daily_token_budget=get_settings().daily_token_budget,
                      events=JobEvents(get_events_redis()),     # the worker publishes, the API listens
                      job_timeout_s=get_settings().job_timeout_minutes * 60,
                      global_daily_token_budget=get_settings().global_daily_token_budget,
                      max_active_uploads=get_settings().max_active_uploads_per_user)


# ---------- draft writer ----------

@lru_cache
def get_support_checker() -> SupportChecker | None:
    """The local NLI support check for drafts (support_check.py), created ONCE per process: the model (~85 MB)
    loads on its first use and stays in memory. None when SUPPORT_CHECK=off (the pipeline then skips it)."""
    return None if get_settings().support_check == "off" else SupportChecker()


def get_draft_pipeline() -> DraftPipeline:
    """The draft writer's AI stages (run inside a 'draft' job by the worker)."""
    return DraftPipeline(session_scope, get_ask_service(), get_research_service(), get_llm_gateway(),
                         support=get_support_checker())


def get_draft_service() -> DraftService:
    return DraftService(session_scope, get_job_service(), get_research_service(), get_ask_service(),
                        get_draft_pipeline())


async def close_resources() -> None:
    """
    Close shared connections cleanly (called when the web server stops or the CLI ends).
    Async connections belong to one event loop, so they must be closed before that loop ends.
    """
    global _arq_pool
    await get_engine().dispose()                 # close all pooled database connections
    if _arq_pool is not None:                    # the job queue's Redis connection (7.1)
        await _arq_pool.aclose()
        _arq_pool = None
    if get_redis.cache_info().currsize:          # only if a Redis client was ever created
        await get_redis().aclose()
        get_redis.cache_clear()
    if get_events_redis.cache_info().currsize:   # job-change signals (SSE step 6)
        await get_events_redis().aclose()
        get_events_redis.cache_clear()
    if get_llm_gateway.cache_info().currsize:    # only if the gateway was ever created
        await get_llm_gateway().aclose()         # close the LLM providers' HTTP connections
        get_llm_gateway.cache_clear()
    if get_judge_gateway.cache_info().currsize:  # the eval judge's own gateway (milestone 6)
        await get_judge_gateway().aclose()
        get_judge_gateway.cache_clear()
    if get_http_client.cache_info().currsize:    # only if the HTTP client was ever created
        await get_http_client().aclose()          # close the academic APIs' connections
        get_http_client.cache_clear()
        get_source_clients.cache_clear()          # the clients held the closed HTTP client
