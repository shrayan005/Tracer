"""
More legal free full texts (1 Dec 2026): OpenAlex open-access locations, CORE, one retry on a temporary failure,
and temporary failures marked so the miss cache never remembers them. Fakes and httpx.MockTransport: no network.
"""

import asyncio

import httpx
import pytest

import app.dependencies as deps
import app.integrations.downloader as downloader_module
import app.integrations.sources.base as base
from app.config import get_settings
from app.domain.errors import DownloadError, SourceError
from app.domain.schemas import PaperRecord
from app.integrations.downloader import SafeDownloader
from app.integrations.sources import core
from app.integrations.sources.core import CoreClient
from app.integrations.sources.openalex import OpenAccessCopies, OpenAlexClient, parse_open_access_copies
from app.integrations.sources.unpaywall import UnpaywallClient, UnpaywallResult
from app.services.fulltext_finder import FullTextFinder, is_temporary

PDF = b"%PDF-1.7\n" + b"x" * 1000 + b"\n%%EOF"


@pytest.fixture(autouse=True)
def no_retry_pause(monkeypatch):
    """The clients and the downloader pause 2 s before their retry; tests don't wait."""
    async def no_wait(sleep, seconds, reason, **attrs):
        return None
    monkeypatch.setattr(base, "traced_wait", no_wait)
    monkeypatch.setattr(downloader_module, "traced_wait", no_wait)


def paper(**kwargs) -> PaperRecord:
    return PaperRecord(source="x", title="Triceps study", **kwargs)


def mock_http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ---------- OpenAlex open-access locations ----------

WORK = {
    "id": "https://openalex.org/W1",
    "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC7654321"},
    "best_oa_location": {"is_oa": True, "pdf_url": "https://repo.uni.edu/a.pdf", "license": "cc-by"},
    "locations": [
        {"is_oa": False, "pdf_url": "https://publisher.com/closed.pdf"},              # closed: never a link
        {"is_oa": True, "pdf_url": "https://repo.uni.edu/a.pdf"},                      # duplicate of the best one
        {"is_oa": True, "pdf_url": None, "landing_page_url": "https://europepmc.org/article/PMC/PMC7654321"},
        {"is_oa": True, "pdf_url": "https://eprints.other.ac.uk/b.pdf", "license": None},
        {"is_oa": True, "pdf_url": "ftp://odd.example/c.pdf"},                         # not http(s)
        None,
    ],
}


def test_parse_reads_the_pmcid_from_openalex_ids_without_the_pmc_prefix():
    work = {"ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/6729385"}}          # live shape
    assert parse_open_access_copies(work).pmcid == "PMC6729385"
    assert parse_open_access_copies({"ids": {"pmcid": "PMC123456"}}).pmcid == "PMC123456"
    assert parse_open_access_copies({"ids": {"pmcid": "https://x.org/articles/abc"}}).pmcid is None


def test_parse_keeps_only_open_access_pdfs_best_first_without_duplicates():
    copies = parse_open_access_copies(WORK)
    assert copies.pdfs == [("https://repo.uni.edu/a.pdf", "cc-by"), ("https://eprints.other.ac.uk/b.pdf", None)]
    assert copies.pmcid == "PMC7654321"
    assert parse_open_access_copies({}) == OpenAccessCopies()
    assert parse_open_access_copies({"locations": "garbage", "best_oa_location": 3}) == OpenAccessCopies()


