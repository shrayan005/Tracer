"""Citation chasing (snowball.py), PubMed as a search source and their wiring into discovery. Fakes only: no network."""

import httpx

from app.domain.errors import SourceError
from app.domain.schemas import Candidate, FoundBy, PaperRecord, ResearchPlan
from app.integrations.sources.ncbi_pmc import NcbiRateLimit
from app.integrations.sources.pubmed import PubMedClient, parse_pubmed_xml
from app.services.dedupe import merge_records
from app.services.discovery_service import DiscoveryService
from app.services.snowball import SOURCE, CitationChaser, choose_seeds, citation_links, exclusion_keys


def rec(oa_id, title, **kw):
    return PaperRecord(source="openalex", title=title, openalex_id=oa_id, abstract="a", **kw)


def cand(oa_id, title, query="creatine older adults", **kw):
    return Candidate(paper=rec(oa_id, title, found_by_query=query, **kw),
                     found_by=[FoundBy(source="openalex", query=query)])


class FakeOpenAlex:
    name = "openalex"

    def __init__(self, refs=None, works=None, citing=None, fail=False):
        self.refs, self.works_by_id, self.citing_list, self.fail = refs or {}, works or {}, citing or [], fail
        self.looked_up: list[str] = []
        self.searched: list[str] = []

    async def search(self, query, limit):
        self.searched.append(query)
        return [rec("W1", "Creatine supplementation in older adults: a review", found_by_query=query,
                    publication_type="review"),
                rec("W2", "Creatine and muscle strength in older adults", found_by_query=query)]

    async def reference_lists(self, ids):
        if self.fail:
            raise SourceError("openalex", "HTTP 503")
        return {i: self.refs.get(i, []) for i in ids}

    async def works(self, ids):
        self.looked_up += ids
        return [self.works_by_id[i] for i in ids if i in self.works_by_id]

    async def citing(self, ids, limit=50, search=None):
        return self.citing_list


# ---------- seeds ----------

def test_seeds_prefer_reviews_name_the_core_term_and_skip_excluded_papers():
    cands = [cand("W1", "Creatine older adults"), cand("W2", "Creatine older adults: a systematic review"),
             cand("W3", "Protein in older adults"), cand("W4", "Creatine older adults meta-analysis")]
    seeds = choose_seeds(cands, ["creatine older adults"], "creatine", limit=2, reviews=1,
                         exclude=exclusion_keys([cands[1].paper]))
    titles = [s.paper.title for s in seeds]
    assert titles[0] == "Creatine older adults meta-analysis"           # a review first; W2 is excluded
    assert "Protein in older adults" not in titles and len(titles) == 2  # no core term -> never a seed


# ---------- chasing ----------

async def test_backward_and_forward_links_count_the_seeds_pointing_to_a_paper():
    old_men = rec("W10", "Effects of creatine on fitness in men 55-75 yr")
    oa = FakeOpenAlex(refs={"W1": ["W10", "W11", "W2"], "W2": ["W10"]},
                      works={"W10": old_men, "W11": rec("W11", "Creatine in rats")},
                      citing=[(rec("W20", "Creatine in older women"), ["W1", "W2", "W99"])])
    cands = [cand("W1", "Creatine older adults review", publication_type="review"),
             cand("W2", "Creatine older adults trial")]
    out = await CitationChaser(oa, seeds=2, citing=10).chase(cands, ["creatine older adults"], "creatine")
    merged = {c.paper.openalex_id: c for c in merge_records([c.paper for c in cands] + out.records)}
    assert citation_links(merged["W10"]) == 2          # cited by both seeds
    assert citation_links(merged["W11"]) == 1
    assert citation_links(merged["W20"]) == 2          # cites both seeds
    assert citation_links(merged["W2"]) == 1           # an already-found paper gains a link, not a lookup
    assert oa.looked_up == ["W10", "W11"]              # most-cited first; known papers are never looked up
    assert out.new_papers == 3 and out.requests == 3
    assert all(r.source == SOURCE for r in out.records)


async def test_reference_lookups_are_capped_and_a_failure_is_reported_not_raised():
    oa = FakeOpenAlex(refs={"W1": ["W10", "W11", "W12"], "W2": ["W12"]})
    cands = [cand("W1", "Creatine older adults"), cand("W2", "Creatine older adults trial")]
    await CitationChaser(oa, max_references=1, citing=0).chase(cands, ["creatine older adults"], "creatine")
    assert oa.looked_up == ["W12"]                     # the one cited by 2 seeds
    out = await CitationChaser(FakeOpenAlex(fail=True), citing=0).chase(cands, ["creatine"], "creatine")
    assert out.records == [] and "503" in out.errors[0]


