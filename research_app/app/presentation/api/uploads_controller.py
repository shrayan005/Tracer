"""
Uploading a PDF to a topic (upload step 2).

The body IS the file (Content-Type: application/pdf), not a multipart form: one file per request, no extra
library, and we can stop reading the moment it passes the size limit. The browser sends it with
    fetch(`/api/topics/12/uploads?filename=${encodeURIComponent(file.name)}`,
          {method: "POST", body: file, headers: {"Content-Type": "application/pdf"}})
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse

from app.dependencies import get_job_service, get_upload_service, require_user_id
from app.domain.errors import FileTooLargeError
from app.domain.schemas import JobInfo, UploadInfo
from app.presentation.api.sse import keep_alive, retry_after, sse, stream
from app.services.job_service import ACTIVE, JobService
from app.services.upload_service import UploadService

router = APIRouter(prefix="/api/topics", tags=["uploads"])

PDF_BODY = {"requestBody": {"required": True,
                            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}}


async def read_limited(request: Request, max_bytes: int) -> bytes:
    """The request body, refused as soon as it passes max_bytes (a 2 GB upload never fills the memory).
    Content-Length is checked first, but it is only a claim: the counting while reading is the real limit."""
    too_large = FileTooLargeError(f"the file is larger than {max_bytes // (1024 * 1024)} MB")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise too_large
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > max_bytes:
            raise too_large
    return bytes(data)


@router.post("/{topic_id}/uploads", response_model=JobInfo, status_code=status.HTTP_202_ACCEPTED,
             openapi_extra=PDF_BODY)
async def upload_pdf(topic_id: int, request: Request, filename: str | None = Query(None, max_length=255),
                     uploads: UploadService = Depends(get_upload_service),
                     user_id: int = Depends(require_user_id)) -> JobInfo:
    """Store a PDF for this topic and queue the job that reads it. 413 too large, 400 not a PDF,
    404 not your topic, 409 upload limit reached, 429 daily LLM budget used up."""
    data = await read_limited(request, uploads.max_bytes)
    return await uploads.upload(user_id, topic_id, data, filename)


@router.get("/{topic_id}/uploads", response_model=list[UploadInfo])
async def list_uploads(topic_id: int, uploads: UploadService = Depends(get_upload_service),
                       user_id: int = Depends(require_user_id)) -> list[UploadInfo]:
    """The topic's uploaded PDFs, newest first: queued / running / failed (with why) / ready."""
    return await uploads.list(user_id, topic_id)


@router.get("/{topic_id}/uploads/events", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "event `job` (a JobInfo) for each of the topic's upload jobs that is "
                                            "queued or running, now and after every change; event `idle` when "
                                            "none is left (the stream then ends: close it); keep-alive comments "
                                            "in between"}})
async def upload_events(topic_id: int, uploads: UploadService = Depends(get_upload_service),
                        jobs: JobService = Depends(get_job_service),
                        user_id: int = Depends(require_user_id)) -> StreamingResponse:
    """Follow ALL of the topic's PDFs being read over ONE stream (Server-Sent Events), instead of asking
    GET /uploads again and again, or one stream per file (a browser allows only ~6 connections per server).
    404 before the stream starts if the topic is not yours; only your own jobs are ever sent. Ends with
    `idle` when nothing is being read, or after a minute (the browser then reconnects by itself)."""
    await uploads.list(user_id, topic_id)                       # the same ownership check as GET /uploads: 404
    updates = jobs.follow_uploads(user_id, topic_id)

    async def events() -> AsyncIterator[str]:
        yield retry_after(1000)
        latest: dict[int, JobInfo] = {}
        async for info in updates:
            if info is None:
                yield keep_alive()
                continue
            latest[info.id] = info
            yield sse("job", info)
        if not any(i.status in ACTIVE for i in latest.values()):
            yield sse("idle", {})                               # nothing left to follow: the browser closes

    return stream(events())


@router.delete("/{topic_id}/uploads/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_upload(topic_id: int, document_id: int, uploads: UploadService = Depends(get_upload_service),
                        user_id: int = Depends(require_user_id)) -> None:
    """Take an uploaded PDF out of the topic (409 while it is still being read)."""
    await uploads.remove(user_id, topic_id, document_id)