def test_parse_keeps_open_access_repository_pages_without_a_pdf_but_not_pubmed_or_closed_ones():
    repo = {"type": "repository"}
    work = {"locations": [
        {"is_oa": True, "pdf_url": None, "source": repo,                                  # kept (the UPenn case)
         "landing_page_url": "https://repository.upenn.edu/handle/20.500.14332/42606"},
        {"is_oa": True, "pdf_url": None, "source": repo,                                  # same page again
         "landing_page_url": "https://repository.upenn.edu/handle/20.500.14332/42606"},
        {"is_oa": True, "pdf_url": None, "source": repo, "landing_page_url": "https://pubmed.ncbi.nlm.nih.gov/1/"},
        {"is_oa": True, "pdf_url": None, "source": repo,
         "landing_page_url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567"},
        {"is_oa": True, "pdf_url": None, "source": repo, "landing_page_url": "https://europepmc.org/abstract/MED/1"},
        {"is_oa": False, "pdf_url": None, "source": repo, "landing_page_url": "https://eprints.closed.ac.uk/2"},
        {"is_oa": True, "pdf_url": None, "source": {"type": "journal"}, "landing_page_url": "https://journal.com/a"},
        {"is_oa": True, "pdf_url": "https://eprints.x.ac.uk/3.pdf", "source": repo,      # has a PDF: no page needed
         "landing_page_url": "https://eprints.x.ac.uk/3"},
        {"is_oa": True, "pdf_url": None, "source": repo, "landing_page_url": "ftp://odd.example/4"},
        {"is_oa": True, "pdf_url": None, "source": "garbage", "landing_page_url": "https://x.org/5"},
    ]}
    copies = parse_open_access_copies(work)
    assert copies.landings == ["https://repository.upenn.edu/handle/20.500.14332/42606"]
    assert copies.pdfs == [("https://eprints.x.ac.uk/3.pdf", None)]
    assert copies.pmcid == "PMC1234567"                       # PubMed pages still give the PMC id


async def test_openalex_looks_up_by_id_else_doi_and_404_means_no_copies():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if "W404" in request.url.path:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json=WORK)

    client = OpenAlexClient(mock_http(handler))
    assert (await client.open_access_copies(openalex_id="W1", doi="10.1/a")).pdfs[0][0] == "https://repo.uni.edu/a.pdf"
    await client.open_access_copies(doi="10.1/a")
    assert seen == ["/works/W1", "/works/doi:10.1/a"]                          # one request per paper
    assert await client.open_access_copies(openalex_id="W404") == OpenAccessCopies()
    assert await client.open_access_copies() == OpenAccessCopies() and len(seen) == 3      # no ids: no request


class FakeOpenAlex:
    def __init__(self, copies=None, error=None):
        self.copies, self.error, self.calls = copies or OpenAccessCopies(), error, []

    async def open_access_copies(self, *, openalex_id=None, doi=None):
        self.calls.append((openalex_id, doi))
        if self.error:
            raise self.error
        return self.copies


class FakeUnpaywall:
    def __init__(self, result=None, error=None):
        self.result, self.error = result or UnpaywallResult(), error

    async def lookup(self, doi):
        if self.error:
            raise self.error
        return self.result


class FakeCore:
    def __init__(self, urls=(), error=None):
        self.urls, self.error, self.calls = list(urls), error, 0

    async def pdf_urls(self, doi):
        self.calls += 1
        if self.error:
            raise self.error
        return self.urls


async def test_openalex_links_come_after_arxiv_and_metadata_and_before_unpaywall_and_landings():
    openalex = FakeOpenAlex(OpenAccessCopies(pdfs=[("https://pub.org/a.pdf", None),            # = metadata pdf_url
                                                   ("https://repo.uni.edu/a.pdf", "cc-by")]))
    unpaywall = FakeUnpaywall(UnpaywallResult(pdfs=[("https://repo.uni.edu/a.pdf/", None),     # dupe (slash)
                                                    ("https://pub.org/b.pdf", None)],
                                              landings=["https://doi.org/10.1/a"]))
    finder = FullTextFinder(None, unpaywall, openalex=openalex, core=FakeCore(["https://core.ac.uk/download/1.pdf"]))
    found = await finder.find(paper(doi="10.1/a", openalex_id="W1", arxiv_id="2401.00001",
                                    pdf_url="https://pub.org/a.pdf"))
    assert [(l.via, l.url) for l in found.links] == [
        ("arxiv", "https://arxiv.org/pdf/2401.00001"),
        ("metadata", "https://pub.org/a.pdf"),                         # the same URL from OpenAlex is not repeated
        ("openalex-location", "https://repo.uni.edu/a.pdf"),
        ("unpaywall", "https://pub.org/b.pdf"),
        ("core", "https://core.ac.uk/download/1.pdf"),
        ("unpaywall-landing", "https://doi.org/10.1/a")]
    assert found.links[2].license == "cc-by"
    assert openalex.calls == [("W1", "10.1/a")]
    assert found.lookup_failures == [] and not found.incomplete