async def test_discovery_chases_citations_after_the_search_and_never_from_excluded_seeds():
    oa = FakeOpenAlex(refs={"W1": ["W10"], "W2": ["W11"]},
                      works={"W10": rec("W10", "Creatine in men 55-75 yr"), "W11": rec("W11", "Creatine aged men")})
    plan = ResearchPlan(field="x", is_biomedical=False, is_cs_math_physics=False, research_brief="b",
                        queries=["creatine older adults"])
    service = DiscoveryService({"openalex": oa}, None, None, chaser=CitationChaser(oa, citing=0))
    review = rec("W1", "Creatine supplementation in older adults: a review")
    out = await service.search_only("creatine older adults", plan=plan, exclude_seeds=[review])
    ids = {c.paper.openalex_id for c in out.candidates}
    assert "W11" in ids and "W10" not in ids           # W1 (the excluded review) was not a seed
    assert out.snowball["new_papers"] == 1


# ---------- PubMed search ----------

ARTICLE = """<PubmedArticle><MedlineCitation><PMID Version="1">{pmid}</PMID><Article><Journal><JournalIssue>
<PubDate><MedlineDate>1998 Jan-Feb</MedlineDate></PubDate></JournalIssue><Title>J Gerontol</Title></Journal>
<ArticleTitle>Creatine in <i>older</i> men.</ArticleTitle><AuthorList><Author><LastName>Smith</LastName>
<ForeName>Ann</ForeName></Author></AuthorList><PublicationTypeList><PublicationType>Randomized Controlled Trial
</PublicationType></PublicationTypeList></Article><MeshHeadingList><MeshHeading><DescriptorName>Aged
</DescriptorName></MeshHeading></MeshHeadingList></MedlineCitation></PubmedArticle>"""


def test_pubmed_xml_gives_title_year_journal_authors_and_mesh():
    (entry,) = parse_pubmed_xml(f"<PubmedArticleSet>{ARTICLE.format(pmid=7)}</PubmedArticleSet>".encode())
    assert (entry.title, entry.year, entry.journal, entry.authors, entry.mesh) == \
        ("Creatine in older men", 1998, "J Gerontol", ["Ann Smith"], ["Aged"])


