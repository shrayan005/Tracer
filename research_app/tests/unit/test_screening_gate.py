"""Screening's embedding gate: clear cases decided by similarity, only borderline papers go to the LLM."""

import json

from app.domain.errors import ProviderRateLimited
from app.domain.schemas import PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.screening_service import ScreeningService, guess_study_type
from tests.fakes import FakeProvider

BRIEF = "creatine and muscle strength in older adults"


async def no_sleep(_seconds):
    pass


class FakeEmbedder:
    """Vectors chosen per text: the brief is [1, 0]; a paper's vector gives its similarity to the brief."""

    def __init__(self, similarity: dict[str, float], fail=False):
        self.similarity, self.fail, self.calls = similarity, fail, []

    async def embed(self, texts, task):
        self.calls.append((task, list(texts)))
        if self.fail:
            raise ProviderRateLimited("gemini-embed", "quota used up", status=429)
        out = []
        for t in texts:
            if task == "query":
                out.append([1.0, 0.0])
            else:
                s = self.similarity[t.split("\n")[0]]
                out.append([s, (1 - s * s) ** 0.5])
        return out


def paper(title, abstract="An abstract.", pub_types=()):
    return PaperRecord(source="openalex", title=title, abstract=abstract, pub_types=list(pub_types))


def llm_reply(*ids, relevance=5):
    return json.dumps({"results": [{"id": i, "relevance": relevance, "reason": "r", "study_type": "cohort"}
                                   for i in ids]})


def service(embedder, replies):
    provider = FakeProvider("fake", replies)
    return ScreeningService(LlmGateway([provider], sleep=no_sleep), embedder=embedder,
                            include_at=0.75, exclude_below=0.62), provider


async def test_clear_papers_skip_the_llm_and_borderline_ones_go_to_it():
    papers = [paper("A randomized trial of creatine in older men"), paper("Knee surgery outcomes"),
              paper("Creatine and bone"), paper("Creatine pilot study in older women")]
    sims = {"A randomized trial of creatine in older men": 0.80, "Knee surgery outcomes": 0.55,
            "Creatine and bone": 0.70, "Creatine pilot study in older women": 0.78}
    screener, provider = service(FakeEmbedder(sims), [llm_reply(2, 3)])
    results = await screener.screen(BRIEF, papers)
    assert provider.calls == 1
    sent = provider.last_kwargs["messages"][-1]["content"]
    assert "Creatine and bone" in sent and "older women" in sent          # borderline + design unknown -> LLM
    assert "older men" not in sent and "Knee" not in sent
    assert results[0].relevance == 8 and results[0].study_type == "randomized_trial"   # 7 + 1 step above 0.75
    assert "without an LLM call" in results[0].reason
    assert results[1].relevance == 2                                      # excluded
    assert results[2].relevance == 5 and results[3].relevance == 5        # the LLM's scores
    assert dict(screener.gate_counts) == {"gate_included": 1, "gate_excluded": 1, "sent_to_llm": 2}


async def test_a_title_without_abstract_is_never_included_by_the_gate():
    screener, provider = service(FakeEmbedder({"Creatine RCT in older adults": 0.9}), [llm_reply(0)])
    results = await screener.screen(BRIEF, [paper("Creatine RCT in older adults", abstract=None,
                                                  pub_types=["Randomized Controlled Trial"])])
    assert provider.calls == 1 and results[0].relevance == 5


async def test_a_failed_embedding_sends_every_paper_to_the_llm():
    screener, provider = service(FakeEmbedder({}, fail=True), [llm_reply(0, 1)])
    results = await screener.screen(BRIEF, [paper("a"), paper("b")])
    assert provider.calls == 1 and set(results) == {0, 1}


async def test_without_an_embedder_nothing_changes():
    provider = FakeProvider("fake", [llm_reply(0)])
    results = await ScreeningService(LlmGateway([provider], sleep=no_sleep)).screen(BRIEF, [paper("a")])
    assert provider.calls == 1 and results[0].relevance == 5


async def test_embeddings_are_cached_between_calls():
    embedder = FakeEmbedder({"a": 0.9, "b": 0.5})
    screener, _ = service(embedder, [])
    p = [paper("a meta-analysis"), paper("b")]
    embedder.similarity["a meta-analysis"] = 0.9
    await screener.screen(BRIEF, p)
    await screener.screen(BRIEF, p)                                       # adaptive screening re-sends the brief
    assert len(embedder.calls) == 2                                       # brief + papers, once each


def test_study_type_from_tags_and_phrases():
    assert guess_study_type(paper("Creatine in older adults", pub_types=["Meta-Analysis"])) == "meta_analysis"
    assert guess_study_type(paper("Creatine in older adults: a systematic review and meta-analysis")) == "meta_analysis"
    assert guess_study_type(paper("Creatine for older adults: a review")) == "narrative_review"
    # a review's abstract mentions randomised trials: still a review
    assert guess_study_type(paper("Creatine and ageing", "This review summarises randomized trials.")) == \
        "narrative_review"
    assert guess_study_type(paper("Creatine in older men", "A randomised, placebo-controlled study.")) == \
        "randomized_trial"
    assert guess_study_type(paper("Triceps EMG during push-downs", "Twelve men performed push-downs.")) is None