async def test_openalex_repository_pages_come_last_after_unpaywall_pages_without_duplicates():
    openalex = FakeOpenAlex(OpenAccessCopies(landings=["https://doi.org/10.1/a",              # = Unpaywall's page
                                                       "https://repository.upenn.edu/handle/1"]))
    unpaywall = FakeUnpaywall(UnpaywallResult(landings=["https://doi.org/10.1/a"]))
    finder = FullTextFinder(None, unpaywall, openalex=openalex)
    found = await finder.find(paper(doi="10.1/a", openalex_id="W1"))
    assert [(l.kind, l.via, l.url) for l in found.links] == [
        ("landing", "unpaywall-landing", "https://doi.org/10.1/a"),
        ("landing", "openalex-landing", "https://repository.upenn.edu/handle/1")]


async def test_an_openalex_pmcid_gives_the_ncbi_xml_link():
    class FakeNcbi:
        async def find_pmcid(self, *, pmid=None, doi=None):
            return None

        @staticmethod
        def xml_url(pmcid):
            return f"https://ncbi.example/{pmcid}.xml"

    finder = FullTextFinder(None, None, ncbi=FakeNcbi(), openalex=FakeOpenAlex(OpenAccessCopies(pmcid="PMC42")),
                            pmc_xml=False)                            # as configured: Europe PMC XML off
    found = await finder.find(paper(doi="10.1/a"))
    assert [(l.via, l.url) for l in found.links] == [("ncbi_pmc", "https://ncbi.example/PMC42.xml")]


async def test_an_openalex_failure_only_means_fewer_links_and_marks_the_answer_incomplete():
    finder = FullTextFinder(None, None, openalex=FakeOpenAlex(error=SourceError("openalex", "HTTP 503", status=503,
                                                                                retryable=True)))
    found = await finder.find(paper(doi="10.1/a", pdf_url="https://pub.org/a.pdf"))
    assert [l.via for l in found.links] == ["metadata"]
    assert found.lookup_failures == ["openalex lookup: HTTP 503"] and found.incomplete


async def test_a_slow_lookup_is_cut_off_with_a_temporary_timed_out_failure():
    class SlowOpenAlex(FakeOpenAlex):
        async def open_access_copies(self, *, openalex_id=None, doi=None):
            await asyncio.sleep(5)

    finder = FullTextFinder(None, None, openalex=SlowOpenAlex(), lookup_timeout_s=0.02)
    found = await finder.find(paper(doi="10.1/a"))
    assert found.links == [] and found.incomplete
    assert found.lookup_failures[0].startswith("openalex lookup: timed out after")    # "timed out": temporary


async def test_a_permanent_lookup_failure_does_not_make_the_answer_incomplete():
    finder = FullTextFinder(None, FakeUnpaywall(error=SourceError("unpaywall", "HTTP 422: bad DOI", status=422)),
                            core=FakeCore(error=KeyError("results")))
    found = await finder.find(paper(doi="10.1/a"))
    assert found.lookup_failures == ["core lookup: KeyError: 'results'", "unpaywall lookup: HTTP 422: bad DOI"]
    assert not found.incomplete                                       # asking again would give the same answer


@pytest.mark.parametrize("error, temporary", [
    (TimeoutError(), True),
    (httpx.ReadTimeout("slow"), True),
    (SourceError("x", "network error: ReadTimeout", retryable=True), True),
    (SourceError("x", "HTTP 503", status=503, retryable=True), True),
    (SourceError("x", "HTTP 429", status=429, retryable=True), True),
    (SourceError("x", "not JSON (text/html)"), True),                 # an HTML error page with HTTP 200
    (SourceError("x", "HTTP 401: bad key", status=401), False),
    (KeyError("results"), False),
])
def test_is_temporary(error, temporary):
    assert is_temporary(error) is temporary


# ---------- CORE ----------

CORE_ANSWER = {   # shape of a real answer (1 Dec 2026), trimmed
    "totalHits": 2, "limit": 3, "offset": 0, "searchId": "x",
    "results": [
        {"id": 1, "doi": "10.1371/journal.pone.0000308",
         "downloadUrl": "https://core.ac.uk/download/12211618.pdf",
         "sourceFulltextUrls": ["https://core.ac.uk/download/12211618.pdf",
                                "http://europepmc.org/articles/PMC1817752?pdf=render"],
         "links": [{"type": "download", "url": "https://core.ac.uk/download/12211618.pdf"},
                   {"type": "reader", "url": "https://core.ac.uk/reader/12211618"},
                   {"type": "display", "url": "https://core.ac.uk/works/3254576"}]},
        {"id": 2, "doi": "10.9999/other", "downloadUrl": "https://core.ac.uk/download/999.pdf"},   # another work
    ],
}


