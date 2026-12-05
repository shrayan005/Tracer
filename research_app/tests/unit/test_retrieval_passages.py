"""Which passages an answer reads (4 Dec 2026): refill under the per-paper cap, dynamic k, small-to-big."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

from app.services import retrieval_service as rs
from app.services.retrieval_service import Hit, cut, diversify, join_overlapping, relevance


def hit(cid, paper=1, rel=None, position=None, kind="results", title="Results", text="t") -> Hit:
    return Hit(chunk_id=cid, paper_id=paper, kind=kind, title=title, text=text, score=1.0 / cid,
               relevance=rel, position=position)


# ---------- refill ----------

def test_the_cap_alone_leaves_places_empty_when_one_paper_is_searched():
    hits = [hit(i) for i in range(1, 11)]                                  # all from paper 1 (a named paper)
    assert len(diversify(hits, k=8, per_paper=3)) == 3


def test_refill_fills_the_empty_places_in_ranked_order():
    hits = [hit(1), hit(2), hit(3), hit(4), hit(5, paper=2), hit(6), hit(7)]
    picked = diversify(hits, k=6, per_paper=3, refill=True)
    assert [h.chunk_id for h in picked] == [1, 2, 3, 4, 5, 6]              # 4 and 6 were skipped by the cap


def test_refill_changes_nothing_when_the_cap_already_fills_k():
    hits = [hit(1), hit(2), hit(3), hit(4), hit(5, paper=2), hit(6, paper=3), hit(7, paper=4)]
    assert diversify(hits, k=4, per_paper=3, refill=True) == diversify(hits, k=4, per_paper=3)


# ---------- dynamic k ----------

def test_relevance_maps_a_logit_to_0_1():
    assert relevance(0) == 0.5
    assert relevance(8) > 0.99 and relevance(-8) < 0.01
    assert relevance(1e6) == relevance(30)                                 # no overflow


def test_dynamic_k_keeps_the_relevant_passages_within_min_and_max():
    hits = [hit(i, rel=r) for i, r in enumerate([0.99, 0.9, 0.7, 0.3, 0.1, 0.05], start=1)]
    assert [h.chunk_id for h in cut(hits, 2, 5, 0.5)] == [1, 2, 3]         # 3 relevant
    assert [h.chunk_id for h in cut(hits, 4, 5, 0.5)] == [1, 2, 3, 4]      # at least min_k
    assert [h.chunk_id for h in cut(hits, 1, 2, 0.5)] == [1, 2]            # at most max_k


def test_dynamic_k_keeps_the_fused_order_when_the_reranker_did_not_reorder():
    hits = [hit(1, rel=0.2), hit(2, rel=0.9), hit(3, rel=0.1), hit(4, rel=0.8)]
    assert [h.chunk_id for h in cut(hits, 1, 4, 0.5)] == [2, 4]            # the relevant ones, fused order
    assert [h.chunk_id for h in cut(hits, 3, 4, 0.5)] == [1, 2, 4]         # topped up with the best of the rest


def test_hits_below_the_reranked_candidates_count_as_not_relevant():
    hits = [hit(1, rel=0.9), hit(2, rel=0.8), hit(3), hit(4), hit(5)]      # only the best 2 were reranked
    assert [h.chunk_id for h in cut(hits, 1, 5, 0.5)] == [1, 2]
    assert [h.chunk_id for h in cut(hits, 3, 5, 0.5)] == [1, 2, 3]         # unscored ones only top up to min_k


async def test_the_reranker_gives_relevance_and_may_leave_the_order_alone():
    class Scores:
        async def scores(self, question, passages):
            return [-5.0, 5.0]
    service = rs.RetrievalService(None, None, reranker=Scores(), rerank_reorder=False)
    hits = [hit(1), hit(2)]
    out = await service._rerank("q", hits)
    assert [h.chunk_id for h in out] == [1, 2]                             # fused order kept
    assert out[0].relevance < 0.01 and out[1].relevance > 0.99


# ---------- small-to-big ----------

def test_neighbours_are_joined_without_the_chunkers_repeated_sentence():
    first = "Twenty men took part. They took 5 g a day."
    second = "They took 5 g a day. Strength rose by 10%."
    assert join_overlapping(first, second) == "Twenty men took part. They took 5 g a day. Strength rose by 10%."
    assert join_overlapping("A first one.", "A second one.") == "A first one. A second one."


def fake_uow(rows):
    @asynccontextmanager
    async def uow():
        class Session:
            async def execute(self, statement):
                return SimpleNamespace(all=lambda: rows)
        yield Session()
    return uow


def row(cid, position, text, paper=1, kind="results", title="Results"):
    return SimpleNamespace(id=cid, paper_id=paper, position=position, kind=kind, title=title, text=text)


async def test_the_best_hits_read_their_neighbours_in_the_same_section_only():
    rows = [row(10, 4, "Methods text.", kind="methods", title="Methods"),   # another section: not joined
            row(11, 5, "Before."), row(12, 6, "The hit."), row(13, 7, "After."),
            row(20, 2, "Other before."), row(21, 3, "Other hit.")]
    service = rs.RetrievalService(fake_uow(rows), None)
    hits = [hit(12, position=6, text="The hit."), hit(21, position=3, text="Other hit."),
            hit(30, position=9, text="Third, beyond top.")]
    out = await service.expand(hits, top=2, window=2)
    assert out[0].text == "Before. The hit. After." and out[0].neighbors == 2
    assert out[1].text == "Other before. Other hit." and out[1].neighbors == 1
    assert out[2].text == "Third, beyond top." and out[2].neighbors == 0
    assert hits[0].text == "The hit."                                       # the original hits are not changed


async def test_a_neighbour_that_is_itself_a_hit_is_not_sent_twice():
    rows = [row(11, 5, "First hit."), row(12, 6, "Second hit.")]
    service = rs.RetrievalService(fake_uow(rows), None)
    hits = [hit(11, position=5, text="First hit."), hit(12, position=6, text="Second hit.")]
    out = await service.expand(hits, top=2, window=1)
    assert [h.text for h in out] == ["First hit.", "Second hit."]


def test_dynamic_k_uses_max_k_with_scores_and_the_fixed_k_without():
    hits = [hit(i, paper=i, rel=0.9) for i in range(1, 21)]                 # 20 relevant passages, 20 papers
    service = rs.RetrievalService(None, None, dynamic_k=(3, 12, 0.5))
    assert len(service._pick(hits, 8, dynamic=True)) == 12                  # relevant: up to max_k
    assert len(service._pick(hits, 15, dynamic=True)) == 15                 # Detailed keeps its bigger k
    assert len(service._pick(hits, 8, dynamic=False)) == 8                  # not asked for (e.g. draft writer)
    for h in hits:
        h.relevance = None                                                  # the reranker failed
    assert len(service._pick(hits, 8, dynamic=True)) == 8                   # the normal k, not 12
