"""
Command line (presentation layer, like the HTTP controllers).

    python -m app.cli health [--deep]
    python -m app.cli ask "What is a token?"            # one real LLM call through the gateway
    python -m app.cli usage                              # recent LLM calls + total cost
    python -m app.cli search "biomechanics of triceps"   # discover papers for a topic
    python -m app.cli research "biomechanics of triceps" # full pipeline -> reports/<id>-<topic>.md
    python -m app.cli report 12                          # rebuild topic 12's report (no LLM calls)
    python -m app.cli summarize 12                       # summaries again from the stored text (after reextract)
    python -m app.cli fetch 12 [--retry]                 # download + extract free full texts of topic 12's papers
    python -m app.cli fulltext refresh --all [--dry-run] # existing topics: full text for abstract-only papers, re-read
                                                         # only those, update their topics (or --topic 12)
    python -m app.cli analyze 12 [--refresh]             # claims, quality, connections, gaps (stored)
    python -m app.cli analyze 12 --synthesis-only        # connections + gaps again, from the stored analyses
    python -m app.cli paper 12 3                         # detailed page for the paper ranked 3 in topic 12
    python -m app.cli index 12 [--refresh]               # prepare topic 12's papers for questions
    python -m app.cli models fetch                       # download the local embedding, reranking + support models once
    python -m app.cli reindex                            # after switching embedding model: embed every paper again
    python -m app.cli jobs submit research "topic"       # queue a background job (workers: arq app.worker.WorkerSettings + arq app.worker.UploadWorkerSettings)
    python -m app.cli jobs status 42 | jobs list | jobs retry 42
    python -m app.cli jobs timeline 42 [--min-ms 300] [--depth 4]   # where job 42 spent its time
    python -m app.cli users set-password local@localhost  # let the CLI's user log in to the web app
    python -m app.cli users add you@example.com --name You
    python -m app.cli oauth list | oauth revoke <client id> | oauth cleanup   # apps connected through OAuth
    python -m app.cli storage check                      # save, read back and delete a test file in the storage
    python -m app.cli storage copy [--dry-run]           # copy data/files into the S3 bucket (before STORAGE_BACKEND=s3)
    python -m app.cli storage cors [--set [--origin URL]]  # bucket CORS rule for direct PDF links

The app is async, so main() starts ONE event loop with asyncio.run() and everything
inside run() can await.
"""

import argparse
import asyncio
import getpass
import json
import sys
import uuid
from pathlib import Path

from app.common.logging import setup_logging
from app.common.progress import printer
from app.integrations.llm.run_context import user_scope
from app.config import get_settings
from app.dependencies import (close_resources, get_admin_auth_service, get_admin_service, get_auth_service,
                              get_current_user_id, get_daily_budget, get_discovery_service, get_oauth_provider, get_rate_limiter,
                              get_extraction_service, get_fulltext_fetcher, get_fulltext_refresher,
                              get_file_storage, get_health_service, get_job_service, get_local_file_storage,
                              get_index_service, get_llm_gateway, get_research_service, get_s3_client)
from app.domain.errors import (ConflictError, ForbiddenError, InvalidInputError, NotFoundError,
                               QuotaExceededError)
from app.domain.schemas import (DiscoveryResult, EvidenceGaps, ExtractionResult, FetchResult, JobInfo,
                                PaperDetail, ResearchReport)
from app.integrations.storage.file_storage import S3FileStorage, copy_files, make_key, pdf_cors_rule, sha256_of
from app.presentation.paper_markdown import render_paper
from app.services.fulltext_refresh import RefreshReport
from app.presentation.report_markdown import render, slugify
from app.presentation.timeline_text import render as render_timeline
from app.repositories.llm_call_repository import LlmCallRepository
from app.repositories.session import session_scope
from app.repositories.user_repository import UserRepository