def test_core_parse_keeps_download_links_of_the_exact_doi_only():
    # CORE's own copy first (their preferred route), then the same file through the API (their documented fallback
    # when the copy is blocked: live, core.ac.uk/download answered a Cloudflare challenge), then the source copies
    assert core.parse(CORE_ANSWER, "10.1371/JOURNAL.PONE.0000308") == [
        "https://core.ac.uk/download/12211618.pdf", "https://api.core.ac.uk/v3/outputs/12211618/download",
        "http://europepmc.org/articles/PMC1817752?pdf=render"]


def test_core_parse_accepts_the_documented_snake_case_and_odd_shapes():
    documented = {"results": [{"doi": "10.1/a", "download_url": "https://core.ac.uk/download/1.pdf",
                               "links": ["https://core.ac.uk/reader/1"],               # strings, as documented
                               "source_fulltext_urls": ["https://repo.org/a.pdf", None, 7]}]}
    assert core.parse(documented, "10.1/a") == ["https://core.ac.uk/download/1.pdf",
                                                "https://api.core.ac.uk/v3/outputs/1/download", "https://repo.org/a.pdf"]
    assert core.parse({"results": None}, "10.1/a") == [] and core.parse({}, "10.1/a") == []
    assert core.parse({"results": ["x", {"doi": None, "downloadUrl": "https://a/b.pdf"}]}, "10.1/a") == []
    many = {"results": [{"doi": "10.1/a", "sourceFulltextUrls": [f"https://r{i}.org/a.pdf" for i in range(6)]}]}
    assert len(core.parse(many, "10.1/a")) == core.MAX_LINKS


async def test_core_client_sends_the_key_as_a_bearer_header_and_searches_by_doi():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=CORE_ANSWER)

    urls = await CoreClient(mock_http(handler), "secret-key").pdf_urls("10.1371/journal.pone.0000308")
    assert urls[0] == "https://core.ac.uk/download/12211618.pdf"
    request = seen[0]
    assert request.headers["Authorization"] == "Bearer secret-key"
    assert request.url.params["q"] == 'doi:"10.1371/journal.pone.0000308"' and "api_key" not in request.url.params
    assert str(request.url).startswith("https://api.core.ac.uk/v3/search/works/?")


def _settings(**over):
    return get_settings().model_copy(update={"unpaywall_email": None, "europepmc_fulltext": False,
                                             "ncbi_pmc_fulltext": False, **over})


def test_core_is_used_only_with_a_key_and_openalex_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(deps, "get_settings", lambda: _settings(core_api_key=None))
    finder = deps.get_fulltext_finder()
    assert finder.core is None and isinstance(finder.openalex, OpenAlexClient)
    monkeypatch.setattr(deps, "get_settings", lambda: _settings(core_api_key="k", openalex_fulltext=False))
    finder = deps.get_fulltext_finder()
    assert isinstance(finder.core, CoreClient) and finder.core.api_key == "k" and finder.openalex is None


async def test_no_core_client_means_no_core_request():
    finder = FullTextFinder(None, None)                                # what get_fulltext_finder does without a key
    assert (await finder.find(paper(doi="10.1/a"))).links == []


# ---------- one retry on a temporary failure ----------

def flaky(first_error, answer: httpx.Response, calls: list):
    """A fake web that fails the first request (an exception or an error response), then answers."""
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            if isinstance(first_error, Exception):
                raise first_error
            return first_error
        return answer
    return handler


UNPAYWALL_OA = {"is_oa": True, "best_oa_location": {"url_for_pdf": "https://repo.org/a.pdf", "license": "cc-by"}}


async def test_unpaywall_lookup_is_retried_once_after_a_read_timeout():
    calls = []
    client = UnpaywallClient(mock_http(flaky(httpx.ReadTimeout("slow"), httpx.Response(200, json=UNPAYWALL_OA),
                                             calls)), "me@example.org")
    assert (await client.lookup("10.1/a")).pdfs == [("https://repo.org/a.pdf", "cc-by")]
    assert len(calls) == 2


