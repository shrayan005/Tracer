"""Full-text finder + Unpaywall parsing, with fake clients (no network)."""

import asyncio

from app.domain.errors import SourceError
from app.domain.schemas import FullTextLink, PaperRecord
from app.services.fulltext_finder import FullTextFinder, arxiv_id_from_doi
from app.integrations.sources.unpaywall import UnpaywallResult, parse

XML = "https://www.ebi.ac.uk/europepmc/webservices/rest/{}/fullTextXML"


class FakeEuropePmc:
    def __init__(self, pmcid=None, error=None, delay=0.0):
        self.pmcid, self.error, self.delay, self.calls = pmcid, error, delay, 0

    async def find_pmcid(self, *, pmid=None, doi=None):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.pmcid


class FakeUnpaywall:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result or UnpaywallResult(), error, 0

    async def lookup(self, doi):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def paper(**kwargs) -> PaperRecord:
    return PaperRecord(source="x", title="Triceps study", **kwargs)


# ---------- Unpaywall JSON parsing ----------

def test_parse_collects_pdfs_and_spots_the_pmcid():
    data = {"is_oa": True,
            "best_oa_location": {"url_for_pdf": "https://pub.org/a.pdf", "url": "https://pub.org/a",
                                 "license": "cc-by"},
            "oa_locations": [{"url_for_pdf": "https://pub.org/a.pdf"},                       # duplicate
                             {"url_for_pdf": None, "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC8174684/"},
                             {"url_for_pdf": "https://repo.uni.edu/a.pdf", "license": None}]}
    result = parse(data)
    assert result.pdfs == [("https://pub.org/a.pdf", "cc-by"), ("https://repo.uni.edu/a.pdf", None)]
    assert result.pmcid == "PMC8174684"


def test_parse_not_open_access():
    assert parse({"is_oa": False, "best_oa_location": {"url_for_pdf": "x"}}) == UnpaywallResult()


# ---------- the finder ----------

async def test_links_are_ordered_best_first_and_deduplicated():
    finder = FullTextFinder(FakeEuropePmc(pmcid="PMC1234567"), FakeUnpaywall(UnpaywallResult(
        pdfs=[("https://pub.org/a.pdf", "cc-by"), ("http://arxiv.org/pdf/2401.00001/", None)])))
    links = await finder.find_links(paper(doi="10.1/a", pmid="1", arxiv_id="2401.00001",
                                          pdf_url="https://pub.org/a.pdf"))
    assert [(l.kind, l.via) for l in links] == [("xml", "europepmc"), ("pdf", "arxiv"), ("pdf", "metadata")]
    assert links[0].url == XML.format("PMC1234567")


async def test_pmcid_from_unpaywall_when_europepmc_is_down():
    finder = FullTextFinder(FakeEuropePmc(error=SourceError("europepmc", "network error")),
                            FakeUnpaywall(UnpaywallResult(pmcid="PMC7654321")))
    links = await finder.find_links(paper(doi="10.1/a", pmid="1"))
    assert links == [FullTextLink(kind="xml", url=XML.format("PMC7654321"), via="europepmc")]


async def test_slow_source_is_cut_off_by_the_time_limit():
    finder = FullTextFinder(FakeEuropePmc(pmcid="PMC1111111", delay=5), FakeUnpaywall(UnpaywallResult(
        pdfs=[("https://pub.org/a.pdf", None)])), lookup_timeout_s=0.05)
    links = await finder.find_links(paper(doi="10.1/a"))
    assert [l.via for l in links] == ["unpaywall"]                 # europepmc skipped, no crash


async def test_paper_without_ids_makes_no_requests():
    europepmc, unpaywall = FakeEuropePmc(pmcid="PMC1"), FakeUnpaywall()
    assert await FullTextFinder(europepmc, unpaywall).find_links(paper()) == []
    assert europepmc.calls == 0 and unpaywall.calls == 0


async def test_find_many_keeps_keys_and_works_without_clients():
    finder = FullTextFinder(None, None)
    found = await finder.find_many({3: paper(arxiv_id="2401.00001"), 8: paper()})
    assert [l.via for l in found[3]] == ["arxiv"] and found[8] == []