def main() -> None:
    setup_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    h = sub.add_parser("health", help="check database, redis and LLM providers")
    h.add_argument("--deep", action="store_true", help="also make a tiny real LLM call")
    a = sub.add_parser("ask", help="send one question through the LLM gateway")
    a.add_argument("question", nargs="+")
    sub.add_parser("usage", help="show recent LLM calls and total cost")
    s = sub.add_parser("search", help="discover papers for a topic")
    s.add_argument("topic", nargs="+")
    s.add_argument("--show", type=int, default=15, help="how many candidates to print")
    r = sub.add_parser("research", help="full pipeline: find, screen, select, summarise -> Markdown report")
    r.add_argument("topic", nargs="+")
    r.add_argument("--out", default=None, help="folder for the report (default: REPORTS_DIR)")
    r.add_argument("--papers", type=int, choices=[5, 10, 15, 20], default=10,
                   help="how many papers to pick, read and prepare for questions (default 10)")
    rp = sub.add_parser("report", help="rebuild a topic's report from the database (no LLM calls)")
    rp.add_argument("topic_id", type=int)
    rp.add_argument("--out", default=None, help="folder for the report (default: REPORTS_DIR)")
    sm = sub.add_parser("summarize", help="write a topic's paper summaries again from the current stored text "
                                          "(no new search or ranking), e.g. after reextract")
    sm.add_argument("topic_id", type=int)
    sm.add_argument("--out", default=None, help="folder for the rebuilt report (default: REPORTS_DIR)")
    f = sub.add_parser("fetch", help="download the free full texts of a topic's selected papers")
    f.add_argument("topic_id", type=int)
    f.add_argument("--retry", action="store_true", help="also retry papers that failed recently")
    ft = sub.add_parser("fulltext", help="full texts for EXISTING topics")
    ftsub = ft.add_subparsers(dest="fulltext_command", required=True)
    fr = ftsub.add_parser("refresh", help="look again for the full text of selected papers that are still abstract "
                                          "only; re-read the ones found and update their topics")
    which = fr.add_mutually_exclusive_group(required=True)
    which.add_argument("--topic", type=int, help="one topic")
    which.add_argument("--all", action="store_true", help="every topic (all users)")
    fr.add_argument("--dry-run", action="store_true", help="fetch + extract only: no LLM calls, nothing re-read")
    an = sub.add_parser("analyze", help="claims, quality, connections and gaps for a topic (stored)")
    an.add_argument("topic_id", type=int)
    an.add_argument("--refresh", action="store_true", help="re-analyse even if a stored analysis is still valid")
    an.add_argument("--synthesis-only", action="store_true",
                    help="rebuild connections + gaps from the STORED analyses (only missing or outdated papers "
                         "are analysed): trust levels stay as they are")
    pp = sub.add_parser("paper", help="detailed page for one paper of a topic (no LLM calls)")
    pp.add_argument("topic_id", type=int)
    pp.add_argument("rank", type=int, help="the paper's rank in the topic's report (1 = best)")
    pp.add_argument("--out", default=None, help="folder for the page (default: REPORTS_DIR)")
    sub.add_parser("reindex", help="embed again every paper indexed by another embedding model (after switching "
                                   "EMBEDDING_PROVIDER or the local model)")
    mo = sub.add_parser("models", help="local embedding + reranking models (EMBEDDING_PROVIDER=local, RERANK_ENABLED) "
                                       "and the drafts' support-check model (SUPPORT_CHECK)")
    mo.add_argument("models_command", choices=["fetch"], help="fetch: download them once into LOCAL_MODEL_DIR")
    ix = sub.add_parser("index", help="prepare a topic's papers for questions (passages + embeddings)")
    ix.add_argument("topic_id", type=int)
    ix.add_argument("--refresh", action="store_true", help="re-index even if already indexed")
    rx = sub.add_parser("reextract", help="read a topic's stored PDFs/XML again with the current extractor, "
                                          "then re-index them (e.g. after an extraction fix)")
    rx.add_argument("topic_id", type=int)
    j = sub.add_parser("jobs", help="background jobs (run the workers: arq app.worker.WorkerSettings and arq app.worker.UploadWorkerSettings)")
    jsub = j.add_subparsers(dest="jobs_command", required=True)
    js = jsub.add_parser("submit", help="queue a job")
    js.add_argument("kind", choices=["research", "analyze", "index"])
    js.add_argument("what", nargs="+", help="research: the topic · analyze: the topic id")
    js.add_argument("--refresh", action="store_true", help="analyze: re-analyse even if still valid")
    jst = jsub.add_parser("status", help="one job: status, progress, cost")
    jst.add_argument("job_id", type=int)
    jsub.add_parser("list", help="your recent jobs")
    jsub.add_parser("usage", help="LLM tokens used today against the daily budget")
    jt = jsub.add_parser("timeline", help="where a finished job spent its time (stages, LLM calls, waits)")
    jt.add_argument("job_id", type=int)
    jt.add_argument("--min-ms", type=int, default=300, help="hide spans shorter than this (default 300)")
    jt.add_argument("--depth", type=int, default=4, help="how many levels of the span tree to show (default 4)")
    jr = jsub.add_parser("retry", help="start a failed job again (as a new job)")
    jr.add_argument("job_id", type=int)
    u = sub.add_parser("users", help="accounts for the web app (login)")
    usub = u.add_subparsers(dest="users_command", required=True)
    ua = usub.add_parser("add", help="create an account (asks for the password)")
    ua.add_argument("email")
    ua.add_argument("--name", default=None, help="display name")
    up = usub.add_parser("set-password", help="set or reset a password (e.g. for local@localhost, who owns "
                                              "the topics made with the CLI)")
    up.add_argument("email")
    usub.add_parser("list", help="every account: locked, login methods, jobs, tokens today")
    ad = sub.add_parser("admin", help="admin accounts for the admin panel (/admin/login): SEPARATE from the users")
    adsub = ad.add_subparsers(dest="admin_command", required=True)
    adc = adsub.add_parser("create", help="a new admin account (asks for the password)")
    adp = adsub.add_parser("set-password", help="a new password for an admin (ends their admin sessions)")
    add = adsub.add_parser("disable", help="an admin can no longer log in (their sessions end at once)")
    ade = adsub.add_parser("enable", help="let a disabled admin log in again")
    for p in (adc, adp, add, ade):
        p.add_argument("email")
    adsub.add_parser("list", help="every admin account")
    o = sub.add_parser("oauth", help="apps connected through the OAuth login (MCP clients like Claude Code)")
    osub = o.add_subparsers(dest="oauth_command", required=True)
    ol = osub.add_parser("list", help="apps that can still act as you (a valid refresh token)")
    orv = osub.add_parser("revoke", help="disconnect an app: its tokens stop at once (it must log in again)")
    orv.add_argument("client_id")
    osub.add_parser("cleanup", help="delete expired tokens now (the worker also does it daily)")
    for p in (ol, orv):
        p.add_argument("--email", default=None, help="another user (default: the local user)")
    lm = sub.add_parser("llm", help="LLM providers and the circuit breaker (blocked providers)")
    lsub = lm.add_subparsers(dest="llm_command", required=True)
    lsub.add_parser("status", help="each provider: ok, or blocked (which limit, until when); rate limits; budgets")
    lu = lsub.add_parser("unblock", help="forget a block now (e.g. after raising a limit; a NEW key or model "
                                         "is never blocked by the old one anyway)")
    lu.add_argument("provider", nargs="?", default=None, help="one provider (default: all)")
    st = sub.add_parser("storage", help="where original PDFs/XML live (STORAGE_BACKEND=local or s3)")
    stsub = st.add_subparsers(dest="storage_command", required=True)
    stsub.add_parser("check", help="save, read back and delete a small test file in the current storage")
    sc = stsub.add_parser("copy", help="copy the local files (FILES_DIR) into the S3 bucket; files already there "
                                       "are skipped, nothing is deleted locally")
    sc.add_argument("--dry-run", action="store_true", help="only count what would be copied")
    scors = stsub.add_parser("cors", help="show the bucket's CORS rules; --set lets the web app's pages load PDFs "
                                          "straight from the bucket (needed for PDF_DIRECT_LINK_SECONDS)")
    scors.add_argument("--set", action="store_true", help="REPLACE the bucket's CORS rules with one read-only rule "
                                                          "for WEB_BASE_URL plus every --origin")
    scors.add_argument("--origin", action="append", default=[], help="another site origin, e.g. "
                                                                       "https://trace.example.org (repeat for more)")
    args = parser.parse_args()

    asyncio.run(run(args))     # start the event loop, run the command, then stop the loop


