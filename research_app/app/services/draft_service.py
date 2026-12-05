"""
The draft writer's service: what the API (and the worker) do with drafts. The AI work is in draft_pipeline.py.

    create          checks (topic yours + has results, prepared for questions, no other draft of it busy,
                    budget) -> a draft row (status "outlining") -> a "draft" job, stage "outline"
    update_outline  the user's edited outline (only while "outline_ready")
    start_writing   status "writing" -> a "draft" job, stage "write" (a retry after a failed write keeps the
                    sections that write finished, so only the rest are written again)
    rebuild_outline status "outlining" -> a "draft" job, stage "outline" again
    start_revising  a done draft, one section: status "revising" -> a "draft" job, stage "revise" (v2 item 7)
    run_stage       (in the worker) runs one pipeline stage; ANY failure marks the draft "failed", then re-raises
                    so the job fails too. A failed REVISE is different: the draft is still whole (the section is
                    only replaced when the revision passed), so it goes back to "done" with `error` set

Statuses:  outlining -> outline_ready -> writing -> done <-> revising;
           any failure -> failed (retry = rebuild / write again), except a revise (-> done, error set)
Another user's draft (or topic) looks exactly like a missing one (404), as everywhere else.
"""

import asyncio

from app.common.logging import get_logger
from app.common.tracing import span
from app.common.progress import Progress
from app.domain.errors import AllProvidersBusy, AppError, ConflictError, LlmError, NotFoundError, NotReadyError
from app.domain.schemas import DraftBrief, DraftInfo, DraftOutline, DraftRevision, DraftSummary
from app.repositories.document_repository import DocumentRepository
from app.repositories.draft_repository import DraftRepository
from app.repositories.models import Draft
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository

log = get_logger(__name__)
BUSY = ("outlining", "writing", "revising")     # a job is working on the draft: no edits, no second job
UNCHANGED = "the section is unchanged"
CLEARED = {"lead": [], "sections": [], "references": [], "stats": {}}     # the written text, reset before a stage


