"""Screening's embedding gate: clear cases decided by similarity, only borderline papers go to the LLM."""

import json

import pytest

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


async def test_on_a_brief_whose_best_papers_score_low_the_cut_follows_them_down():
    """4 Dec 2026: "an overview of Transformer models": best papers ~0.73, BERT and Swin ~0.63-0.65 were excluded."""
    sims = {"Survey A": 0.76, "Survey B": 0.74, "Survey C": 0.73, "Survey D": 0.72, "Survey E": 0.72,
            "Swin": 0.65, "Off topic": 0.55}
    screener, provider = service(FakeEmbedder(sims), [llm_reply(*range(6))])
    screener.exclude_below = 0.673
    results = await screener.screen(BRIEF, [paper(t) for t in sims])
    assert results[5].relevance == 5                                      # Swin: to the LLM, not excluded
    assert results[6].relevance == 2                                      # still far below the best: excluded
    assert screener.exclude_cut(BRIEF, [0.0]) == pytest.approx(0.734 - 0.13)   # the reference only rises


async def test_on_a_brief_whose_best_papers_score_high_the_fixed_cut_stays():
    sims = {f"Close {i}": 0.88 for i in range(5)} | {"Far": 0.66}
    screener, _ = service(FakeEmbedder(sims), [llm_reply(*range(5))])
    screener.exclude_below = 0.673
    results = await screener.screen(BRIEF, [paper(t) for t in sims])
    assert results[5].relevance == 2 and "excluded without an LLM call" in results[5].reason


async def test_protected_papers_are_never_excluded_by_the_gate():
    screener, provider = service(FakeEmbedder({"BERT": 0.40, "Close": 0.90}), [llm_reply(0)])
    results = await screener.screen(BRIEF, [paper("BERT"), paper("Close")], protect={0})
    sent = provider.last_kwargs["messages"][-1]["content"]
    assert "BERT" in sent and results[0].relevance == 5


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


async def test_a_full_cache_is_emptied_without_losing_the_texts_of_the_current_call(monkeypatch):
    import app.services.screening_service as module
    monkeypatch.setattr(module, "CACHE_SIZE", 3)
    embedder = FakeEmbedder({"a": 0.9, "b": 0.5, "c": 0.7})
    screener, _ = service(embedder, [])
    first = await screener.similarities(BRIEF, [paper("a")])             # brief + a cached (2 of 3)
    both = await screener.similarities(BRIEF, [paper("a"), paper("b"), paper("c")])   # would hold 4 > 3
    assert round(first[0], 3) == round(both[0], 3) == 0.9                # 'a' was cached, then cleared: re-embedded
    assert [round(x, 3) for x in both[1:]] == [0.5, 0.7]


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


# ---------- borderline rule (30 Nov 2026): an LLM 5/10 close to the brief counts as relevant ----------

async def test_a_borderline_five_close_to_the_brief_counts_as_relevant():
    papers = [paper("Elbow torque strategies"), paper("Rat triceps EMG"), paper("Triceps tendon repair")]
    sims = {"Elbow torque strategies": 0.72, "Rat triceps EMG": 0.66, "Triceps tendon repair": 0.73}
    replies = [json.dumps({"results": [
        {"id": 0, "relevance": 5, "reason": "partly", "study_type": "lab_experiment"},
        {"id": 1, "relevance": 5, "reason": "animals", "study_type": "lab_experiment"},
        {"id": 2, "relevance": 4, "reason": "surgery", "study_type": "cohort"}]})]
    provider = FakeProvider("fake", replies)
    screener = ScreeningService(LlmGateway([provider], sleep=no_sleep), embedder=FakeEmbedder(sims),
                                include_at=0.75, exclude_below=0.62, borderline_sim=0.70)
    results = await screener.screen(BRIEF, papers)
    assert results[0].relevance == 6 and "borderline 5/10" in results[0].reason      # raised
    assert results[1].relevance == 5                                                 # 5/10 but not close enough
    assert results[2].relevance == 4                                                 # only 5/10 is borderline
    assert screener.gate_counts["borderline_raised"] == 1


async def test_borderline_rule_off_or_without_embeddings_keeps_the_llm_score():
    sims = {"Elbow torque strategies": 0.72}
    screener, _ = service(FakeEmbedder(sims), [llm_reply(0)])                  # borderline_sim None: off
    assert (await screener.screen(BRIEF, [paper("Elbow torque strategies")]))[0].relevance == 5
    provider = FakeProvider("fake", [llm_reply(0)])
    failing = ScreeningService(LlmGateway([provider], sleep=no_sleep), embedder=FakeEmbedder({}, fail=True),
                               include_at=0.75, exclude_below=0.62, borderline_sim=0.70)
    assert (await failing.screen(BRIEF, [paper("Elbow torque strategies")]))[0].relevance == 5


async def test_borderline_rule_works_without_the_gate_thresholds():
    provider = FakeProvider("fake", [llm_reply(0)])
    screener = ScreeningService(LlmGateway([provider], sleep=no_sleep), embedder=FakeEmbedder({"x": 0.71}),
                                borderline_sim=0.70)
    results = await screener.screen(BRIEF, [paper("x")])
    assert provider.calls == 1 and results[0].relevance == 6


def test_screen_prompt_asks_for_direct_evidence_not_reviews_first():
    from app.services.screening_service import SCREEN_PROMPT
    assert "primary study" in SCREEN_PROMPT and "{brief}" in SCREEN_PROMPT
    assert "animals" in SCREEN_PROMPT
