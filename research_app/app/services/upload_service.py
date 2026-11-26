"""
Uploads (upload step 2): a user's own PDF, added to one of their topics (option A).

The request only CHECKS and STORES the file; reading it happens later in the worker (an 'upload' job),
because PDFs are untrusted and slow to parse. Checked in this order, cheapest first:

    size     over UPLOAD_MAX_MB -> 413 (the controller already stops reading the body at the limit)
    pdf      the bytes must start with %PDF- (a filename or Content-Type is only a claim) -> 400
    topic    must be yours: another user's topic looks exactly like a missing one -> 404
    quota    at most UPLOAD_MAX_PER_USER files per user -> 409
    budget   the daily LLM budget, BEFORE anything is stored -> 429

Stored like downloads: the file is named by its SHA-256, so the same PDF uploaded twice (or by two users)
is kept once on disk. Each user still gets their OWN private Paper for it (built by the job, step 3), so
one user's edits or deletion never touch another user's copy.

Listing (step 4): a topic's uploads come from its upload JOBS (the newest per file): queued / running /
failed (with the reason) / ready (with the paper). Removing (step 4) takes the paper out of the topic; when
no topic of the user has it any more, the private paper (and its passages) and the user's link go too, and
the file itself once nobody else has uploaded it.
"""

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.common.logging import get_logger
from app.domain.errors import ConflictError, FileTooLargeError, InvalidInputError, NotFoundError
from app.domain.schemas import JobInfo, UploadInfo
from app.integrations.storage.file_storage import FileStorage, make_key, sha256_of
from app.repositories.document_repository import DocumentRepository
from app.repositories.job_repository import JobRepository
from app.repositories.models import Document, Paper, TopicPaper, UserDocument
from app.repositories.paper_repository import to_record
from app.repositories.topic_repository import TopicRepository
from app.services.citations import in_text
from app.services.discovery_service import UnitOfWork

log = get_logger(__name__)
PDF_MAGIC = b"%PDF-"            # every real PDF starts with these 5 bytes


def check_pdf(data: bytes, max_bytes: int) -> None:
    if len(data) > max_bytes:
        raise FileTooLargeError(f"the file is larger than {max_bytes // (1024 * 1024)} MB")
    if not data.startswith(PDF_MAGIC):
        raise InvalidInputError("this is not a PDF file" if data else "the file is empty")


def clean_filename(name: str | None) -> str | None:
    """Only for SHOWING the user which file it was; never used as a path (the key is the SHA-256).
    'C:\\docs\\my paper.pdf' -> 'my paper.pdf'; invisible control characters removed; at most 255 chars."""
    if not name:
        return None
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    return name[:255] or None