async def run(args: argparse.Namespace) -> None:
    try:
        with user_scope(None if args.command in ("health", "users", "admin", "oauth", "llm", "storage")
                        else await get_current_user_id()):
            await dispatch(args)        # LLM calls made here count toward the local user's budget (7.4)
    finally:
        await close_resources()   # close DB/Redis/HTTP connections before the event loop ends


async def dispatch(args: argparse.Namespace) -> None:
    if args.command == "health":
        report = await get_health_service().check(deep=args.deep)
        print(json.dumps(report.model_dump(), indent=2))
    elif args.command == "llm":
        gateway = get_llm_gateway()
        if args.llm_command == "unblock":
            if gateway.health is None:
                print("the circuit breaker is off (LLM_CIRCUIT_BREAKER=false): nothing is blocked")
                return
            for p in gateway.providers:
                if args.provider in (None, p.name):
                    await gateway.health.clear(p)
                    print(f"{p.name}: unblocked")
            await get_admin_service().log_cli("unblock", args.provider or "all providers", "from the CLI")
        for row in await get_health_service().providers():
            print(f"{row.provider:<11} {row.model:<38} {row.state:<8} {row.message}")
        if args.llm_command == "status":
            print("\nrate limits (config.DEFAULT_RATE_LIMITS + RATE_LIMITS; shared by every process):")
            for name, rate in sorted(get_rate_limiter().rates.items()):
                print(f"  {name:<22} {rate.text:<18} (at most {rate.per_minute_at_most:.0f} in any minute)")
            print("\nbudgets today (UTC, from llm_calls; checked before every call):")
            for line in await get_daily_budget().status():
                print(f"  {line}")
    elif args.command == "ask":
        result = await get_llm_gateway().complete(
            [{"role": "user", "content": " ".join(args.question)}], purpose="cli_ask")
        print(result.text)
        print(f"\n[{result.provider} · {result.model} · in {result.input_tokens} / out "
              f"{result.output_tokens} / thinking {result.thinking_tokens} · {result.latency_s}s · "
              f"cost {result.cost_usd} · attempts {result.attempts}]")
    elif args.command == "usage":
        async with session_scope() as session:
            repo = LlmCallRepository(session)
            for c in await repo.recent(15):
                print(f"{c.created_at:%Y-%m-%d %H:%M:%S} {c.purpose:<10} {c.provider:<10} {c.status:<5} "
                      f"in {c.input_tokens:>5} out {c.output_tokens:>5} think {c.thinking_tokens:>5} "
                      f"{c.latency_ms:>6}ms {c.error or ''}"[:160])
            print(f"Total cost: ${await repo.total_cost():.6f}")
    elif args.command == "search":
        result = await get_discovery_service().discover(" ".join(args.topic), await get_current_user_id())
        print_discovery(result, args.show)
    elif args.command == "research":
        report = await get_research_service().research(" ".join(args.topic), await get_current_user_id(),
                                                       progress=printer(), papers=args.papers)
        save_report(report, args.out)
    elif args.command == "report":
        try:
            report = await get_research_service().load(args.topic_id, await get_current_user_id())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        save_report(report, args.out)
    elif args.command == "fetch":
        try:
            report = await get_research_service().load(args.topic_id, await get_current_user_id())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        results = await get_fulltext_fetcher().fetch_many({p.paper_id: p.paper for p in report.papers},
                                                          retry_failed=args.retry)
        extractor = get_extraction_service()
        extracted = {pid: await extractor.extract_or_ocr(r.document_id)   # one at a time: CPU work
                     for pid, r in results.items() if r.document_id is not None}
        print_fetch(report, results, extracted)
    elif args.command == "fulltext":
        result = await get_fulltext_refresher().refresh(args.topic, dry_run=args.dry_run, progress=printer())
        print_refresh(result, args.dry_run)
    elif args.command == "analyze":
        service, user_id = get_research_service(), await get_current_user_id()
        try:
            report = await service.load(args.topic_id, user_id)
            if args.synthesis_only:                          # re-analysing re-rolls every paper's facts: don't
                report = await service.analyze_topic(args.topic_id, user_id, refresh=False, progress=printer(),
                                                     index=False)
            elif args.refresh or report.gaps is None:        # not analysed yet (or asked to redo it)
                report = await service.analyze_topic(args.topic_id, user_id, refresh=args.refresh,
                                                     progress=printer())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        print_analysis(report)
        print_connections(report)
        if report.gaps is not None:
            print_gaps(report.gaps)
    elif args.command == "paper":
        try:
            detail = await get_research_service().paper_detail(args.topic_id, args.rank,
                                                               await get_current_user_id())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        save_paper(detail, args.out)
    elif args.command == "models":
        from app.integrations.embeddings.local import fetch
        s = get_settings()
        print(f"downloading into {s.local_model_dir} ...")
        # the reranker (~80 MB) only when it is switched on (on by default since 4 Dec: docs/retrieval_experiments.md)
        fetch([("embed", s.local_embedding_model)] + ([("rerank", s.rerank_model)] if s.rerank_enabled else []),
              s.local_model_dir)
        if s.support_check != "off":
            # the draft writer's local support check (~85 MB): loading it once downloads it, so the first draft
            # need not (with no network then, the check would be skipped for 5 minutes)
            from app.services.support_check import OnnxNli
            OnnxNli(s.support_model, s.support_model_file, s.local_model_dir, max_tokens=s.support_max_tokens)
            print(f"support model ready: {s.support_model} ({s.support_model_file})")
    elif args.command == "reindex":
        await run_reindex()
    elif args.command == "index":
        try:
            report = await get_research_service().load(args.topic_id, await get_current_user_id())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        result = await get_index_service().index([p.paper_id for p in report.papers], refresh=args.refresh,
                                                 progress=printer())
        print(f"topic #{report.topic_id}: {result.indexed} papers indexed ({result.passages} passages), "
              f"{result.reused} already indexed, {result.empty} without any text")
        for failure in result.failed:
            print("  failed:", failure)
    elif args.command == "reextract":
        await run_reextract(args.topic_id)
    elif args.command == "summarize":
        try:
            report, warnings = await get_research_service().resummarize(
                args.topic_id, await get_current_user_id(), progress=printer())
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        for p in report.papers:
            s = p.summary
            line = "no summary" if s is None or s.summary is None else \
                f"{s.based_on} · {len(s.summary.key_findings)} findings · {len(s.flags)} flags · {s.summary.tldr[:90]}"
            print(f" {p.rank:>2}. {p.paper.title[:60]}\n     {line}")
        for warning in warnings:
            print("  warning:", warning)
        save_report(report, args.out)
    elif args.command == "jobs":
        await run_jobs(args, await get_current_user_id())
    elif args.command == "users":
        await run_users(args)
    elif args.command == "admin":
        await run_admin(args)
    elif args.command == "oauth":
        await run_oauth(args)
    elif args.command == "storage":
        await run_storage(args)


