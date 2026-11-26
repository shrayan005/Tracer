"""Uploading a PDF: the checks and the HTTP endpoint (step 2), the metadata helpers (step 3). No database."""

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.dependencies import get_upload_service, require_user_id
from app.domain.errors import ConflictError, FileTooLargeError, InvalidInputError, NotFoundError
from app.domain.schemas import JobInfo, UploadInfo, UploadMetadata
from app.main import app
from app.services.upload_processor import clean_metadata, front_text, title_from_filename
from app.services.upload_service import check_pdf, clean_filename

NOW = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
ME = 1
PDF = b"%PDF-1.7\n triceps study"


# ---------- the checks ----------

def test_check_pdf_accepts_a_pdf():
    check_pdf(PDF, max_bytes=1000)


@pytest.mark.parametrize("data, message", [(b"", "empty"), (b"<html>not a pdf</html>", "not a PDF"),
                                           (b"MZ\x90\x00 an .exe renamed to .pdf", "not a PDF")])
def test_check_pdf_refuses_what_is_not_a_pdf(data, message):
    with pytest.raises(InvalidInputError, match=message):
        check_pdf(data, max_bytes=1000)


def test_check_pdf_refuses_too_large():
    with pytest.raises(FileTooLargeError):
        check_pdf(PDF + b"x" * 100, max_bytes=50)


@pytest.mark.parametrize("raw, shown", [
    ("my paper.pdf", "my paper.pdf"),
    ("C:\\Users\\ana\\docs\\study.pdf", "study.pdf"),           # Windows path: only the name is kept
    ("../../etc/passwd", "passwd"),                             # never a path (and never USED as one)
    ("bad\x00name\n.pdf", "badname.pdf"),                       # control characters removed
    ("", None), (None, None), ("   ", None),
    ("a" * 300 + ".pdf", "a" * 255),
])
def test_clean_filename(raw, shown):
    assert clean_filename(raw) == shown


# ---------- the endpoint ----------

class FakeUploads:
    max_bytes = 100

    def __init__(self):
        self.received = []

    async def upload(self, user_id, topic_id, data, filename=None):
        if topic_id != 12:
            raise NotFoundError(f"topic {topic_id} does not exist")
        check_pdf(data, self.max_bytes)
        self.received.append((user_id, topic_id, data, filename))
        return JobInfo(id=30, kind="upload", status="queued", created_at=NOW,
                       params={"topic_id": topic_id, "document_id": 4, "filename": filename})

    async def list(self, user_id, topic_id):
        if topic_id != 12:
            raise NotFoundError(f"topic {topic_id} does not exist")
        return [UploadInfo(document_id=4, filename="study.pdf", status="ready", job_id=30, paper_id=900,
                           title="Triceps EMG", label="(Ji et al., 2021)", size_bytes=2048, created_at=NOW)]

    async def remove(self, user_id, topic_id, document_id):
        if document_id == 5:
            raise ConflictError("this PDF is still being read: remove it when that has finished")
        if topic_id != 12 or document_id != 4:
            raise NotFoundError("this upload does not exist")
        self.received.append(("removed", document_id))


@pytest.fixture
async def client():
    uploads = FakeUploads()
    app.dependency_overrides.update({get_upload_service: lambda: uploads, require_user_id: lambda: ME})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.uploads = uploads
        yield c
    app.dependency_overrides.clear()


async def test_upload_queues_a_job(client):
    r = await client.post("/api/topics/12/uploads", params={"filename": "study.pdf"}, content=PDF,
                          headers={"Content-Type": "application/pdf"})
    assert r.status_code == 202
    assert r.json()["kind"] == "upload" and r.json()["status"] == "queued"
    assert client.uploads.received == [(ME, 12, PDF, "study.pdf")]


async def test_upload_not_a_pdf_is_400(client):
    r = await client.post("/api/topics/12/uploads", content=b"hello")
    assert r.status_code == 400 and "not a PDF" in r.json()["detail"]


async def test_upload_too_large_is_413_and_stops_reading(client):
    r = await client.post("/api/topics/12/uploads", content=PDF + b"x" * 500)
    assert r.status_code == 413
    assert client.uploads.received == []                        # the service never saw it


async def test_upload_too_large_without_content_length_is_413(client):
    async def chunks():                                         # streamed: no Content-Length header
        for _ in range(10):
            yield b"%PDF-" + b"x" * 30
    r = await client.post("/api/topics/12/uploads", content=chunks())
    assert r.status_code == 413


async def test_upload_to_someone_elses_topic_is_404(client):
    r = await client.post("/api/topics/99/uploads", content=PDF)
    assert r.status_code == 404


async def test_list_uploads(client):
    r = await client.get("/api/topics/12/uploads")
    assert r.status_code == 200 and r.json()[0]["status"] == "ready" and r.json()[0]["label"] == "(Ji et al., 2021)"
    assert (await client.get("/api/topics/99/uploads")).status_code == 404


async def test_remove_upload(client):
    assert (await client.delete("/api/topics/12/uploads/4")).status_code == 204
    assert client.uploads.received == [("removed", 4)]
    assert (await client.delete("/api/topics/12/uploads/5")).status_code == 409     # still being read
    assert (await client.delete("/api/topics/12/uploads/6")).status_code == 404


async def test_upload_needs_login():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/topics/12/uploads", content=PDF)
    assert r.status_code == 401


# ---------- the metadata helpers (upload step 3) ----------


def test_title_from_filename():
    assert title_from_filename("triceps_study-2021.PDF") == "triceps study 2021"
    assert title_from_filename(None) is None and title_from_filename(".pdf") is None


def test_front_text_keeps_headings_and_stops_at_the_limit():
    sections = [SimpleNamespace(title="Triceps EMG in older men", text="Ana Ji, Ben Lo"),
                SimpleNamespace(title=None, text="x" * 5000), SimpleNamespace(title="Methods", text="never")]
    front = front_text(sections, limit=100)
    assert front.startswith("Triceps EMG in older men\nAna Ji, Ben Lo") and len(front) == 100
    assert "Methods" not in front


def test_clean_metadata_drops_impossible_years_and_empties():
    meta = UploadMetadata(title="  Triceps \n EMG  ", authors=["Ji, A.", " ", ""], year=3024, venue="  ")
    clean = clean_metadata(meta, "fallback")
    assert clean == UploadMetadata(title="Triceps EMG", authors=["Ji, A."], year=None, venue=None)
    assert clean_metadata(UploadMetadata(title="   "), "from file").title == "from file"
    assert clean_metadata(UploadMetadata(title="T", year=2021), "f").year == 2021
