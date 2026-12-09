"""Missing abstracts from PubMed: XML parsing, batching, the DOI fallback, misses and never-fatal errors.
A fake web (httpx.MockTransport): no network."""

import httpx
import pytest

from app.domain.errors import SourceError
from app.domain.schemas import PaperRecord
from app.integrations.sources.ncbi_pmc import NcbiRateLimit
from app.integrations.sources.pubmed import FETCH_BATCH, PubMedClient, parse_pubmed_xml
from app.services.abstract_service import AbstractFiller
from app.services.screening_service import guess_study_type

LONG = "Creatine supplementation was compared with placebo in trained men over twelve weeks. " * 4


def article(pmid: str, abstract_xml: str = "", types: tuple[str, ...] = ("Journal Article",),
            doi: str | None = None) -> str:
    types_xml = "".join(f'<PublicationType UI="D0">{t}</PublicationType>' for t in types)
    ids = f'<ArticleIdList><ArticleId IdType="pubmed">{pmid}</ArticleId>' + (
        f'<ArticleId IdType="doi">{doi}</ArticleId>' if doi else "") + "</ArticleIdList>"
    abstract = f"<Abstract>{abstract_xml}</Abstract>" if abstract_xml else ""
    return (f'<PubmedArticle><MedlineCitation><PMID Version="1">{pmid}</PMID><Article>'
            f"<ArticleTitle>T</ArticleTitle>{abstract}<PublicationTypeList>{types_xml}</PublicationTypeList>"
            f"</Article></MedlineCitation><PubmedData>{ids}</PubmedData></PubmedArticle>")


def answer(*articles: str) -> bytes:
    return ('<?xml version="1.0" ?>\n<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January '
            '2025//EN" "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">\n<PubmedArticleSet>'
            + "".join(articles) + "</PubmedArticleSet>").encode()


# ---------- parsing ----------

def test_structured_and_plain_abstracts_publication_types_and_doi():
    xml = answer(
        article("111", '<AbstractText Label="BACKGROUND" NlmCategory="BACKGROUND">Why <i>it</i> matters.</AbstractText>'
                       '<AbstractText Label="METHODS">Twenty men, 12 weeks.</AbstractText>'
                       '<AbstractText Label="UNLABELLED">Extra text.</AbstractText>',
                types=("Journal Article", "Randomized Controlled Trial", "Research Support, Non-U.S. Gov't"),
                doi="10.1000/ABC"),
        article("222", "<AbstractText>One plain paragraph with H<sub>2</sub>O.</AbstractText>",
                types=("Meta-Analysis", "Systematic Review", "Review")),
        article("333"))                                                       # no abstract at all
    a, b, c = parse_pubmed_xml(xml)
    assert a.pmid == "111" and a.doi == "10.1000/abc"
    assert a.abstract == "BACKGROUND: Why it matters.\nMETHODS: Twenty men, 12 weeks.\nExtra text."
    assert a.pub_types == ["randomized controlled trial", "research support, non-u.s. gov't"]   # no "journal article"
    assert b.abstract == "One plain paragraph with H2O."
    assert b.pub_types == ["meta-analysis", "systematic review", "review"]
    assert c.abstract is None and c.pub_types == []


@pytest.mark.parametrize("content", [b"<!DOCTYPE html><html><body>Service unavailable</body></html>",
                                     b"<PubmedArticleSet><PubmedArticle>", b"<eFetchResult><ERROR>x</ERROR></eFetchResult>"])
def test_bad_xml_is_a_source_error(content):
    with pytest.raises(SourceError, match="pubmed"):
        parse_pubmed_xml(content)


def test_publication_types_name_the_design_without_an_llm():
    entry = parse_pubmed_xml(answer(article("1", "<AbstractText>x</AbstractText>",
                                            types=("Randomized Controlled Trial",))))[0]
    paper = PaperRecord(source="openalex", title="Creatine and strength", pub_types=entry.pub_types)
    assert guess_study_type(paper) == "randomized_trial"


# ---------- the client ----------

def fake_web(handler) -> PubMedClient:
    return PubMedClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), limiter=NcbiRateLimit(0))


async def test_efetch_in_batches_of_200():
    seen = []

    def handler(request):
        params = dict(request.url.params)
        seen.append(params)
        return httpx.Response(200, content=answer(*(article(p, f"<AbstractText>{LONG}</AbstractText>")
                                                    for p in params["id"].split(","))))
    pubmed = fake_web(handler)
    pmids = [str(n) for n in range(1, 451)]
    entries = await pubmed.fetch(pmids + ["1", "not-a-pmid", ""])            # duplicates and junk dropped
    assert [len(p["id"].split(",")) for p in seen] == [FETCH_BATCH, FETCH_BATCH, 50]
    assert all(p["db"] == "pubmed" and p["retmode"] == "xml" and p["tool"] == "research_app" for p in seen)
    assert "api_key" not in seen[0] and len(entries) == 450 and pubmed.requests == 3