async def run_storage(args: argparse.Namespace) -> None:
    settings = get_settings()
    if args.storage_command == "check":
        where = (f"s3 bucket {settings.s3_bucket} at {settings.s3_endpoint_url or 'AWS'}"
                 if settings.storage_backend == "s3" else f"local folder {settings.files_dir}")
        print(f"storage: {where}")
        data = f"tracer storage check {uuid.uuid4()}".encode()
        key = make_key(sha256_of(data), "txt")      # a unique key: never one of the real files
        try:
            storage = get_file_storage()            # RuntimeError if an S3_* setting is missing
            await storage.save(key, data)
            same = await storage.read(key) == data
            await storage.delete(key)
            gone = not await storage.exists(key)
        except (OSError, RuntimeError) as e:
            sys.exit(f"FAILED: {e}")
        print(f"save ok · read back {'same bytes' if same else 'DIFFERENT bytes'} · delete "
              f"{'ok' if gone else 'FAILED (still there)'}")
        if not (same and gone):
            sys.exit(1)
    elif args.storage_command == "copy":
        if not settings.s3_bucket:
            sys.exit("error: set S3_BUCKET (and the other S3_* settings) in .env first")
        source = get_local_file_storage()
        try:
            target = S3FileStorage(get_s3_client(), settings.s3_bucket)
        except RuntimeError as e:
            sys.exit(f"error: {e}")
        print(f"copying {source.root} -> bucket {settings.s3_bucket}{' (dry run)' if args.dry_run else ''}")
        report = await copy_files(source, target, dry_run=args.dry_run)
        verb = "would copy" if args.dry_run else "copied"
        print(f"{verb} {len(report.copied)} files ({report.copied_bytes / 1e6:.1f} MB) · "
              f"{report.already_there} already in the bucket · {len(report.failed)} failed")
        for key, error in report.failed[:20]:
            print(f"  failed {key}: {error[:160]}")
        if report.failed:
            sys.exit("some files were not copied: run the command again (it only copies what is missing)")
        if not args.dry_run and settings.storage_backend != "s3":
            print("all files are in the bucket: set STORAGE_BACKEND=s3 in .env and restart the API and workers")
    elif args.storage_command == "cors":
        await run_storage_cors(args, settings)


