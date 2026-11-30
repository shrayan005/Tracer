"""NCBI PubMed Central client with a fake web (httpx.MockTransport): no network."""

import httpx
import pytest

from app.domain.errors import SourceError
from app.integrations.sources.europepmc import EuropePmcClient
from app.integrations.sources.ncbi_pmc import NcbiPmcClient
from app.integrations.sources.unpaywall import UnpaywallClient


def client(records, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"status": "ok", "records": records})
    return NcbiPmcClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_pmid_first_then_the_pmcid_comes_back():
    seen = []
    ncbi = client([{"pmid": 35238586, "pmcid": "PMC8893218"}], seen)
    assert await ncbi.find_pmcid(pmid="35238586", doi="10.1037/bul0000348") == "PMC8893218"
    assert seen[0]["ids"] == "35238586" and seen[0]["tool"] == "research_app" and "email" not in seen[0]


async def test_a_paper_not_in_pmc_and_a_paper_without_ids():
    seen = []
    ncbi = client([{"requested-id": "10.1097/x", "status": "error", "errmsg": "Identifier not found in PMC"}], seen)
    assert await ncbi.find_pmcid(doi="10.1097/x") is None and seen[0]["ids"] == "10.1097/x"
    assert await ncbi.find_pmcid() is None and len(seen) == 1                 # no ids: no request


def test_xml_url():
    assert NcbiPmcClient.xml_url("PMC4890572") == ("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
                                                   "?db=pmc&id=4890572&retmode=xml&tool=research_app")


# ---------- a 200 answer that is not JSON (an HTML error page) is a SourceError, never a JSONDecodeError ----------

HTML_PAGE = b"<!DOCTYPE html><html><body>Service temporarily unavailable</body></html>"


def answering(content: bytes, content_type: str = "text/html") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=content, headers={"content-type": content_type})))


@pytest.mark.parametrize("content", [HTML_PAGE, b'{"records": [', b'["not", "an", "object"]'])
async def test_malformed_json_from_each_source_is_a_source_error(content):
    with pytest.raises(SourceError, match="ncbi_pmc"):
        await NcbiPmcClient(answering(content)).find_pmcid(pmid="35238586")
    with pytest.raises(SourceError, match="europepmc"):
        await EuropePmcClient(answering(content)).find_pmcid(pmid="35238586")
    with pytest.raises(SourceError, match="europepmc"):
        await EuropePmcClient(answering(content)).search("triceps")
    with pytest.raises(SourceError, match="unpaywall"):
        await UnpaywallClient(answering(content), email="x@example.org").lookup("10.1/a")


async def test_odd_but_valid_json_finds_nothing():
    assert await NcbiPmcClient(answering(b'{"records": ["x"]}', "application/json")).find_pmcid(pmid="1") is None
    assert await EuropePmcClient(answering(b'{"resultList": {"result": null}}', "application/json")) \
        .find_pmcid(pmid="1") is None