async def test_api_key_is_sent_when_set():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=answer())
    pubmed = PubMedClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), api_key="k",
                          limiter=NcbiRateLimit(0))
    await pubmed.fetch(["1"])
    assert seen[0]["api_key"] == "k"


# ---------- the filler ----------

class MemoryMisses:
    def __init__(self):
        self.items: dict = {}

    async def get(self, key):
        return self.items.get(key)

    async def remember(self, key, reason):
        self.items[key] = reason


def paper(title, abstract=None, pmid=None, doi=None):
    return PaperRecord(source="openalex", title=title, abstract=abstract, pmid=pmid, doi=doi)


async def test_only_papers_without_an_abstract_are_fetched_and_filled_in_place():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=answer(
            article("2", f'<AbstractText Label="RESULTS">{LONG}</AbstractText>',
                    types=("Randomized Controlled Trial",))))
    papers = [paper("has one", abstract=LONG, pmid="1"), paper("missing", pmid="2"),
              paper("too short", abstract="A blurb.", pmid=None), paper("no ids")]
    filled = await AbstractFiller(fake_web(handler), doi_lookup=False).fill(papers)
    assert [p["id"] for p in seen] == ["2"]                     # the paper WITH an abstract was not asked for
    assert papers[1].abstract.startswith("RESULTS: Creatine") and papers[1].pub_types == ["randomized controlled trial"]
    assert papers[0].abstract == LONG and papers[2].abstract == "A blurb."
    assert (filled.missing, filled.with_pmid, filled.fetched, filled.tagged, filled.requests) == (3, 1, 1, 1, 1)


async def test_nothing_missing_means_no_request():
    def handler(request):
        raise AssertionError("no request expected")
    filled = await AbstractFiller(fake_web(handler)).fill([paper("a", abstract=LONG, pmid="1")])
    assert filled.missing == 0 and filled.requests == 0


@pytest.mark.parametrize("failure", ["http500", "timeout", "html", "boom"])
async def test_a_failure_is_never_fatal(failure, monkeypatch):
    async def no_wait(_):
        return None
    monkeypatch.setattr("app.integrations.sources.base.asyncio.sleep", no_wait)

    def handler(request):
        if failure == "http500":
            return httpx.Response(500)
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if failure == "html":
            return httpx.Response(200, content=b"<html><body>busy</body></html>")
        raise RuntimeError("something unexpected")
    papers = [paper("missing", pmid="2")]
    misses = MemoryMisses()
    filled = await AbstractFiller(fake_web(handler), no_abstract=misses).fill(papers)
    assert papers[0].abstract is None and filled.fetched == 0 and filled.errors
    assert misses.items == {}                     # a failure is not "PubMed has no abstract": ask again next run


async def test_no_abstract_on_pubmed_is_remembered_and_not_asked_again():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=answer(article("2", types=("Letter",))))     # no abstract; "9" unknown
    misses = MemoryMisses()
    filler = AbstractFiller(fake_web(handler), no_abstract=misses)
    first = [paper("letter", pmid="2"), paper("gone", pmid="9")]
    await filler.fill(first)
    assert set(misses.items) == {"2", "9"} and first[0].pub_types == ["letter"]
    filled = await filler.fill([paper("letter", pmid="2"), paper("gone", pmid="9")])
    assert len(seen) == 1 and filled.skipped_known_misses == 2 and filled.requests == 0


async def test_doi_without_pmid_is_looked_up_in_one_esearch_and_not_fetched_twice():
    seen = []

    def handler(request):
        params = dict(request.url.params)
        seen.append(params)
        if request.url.path.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["77"]}})
        return httpx.Response(200, content=answer(article("77", f"<AbstractText>{LONG}</AbstractText>",
                                                          doi="10.1/found")))
    misses = MemoryMisses()
    papers = [paper("in pubmed", doi="https://doi.org/10.1/FOUND"), paper("not in pubmed", doi="10.1/absent")]
    filled = await AbstractFiller(fake_web(handler), no_pmid=misses).fill(papers)
    assert seen[0]["term"] == '"10.1/found"[doi] OR "10.1/absent"[doi]'
    assert len(seen) == 2                                         # one esearch + one efetch, no second efetch
    assert papers[0].pmid == "77" and papers[0].abstract == LONG.strip() and papers[1].pmid is None
    assert filled.pmid_from_doi == 1 and filled.fetched == 1 and set(misses.items) == {"10.1/absent"}


