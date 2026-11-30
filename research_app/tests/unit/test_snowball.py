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