async def run_storage_cors(args: argparse.Namespace, settings) -> None:
    """Show the bucket's CORS rules, or (--set) replace them with the one rule direct PDF links need."""
    if not settings.s3_bucket:
        sys.exit("error: set S3_BUCKET (and the other S3_* settings) in .env first")
    try:
        client = get_s3_client()
        if args.set:
            rule = pdf_cors_rule([settings.web_base_url, *args.origin])
            await asyncio.to_thread(client.put_bucket_cors, Bucket=settings.s3_bucket,
                                    CORSConfiguration={"CORSRules": [rule]})
            print(f"set: pages on {', '.join(rule['AllowedOrigins'])} may read files of {settings.s3_bucket}")
        rules = (await asyncio.to_thread(client.get_bucket_cors, Bucket=settings.s3_bucket)).get("CORSRules", [])
    except ValueError as e:
        sys.exit(f"error: {e}")
    except Exception as e:                            # botocore errors: no such rules, no permission, network
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code.lower() == "nosuchcorsconfiguration":          # AWS: ...CORS...; Backblaze B2: ...Cors...
            rules = []
        else:
            sys.exit(f"FAILED: {type(e).__name__}: {e}")
    if not rules:
        print(f"bucket {settings.s3_bucket}: no CORS rules (browsers can't load its files directly)")
    for rule in rules:
        print(f"origins {rule.get('AllowedOrigins')} · methods {rule.get('AllowedMethods')} · "
              f"headers {rule.get('AllowedHeaders', [])} · exposed {rule.get('ExposeHeaders', [])}")


async def run_reindex() -> None:
    """Every paper whose passages another embedding model made, embedded again with the current one."""
    import time
    from app.repositories.chunk_repository import ChunkRepository
    indexer = get_index_service()
    async with session_scope() as session:
        stale = await ChunkRepository(session).stale(indexer.version)
    print(f"{len(stale)} papers to embed again with {indexer.version}")
    started = time.perf_counter()
    result = await indexer.index(stale, progress=printer())
    print(f"done in {time.perf_counter() - started:.0f}s: {result.indexed} papers ({result.passages} passages), "
          f"{result.empty} without text, {len(result.failed)} failed")
    for failure in result.failed[:10]:
        print("  failed:", failure)


async def run_reextract(topic_id: int) -> None:
    """Every stored file of a topic's papers, extracted again from the ORIGINAL file (force=True), then the
    passages rebuilt. OCR'd documents are skipped: their original is a scan (re-reading it needs OCR again).
    A PDF now found garbled (old OCR) is OCR'd again if OCRmyPDF is installed; if not, its text is dropped.
    Summaries and analyses keep the old text until the topic is analysed again."""
    from app.dependencies import get_extraction_service
    from app.repositories.document_repository import DocumentRepository
    from app.repositories.session import session_scope
    try:
        report = await get_research_service().load(topic_id)
    except NotFoundError as e:
        sys.exit(f"error: {e}")
    extractor = get_extraction_service()
    paper_ids = [p.paper_id for p in report.papers]
    done = skipped = 0
    for paper_id in paper_ids:
        async with session_scope() as session:
            documents = [d for d in await DocumentRepository(session).for_paper(paper_id) if d.status == "extracted"]
            todo = [(d.id, d.ocr) for d in documents]
        for document_id, ocr in todo:
            if ocr:
                skipped += 1
                continue
            result = await extractor.extract_or_ocr(document_id, force=True)
            done += 1
            print(f"  document {document_id}: {result.status}, {result.sections} sections"
                  + (f" ({result.error})" if result.error else ""))
    result = await get_index_service().index(paper_ids, refresh=True, progress=printer())
    print(f"topic #{topic_id}: {done} documents extracted again ({skipped} OCR'd skipped) · "
          f"{result.indexed} papers re-indexed ({result.passages} passages)"
          + ("" if not result.failed else f" · failed: {result.failed[0]}"))