async def test_pubmed_search_is_esearch_then_efetch_in_relevance_order():
    def handler(request: httpx.Request) -> httpx.Response:
        if "esearch" in request.url.path:
            assert request.url.params["sort"] == "relevance"
            return httpx.Response(200, json={"esearchresult": {"idlist": ["2", "1"]}})
        body = "".join(ARTICLE.format(pmid=p) for p in ("1", "2"))
        return httpx.Response(200, content=f"<PubmedArticleSet>{body}</PubmedArticleSet>".encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PubMedClient(http, limiter=NcbiRateLimit(0))
        records = await client.search("creatine older adults", 5)
    assert [r.pmid for r in records] == ["2", "1"] and client.requests == 2
    assert records[0].source == "pubmed" and records[0].found_by_query == "creatine older adults"
    assert records[0].pub_types == ["randomized controlled trial"]


def test_biomedical_plans_search_pubmed_too():
    service = DiscoveryService({"openalex": object(), "pubmed": object()}, None, None)
    plan = ResearchPlan(field="x", is_biomedical=True, is_cs_math_physics=False, research_brief="b", queries=["q"])
    assert service.choose_sources(plan) == ["openalex", "pubmed"]
    assert service.choose_sources(plan.model_copy(update={"is_biomedical": False})) == ["openalex"]


# ---------- prefilter: "pointed to by N seeds" ----------

def test_prefilter_ranks_a_paper_three_seeds_cite_above_a_weak_keyword_hit():
    from app.services.prefilter import prefilter
    queries = ["creatine supplementation older adults"]
    lone = Candidate(paper=rec("W1", "Creatine in athletes"),
                     found_by=[FoundBy(source="openalex", query=queries[0])])
    cited = Candidate(paper=rec("W2", "Effects of creatine on fitness in men 55-75 yr"),
                      found_by=[FoundBy(source=SOURCE, query=f"references of S{i}") for i in range(3)])
    assert prefilter([lone, cited], queries, keep=1) == [cited]


# ---------- similar articles (PubMed, 3 Dec 2026) ----------

class FakePubMed:
    def __init__(self, lists=None, entries=None, fail=False):
        self.lists, self.entries, self.fail = lists or {}, entries or {}, fail
        self.fetched: list[str] = []

    async def similar(self, pmids, top=50):
        if self.fail:
            raise SourceError("pubmed", "HTTP 503")
        return {p: self.lists.get(p, [])[:top] for p in pmids}

    async def fetch(self, pmids):
        self.fetched += pmids
        return {p: self.entries[p] for p in pmids if p in self.entries}


def entry(pmid, title):
    from app.integrations.sources.pubmed import PubMedEntry
    return PubMedEntry(pmid=pmid, title=title, abstract="a", year=2018)


async def test_similar_articles_most_seeds_list_are_added_and_known_papers_gain_links():
    from app.services.snowball import SIMILAR_SOURCE
    from app.services.prefilter import SEED_SOURCES
    cands = [cand("W1", "Creatine older adults review", publication_type="review", pmid="1"),
             cand("W2", "Creatine older adults trial", pmid="2"),
             cand("W3", "Creatine older women", pmid="3")]
    pubmed = FakePubMed(lists={"1": ["2", "30", "31", "3"], "2": ["31", "1", "3"]},
                        entries={"30": entry("30", "Energy restriction in women"),
                                 "31": entry("31", "Intermittent energy restriction trial")})
    chaser = CitationChaser(FakeOpenAlex(), seeds=2, citing=0, pubmed=pubmed, similar=1)
    out = await chaser.chase(cands, ["creatine older adults"], "creatine")
    assert pubmed.fetched == ["31"]                     # listed by 2 seeds beats 30 (1 seed); capped at 1
    similar = [r for r in out.records if r.source == SIMILAR_SOURCE]
    merged = {c.paper.pmid: c for c in merge_records([c.paper for c in cands] + similar)}
    links = {p: sum(1 for f in c.found_by if f.source in SEED_SOURCES) for p, c in merged.items()}
    assert links == {"1": 0, "2": 0, "3": 2, "31": 2}   # seeds never link each other; W3 (known) gains 2
    assert out.new_papers == 1 and out.requests == 3    # references + elink + efetch


async def test_no_similar_step_without_pubmed_seeds_and_a_failure_is_reported_not_raised():
    cands = [cand("W1", "Creatine older adults"), cand("W2", "Creatine older adults trial")]
    pubmed = FakePubMed(lists={"1": ["9"]})
    out = await CitationChaser(FakeOpenAlex(), citing=0, pubmed=pubmed, similar=10).chase(
        cands, ["creatine"], "creatine")
    assert out.records == [] and pubmed.fetched == []   # no seed has a PMID (e.g. computer science)
    cands = [cand("W1", "Creatine older adults", pmid="1")]
    out = await CitationChaser(FakeOpenAlex(), citing=0, pubmed=FakePubMed(fail=True), similar=10).chase(
        cands, ["creatine"], "creatine")
    assert out.records == [] and "similar" in out.errors[0]


def test_parse_similar_skips_the_paper_itself_and_odd_shapes():
    from app.integrations.sources.pubmed import parse_similar
    answer = {"linksets": [
        {"ids": [1], "linksetdbs": [{"linkname": "pubmed_pubmed", "links": [{"id": "1", "score": "9"},
                                                                          {"id": "5"}, "6", "x"]},
                                    {"linkname": "pubmed_pubmed_citedin", "links": ["7"]}]},
        {"ids": []}, "garbage"]}
    assert parse_similar(answer, top=5) == {"1": ["5", "6"]}
    assert parse_similar(answer, top=1) == {"1": ["5"]}
    assert parse_similar({}, top=5) == {}


async def test_pubmed_similar_sends_every_pmid_in_one_elink_request():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={"linksets": [
            {"ids": ["1"], "linksetdbs": [{"linkname": "pubmed_pubmed", "links": ["1", "8"]}]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PubMedClient(http, limiter=NcbiRateLimit(0))
        assert await client.similar(["1", "2", "x"], top=10) == {"1": ["8"]}
        assert await client.similar([]) == {}
    assert len(seen) == 1 and seen[0].params.get_list("id") == ["1", "2"]
    assert seen[0].params["cmd"] == "neighbor_score"


def test_prefilter_counts_similar_links_like_citation_links():
    from app.services.prefilter import word_scores
    queries = ["creatine supplementation older adults"]

    def linked(source, n):
        return Candidate(paper=rec("W2", "Effects of creatine on fitness in men 55-75 yr"),
                         found_by=[FoundBy(source=source, query=f"x S{i}") for i in range(n)])
    mixed = linked(SOURCE, 2)
    mixed.found_by.append(FoundBy(source="similar", query="similar to S9"))
    scores = word_scores([linked(SOURCE, 3), linked("similar", 3), mixed, linked("similar", 5)], queries)
    assert scores[0] == scores[1] == scores[2] == scores[3]     # same weight, one shared cap of 3 seeds
    assert word_scores([linked("similar", 1)], queries)[0] < scores[0]


def test_core_term_is_the_word_most_queries_share():
    from app.services.snowball import core_term
    plan = ["creatine supplementation and muscle strength in older adults", "creatine muscle strength older adults",
            "dose response creatine elderly resistance training"]
    assert core_term(plan) == "creatine"
    assert core_term(["the of and"]) is None
    assert core_term(["randomized controlled trial of caffeine", "caffeine and sleep"]) == "caffeine"   # generic skipped
