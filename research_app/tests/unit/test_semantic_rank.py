"""Semantic prefilter: word signals + similarity to the brief decide the cut and the screening order;
any embedding problem falls back to the word prefilter."""

import asyncio
from types import SimpleNamespace

import pytest

from app.domain.errors import ProviderRateLimited
from app.domain.schemas import Candidate, FoundBy, PaperRecord
from app.services.prefilter import (SemanticRank, combined_scores, prefilter, rank_for_screening,
                                    semantic_prefilter, semantic_rank_options)

QUERIES = ["creatine supplementation older adults strength"]


def cand(title, abstract="an abstract"):
    return Candidate(paper=PaperRecord(source="openalex", title=title, abstract=abstract),
                     found_by=[FoundBy(source="openalex", query="q")])


# word-rich but off the brief / few query words but exactly the brief ("men 55-75 yr", via citation chasing)
WORDY = cand("Creatine supplementation strength in older adults: rodent muscle signalling")
QUIET = cand("Effects of creatine and exercise training on fitness in men 55-75 yr old")
FILLER = [cand(f"Unrelated paper {i}") for i in range(4)]
SIMS = {WORDY.paper.title: 0.60, QUIET.paper.title: 0.85, **{c.paper.title: 0.55 for c in FILLER}}


def similar_from(table, calls=None):
    async def similar(papers):
        if calls is not None:
            calls.append([p.title for p in papers])
        return [table[p.title] for p in papers]
    return similar


def test_similarity_lifts_an_on_topic_paper_with_few_query_words():
    candidates = [WORDY, QUIET, *FILLER]
    assert prefilter(candidates, QUERIES, keep=1) == [WORDY]                     # words alone
    sims = [SIMS[c.paper.title] for c in candidates]
    assert semantic_prefilter(candidates, QUERIES, sims, keep=1, weight=1.5) == [QUIET]
    assert semantic_prefilter(candidates, QUERIES, sims, keep=1, weight=0.0) == [WORDY]   # weight 0 = words


def test_a_missing_similarity_counts_as_the_lowest():
    candidates = [WORDY, QUIET, FILLER[0]]
    assert combined_scores(candidates, QUERIES, [None, 0.8, 0.5]) == combined_scores(candidates, QUERIES,
                                                                                     [0.5, 0.8, 0.5])


async def test_rank_for_screening_embeds_the_word_pool_and_keeps_the_rest_in_word_order():
    candidates = [*FILLER, QUIET, WORDY]
    calls = []
    ranking = await rank_for_screening(candidates, QUERIES, keep=6, similar=similar_from(SIMS, calls), pool=2)
    assert ranking.semantic and ranking.embedded == 2 and ranking.error is None
    by_words = prefilter(candidates, QUERIES, keep=6)
    assert calls == [[c.paper.title for c in by_words[:2]]]           # only the word score's best 2 embedded
    assert ranking.kept[2:] == by_words[2:]                           # the rest below, in word order
    assert {id(c) for c in ranking.kept[:2]} == {id(c) for c in by_words[:2]}


async def test_rank_for_screening_without_an_embedder_is_the_word_prefilter():
    candidates = [WORDY, QUIET, *FILLER]
    ranking = await rank_for_screening(candidates, QUERIES, keep=3)
    assert not ranking.semantic and ranking.kept == prefilter(candidates, QUERIES, keep=3)


@pytest.mark.parametrize("error", [ProviderRateLimited("gemini-embed", "quota used up", status=429),
                                   RuntimeError("no GEMINI_API_KEY")])
async def test_an_embedding_failure_falls_back_to_the_word_prefilter(error):
    async def failing(papers):
        raise error

    candidates = [WORDY, QUIET, *FILLER]
    ranking = await rank_for_screening(candidates, QUERIES, keep=3, similar=failing)
    assert not ranking.semantic and ranking.error
    assert ranking.kept == prefilter(candidates, QUERIES, keep=3)


async def test_a_slow_embedding_falls_back_after_the_timeout():
    async def slow(papers):
        await asyncio.sleep(5)

    candidates = [WORDY, QUIET]
    ranking = await rank_for_screening(candidates, QUERIES, keep=2, similar=slow, timeout_s=0.01)
    assert not ranking.semantic and ranking.kept == prefilter(candidates, QUERIES, keep=2)


def test_options_need_the_gate_and_a_key():
    s = SimpleNamespace(semantic_rank_enabled=True, screen_gate_enabled=True, gemini_api_key="k",
                        semantic_rank_weight=2.0, semantic_rank_pool=150, semantic_rank_timeout_seconds=60)
    assert semantic_rank_options(s) == SemanticRank(weight=2.0, pool=150, timeout_s=60)
    for off in ({"semantic_rank_enabled": False}, {"screen_gate_enabled": False}, {"gemini_api_key": None}):
        assert semantic_rank_options(SimpleNamespace(**{**vars(s), **off})) is None
