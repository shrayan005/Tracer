"""The paper map's citation links (citation_map.py) and its endpoint. Fakes only: no network, no Redis."""

import httpx
import pytest

from app.dependencies import get_citation_map, get_research_service, require_user_id
from app.domain.errors import SourceError
from app.main import app
from app.services.citation_map import CitationMap, cache_key, links_between
from tests.unit.test_api import ME, FakeResearch
from tests.unit.test_report_markdown import make_report


class FakeOpenAlex:
    def __init__(self, lists=None, fail=False):
        self.lists, self.fail, self.calls = lists or {}, fail, 0

    async def reference_lists(self, ids):
        self.calls += 1
        if self.fail:
            raise SourceError("openalex", "HTTP 503")
        return {i: self.lists.get(i, []) for i in ids}


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value


PAPERS = [(1, "W1"), (2, "W2"), (3, "W3"), (4, None)]


def test_links_between_keeps_only_links_inside_the_topic_and_no_self_links():
    lists = {"W1": ["W2", "W9", "W1", "W2"], "W3": ["W1"], "W8": ["W1"]}
    links = links_between(lists, {"W1": 1, "W2": 2, "W3": 3})
    assert [(l.citing, l.cited) for l in links] == [(1, 2), (3, 1)]


def test_the_cache_key_ignores_order_and_repeats():
    assert cache_key(["W2", "W1"]) == cache_key(["W1", "W2", "W1"]) != cache_key(["W1", "W3"])


async def test_links_are_read_once_then_served_from_the_cache():
    oa, redis = FakeOpenAlex({"W1": ["W2", "W77"], "W3": ["W1", "W2"]}), FakeRedis()
    citations = CitationMap(oa, redis)
    first = await citations.links(PAPERS)
    second = await citations.links(list(reversed(PAPERS)))
    assert [(l.citing, l.cited) for l in first.links] == [(1, 2), (3, 1), (3, 2)]
    assert second == first and first.checked == 3 and first.available
    assert oa.calls == 1
    assert "W77" not in next(iter(redis.store.values()))        # only links inside the topic are cached


async def test_a_failure_or_too_few_papers_gives_an_empty_map_not_an_error():
    out = await CitationMap(FakeOpenAlex(fail=True), FakeRedis()).links(PAPERS)
    assert out.links == [] and not out.available
    assert (await CitationMap(None, None).links(PAPERS)).available is False
    single = await CitationMap(FakeOpenAlex(), None).links([(1, "W1"), (2, None)])
    assert single.links == [] and single.checked == 1 and single.available


@pytest.fixture
async def client():
    report = make_report()
    ids = {p.paper_id: f"W{p.paper_id}" for p in report.papers}
    first, second = list(ids)[:2]
    oa = FakeOpenAlex({ids[first]: [ids[second]]})

    class Research(FakeResearch):
        async def load(self, topic_id, user_id=None):
            loaded = await super().load(topic_id, user_id)
            for p in loaded.papers:
                p.paper.openalex_id = ids[p.paper_id]
            return loaded

    app.dependency_overrides.update({get_research_service: Research, require_user_id: lambda: ME,
                                     get_citation_map: lambda: CitationMap(oa, FakeRedis())})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.pair = (first, second)
        yield c
    app.dependency_overrides.clear()


async def test_the_endpoint_returns_the_links_of_your_topic_only(client):
    r = await client.get("/api/topics/119/citations")
    assert r.status_code == 200
    assert r.json()["links"] == [{"citing": client.pair[0], "cited": client.pair[1]}]
    assert (await client.get("/api/topics/1/citations")).status_code == 404
    assert (await client.get("/api/topics/5/citations")).status_code == 409
