"""Prefilter ranking: a short title matching one query fully beats a long title touching many words."""

from app.domain.schemas import Candidate, FoundBy, PaperRecord
from app.services.prefilter import best_query_match, keywords, prefilter


def cand(title, abstract="x"):
    return Candidate(paper=PaperRecord(source="openalex", title=title, abstract=abstract),
                     found_by=[FoundBy(source="openalex", query="q")])


def test_best_query_match_is_the_best_share_of_one_query():
    title = keywords(["Acute Creatine Supplementation in Older Men"])
    queries = [keywords(["creatine supplementation older men"]), keywords(["creatine sarcopenia"])]
    assert best_query_match(title, queries) == 1.0
    assert best_query_match(keywords(["Sarcopenia in rats"]), queries) == 0.5
    assert best_query_match(title, []) == 0.0


def test_exact_short_title_beats_verbose_scattered_match():
    queries = ["creatine supplementation older men", "phosphocreatine metabolism aging muscle",
               "muscle protein synthesis creatine aging", "dose response creatine elderly resistance training"]
    exact = cand("Acute Creatine Supplementation in Older Men")
    verbose = cand("Resistance training dose, muscle protein and metabolism in aging",   # no query fully
                   abstract="creatine elderly response muscle aging metabolism synthesis protein training")
    assert prefilter([verbose, exact], queries, keep=1) == [exact]


# ---------- shared foundations (1 Dec 2026: "Attention Is All You Need" for the topic "transformer") ----------

def linked(title, links, citations=0):
    """A candidate found by citation chasing: `links` seed papers point to it."""
    c = cand(title)
    c.paper.citation_count = citations
    c.found_by = [FoundBy(source="citations", query=f"references of W{n}") for n in range(links)]
    return c


def test_a_paper_most_seed_papers_cite_is_screened_first_whatever_its_title():
    from app.services.prefilter import promote_foundations, seed_links
    vaswani = linked("Attention Is All You Need", links=7, citations=128826)
    others = [cand(f"Transformer architecture study {i}") for i in range(80)]
    kept = prefilter(others + [vaswani], ["transformer architecture"], keep=60)
    assert kept[0] is vaswani                                  # before: ranked far below 60 by its title words
    assert seed_links(vaswani) == 7
    once = linked("Some paper one seed cites", links=1)
    assert promote_foundations([once, vaswani])[0] is vaswani
    assert promote_foundations([once])[0] is once              # below CONSENSUS_LINKS: order unchanged


def test_at_most_five_foundations_are_promoted_most_linked_first():
    from app.services.prefilter import promote_foundations
    core = [linked(f"Classic {n}", links=n) for n in range(4, 11)]          # 7 papers with 4..10 links
    ranked = [cand("best by words")] + core
    out = promote_foundations(ranked)
    assert [c.paper.title for c in out[:5]] == ["Classic 10", "Classic 9", "Classic 8", "Classic 7", "Classic 6"]
    assert out[5].paper.title == "best by words"                # the rest keep their order
    assert len(out) == len(ranked)
