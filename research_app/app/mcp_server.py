"""
Tracer as an MCP server (1 Dec 2026): any MCP client (Claude Code, Claude Desktop, another agent) can research
topics and ask questions answered with checked quotes, using the same services as the web app and the CLI.

    python -m app.mcp_server                    # stdio: the client starts this process and talks over stdin/stdout

MCP in three words:
    tool       a function the AGENT decides to call (search, ask, start a research). Its type hints become the
               JSON schema the agent sees, its docstring the description it reads to decide when to call it.
    resource   data the CLIENT/user can attach as context, addressed by a URI (here: a topic's report).
    transport  how messages travel: stdio (a local child process) now; streamable HTTP later (needs a login).

Who is asking: over stdio the server runs on YOUR machine as the CLI's local user (the same trust as
`python -m app.cli`): every LLM call counts toward that user's daily budget, and only that user's topics are
visible. stdout carries the protocol, so logs go to stderr (never print() here).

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
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from app.common.logging import get_logger
from app.domain.errors import AppError
from app.domain.schemas import Answer, JobInfo
from app.integrations.llm.run_context import user_scope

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


def build_server(services: Services | None = None) -> MCPServer:
    state: dict[str, Services] = {}

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        state["s"] = services or real_services()
        try:
            yield
        finally:
            if state["s"].close is not None:
                await state["s"].close()          # DB, Redis and HTTP connections, before the event loop ends

    server = MCPServer(name="tracer", title="Tracer research", instructions=INSTRUCTIONS, lifespan=lifespan)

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
            return "No topics yet. Start one with start_research(topic)."
        lines = [f"topic {t.id}: {t.query} · {t.papers} papers · {t.created_at:%Y-%m-%d}"
                 + ("" if t.has_results else " · no results (still running or failed)")
                 for t in topics]
        return "\n".join(lines) + "\n\nNext: get_report(topic_id) or ask(topic_id, question)."

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=True, idempotent_hint=False))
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

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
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
    setup_logging(get_settings().log_level)       # basicConfig writes to stderr: stdout is the protocol
    build_server().run("stdio")


if __name__ == "__main__":
    main()
