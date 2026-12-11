"""
The PDF viewer against the real Postgres (rolled back) and a temporary folder: who may open a stored PDF, the HTTP
headers pdf.js relies on, path safety, locating a quote, and citations that know their PDF.

World: Ana owns topic A (paper Q with a PDF, paper X with only JATS XML); Ben owns topic B (paper P with a PDF) and
uploaded his own PDF into it. Ana must not open Ben's upload nor P's PDF (P is not in any topic of hers).
"""

from contextlib import asynccontextmanager

import httpx
import pymupdf
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.dependencies import get_pdf_view_service, require_user_id
from app.domain.errors import NotFoundError
from app.domain.schemas import AnswerSentence
from app.integrations.storage.file_storage import LocalFileStorage, make_key, sha256_of
from app.main import app
from app.repositories.document_repository import DocumentRepository
from app.repositories.models import Document, Paper, UserDocument
from app.repositories.topic_repository import TopicRepository
from app.repositories.user_repository import UserRepository
from app.services.ask_service import Checker, fill_documents
from app.services.pdf_view_service import PdfViewService
from app.services.retrieval_service import Hit

pytestmark = pytest.mark.integration


def make_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((40, 80), text, fontsize=10)
    return doc.tobytes()


@pytest.fixture
async def session():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        db = AsyncSession(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
        yield db
        await db.close()
        await transaction.rollback()
    await engine.dispose()


class FakeCache:
    def __init__(self):
        self.values, self.asked = {}, []

    async def get(self, key):
        self.asked.append(key)
        return self.values.get(key)

    async def put(self, key, value):
        self.values[key] = value


class World:
    pass


@pytest.fixture
async def world(session, tmp_path):
    w = World()
    users, topics = UserRepository(session), TopicRepository(session)
    w.ana = await users.get_or_create("ana-viewer@example.com")
    w.ben = await users.get_or_create("ben-viewer@example.com")
    w.topic_a = await topics.create("caffeine", user_id=w.ana.id)
    w.topic_b = await topics.create("sleep", user_id=w.ben.id)
    storage = LocalFileStorage(tmp_path)

    async def paper(title, topic, owner=None):
        row = Paper(title=title, owner_user_id=owner)
        session.add(row)
        await session.flush()
        await topics.link_paper(topic.id, row.id, [])
        return row

    async def document(data, paper_id=None, origin="open_access", kind="pdf"):
        sha = sha256_of(data)
        key = make_key(sha, kind)
        await storage.save(key, data)
        row = Document(sha256=sha, storage_key=key, content_type=f"application/{kind}", size_bytes=len(data),
                       origin=origin, paper_id=paper_id, status="extracted", page_count=1)
        session.add(row)
        await session.flush()
        return row

    w.q = await paper("Caffeine and cycling", w.topic_a)
    w.x = await paper("Caffeine in PMC", w.topic_a)
    w.p = await paper("Sleep and caffeine", w.topic_b)
    w.q_pdf = await document(make_pdf("Caffeine improved time trial performance by three percent."), w.q.id)
    w.x_xml = await document(b"<article><body>jats</body></article>", w.x.id, kind="xml")
    w.p_pdf = await document(make_pdf("Sleep was shorter after an evening dose of caffeine."), w.p.id)
    w.ben_paper = await paper("Ben's own study", w.topic_b, owner=w.ben.id)
    w.upload = await document(make_pdf("Ben's private notes on caffeine and sleep."), origin="upload")
    session.add(UserDocument(user_id=w.ben.id, document_id=w.upload.id, original_filename="Bén's \"notes\";.pdf",
                             paper_id=w.ben_paper.id))
    await session.flush()

    @asynccontextmanager
    async def unit_of_work():
        yield session
        await session.flush()

    w.cache = FakeCache()
    w.viewer = PdfViewService(unit_of_work, storage, w.cache, timeout_s=30)
    w.storage, w.tmp = storage, tmp_path
    return w


@pytest.fixture
async def client(world):
    who = {"user": world.ana.id}
    app.dependency_overrides.update({get_pdf_view_service: lambda: world.viewer, require_user_id: lambda: who["user"]})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.who = who
        yield c
    app.dependency_overrides.clear()


# ---------- who may open a PDF ----------

async def test_the_owner_of_a_topic_with_the_paper_gets_the_pdf_with_safe_headers(client, world):
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert r.headers["etag"] == f'"{world.q_pdf.sha256}"'
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-disposition"].startswith(f'inline; filename="paper-{world.q.id}.pdf"')


async def test_a_user_cannot_open_another_users_upload(client, world):
    assert (await client.get(f"/api/documents/{world.upload.id}/pdf")).status_code == 404          # Ana
    r = await client.post(f"/api/documents/{world.upload.id}/locate", json={"quote": "private notes on caffeine"})
    assert r.status_code == 404 and world.cache.asked == []        # refused before the cache is even asked
    client.who["user"] = world.ben.id
    r = await client.get(f"/api/documents/{world.upload.id}/pdf")
    assert r.status_code == 200
    disposition = r.headers["content-disposition"]                 # his own file name, made safe
    assert disposition.startswith('inline; filename="Ben_s _notes_.pdf"; ')           # ASCII, no quotes or ";"
    assert disposition.count('"') == 2 and "filename*=UTF-8''B%C3%A9n%27s%20%22notes%22%3B.pdf" in disposition


async def test_a_paper_pdf_from_a_topic_you_do_not_own_is_not_found(client, world):
    assert (await client.get(f"/api/documents/{world.p_pdf.id}/pdf")).status_code == 404           # Ana
    client.who["user"] = world.ben.id
    assert (await client.get(f"/api/documents/{world.p_pdf.id}/pdf")).status_code == 200
    assert (await client.get(f"/api/documents/{world.q_pdf.id}/pdf")).status_code == 404           # Ben, Ana's


async def test_invalid_document_ids(client, world):
    assert (await client.get("/api/documents/999999999/pdf")).status_code == 404
    assert (await client.get(f"/api/documents/{world.x_xml.id}/pdf")).status_code == 404    # XML: not a PDF
    for bad in ("0", "-1", "abc", str(2**40), "1.5"):
        assert (await client.get(f"/api/documents/{bad}/pdf")).status_code == 422, bad
    assert (await client.post("/api/documents/999999999/locate", json={"quote": "x"})).status_code == 404
    assert (await client.post(f"/api/documents/{world.q_pdf.id}/locate", json={"quote": ""})).status_code == 422


async def test_the_file_path_comes_only_from_the_stored_sha256(client, world, session, tmp_path):
    secret = tmp_path.parent / "secret.pdf"
    secret.write_bytes(b"%PDF secret")
    world.q_pdf.storage_key = "../secret.pdf"           # a tampered storage_key is never used as a path
    await session.flush()
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf")
    assert r.status_code == 200 and r.content == await world.storage.read(make_key(world.q_pdf.sha256, "pdf"))
    world.q_pdf.sha256 = "../../secret"                  # a sha256 that isn't 64 hex characters: no file at all
    await session.flush()
    assert (await client.get(f"/api/documents/{world.q_pdf.id}/pdf")).status_code == 404


async def test_a_stored_file_that_went_missing_is_a_404(client, world):
    await world.storage.delete(make_key(world.q_pdf.sha256, "pdf"))
    assert (await client.get(f"/api/documents/{world.q_pdf.id}/pdf")).status_code == 404


# ---------- caching and ranges (pdf.js) ----------

async def test_etag_gives_304_and_ranges_give_206(client, world):
    url = f"/api/documents/{world.q_pdf.id}/pdf"
    whole = (await client.get(url)).content
    etag = f'"{world.q_pdf.sha256}"'
    r = await client.get(url, headers={"If-None-Match": etag})
    assert r.status_code == 304 and r.content == b"" and r.headers["etag"] == etag
    r = await client.get(url, headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.content == whole[:100]
    assert r.headers["content-range"] == f"bytes 0-99/{len(whole)}"
    r = await client.get(url, headers={"Range": "bytes=-10"})
    assert r.status_code == 206 and r.content == whole[-10:]
    r = await client.get(url, headers={"Range": f"bytes={len(whole)}-"})
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(whole)}"
    r = await client.get(url, headers={"Range": "bytes=0-9", "If-Range": '"another-version"'})
    assert r.status_code == 200 and r.content == whole                  # stale If-Range: the whole file
    r = await client.get(url, headers={"Range": "bytes=0-9,20-29"})
    assert r.status_code == 200 and r.content == whole                  # several ranges: the whole file


class CountingStorage(LocalFileStorage):
    """The local folder, counting reads; a bucket-like direct link when `link` is set."""
    def __init__(self, root, link: bool):
        super().__init__(root)
        self.reads, self.link, self.signed = 0, link, []

    async def read(self, key):
        self.reads += 1
        return await super().read(key)

    async def direct_url(self, key, *, expires_s, content_type, content_disposition):
        self._path(key)
        if not self.link:
            return None
        self.signed.append((key, expires_s, content_type, content_disposition))
        return f"https://bucket.example/{key}?X-Amz-Expires={expires_s}&X-Amz-Signature=abc"


async def test_a_304_never_reads_the_file(client, world):
    world.viewer.storage = storage = CountingStorage(world.tmp, link=False)
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf", headers={"If-None-Match": f'"{world.q_pdf.sha256}"'})
    assert r.status_code == 304 and storage.reads == 0


async def test_direct_links_redirect_to_the_bucket_after_the_access_check(client, world):
    world.viewer.storage = storage = CountingStorage(world.tmp, link=True)
    world.viewer.direct_link_seconds = 300
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf", headers={"Range": "bytes=0-99"})
    assert r.status_code == 307 and r.content == b""
    key = make_key(world.q_pdf.sha256, "pdf")
    assert r.headers["location"] == f"https://bucket.example/{key}?X-Amz-Expires=300&X-Amz-Signature=abc"
    assert r.headers["cache-control"] == "private, no-store"            # an expired link is never reused
    assert storage.reads == 0                                            # the API didn't download it
    assert storage.signed[0][1:3] == (300, "application/pdf")
    assert storage.signed[0][3].startswith(f'inline; filename="paper-{world.q.id}.pdf"')
    await client.get(f"/api/documents/{world.q_pdf.id}/pdf?download=1")
    assert storage.signed[1][3].startswith(f'attachment; filename="paper-{world.q.id}.pdf"')
    assert (await client.get(f"/api/documents/{world.upload.id}/pdf")).status_code == 404   # Ben's: no link
    assert len(storage.signed) == 2


async def test_direct_links_off_or_local_storage_serve_the_bytes(client, world):
    world.viewer.storage = storage = CountingStorage(world.tmp, link=True)
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf")                # direct_link_seconds = 0: off
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and storage.signed == []
    world.viewer.storage, world.viewer.direct_link_seconds = CountingStorage(world.tmp, link=False), 300
    r = await client.get(f"/api/documents/{world.q_pdf.id}/pdf?download=1")    # local storage: no link to give
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment; ")


# ---------- locate ----------

async def test_locate_finds_the_quote_and_caches_it_by_file(client, world):
    url = f"/api/documents/{world.q_pdf.id}/locate"
    r = await client.post(url, json={"quote": "improved time trial performance"})
    assert r.status_code == 200
    body = r.json()
    assert body["page_count"] == 1 and body["method"] == "exact"
    assert body["matches"][0]["page"] == 1 and len(body["matches"][0]["rects"][0]) == 4
    [key] = world.cache.values
    assert world.q_pdf.sha256 in key
    assert (await client.post(url, json={"quote": "improved time trial performance"})).json() == body
    r = await client.post(url, json={"quote": "never written anywhere in it", "passage": "nor this one"})
    assert r.json() == {"page_count": 1, "method": "none", "matches": []}


# ---------- a paper's document ----------

async def test_paper_document_says_if_there_is_a_pdf_to_view(client, world):
    r = await client.get(f"/api/papers/{world.q.id}/document", params={"topic_id": world.topic_a.id})
    assert r.json() == {"document_id": world.q_pdf.id, "pdf": True}
    r = await client.get(f"/api/papers/{world.x.id}/document")
    assert r.json() == {"document_id": world.x_xml.id, "pdf": False}            # JATS XML only: no PDF to show
    assert (await client.get(f"/api/papers/{world.p.id}/document")).status_code == 404          # Ben's topic
    assert (await client.get(f"/api/papers/{world.q.id}/document",
                             params={"topic_id": world.topic_b.id})).status_code == 404       # not in that topic
    client.who["user"] = world.ben.id
    r = await client.get(f"/api/papers/{world.ben_paper.id}/document")
    assert r.json() == {"document_id": world.upload.id, "pdf": True}


async def test_paper_document_without_any_file(world, session):
    bare = Paper(title="Abstract only")
    session.add(bare)
    await session.flush()
    await TopicRepository(session).link_paper(world.topic_a.id, bare.id, [])
    assert (await world.viewer.paper_document(world.ana.id, bare.id)).model_dump() == {"document_id": None,
                                                                                         "pdf": False}
    with pytest.raises(NotFoundError):
        await world.viewer.paper_document(world.ben.id, bare.id)


# ---------- citations know their PDF ----------

async def test_citations_carry_the_document_only_for_files_the_user_may_open(world, session):
    documents = DocumentRepository(session)
    papers = {world.q.id: (1, "(Q, 2020)"), world.x.id: (2, "(X, 2021)"), world.p.id: (3, "(P, 2022)")}
    files = await documents.paper_files(world.ana.id, list(papers))
    hits = {"E1": Hit(chunk_id=1, paper_id=world.q.id, kind="results", title=None, score=1.0,
                      text="Caffeine improved time trial performance by three percent."),
            "E2": Hit(chunk_id=2, paper_id=world.x.id, kind="results", title=None, score=1.0, text="jats text here"),
            "E3": Hit(chunk_id=3, paper_id=world.p.id, kind="results", title=None, score=1.0,
                      text="Sleep was shorter after an evening dose")}
    checker = Checker(hits, papers, files)
    q = checker.check(AnswerSentence(text="It helped.", excerpt="E1", quote="improved time trial performance"))
    x = checker.check(AnswerSentence(text="Text.", excerpt="E2", quote="jats text here"))
    p = checker.check(AnswerSentence(text="Sleep.", excerpt="E3", quote="Sleep was shorter"))
    assert (q.citation.document_id, q.citation.pdf) == (world.q_pdf.id, True)
    assert (x.citation.document_id, x.citation.pdf) == (world.x_xml.id, False)
    assert (p.citation.document_id, p.citation.pdf) == (None, False)         # P is in none of Ana's topics
    # a citation saved before the viewer existed is filled in when it is read
    q.citation.document_id, q.citation.pdf = None, False
    await fill_documents(documents, world.ana.id, [q, x, p])
    assert (q.citation.document_id, q.citation.pdf) == (world.q_pdf.id, True)
    # Ben's upload: his citations point at it, Ana's never do
    assert (await documents.paper_docs(world.ben.id, [world.ben_paper.id])) == {world.ben_paper.id: (world.upload.id, True)}
    assert (await documents.paper_docs(world.ana.id, [world.ben_paper.id])) == {}
