"""
Tracer as an MCP server (1 Dec 2026): any MCP client (Claude Code, Claude Desktop, another agent) can research
topics and ask questions answered with checked quotes, using the same services as the web app and the CLI.

    python -m app.mcp_server                    # stdio: the client starts this process and talks over stdin/stdout
    POST http://localhost:8010/mcp              # streamable HTTP (3 Dec 2026): part of the web server (app.main),
                                                # every request carries an OAuth token: 'Authorization: Bearer tro_...'

MCP in three words:
    tool       a function the AGENT decides to call (search, ask, start a research). Its type hints become the
               JSON schema the agent sees, its docstring the description it reads to decide when to call it.
    resource   data the CLIENT/user can attach as context, addressed by a URI (here: a topic's report).
    transport  how messages travel: stdio (a local child process) or streamable HTTP (a URL, many clients).

Who is asking:
    stdio   the server runs on YOUR machine as the CLI's local user (the same trust as `python -m app.cli`).
            stdout carries the protocol, so logs go to stderr (never print() here).
    HTTP    ONE server process for every client, so the process can't be "someone": each request must prove
            who it is with an OAuth access token. The client gets one itself: the user logs in and clicks Allow
            in the browser (app/services/oauth_provider.py, docs/mcp_server.md). The SDK checks the token on
            EVERY request (401 if it's missing, revoked or expired) and ties each MCP session to the token's
            client + user, so another token can't take over a session. A tool reads the user from the token
            (token_user_id).
Either way, every LLM call counts toward that user's daily budget, and only that user's topics are visible.

Designing tools for an agent (not for a person clicking):
    * few tools, each a whole step (start_research, job_status, ask), not one per API endpoint
    * answers as short plain text with the ids the next call needs ("topic 9196: ...") and a hint of what to
      call next; long text is cut with a note instead of filling the agent's context
    * slow work never blocks a call for minutes: start_research returns a job id at once, job_status waits
      at most `wait_seconds` and reports progress meanwhile
    * errors written for the agent ("you already have a research running: wait for job 123") instead of
      stack traces
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Annotated, Literal
from urllib.parse import urlparse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette

from app.common.logging import get_logger
from app.domain.errors import AppError
from app.domain.schemas import Answer, JobInfo
from app.integrations.llm.run_context import user_scope
from app.presentation.ideas_markdown import render_ideas

log = get_logger(__name__)

MAX_REPORT_CHARS = 30_000      # a whole report can be ~100k characters: too much for an agent's context at once
POLL_S = 2.0                   # job_status checks the job this often while it waits
INSTRUCTIONS = """\
Tracer finds academic papers on a topic, reads them, and answers questions with sentences that each cite a
paper and a quote that code checked is really in that paper.

Typical flow:
1. list_topics: what has already been researched (reuse a topic when it fits: research costs minutes and tokens).
2. start_research(topic): returns a job id at once; the run takes about 1-4 minutes.
3. job_status(job_id, wait_seconds=60): repeat until it says done; it gives the topic id.
4. get_report(topic_id) for the overview, ask(topic_id, question) for a cited answer,
   search_passages(query) to find exact passages across topics.
Cite answers with the paper labels and quotes Tracer returns; never invent citations."""

# Without the LLM tools (9 Dec 2026, MCP_START_RESEARCH / MCP_ASK off): the agent reads what the user researched in
# the web app and does the reading itself. None of these tools makes an LLM call, so it can't spend the free tier.
READ_ONLY_INSTRUCTIONS = """\
Tracer finds academic papers on a topic and reads them; the user starts research in the Tracer web app.
Here you read the results. None of these tools uses Tracer's AI.