class DraftService:
    def __init__(self, unit_of_work: UnitOfWork, jobs, research, asker, pipeline):
        self.unit_of_work = unit_of_work
        self.jobs = jobs                 # JobService: budget, submit, a job's status
        self.research = research         # ResearchService: load() = the topic is yours and has results
        self.asker = asker               # AskService: readiness() = papers prepared for questions
        self.pipeline = pipeline         # DraftPipeline: the AI stages (run by the worker)

    # ---------- what users do ----------

    async def list(self, user_id: int, topic_id: int) -> list[DraftSummary]:
        """A topic's drafts, newest first (404 if the topic isn't yours)."""
        async with self.unit_of_work() as session:
            topic = await TopicRepository(session).get(topic_id)
            if topic is None or topic.user_id != user_id:
                raise NotFoundError(f"topic {topic_id} does not exist")
            rows = await DraftRepository(session).list_for_topic(user_id, topic_id)
            return [to_summary(d) for d in rows]

    async def create(self, topic_id: int, user_id: int, brief: DraftBrief) -> DraftInfo:
        """Start a draft: the checks in order (404/409, 409 not prepared, 409 busy, 429), then row + job."""
        await self.research.load(topic_id, user_id)                   # 404 not yours; 409 no results yet
        if (await self.asker.readiness(topic_id, user_id)).prepared == 0:
            raise NotReadyError("prepare the topic for questions first: the draft cites its passages")
        async with self.unit_of_work() as session:
            if any(d.status in BUSY for d in await DraftRepository(session).list_for_topic(user_id, topic_id)):
                raise ConflictError("a draft of this topic is already being outlined, written or revised: "
                                    "wait for it")
        await self.jobs.check_budget(user_id)                          # 429 before a row exists
        async with self.unit_of_work() as session:
            draft = await DraftRepository(session).create(user_id=user_id, topic_id=topic_id,
                                                          brief=brief.model_dump())
            draft_id = draft.id
        return await self._submit(draft_id, topic_id, user_id, "outline")

    async def get(self, draft_id: int, user_id: int) -> DraftInfo:
        draft = await self._owned(draft_id, user_id)
        if draft.status in BUSY and draft.job_id is not None:          # its job died (worker stopped)?
            job = await self.jobs.get(draft.job_id, user_id)
            if job.status == "failed":
                if draft.status == "revising":             # the draft's text is untouched: still done
                    await self._set(draft_id, status="done",
                                    error=f"the revision stopped ({job.error or 'the job stopped'}); {UNCHANGED}")
                else:
                    await self._mark_failed(draft_id, job.error or "the job stopped")
                draft = await self._owned(draft_id, user_id)
        info = to_info(draft)
        parts = [*info.lead, *(p for section in info.sections for p in section.parts)]
        if any(p.citation is not None and p.citation.document_id is None for p in parts):
            # written before the PDF viewer: fill each citation's document_id / pdf (not saved: cheap to redo)
            from app.services.ask_service import fill_documents          # (ask_service imports a lot)
            async with self.unit_of_work() as session:
                await fill_documents(DocumentRepository(session), user_id, parts)
        return info

    async def update_outline(self, draft_id: int, user_id: int, outline: DraftOutline) -> DraftInfo:
        """Save the user's edits (renamed, reordered, added or deleted sections) before writing."""
        draft = await self._owned(draft_id, user_id)
        if draft.status != "outline_ready":
            raise ConflictError(f"the outline can only be edited when it is ready (the draft is {draft.status})")
        async with self.unit_of_work() as session:
            await DraftRepository(session).update(draft_id, outline=outline.model_dump(), title=outline.title)
        return await self.get(draft_id, user_id)

    async def start_writing(self, draft_id: int, user_id: int) -> DraftInfo:
        """Write the draft from its outline (also the retry after a failed write)."""
        draft = await self._owned(draft_id, user_id)
        if not (draft.status == "outline_ready" or (draft.status == "failed" and draft.outline)):
            raise ConflictError(f"a draft can be written only when its outline is ready (it is {draft.status})")
        await self.jobs.check_budget(user_id)
        # a retry after a failed write keeps the sections that write finished (fully checked): the pipeline
        # writes only the others. A first write starts from nothing.
        keep = {"sections": draft.sections or []} if draft.status == "failed" else {}
        await self._set(draft_id, status="writing", error=None, **{**CLEARED, **keep})
        return await self._submit(draft_id, draft.topic_id, user_id, "write")

    async def rebuild_outline(self, draft_id: int, user_id: int) -> DraftInfo:
        """Build the outline again (a fresh start; also the retry after a failed outline)."""
        draft = await self._owned(draft_id, user_id)
        if draft.status in BUSY:
            raise ConflictError(f"the draft is {draft.status}: wait for it to finish")
        await self.jobs.check_budget(user_id)
        await self._set(draft_id, status="outlining", error=None, **CLEARED)
        return await self._submit(draft_id, draft.topic_id, user_id, "outline")

    async def start_revising(self, draft_id: int, user_id: int, key: str, request: DraftRevision) -> DraftInfo:
        """Rewrite ONE section of a done draft (expand, simplify, shorten, more technical, or the user's words).
        409 unless done; 404 for a section the draft does not have; 429 over budget."""
        draft = await self._owned(draft_id, user_id)
        if draft.status != "done":
            raise ConflictError(f"a section can be revised only when the draft is done (it is {draft.status})")
        if not any(s.get("key") == key for s in draft.sections or []):
            raise NotFoundError(f"draft {draft_id} has no section {key}")
        await self.jobs.check_budget(user_id)
        await self._set(draft_id, status="revising", error=None)
        custom = " ".join(request.custom.split())[:300] if request.custom else None
        return await self._submit(draft_id, draft.topic_id, user_id, "revise",
                                  section=key, instruction=request.instruction, custom=custom)

    async def delete(self, draft_id: int, user_id: int) -> None:
        draft = await self._owned(draft_id, user_id)
        if draft.status in BUSY:
            raise ConflictError(f"the draft is {draft.status}: wait for it to finish before deleting it")
        async with self.unit_of_work() as session:
            row = await DraftRepository(session).get(draft_id)
            if row is not None:
                await DraftRepository(session).delete(row)

    # ---------- what the worker does ----------

    async def run_stage(self, draft_id: int, stage: str, progress: Progress, section: str | None = None,
                        instruction: str | None = None, custom: str | None = None) -> None:
        """One pipeline stage ("outline", "write" or "revise"; a revise also gets the section key and the
        instruction). Any failure: the draft is marked failed (a revise: back to done, error set), then
        re-raised so the job fails too."""
        try:
            if stage == "outline":
                with span("draft outline", draft_id=draft_id):
                    await self.pipeline.build_outline(draft_id, progress)
            elif stage == "write":
                with span("draft write", draft_id=draft_id):
                    await self.pipeline.write(draft_id, progress)
            elif stage == "revise":
                with span("draft revise", draft_id=draft_id, section=section or ""):
                    await self.pipeline.revise(draft_id, section, instruction, custom, progress)
            else:
                raise ValueError(f"unknown draft stage {stage!r}")
        except asyncio.CancelledError:                     # the job's time limit, or the worker is shutting down
            stopped = "stopped: the draft took too long or the worker was shut down"
            await self._mark_failed(draft_id, f"{stopped}; {UNCHANGED}" if stage == "revise" else stopped, stage)
            raise
        except Exception as e:                             # noqa: BLE001 (re-raised: the job fails too)
            await self._mark_failed(draft_id, friendly(e, stage), stage)
            raise

    # ---------- helpers ----------

    async def _owned(self, draft_id: int, user_id: int) -> Draft:
        async with self.unit_of_work() as session:
            draft = await DraftRepository(session).get(draft_id)
        if draft is None or draft.user_id != user_id:
            raise NotFoundError(f"draft {draft_id} does not exist")
        return draft

    async def _set(self, draft_id: int, **fields) -> None:
        async with self.unit_of_work() as session:
            await DraftRepository(session).update(draft_id, **fields)

    async def _mark_failed(self, draft_id: int, error: str, stage: str | None = None) -> None:
        # a revise only replaces its section when it succeeded: on failure the draft is still the done draft
        status = "done" if stage == "revise" else "failed"
        try:
            await self._set(draft_id, status=status, error=error)
        except Exception:                                  # noqa: BLE001 (never hide the original failure)
            log.exception("draft %s: could not mark it failed", draft_id)

    async def _submit(self, draft_id: int, topic_id: int, user_id: int, stage: str, **extra) -> DraftInfo:
        """Queue the job for one stage and remember it on the draft. If it can't be queued: draft failed (a
        revise: back to done). `extra`: the revise's section, instruction and custom text (job params)."""
        try:
            job = await self.jobs.submit("draft", {"draft_id": draft_id, "topic_id": topic_id, "stage": stage,
                                                   **extra}, user_id)
        except Exception as e:
            await self._mark_failed(draft_id, f"could not start the job: {e}", stage)
            raise
        await self._set(draft_id, job_id=job.id)
        return await self.get(draft_id, user_id)