async def run_jobs(args: argparse.Namespace, user_id: int) -> None:
    jobs = get_job_service()
    try:
        if args.jobs_command == "submit":
            if args.kind == "research":
                params = {"topic": " ".join(args.what)}
            else:
                if len(args.what) != 1 or not args.what[0].isdigit():
                    sys.exit(f"error: {args.kind} needs one topic id, e.g. jobs submit {args.kind} 119")
                params = {"topic_id": int(args.what[0])} | ({} if args.kind == "index" else {"refresh": args.refresh})
            job = await jobs.submit(args.kind, params, user_id)
            print(f"job {job.id} queued ({job.kind} {params}). Follow it: python -m app.cli jobs status {job.id}")
        elif args.jobs_command == "status":
            print_job(await jobs.get(args.job_id, user_id))
        elif args.jobs_command == "list":
            for job in await jobs.list(user_id):
                what = job.params.get("topic") or f"topic #{job.params.get('topic_id')}"
                print(f"{job.id:>5} {job.status:<8} {job.kind:<8} {job.created_at:%Y-%m-%d %H:%M} {what[:60]}"
                      f"{f' -> topic #{job.topic_id}' if job.topic_id and job.kind == 'research' else ''}")
        elif args.jobs_command == "usage":
            u = await jobs.usage(user_id)
            limit = f"{u.daily_budget:,} · {u.remaining:,} left" if u.daily_budget else "no limit"
            print(f"today: {u.tokens_today:,} tokens · ${u.cost_today_usd:.4f} · budget {limit} · "
                  f"resets {u.resets_at:%Y-%m-%d %H:%M} UTC")
        elif args.jobs_command == "timeline":
            print(render_timeline(await jobs.timeline(args.job_id, user_id), min_ms=args.min_ms,
                                  max_depth=args.depth))
        elif args.jobs_command == "retry":
            job = await jobs.retry(args.job_id, user_id)
            print(f"job {job.id} queued (a retry of job {args.job_id})")
    except (NotFoundError, ConflictError, QuotaExceededError, ValueError) as e:
        sys.exit(f"error: {e}")


async def run_users(args: argparse.Namespace) -> None:
    if args.users_command == "list":
        for u in await get_admin_service().users():
            flags = ", ".join(f for f, on in (("LOCKED", not u.is_active), ("password", u.has_password),
                                             ("google", u.has_google)) if on)
            print(f"{u.id:>4}  {u.email:<40} {flags or '-':<24} {u.jobs:>4} jobs  {u.tokens_today:>9,} tokens today")
        return
    auth = get_auth_service()
    if args.users_command == "set-password":
        await get_current_user_id()                       # makes sure the default local user exists
    password = getpass.getpass("password (10+ characters): ")
    if getpass.getpass("again: ") != password:
        sys.exit("error: the passwords differ")
    try:
        if args.users_command == "add":
            user = await auth.register(args.email, password, args.name)
            print(f"created user {user.id} <{user.email}>")
        else:
            user = await auth.set_password(args.email, password)     # also ends all the user's sessions
            print(f"password set for user {user.id} <{user.email}>; their existing sessions were logged out")
    except (ConflictError, ForbiddenError, InvalidInputError) as e:
        sys.exit(f"error: {e}")


async def run_admin(args: argparse.Namespace) -> None:
    """Admin accounts (11 Dec 2026): separate from the research users, made only here. They log in at /admin/login."""
    auth, log = get_admin_auth_service(), get_admin_service().log_cli
    try:
        if args.admin_command == "list":
            for me, active in await auth.list():
                last = f"last login {me.last_login_at:%Y-%m-%d %H:%M} UTC" if me.last_login_at else "never logged in"
                print(f"{me.id:>4}  {me.email:<40} {'active' if active else 'DISABLED':<9} {last}")
            return
        if args.admin_command in ("disable", "enable"):
            me = await auth.set_active(args.email, args.admin_command == "enable")
            await log(f"admin_{args.admin_command}", me.email, "from the CLI")
            print(f"admin <{me.email}> {args.admin_command}d")
            return
        password = getpass.getpass("admin password (10+ characters): ")
        if getpass.getpass("again: ") != password:
            sys.exit("error: the passwords differ")
        if args.admin_command == "create":
            me = await auth.create(args.email, password)
            await log("admin_create", me.email, "from the CLI")
            print(f"admin <{me.email}> created: log in at /admin/login")
        else:
            me = await auth.set_password(args.email, password)
            await log("admin_set_password", me.email, "from the CLI")
            print(f"password set for admin <{me.email}>; their admin sessions were logged out")
    except (ConflictError, InvalidInputError, NotFoundError) as e:
        sys.exit(f"error: {e}")


async def user_id_for_email(email: str | None) -> int:
    """--email's user, or the local user. The CLI runs on the server machine, so it may act for any user."""
    if not email:
        return await get_current_user_id()
    async with session_scope() as session:
        user = await UserRepository(session).get_by_email(email)
    if user is None:
        sys.exit(f"error: no user <{email}> (python -m app.cli users add {email})")
    return user.id


async def run_oauth(args: argparse.Namespace) -> None:
    """Apps connected through the OAuth login (3 Dec 2026)."""
    oauth = get_oauth_provider()
    if args.oauth_command == "cleanup":
        print(f"deleted {await oauth.delete_expired_tokens()} expired tokens")
        return
    user_id = await user_id_for_email(args.email)
    if args.oauth_command == "list":
        apps = await oauth.connected_apps(user_id)
        if not apps:
            print("no connected apps (an MCP client connects by logging in through the browser)")
        for client_id, name, first, last in apps:
            print(f"{client_id}  {name or '(no name)':<24} connected {first:%Y-%m-%d} · last token {last:%Y-%m-%d %H:%M}")
    else:
        try:
            stopped = await oauth.disconnect(user_id, args.client_id)
        except NotFoundError as e:
            sys.exit(f"error: {e}")
        print(f"disconnected {args.client_id}: {stopped} tokens stopped; it gets 401 and must log in again")