Typical flow:
1. list_topics: the topics already researched.
2. get_report(topic_id): the papers (with labels to cite), their findings, how they connect, the gaps.
3. search_passages(query, topic_id): exact passages from the papers, to quote and to answer from.
4. get_research_ideas(topic_id): new studies the papers point to (made in the web app's Ideas tab).
Cite with the paper labels and the passages Tracer returns; never invent citations or quotes."""


def server_instructions(research_tool: bool, ask_tool: bool) -> str:
    if research_tool and ask_tool:
        return INSTRUCTIONS
    if not research_tool and not ask_tool:
        return READ_ONLY_INSTRUCTIONS
    on = "start_research(topic) then job_status(job_id, wait_seconds=60)" if research_tool else \
        "ask(topic_id, question) for an answer whose quotes code checked"
    return READ_ONLY_INSTRUCTIONS + f"\nAlso available, and it uses Tracer's AI (the user's daily budget): {on}."


@dataclass
class Services:
    """What the tools need. The real ones come from app.dependencies; tests pass fakes."""
    jobs: object                      # JobService
    research: object                  # ResearchService
    asking: object                    # AskService
    user_id: Callable[[], Awaitable[int]]
    render_report: Callable[[object], str]
    close: Callable[[], Awaitable[None]] | None = None


def real_services() -> Services:
    from app.dependencies import (close_resources, get_ask_service, get_current_user_id, get_job_service,
                                  get_research_service)
    from app.presentation.report_markdown import render
    return Services(jobs=get_job_service(), research=get_research_service(), asking=get_ask_service(),
                    user_id=get_current_user_id, render_report=render, close=close_resources)


# ---------- streamable HTTP (3 Dec 2026) ----------

TOKEN_SCOPE = "tracer"          # what an OAuth token allows: all of Tracer's tools, as its user


async def token_user_id() -> int:
    """The user of the token that opened this MCP session (the SDK refuses other tokens on the session)."""
    access = get_access_token()
    if access is None or access.subject is None:
        raise ToolError("not logged in: connect through the OAuth login (docs/mcp_server.md)")
    return int(access.subject)


def http_services() -> Services:
    """The real services, as the token's user. No close(): the web server owns the connections (app.main)."""
    return replace(real_services(), user_id=token_user_id, close=None)


def build_http_app(oauth_provider: object, services: Services | Callable[[], Services] = http_services, *,
                   base_url: str = "http://localhost:8010", research_tool: bool = True,
                   ask_tool: bool = True) -> tuple[Starlette, MCPServer]:
    """/mcp and the OAuth routes as an ASGI app for app.main to add. Its session manager must run while the web
    server runs: `async with server.session_manager.run():` in the FastAPI lifespan.

    oauth_provider: TracerOAuthProvider (app.dependencies.get_oauth_provider), or a fake in tests.
    DNS-rebinding protection: only Host localhost/127.0.0.1 (and the public tunnel's name, when base_url is one)
    is accepted, so a web page in your browser can't reach this server through a domain that points at your
    machine."""
    server = build_server(services, oauth_provider=oauth_provider, base_url=base_url, research_tool=research_tool,
                          ask_tool=ask_tool)
    app = server.streamable_http_app(streamable_http_path="/mcp", transport_security=host_check(base_url))
    return app, server


def host_check(base_url: str) -> TransportSecuritySettings:
    """The SDK's localhost-only defaults, plus the public name (and its https origin) if base_url is public."""
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    public = urlparse(base_url)
    if public.hostname not in ("localhost", "127.0.0.1", "::1"):
        hosts.append(public.netloc)                       # 'abc.ngrok-free.app' (https: no port in Host)
        origins.append(f"{public.scheme}://{public.netloc}")
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts,
                                     allowed_origins=origins)