async def test_pmc_xml_switched_off_gives_pdfs_only():
    """EUROPEPMC_FULLTEXT=false: a PMC id from Unpaywall no longer becomes a Europe PMC XML link."""
    finder = FullTextFinder(None, FakeUnpaywall(UnpaywallResult(
        pmcid="PMC7654321", pdfs=[("https://repo.org/a.pdf", "cc-by")])), pmc_xml=False)
    links = await finder.find_links(paper(doi="10.1/x"))
    assert [link.via for link in links] == ["unpaywall"]


def test_arxiv_id_from_an_arxiv_doi():
    assert arxiv_id_from_doi("10.48550/arxiv.2310.09478") == "2310.09478"
    assert arxiv_id_from_doi("10.48550/arXiv.cs/0112017") == "cs/0112017"          # old-style id
    assert arxiv_id_from_doi("10.1093/nutrit/nuab012") is None and arxiv_id_from_doi(None) is None


async def test_an_arxiv_doi_without_arxiv_id_gives_the_arxiv_pdf():
    # OpenAlex: arXiv DOI, no arxiv_id (topic 702's MiniGPT-v2 looked paywalled)
    links = await FullTextFinder(None, None).find_links(paper(doi="10.48550/arxiv.2310.09478"))
    assert [(l.via, l.url) for l in links] == [("arxiv", "https://arxiv.org/pdf/2310.09478")]


class FakeNcbi(FakeEuropePmc):
    @staticmethod
    def xml_url(pmcid):
        return f"https://ncbi.example/{pmcid}.xml"


async def test_ncbi_pmc_xml_comes_first_and_also_uses_other_sources_pmc_ids():
    found = await FullTextFinder(None, FakeUnpaywall(), ncbi=FakeNcbi(pmcid="PMC1")).find_links(
        paper(pmid="123", arxiv_id="2401.00001"))
    assert [l.via for l in found] == ["ncbi_pmc", "arxiv"] and found[0].kind == "xml"
    # NCBI's lookup failed, but Unpaywall named the PMC id: NCBI still gets a link
    unpaywall = FakeUnpaywall(UnpaywallResult(pmcid="PMC9"))
    found = await FullTextFinder(None, unpaywall, ncbi=FakeNcbi(error=SourceError("ncbi_pmc", "HTTP 500"))) \
        .find_links(paper(doi="10.1/x"))
    assert found[0].url == "https://ncbi.example/PMC9.xml"


def test_parse_keeps_open_access_pages_without_a_pdf_link():
    data = {"is_oa": True, "best_oa_location": {"url_for_pdf": None, "url": "https://doi.org/10.17863/cam.69895",
                                                "url_for_landing_page": "https://doi.org/10.17863/cam.69895"},
            "oa_locations": [{"url_for_pdf": "https://pub.org/a.pdf", "url": "https://pub.org/a"}]}
    result = parse(data)
    assert result.landings == ["https://doi.org/10.17863/cam.69895"]      # a location WITH a pdf adds no landing
    assert result.pdfs == [("https://pub.org/a.pdf", None)]


async def test_landing_links_come_last():
    unpaywall = FakeUnpaywall(UnpaywallResult(pdfs=[("https://pub.org/a.pdf", None)], landings=["https://repo/a"]))
    found = await FullTextFinder(None, unpaywall).find_links(paper(doi="10.1/x"))
    assert [(l.kind, l.via) for l in found] == [("pdf", "unpaywall"), ("landing", "unpaywall-landing")]


async def test_any_lookup_failure_is_skipped_never_raised():
    # 30 Nov 2026: NCBI answered 200 with an HTML page; the JSONDecodeError escaped the finder and failed the job
    class BrokenNcbi:
        async def find_pmcid(self, *, pmid=None, doi=None):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

        def xml_url(self, pmcid):
            return f"https://ncbi/{pmcid}"

    finder = FullTextFinder(FakeEuropePmc(error=KeyError("resultList")), FakeUnpaywall(error=ValueError("bad json")),
                            ncbi=BrokenNcbi())
    links = await finder.find_links(paper(doi="10.1/a", pmid="1", pdf_url="https://pub.org/a.pdf"))
    assert [l.via for l in links] == ["metadata"]                  # every lookup failed: still a usable answer