# ---------- a second source after PubMed (Semantic Scholar, 9 Dec 2026) ----------

ECON = "Using data from the longitudinal panel surveys of 1996, 2004 and 2011, this paper examines remittances. " * 3


class FakeAbstracts:
    """An AbstractSource: abstracts by DOI from a dict; remembers what it was asked; may fail."""
    name = "semantic_scholar"

    def __init__(self, known=None, error=None):
        self.known, self.error, self.asked = known or {}, error, []

    async def abstracts(self, dois):
        self.asked.append(list(dois))
        if self.error is not None:
            raise self.error
        return {d: self.known[d] for d in dois if d in self.known}


async def test_the_second_source_gets_only_the_papers_pubmed_could_not_fill():
    def handler(request):
        return httpx.Response(200, content=answer(article("2", f"<AbstractText>{LONG}</AbstractText>")))
    extra = FakeAbstracts({"10.1016/j.worlddev.2018.05.019": ECON, "10.1/in-pubmed": "never asked"})
    papers = [paper("in pubmed", pmid="2", doi="10.1/in-pubmed"),
              paper("economics", doi="https://doi.org/10.1016/J.WORLDDEV.2018.05.019"),
              paper("no doi"), paper("has one", abstract=LONG, doi="10.1/has-one")]
    filled = await AbstractFiller(fake_web(handler), doi_lookup=False, extra=extra).fill(papers)
    assert extra.asked == [["10.1016/j.worlddev.2018.05.019"]]            # ONE batch, after PubMed, by DOI
    assert papers[0].abstract == LONG.strip() and papers[1].abstract == ECON.strip() and papers[2].abstract is None
    assert (filled.missing, filled.fetched, filled.fetched_extra) == (3, 1, 1)
    assert "1 from semantic_scholar" in filled.summary()


async def test_second_source_misses_are_remembered_and_its_failures_are_not():
    def handler(request):
        raise AssertionError("no PubMed request expected: no PMID, no DOI lookup")
    misses = MemoryMisses()
    extra = FakeAbstracts({})
    filler = AbstractFiller(fake_web(handler), doi_lookup=False, extra=extra, no_extra=misses)
    await filler.fill([paper("unknown", doi="10.1/gone")])
    assert set(misses.items) == {"10.1/gone"}
    await filler.fill([paper("unknown", doi="10.1/gone")])
    assert extra.asked == [["10.1/gone"]]                                   # a known miss is not asked again

    busy = AbstractFiller(fake_web(handler), doi_lookup=False, no_extra=(fresh := MemoryMisses()),
                          extra=FakeAbstracts(error=SourceError("semantic_scholar", "HTTP 429", status=429)))
    papers = [paper("busy", doi="10.1/busy")]
    filled = await busy.fill(papers)                                        # never fatal
    assert papers[0].abstract is None and filled.errors == ["[semantic_scholar] HTTP 429"]
    assert fresh.items == {}                                                # ask again next run


async def test_the_second_source_runs_even_when_pubmed_fails():
    def handler(request):
        return httpx.Response(200, content=b"<html><body>busy</body></html>")
    papers = [paper("p", pmid="2", doi="10.1/b")]
    filler = AbstractFiller(fake_web(handler), doi_lookup=False, extra=FakeAbstracts({"10.1/b": ECON}))
    filled = await filler.fill(papers)
    assert papers[0].abstract == ECON.strip() and filled.fetched == 0 and filled.fetched_extra == 1 and filled.errors


async def test_semantic_scholar_batch_lookup_posts_the_dois_once():
    import json

    from app.integrations.sources.semantic_scholar import SemanticScholarClient
    seen = []

    def handler(request):
        seen.append((request.method, dict(request.url.params), json.loads(request.content)))
        return httpx.Response(200, json=[{"paperId": "x", "abstract": ECON}, None, {"paperId": "y", "abstract": None}])
    s2 = SemanticScholarClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    found = await s2.abstracts(["https://doi.org/10.1/A", "10.1/b", "10.1/c", "10.1/a"])
    assert seen == [("POST", {"fields": "externalIds,abstract"}, {"ids": ["DOI:10.1/a", "DOI:10.1/b", "DOI:10.1/c"]})]
    assert found == {"10.1/a": ECON.strip(), "10.1/c": None}               # 10.1/b: unknown to S2, left out
