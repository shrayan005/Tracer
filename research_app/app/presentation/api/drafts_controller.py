"""The draft writer (see docs/draft_writer_contract.md): start a draft, edit its outline, write it, download it.
The AI work runs in the worker as 'draft' jobs: follow them with GET /api/jobs/{job_id}/events, then GET the
draft again."""

from fastapi import APIRouter, Depends, Response, status

from app.dependencies import get_draft_service, require_user_id
from app.domain.errors import ConflictError
from app.domain.schemas import DraftBrief, DraftInfo, DraftOutline, DraftRevision, DraftSummary
from app.presentation.draft_export import to_docx, to_markdown
from app.presentation.report_markdown import slugify
from app.services.draft_service import DraftService

router = APIRouter(prefix="/api", tags=["drafts"])
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/topics/{topic_id}/drafts", response_model=list[DraftSummary])
async def list_drafts(topic_id: int, drafts: DraftService = Depends(get_draft_service),
                      user_id: int = Depends(require_user_id)) -> list[DraftSummary]:
    """A topic's drafts, newest first."""
    return await drafts.list(user_id, topic_id)


@router.post("/topics/{topic_id}/drafts", response_model=DraftInfo, status_code=status.HTTP_202_ACCEPTED)
async def create_draft(topic_id: int, brief: DraftBrief, drafts: DraftService = Depends(get_draft_service),
                       user_id: int = Depends(require_user_id)) -> DraftInfo:
    """Start a draft: its outline is built by a background job (`job_id`). 409 if the topic has no results,
    isn't prepared for questions, or already has a draft being outlined/written; 429 if over budget."""
    return await drafts.create(topic_id, user_id, brief)


@router.get("/drafts/{draft_id}", response_model=DraftInfo)
async def get_draft(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                    user_id: int = Depends(require_user_id)) -> DraftInfo:
    return await drafts.get(draft_id, user_id)


@router.put("/drafts/{draft_id}/outline", response_model=DraftInfo)
async def update_outline(draft_id: int, outline: DraftOutline, drafts: DraftService = Depends(get_draft_service),
                         user_id: int = Depends(require_user_id)) -> DraftInfo:
    """Save your edited outline (only while it is 'outline_ready')."""
    return await drafts.update_outline(draft_id, user_id, outline)


@router.post("/drafts/{draft_id}/outline", response_model=DraftInfo, status_code=status.HTTP_202_ACCEPTED)
async def rebuild_outline(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                          user_id: int = Depends(require_user_id)) -> DraftInfo:
    """Build the outline again, as a new job (409 while the draft is being outlined or written)."""
    return await drafts.rebuild_outline(draft_id, user_id)


@router.post("/drafts/{draft_id}/write", response_model=DraftInfo, status_code=status.HTTP_202_ACCEPTED)
async def write_draft(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                      user_id: int = Depends(require_user_id)) -> DraftInfo:
    """Write the draft from its outline, as a job (409 unless the outline is ready, or a write failed)."""
    return await drafts.start_writing(draft_id, user_id)


@router.post("/drafts/{draft_id}/sections/{key}/revise", response_model=DraftInfo,
             status_code=status.HTTP_202_ACCEPTED)
async def revise_section(draft_id: int, key: str, request: DraftRevision,
                         drafts: DraftService = Depends(get_draft_service),
                         user_id: int = Depends(require_user_id)) -> DraftInfo:
    """Rewrite ONE section of a done draft (expand, simplify, shorten, more technical, or `custom` words), as a
    job (`job_id`; the draft is 'revising' meanwhile). 409 unless the draft is done; 404 for an unknown section;
    429 if over budget. If the revision fails, the draft is 'done' again with its old section and `error` set."""
    return await drafts.start_revising(draft_id, user_id, key, request)


@router.delete("/drafts/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_draft(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                       user_id: int = Depends(require_user_id)) -> None:
    await drafts.delete(draft_id, user_id)


async def _finished(drafts: DraftService, draft_id: int, user_id: int) -> DraftInfo:
    draft = await drafts.get(draft_id, user_id)
    if draft.status != "done":
        raise ConflictError(f"the draft is {draft.status}: it can be downloaded when it is done")
    return draft


def _attachment(draft: DraftInfo, extension: str) -> dict[str, str]:
    name = f"{draft.id}-{slugify(draft.title or 'draft')}.{extension}"
    return {"Content-Disposition": f'attachment; filename="{name}"'}


@router.get("/drafts/{draft_id}/export.md", response_class=Response,
            responses={200: {"content": {"text/markdown": {}}, "description": "the draft as a Markdown file"}})
async def export_markdown(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                          user_id: int = Depends(require_user_id)) -> Response:
    draft = await _finished(drafts, draft_id, user_id)
    return Response(to_markdown(draft), media_type="text/markdown; charset=utf-8",
                    headers=_attachment(draft, "md"))


@router.get("/drafts/{draft_id}/export.docx", response_class=Response,
            responses={200: {"content": {DOCX: {}}, "description": "the draft as a Word file"}})
async def export_docx(draft_id: int, drafts: DraftService = Depends(get_draft_service),
                      user_id: int = Depends(require_user_id)) -> Response:
    draft = await _finished(drafts, draft_id, user_id)
    return Response(to_docx(draft), media_type=DOCX, headers=_attachment(draft, "docx"))