def build_server(services: Services | Callable[[], Services] | None = None, *,
                 oauth_provider: object | None = None, base_url: str = "http://localhost:8010",
                 research_tool: bool = True, ask_tool: bool = True) -> MCPServer:
    """services: the services themselves (tests), a function that makes them when the server starts (HTTP), or
    None for the real ones as the local user (stdio). oauth_provider: HTTP only, every request needs a token
    from the OAuth login (TracerOAuthProvider); None for stdio (no auth: the client started this process).
    research_tool / ask_tool: offer start_research / ask, the two tools that spend LLM tokens. Off, the tool is
    not registered at all: the agent never sees it, so it can't call it (settings MCP_START_RESEARCH, MCP_ASK)."""
    state: dict[str, Services] = {}

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        state["s"] = services() if callable(services) else (services or real_services())
        try:
            yield
        finally:
            if state["s"].close is not None:
                await state["s"].close()          # DB, Redis and HTTP connections, before the event loop ends

    base_url = base_url.rstrip("/")
    if oauth_provider is not None:
        # Tracer is its own OAuth authorization server. The SDK adds the routes: discovery
        # (/.well-known/oauth-protected-resource/mcp -> /.well-known/oauth-authorization-server), /register,
        # /authorize, /token, /revoke; a 401 from /mcp points the client at the discovery document.
        # validate_token_resource=False: our tokens are only ever for this one server, so there is no
        # audience to compare (and clients that don't send `resource` must still work).
        auth = AuthSettings(issuer_url=base_url, resource_server_url=f"{base_url}/mcp",
                            required_scopes=[TOKEN_SCOPE], validate_token_resource=False,
                            client_registration_options=ClientRegistrationOptions(
                                enabled=True, valid_scopes=[TOKEN_SCOPE], default_scopes=[TOKEN_SCOPE]),
                            revocation_options=RevocationOptions(enabled=True))
    else:
        auth = None
    server = MCPServer(name="tracer", title="Tracer research", instructions=server_instructions(research_tool, ask_tool),
                       lifespan=lifespan, auth_server_provider=oauth_provider, auth=auth)
    llm_tool = ToolAnnotations(read_only_hint=False, open_world_hint=True, idempotent_hint=False)

    @asynccontextmanager
    async def as_user() -> AsyncIterator[tuple[Services, int]]:
        """The services + who is asking; LLM calls inside count toward that user's budget; our own errors
        become a ToolError the agent can read, anything else a short message (details go to the log)."""
        s = state["s"]
        user_id = await s.user_id()
        try:
            with user_scope(user_id):
                yield s, user_id
        except ToolError:
            raise
        except AppError as e:                     # written for people: fine for an agent too
            raise ToolError(str(e)) from e
        except Exception as e:                    # noqa: BLE001
            log.exception("MCP tool failed")
            raise ToolError(f"Tracer failed ({type(e).__name__}); try again later") from e

    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.tool(annotations=read_only)
    async def list_topics(limit: Annotated[int, Field(ge=1, le=100)] = 20) -> str:
        """Topics already researched, newest first: id, question, papers, whether questions can be asked.
        Check here before starting a new research: an existing topic answers at once and costs nothing."""
        async with as_user() as (s, user_id):
            topics = await s.research.topics(user_id, limit)
        if not topics:
            return ("No topics yet. Start one with start_research(topic)." if research_tool else
                    "No topics yet. The user starts research in the Tracer web app.")
        lines = [f"topic {t.id}: {t.query} · {t.papers} papers · {t.created_at:%Y-%m-%d}"
                 + ("" if t.has_results else " · no results (still running or failed)")
                 for t in topics]
        then = "ask(topic_id, question)" if ask_tool else "search_passages(query, topic_id)"
        return "\n".join(lines) + f"\n\nNext: get_report(topic_id) or {then}."

    async def start_research(topic: Annotated[str, Field(min_length=3, max_length=300,
                                                         description="the research question, in plain words")],
                             papers: Literal[5, 10, 15, 20] = 10) -> str:
        """Start researching a topic: search the academic sources, screen and pick the best `papers`, read them,
        connect them. Returns a job id AT ONCE; the run itself takes about 1-4 minutes and uses LLM tokens.
        Follow it with job_status(job_id, wait_seconds=60). Only one research per user can run at a time."""
        async with as_user() as (s, user_id):
            job = await s.jobs.submit("research", {"topic": topic.strip(), "papers": papers}, user_id)
        return (f"Started job {job.id}: researching '{topic.strip()}' ({papers} papers). It takes about 1-4 minutes.\n"
                f"Next: job_status({job.id}, wait_seconds=60).")

    if research_tool:
        server.tool(annotations=llm_tool)(start_research)

    @server.tool(annotations=read_only)
    async def job_status(job_id: int, ctx: Context,
                         wait_seconds: Annotated[int, Field(ge=0, le=120, description=(
                             "wait up to this long for the job to finish (0 = answer at once)"))] = 0) -> str:
        """Status of a job: queued, running (with its latest steps), done (with the topic id) or failed (why).
        With wait_seconds it waits for the job to finish, sending progress meanwhile."""
        async with as_user() as (s, user_id):
            job = await s.jobs.get(job_id, user_id)
            deadline, seen = time.monotonic() + wait_seconds, len(job.progress)
            while job.status in ("queued", "running") and time.monotonic() < deadline:
                await asyncio.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))
                job = await s.jobs.get(job_id, user_id)
                for step in job.progress[seen:]:          # the client shows these while the call is open
                    await ctx.report_progress(len(job.progress), None, step.message)
                seen = len(job.progress)
        return describe_job(job)

    @server.tool(annotations=read_only)
    async def get_report(topic_id: int, max_chars: Annotated[int, Field(ge=2000, le=MAX_REPORT_CHARS)] = 15_000
                         ) -> str:
        """A topic's report in Markdown: the selected papers (with labels to cite, study type, trust, summary
        and main findings), how they connect, and gaps in the evidence. No LLM call. Long reports are cut at
        max_chars."""
        async with as_user() as (s, user_id):
            report = await s.research.load(topic_id, user_id)
        return cut(s.render_report(report), max_chars)

    @server.tool(annotations=read_only)
    async def get_research_ideas(topic_id: int,
                                 max_chars: Annotated[int, Field(ge=2000, le=MAX_REPORT_CHARS)] = 15_000) -> str:
        """New studies a topic's papers point to, in Markdown: each with the numbered evidence it builds on (gaps,
        disagreements, single-study results, the authors' future-work sentences), similar published work, and a
        how-to guide built from the papers' facts. No LLM call: only ideas already made in the app's Ideas tab."""
        async with as_user() as (s, user_id):
            report = await s.research.load(topic_id, user_id)
        if report.ideas is None:
            raise ToolError(f"topic {topic_id} has no research ideas yet: make them in Tracer's Ideas tab")
        return cut(render_ideas(report), max_chars)

    async def ask(topic_id: int,
                  question: Annotated[str, Field(min_length=3, max_length=500)],
                  detail: Literal["short", "detailed", "agent"] = "short") -> str:
        """Ask a question about one topic's papers. Each answer sentence cites a paper and an exact quote that
        code checked against the paper; a sentence whose quote could not be found is marked. detail: "short"
        (fast), "detailed" (longer), "agent" (Tracer searches and reads sections step by step: slowest, best for
        hard questions). Uses LLM tokens. The question is saved in a new chat on the topic."""
        async with as_user() as (s, user_id):
            ready = await s.asking.readiness(topic_id, user_id)
            if ready.prepared == 0:
                raise ToolError(f"topic {topic_id} is not prepared for questions yet ({ready.papers} papers, none "
                                "prepared): wait for its research job to finish, then try again")
            result = await s.asking.ask(topic_id, user_id, question, detail=detail)
        return describe_answer(result.answer.answer, result.chat_id)

    if ask_tool:
        server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))(ask)

    @server.tool(annotations=read_only)
    async def search_passages(query: Annotated[str, Field(min_length=2, max_length=300)],
                              topic_id: int | None = None,
                              k: Annotated[int, Field(ge=1, le=30)] = 10) -> str:
        """Find passages in the papers (word + meaning search, no LLM): in one topic, or in all your topics when
        topic_id is left out. Returns the paper label, section and the matching text, to quote or to read on."""
        async with as_user() as (s, user_id):
            hits = await s.asking.search(user_id, query, topic_id=topic_id, k=k)
        if not hits:
            return f"No passages found for '{query}'."
        return "\n\n".join(
            f"[{i}] {h.label} · topic {h.topic_id} · {h.section}\n    {h.title}\n    "
            + h.snippet.replace("\u0002", "**").replace("\u0003", "**")
            for i, h in enumerate(hits, start=1))

    @server.resource("tracer://topics/{topic_id}/report", name="topic report", mime_type="text/markdown",
                     description="A researched topic's full report (Markdown), to attach as context.")
    async def report_resource(topic_id: int) -> str:
        async with as_user() as (s, user_id):
            return s.render_report(await s.research.load(topic_id, user_id))

    return server