async def test_a_lookup_is_retried_only_once():
    calls = []

    def always_slow(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(SourceError, match="network error") as caught:
        await UnpaywallClient(mock_http(always_slow), "me@example.org").lookup("10.1/a")
    assert len(calls) == 2 and caught.value.retryable


async def test_openalex_and_core_lookups_are_retried_once_after_a_5xx():
    calls = []
    client = OpenAlexClient(mock_http(flaky(httpx.Response(502), httpx.Response(200, json=WORK), calls)))
    assert (await client.open_access_copies(openalex_id="W1")).pdfs
    assert len(calls) == 2
    calls = []
    client = CoreClient(mock_http(flaky(httpx.ConnectError("reset"), httpx.Response(200, json=CORE_ANSWER), calls)),
                        "k")
    assert await client.pdf_urls("10.1371/journal.pone.0000308")
    assert len(calls) == 2


async def fake_dns(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]                                           # a public address


def safe_downloader(handler, **kwargs) -> SafeDownloader:
    return SafeDownloader(mock_http(handler), timeout_s=5, resolver=fake_dns, **kwargs)


async def test_a_download_is_retried_once_after_a_read_timeout_or_a_5xx():
    for first in (httpx.ReadTimeout("slow"), httpx.Response(503)):
        calls = []
        result = await safe_downloader(flaky(first, httpx.Response(200, content=PDF), calls)) \
            .download("https://repo.example.org/a.pdf", "pdf")
        assert result.data == PDF and len(calls) == 2


async def test_a_download_retry_happens_once_and_permanent_answers_are_not_retried():
    calls = []

    def always_503(request):
        calls.append(1)
        return httpx.Response(503)

    with pytest.raises(DownloadError, match="HTTP 503"):
        await safe_downloader(always_503).download("https://repo.example.org/a.pdf", "pdf")
    assert len(calls) == 2

    for answer, reason in ((httpx.Response(403), "HTTP 403"),
                           (httpx.Response(202, content=b"<html>checking your browser</html>"), "HTTP 202"),
                           (httpx.Response(200, content=b"<!DOCTYPE html><html>login</html>"), "HTML page")):
        calls = []

        def once(request, answer=answer):
            calls.append(1)
            return answer

        with pytest.raises(DownloadError, match=reason):
            await safe_downloader(once).download("https://repo.example.org/a.pdf", "pdf")
        assert len(calls) == 1                                         # asking again would change nothing


async def test_a_landing_page_download_is_retried_too():
    calls = []
    page = b'<html><head><meta name="citation_pdf_url" content="https://repo.example.org/a.pdf"></head></html>'

    def handler(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            raise httpx.ConnectError("reset")
        return httpx.Response(200, content=page if request.url.path == "/landing" else PDF)

    result = await safe_downloader(handler).download_via_landing("https://repo.example.org/landing")
    assert result.data == PDF and calls[0] == calls[1] == "https://repo.example.org/landing"


async def test_the_core_key_is_sent_to_the_core_api_host_only_never_after_a_redirect_elsewhere():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "api.core.ac.uk":
            return httpx.Response(302, headers={"location": "https://files.example.org/a.pdf"})
        return httpx.Response(200, content=PDF)

    downloader = safe_downloader(handler, host_headers=core.auth_headers("secret-key"))
    result = await downloader.download("https://api.core.ac.uk/v3/outputs/1/download", "pdf")
    assert result.data == PDF and result.final_url == "https://files.example.org/a.pdf"
    assert seen[0].headers["Authorization"] == "Bearer secret-key"
    assert "Authorization" not in seen[1].headers                        # the other host never sees the key
    assert seen[0].headers["User-Agent"] == seen[1].headers["User-Agent"] == base.USER_AGENT


async def test_downloads_keep_the_polite_user_agent_and_the_read_timeout():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=PDF)

    await safe_downloader(handler, read_timeout_s=20).download("https://repo.example.org/a.pdf", "pdf")
    assert seen[0].headers["User-Agent"] == base.USER_AGENT
    assert seen[0].extensions["timeout"]["read"] == 20
