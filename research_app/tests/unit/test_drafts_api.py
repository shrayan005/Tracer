"""The drafts API with a fake service: no LLM, no Redis, no database (like test_api.py)."""

import httpx
import pytest

from app.dependencies import get_draft_service, require_user_id
from app.domain.errors import ConflictError, NotFoundError, NotReadyError, QuotaExceededError
from app.domain.schemas import DraftBrief, DraftSummary
from app.main import app
from tests.unit.test_draft_export import NOW, make_draft

ME = 1


class FakeDrafts:
    """Draft 12 is mine and done; draft 13 is mine and still outlining; anything else is missing."""

    def __init__(self):
        self.calls = []

    async def list(self, user_id, topic_id):
        if topic_id != 119:
            raise NotFoundError(f"topic {topic_id} does not exist")
        return [DraftSummary(id=12, topic_id=119, status="done", type="explainer", title="T", created_at=NOW,
                             updated_at=NOW)]

    async def create(self, topic_id, user_id, brief):
        self.calls.append(("create", topic_id, brief))
        if topic_id == 5:
            raise NotReadyError("prepare the topic for questions first")
        if topic_id == 6:
            raise ConflictError("a draft of this topic is already being outlined or written")
        if topic_id == 7:
            raise QuotaExceededError("your daily LLM budget is used up", retry_after=60)
        return make_draft(id=14, status="outlining", job_id=41, brief=brief, title=None, lead=[], sections=[])

    async def get(self, draft_id, user_id):
        if draft_id == 13:
            return make_draft(id=13, status="outlining", job_id=40)
        if draft_id != 12 or user_id != ME:
            raise NotFoundError(f"draft {draft_id} does not exist")
        return make_draft()

    async def update_outline(self, draft_id, user_id, outline):
        self.calls.append(("outline", draft_id, outline.title))
        return make_draft(status="outline_ready", outline=outline)

    async def start_writing(self, draft_id, user_id):
        if draft_id == 13:
            raise ConflictError("a draft can be written only when its outline is ready (it is outlining)")
        return make_draft(status="writing", job_id=42)

    async def rebuild_outline(self, draft_id, user_id):
        return make_draft(status="outlining", job_id=43)

    async def delete(self, draft_id, user_id):
        self.calls.append(("delete", draft_id))

    async def start_revising(self, draft_id, user_id, key, request):
        self.calls.append(("revise", draft_id, key, request.instruction, request.custom))
        if draft_id == 13:
            raise ConflictError("a section can be revised only when the draft is done (it is outlining)")
        if key != "s1":
            raise NotFoundError(f"draft {draft_id} has no section {key}")
        if draft_id == 7:
            raise QuotaExceededError("your daily LLM budget is used up", retry_after=60)
        return make_draft(status="revising", job_id=44)


@pytest.fixture
async def client():
    drafts = FakeDrafts()
    app.dependency_overrides.update({get_draft_service: lambda: drafts, require_user_id: lambda: ME})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.drafts = drafts
        yield c
    app.dependency_overrides.clear()


async def test_create_returns_202_with_the_job(client):
    r = await client.post("/api/topics/119/drafts", json={"type": "policy_brief", "focus": "women"})
    assert r.status_code == 202 and r.json()["job_id"] == 41 and r.json()["status"] == "outlining"
    assert client.drafts.calls == [("create", 119, DraftBrief(type="policy_brief", focus="women"))]


async def test_create_errors_map_to_http(client):
    assert (await client.post("/api/topics/5/drafts", json={})).status_code == 409
    assert (await client.post("/api/topics/6/drafts", json={})).status_code == 409
    r = await client.post("/api/topics/7/drafts", json={})
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert (await client.post("/api/topics/119/drafts", json={"type": "poem"})).status_code == 422


async def test_list_and_get(client):
    assert [d["id"] for d in (await client.get("/api/topics/119/drafts")).json()] == [12]
    assert (await client.get("/api/topics/404/drafts")).status_code == 404
    assert (await client.get("/api/drafts/12")).json()["title"] == "Creatine in Older Adults!"
    assert (await client.get("/api/drafts/99")).status_code == 404


async def test_outline_write_rebuild_delete(client):
    outline = {"title": "New title", "sections": [{"key": "s1", "heading": "Muscle"}]}
    r = await client.put("/api/drafts/12/outline", json=outline)
    assert r.status_code == 200 and r.json()["outline"]["title"] == "New title"
    assert (await client.put("/api/drafts/12/outline", json={"title": "x", "sections": []})).status_code == 422
    r = await client.post("/api/drafts/12/write")
    assert r.status_code == 202 and r.json()["status"] == "writing"
    assert (await client.post("/api/drafts/13/write")).status_code == 409
    assert (await client.post("/api/drafts/12/outline")).status_code == 202
    assert (await client.delete("/api/drafts/12")).status_code == 204 and ("delete", 12) in client.drafts.calls


async def test_exports_are_attachments_only_when_done(client):
    r = await client.get("/api/drafts/12/export.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert r.headers["content-disposition"] == 'attachment; filename="12-creatine-in-older-adults.md"'
    assert r.text.startswith("# Creatine in Older Adults!")
    r = await client.get("/api/drafts/12/export.docx")
    assert r.status_code == 200 and r.content[:2] == b"PK"                   # a .docx is a zip file
    assert r.headers["content-disposition"] == 'attachment; filename="12-creatine-in-older-adults.docx"'
    assert (await client.get("/api/drafts/13/export.md")).status_code == 409   # still outlining
    assert (await client.get("/api/drafts/99/export.docx")).status_code == 404


async def test_revise_a_section(client):
    r = await client.post("/api/drafts/12/sections/s1/revise", json={"instruction": "expand", "custom": None})
    assert r.status_code == 202 and r.json()["status"] == "revising" and r.json()["job_id"] == 44
    r = await client.post("/api/drafts/12/sections/s1/revise", json={"instruction": "custom", "custom": "simpler"})
    assert r.status_code == 202 and ("revise", 12, "s1", "custom", "simpler") in client.drafts.calls
    assert (await client.post("/api/drafts/13/sections/s1/revise", json={"instruction": "expand"})).status_code == 409
    assert (await client.post("/api/drafts/12/sections/s9/revise", json={"instruction": "expand"})).status_code == 404
    r = await client.post("/api/drafts/7/sections/s1/revise", json={"instruction": "shorten"})
    assert r.status_code == 429
    for bad in ({"instruction": "rhyme"}, {"instruction": "custom"}, {"instruction": "custom", "custom": "x" * 301}):
        assert (await client.post("/api/drafts/12/sections/s1/revise", json=bad)).status_code == 422