def print_job(job: JobInfo) -> None:
    took = f" · took {(job.finished_at - job.started_at).total_seconds():.0f}s" if job.finished_at and job.started_at else ""
    print(f"job {job.id} · {job.kind} {job.params} · {job.status.upper()}{took}"
          f"{f' · retry of job {job.retry_of}' if job.retry_of else ''}")
    for p in job.progress:
        print(f"  {p.at[11:19]} · {p.message}")
    if job.status == "done" and job.topic_id:
        print(f"result: topic #{job.topic_id} · python -m app.cli report {job.topic_id}")
    if job.error:
        print(f"error: {job.error}\n(start it again: python -m app.cli jobs retry {job.id})")
    print(f"LLM use: {job.tokens:,} tokens · ${job.cost_usd:.4f}")


def save_report(report: ResearchReport, out_dir: str | None) -> Path:
    """Write the Markdown report to <out_dir>/<topic id>-<topic>.md and print a short overview."""
    folder = Path(out_dir or get_settings().reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report.topic_id}-{slugify(report.topic)}.md"
    path.write_text(render(report), encoding="utf-8")

    print(f"\nTopic #{report.topic_id} · {report.plan.field} · {len(report.papers)} papers selected")
    for warning in report.warnings:
        print("  ⚠", warning)
    for p in report.papers:
        print(f"  {p.rank:>2}. {p.score:.2f} rel {p.relevance:>2} {p.trust.label:<9} {p.in_text:<28} "
              f"{p.paper.title[:60]}")
    print(f"\nReport: {path}")
    return path