def friendly(error: Exception, stage: str) -> str:
    """An error message meant for users (raw provider messages are not)."""
    if isinstance(error, AllProvidersBusy):                # circuit breaker: which provider is free again when
        message = error.user_message
    elif isinstance(error, LlmError):
        message = "the AI service is busy or unavailable right now; please try again in a minute"
    elif isinstance(error, AppError):
        message = str(error)
    else:
        log.error("draft stage %s failed: %s: %s", stage, type(error).__name__, error)
        doing = {"outline": "building the outline", "revise": "revising the section"}.get(stage, "writing the draft")
        message = f"something went wrong while {doing}; please try again"
    return f"could not revise the section: {message} ({UNCHANGED})" if stage == "revise" else message


def to_info(draft: Draft) -> DraftInfo:
    """A drafts row -> DraftInfo (pydantic turns the JSONB dicts back into the schemas)."""
    return DraftInfo(id=draft.id, topic_id=draft.topic_id, status=draft.status, brief=draft.brief,
                     title=draft.title, perspectives=draft.perspectives or [], outline=draft.outline,
                     lead=draft.lead or [], sections=draft.sections or [], references=draft.references or [],
                     stats=draft.stats or {}, job_id=draft.job_id, error=draft.error,
                     created_at=draft.created_at, updated_at=draft.updated_at)


def to_summary(draft: Draft) -> DraftSummary:
    return DraftSummary(id=draft.id, topic_id=draft.topic_id, status=draft.status,
                        type=DraftBrief.model_validate(draft.brief).type, title=draft.title,
                        created_at=draft.created_at, updated_at=draft.updated_at)