class UploadService:
    def __init__(self, storage: FileStorage, unit_of_work: UnitOfWork, jobs, *, max_bytes: int,
                 max_per_user: int):
        self.storage = storage
        self.unit_of_work = unit_of_work
        self.jobs = jobs                        # JobService: check_budget + submit
        self.max_bytes = max_bytes
        self.max_per_user = max_per_user

    async def upload(self, user_id: int, topic_id: int, data: bytes, filename: str | None = None) -> JobInfo:
        """Check, store the file, link it to the user, and queue an 'upload' job. Returns the queued job."""
        check_pdf(data, self.max_bytes)
        name = clean_filename(filename)
        async with self.unit_of_work() as session:
            await self._own_topic(session, user_id, topic_id)
            if await DocumentRepository(session).count_for_user(user_id) >= self.max_per_user:
                raise ConflictError(f"you have reached the limit of {self.max_per_user} uploaded files")
        await self.jobs.check_budget(user_id)

        sha = sha256_of(data)
        key = make_key(sha, "pdf")
        await self.storage.save(key, data)      # file first: a row never points at a missing file
        document_id = await self._record(user_id, sha, key, len(data), name)
        log.info("user %d uploaded document %d (%d KB) to topic %d", user_id, document_id, len(data) // 1024,
                 topic_id)
        return await self.jobs.submit("upload", {"topic_id": topic_id, "document_id": document_id,
                                                 "filename": name}, user_id)

    async def list(self, user_id: int, topic_id: int) -> list[UploadInfo]:
        """The topic's uploads, newest first, each with how far reading it got."""
        async with self.unit_of_work() as session:
            await self._own_topic(session, user_id, topic_id)
            documents = DocumentRepository(session)
            seen: set[int] = set()
            uploads = []
            for job in await JobRepository(session).uploads(user_id, topic_id):
                document_id = int(job.params["document_id"])
                if document_id in seen:                          # an older try of the same file
                    continue
                seen.add(document_id)
                link = await documents.get_link(user_id, document_id)
                document = await documents.get(document_id)
                if link is None or document is None:             # removed
                    continue
                paper = await session.get(Paper, link.paper_id) if link.paper_id else None
                in_topic = await session.get(TopicPaper, (topic_id, paper.id)) if paper is not None else None
                if in_topic is None:
                    paper = None                                 # not (or no longer) in THIS topic
                status = {"done": "ready"}.get(job.status, job.status)
                if status == "ready" and paper is None:          # removed from this topic, kept in another
                    continue
                uploads.append(UploadInfo(
                    document_id=document_id, filename=link.original_filename, status=status, job_id=job.id,
                    error=job.error, paper_id=paper.id if paper else None, rank=in_topic.rank if paper else None,
                    title=paper.title if paper else None,
                    authors=list(paper.authors or []) if paper else [], year=paper.year if paper else None,
                    venue=paper.venue if paper else None, label=in_text(to_record(paper)) if paper else None,
                    abstract=paper.abstract if paper else None,
                    pages=document.page_count, ocr=document.ocr, size_bytes=document.size_bytes,
                    created_at=link.created_at))
            return uploads

    async def remove(self, user_id: int, topic_id: int, document_id: int) -> None:
        """Take an upload out of a topic (see the module docstring for what else goes with it)."""
        file_to_delete = None
        async with self.unit_of_work() as session:
            await self._own_topic(session, user_id, topic_id)
            documents = DocumentRepository(session)
            link = await documents.get_link(user_id, document_id)
            jobs = [j for j in await JobRepository(session).uploads(user_id, topic_id)
                    if int(j.params["document_id"]) == document_id]
            if link is None or not jobs:
                raise NotFoundError("this upload does not exist")
            if jobs[0].status in ("queued", "running"):
                raise ConflictError("this PDF is still being read: remove it when that has finished")
            if link.paper_id is not None:
                await session.execute(delete(TopicPaper).where(TopicPaper.topic_id == topic_id,
                                                               TopicPaper.paper_id == link.paper_id))
                synthesis = await TopicRepository(session).get_synthesis(topic_id)
                if synthesis is not None:                        # connections that used it no longer hold
                    synthesis.connections = [c for c in synthesis.connections
                                             if all(m.get("paper") != link.paper_id for m in c.get("members", []))]
                still_used = await session.scalar(select(func.count()).select_from(TopicPaper)
                                                  .where(TopicPaper.paper_id == link.paper_id))
                if still_used:                                   # the user has it in another topic: keep it
                    return
                paper = await session.get(Paper, link.paper_id)
                if paper is not None and paper.owner_user_id == user_id:
                    await session.delete(paper)                  # its passages go with it (cascade)
            await session.delete(link)
            await session.flush()
            others = await session.scalar(select(func.count()).select_from(UserDocument)
                                          .where(UserDocument.document_id == document_id))
            document = await documents.get(document_id)
            if document is not None and not others and document.origin == "upload" and document.paper_id is None:
                file_to_delete = document.storage_key
                await session.delete(document)                   # its sections go with it (cascade)
        if file_to_delete:                                       # after the commit: the row is really gone
            await self.storage.delete(file_to_delete)
        log.info("user %d removed upload %d from topic %d", user_id, document_id, topic_id)

    @staticmethod
    async def _own_topic(session, user_id: int, topic_id: int) -> None:
        topic = await TopicRepository(session).get(topic_id)
        if topic is None or topic.user_id != user_id:
            raise NotFoundError(f"topic {topic_id} does not exist")

    async def _record(self, user_id: int, sha: str, key: str, size: int, name: str | None) -> int:
        """The Document row (shared by everyone with the same bytes) + this user's link to it.
        Two users uploading the same NEW file at the same instant: one insert loses on the unique sha256;
        the second try then finds the winner's row."""
        for attempt in (1, 2):
            try:
                async with self.unit_of_work() as session:
                    documents = DocumentRepository(session)
                    document = await documents.get_by_sha256(sha)
                    if document is None:
                        document = await documents.add(Document(
                            sha256=sha, storage_key=key, content_type="application/pdf", size_bytes=size,
                            origin="upload", status="stored"))
                    await documents.link_user(user_id, document.id, original_filename=name)
                    return document.id
            except IntegrityError:
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")