def save_paper(detail: PaperDetail, out_dir: str | None) -> Path:
    """Write one paper's detail page to <out_dir>/<topic>-paper-<rank>-<title>.md and print a summary."""
    folder = Path(out_dir or get_settings().reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    p = detail.paper
    path = folder / f"{detail.topic_id}-paper-{p.rank}-{slugify(p.paper.title, 40)}.md"
    path.write_text(render_paper(detail), encoding="utf-8")
    base = p.base_trust or p.trust
    claims = len(p.analysis.analysis.claims) if p.analysis else 0
    print(f"\n{p.rank}. {p.in_text} {p.paper.title[:80]}")
    print(f"   trust {base.label} → {p.trust.label} · {claims} claims · {len(detail.connections)} connections · "
          f"{'full text' if detail.document and detail.document.status == 'extracted' else 'abstract only'}")
    print(f"\nPage: {path}")
    return path


def print_fetch(report: ResearchReport, results: dict[int, FetchResult],
                extracted: dict[int, ExtractionResult]) -> None:
    print(f"\nTopic #{report.topic_id}: full texts")
    for p in report.papers:
        r = results[p.paper_id]
        if r.document_id is None:
            print(f"  {p.rank:>2}. ✗ {p.paper.title[:55]:<55} {'; '.join(r.failures)[:100]}")
            continue
        note = "already stored" if r.reused else f"via {r.via}"
        print(f"  {p.rank:>2}. ✓ {p.paper.title[:55]:<55} {r.kind} {(r.size_bytes or 0) // 1024:>5} KB  {note}")
        if r.failures:
            print(f"       (tried first: {'; '.join(r.failures)[:110]})")
        e = extracted[p.paper_id]
        if e.status == "extracted":
            print(f"       extracted{' (earlier)' if e.reused else ''}: {e.sections} sections, "
                  f"{e.characters // 1000}k chars: {', '.join(e.kinds)}")
        else:
            print(f"       extraction failed: {e.error}")
    stored = sum(r.document_id is not None for r in results.values())
    readable = sum(e.status == "extracted" for e in extracted.values())
    print(f"\n{stored} of {len(results)} papers have a stored full text, {readable} extracted to sections")


def print_refresh(r: RefreshReport, dry_run: bool) -> None:
    routes = ", ".join(f"{via} {n}" for via, n in r.by_route.most_common())
    print(f"\nFull texts: {r.tried} papers without one tried again, {len(r.new_text)} readable now"
          + (f" ({routes})" if routes else ""))
    for paper_id, why in sorted(r.misses.items()):
        print(f"  ✗ paper {paper_id}: {why[:120]}")
    print("\nPer topic, selected papers with a full text (before -> after):")
    for topic_id, (before, after, total) in r.topics.items():
        gained = f"  +{after - before}" if after > before else ""
        print(f"  #{topic_id:<6} {before:>2} -> {after:>2} of {total}{gained}")
    before, after, total = r.papers
    print(f"  distinct selected papers: {before} -> {after} of {total} with a full text")
    print(f"\n{len(r.to_read)} papers have a full text but results from the abstract: {r.to_read}")
    if dry_run:
        print(f"dry run: nothing read. A real run would take at most ~{r.estimate_tokens:,} LLM tokens")
    else:
        print(f"re-read from full text: {len(r.reread)} papers {r.reread}\n"
              f"topic summaries replaced: {r.summaries_saved} in topics {r.updated_topics}\n"
              f"connections + gaps redone: {r.resynthesised}\n"
              f"re-indexed: {r.reindexed} papers ({r.passages} passages)")
    for warning in r.warnings:
        print("  warning:", warning)
    print(f"LLM tokens used: {'?' if r.tokens is None else f'{r.tokens:,}'} · took {r.seconds:.0f}s")


ARROWS = {"increase": "↑", "decrease": "↓", "no difference": "=", "association": "~", "other": "·"}
FACT_NAMES = {"control_group": "control", "randomized": "randomised", "blinded": "blinded",
              "statistics_reported": "statistics", "effect_sizes": "effect sizes",
              "conflicts_declared": "conflicts stated", "data_available": "data available"}


def print_analysis(report: ResearchReport) -> None:
    print(f"\nTopic #{report.topic_id}: claims and appraisal facts")
    for p in report.papers:
        result = p.analysis
        print(f"\n{p.rank:>2}. {p.in_text} {p.paper.title[:70]}")
        if result is None:
            print("    (not analysed: no text)")
            continue
        for c in result.analysis.claims:
            print(f"    {ARROWS[c.direction]} {c.factor} → {c.outcome}"
                  f"{f' ({c.magnitude})' if c.magnitude else ''} | {c.population}")
        a = result.analysis.appraisal
        facts = " · ".join(f"{name} {'✓' if getattr(a, key).value == 'yes' else '✗' if getattr(a, key).value == 'no' else '?'}"
                           for key, name in FACT_NAMES.items() if getattr(a, key).value != "not applicable")
        print(f"    n={a.sample_size if a.sample_size is not None else '?'} · {a.sex} · {a.duration} · {facts}"
              f"   [{result.based_on}]")
        base = p.base_trust or p.trust
        print(f"    trust: {base.label} ({base.level}) → {p.trust.label} ({p.trust.level}) · "
              f"{' · '.join(p.trust.reasons[-2:])}")
        for flag in result.flags:
            print(f"    ⚠ {flag}")
    print("\n✓ = yes (quoted)  ✗ = no (quoted)  ? = not reported")


RELATION_ICONS = {"agree": "✓ agree", "contradict": "✗ contradict", "mixed": "≈ mixed"}


def print_connections(report: ResearchReport) -> None:
    names = {p.paper_id: p.in_text for p in report.papers}
    print("\n── How the papers connect ──")
    if not report.connections:
        print("(no comparable findings across papers)")
    for c in report.connections:
        print(f"\n{RELATION_ICONS[c.relation]}: {c.question}")
        for m in c.members:
            claim = m.claim_snapshot                      # the claim exactly as it was connected
            if claim is None:
                continue
            print(f"   {ARROWS[claim.direction]} {m.stance:<9} {names.get(m.paper, '?'):<30} "
                  f"{claim.factor[:40]} → {claim.outcome[:40]}")
        print(f"   finding: {c.finding}")
        if c.why_differ:
            print(f"   why they differ: {c.why_differ}")
    for flag in report.synthesis_flags:
        print("⚠", flag)


def print_gaps(gaps: EvidenceGaps) -> None:
    print("\n── What the evidence is missing ──")
    for gap in gaps.gaps or ["(no gaps found by the rules)"]:
        print(f" - {gap}")
    for note in gaps.notes:
        print(f"   note: {note}")
    print(f"\nLimitations the authors admit ({gaps.papers_with_limitations} of {gaps.n_papers} papers state any):")
    for shared in gaps.shared_limitations:
        print(f" - {shared.theme} ({len(shared.papers)} papers): {', '.join(shared.papers)}")
    if not gaps.shared_limitations:
        print(" - none shared by 2 or more papers")
    if gaps.write_up:
        print(f"\n{gaps.write_up.summary}")
        print("Studies that would fill these gaps:")
        for study in gaps.write_up.next_studies:
            print(f" - {study}")
    for flag in gaps.flags:
        print("⚠", flag)


def print_discovery(result: DiscoveryResult, show: int) -> None:
    """Pretty-print a discovery result (normal function: it only prints, no waiting)."""
    plan = result.plan
    print(f"\nTopic #{result.topic_id} · field: {plan.field}")
    print(f"Brief: {plan.research_brief}")
    print("Queries:", " | ".join(plan.queries))
    print(f"Sources: {', '.join(result.sources_used)} · raw results {result.raw_results} "
          f"→ {result.unique_papers} unique papers · per source {result.per_source}")
    for error in result.errors:
        print("  ⚠", error)
    print()
    for i, c in enumerate(result.candidates[:show], start=1):
        p = c.paper
        sources = sorted({f.source for f in c.found_by})
        print(f"{i:>2}. [{p.year or '????'}] {p.title[:90]}")
        print(f"     {p.venue or '-'} · {p.publication_type or '-'} · cited {p.citation_count or 0} · "
              f"found {len(c.found_by)}x via {', '.join(sources)} · abstract {'yes' if p.abstract else 'no'}"
              f"{' · RETRACTED' if p.is_retracted else ''}")


if __name__ == "__main__":
    main()