# ---------- text for the agent (pure functions: unit-tested) ----------

def cut(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n\n[... cut: {len(text) - max_chars:,} more characters; ask with a larger max_chars]"


def describe_job(job: JobInfo) -> str:
    what = job.params.get("topic") or f"topic {job.params.get('topic_id')}"
    lines = [f"job {job.id} ({job.kind}: {what}): {job.status.upper()}"]
    if job.started_at and job.finished_at:
        lines[0] += f" after {(job.finished_at - job.started_at).total_seconds():.0f}s"
    if job.progress:
        lines.append("latest steps:")
        lines += [f"  - {p.message}" for p in job.progress[-6:]]
    if job.status == "done" and job.topic_id:
        lines.append(f"Result: topic {job.topic_id}. Next: get_report({job.topic_id}) or ask({job.topic_id}, question).")
    elif job.status == "failed":
        lines.append(f"Failed: {job.error}")
    else:
        lines.append(f"Still {job.status}. Next: job_status({job.id}, wait_seconds=60).")
    return "\n".join(lines)


def describe_answer(answer: Answer | None, chat_id: int) -> str:
    if answer is None:
        return "No answer came back."
    if not answer.answered:
        return f"The papers don't answer this. {answer.missing or ''}".strip()
    text, sources = [], []
    for part in answer.parts:
        sentence = part.text.strip()
        if part.citation is not None:
            c = part.citation
            sources.append(f"[{len(sources) + 1}] {c.label}, {c.section}: \"{c.quote}\"")
            sentence += f" [{len(sources)}]"
        if part.flags:
            sentence += f" (warning: {'; '.join(part.flags)})"
        text.append(sentence)
    out = " ".join(text)
    if sources:
        out += "\n\nSources (quotes checked against the papers):\n" + "\n".join(sources)
    if answer.missing:
        out += f"\n\nNot covered by the papers: {answer.missing}"
    if answer.flags:
        out += "\n\nNotes: " + "; ".join(answer.flags)
    return out + f"\n\n(saved as chat {chat_id})"


def main() -> None:
    from app.common.logging import setup_logging
    from app.config import get_settings
    settings = get_settings()
    setup_logging(settings.log_level)             # basicConfig writes to stderr: stdout is the protocol
    build_server(research_tool=settings.mcp_start_research, ask_tool=settings.mcp_ask).run("stdio")


if __name__ == "__main__":
    main()
