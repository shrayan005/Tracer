"""Screen v2: the brief becomes explicit criteria, the LLM answers each per paper, code turns answers into 0-10."""

import json

import pytest

from app.domain.schemas import CriteriaScreening, Criterion, PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.screening_service import ScreeningService, criteria_relevance
from tests.fakes import FakeProvider

BRIEF = "creatine and muscle strength in older adults"
CRITERIA = json.dumps({"criteria": [
    {"kind": "population", "question": "Are the participants older adults?"},
    {"kind": "intervention", "question": "Does it test creatine?"},
    {"kind": "outcome", "question": "Does it measure muscle strength?"},
]})
ASKED = [Criterion(kind=k, question="?") for k in ("population", "intervention", "outcome")]


async def no_sleep(_seconds):
    pass


def paper(title, abstract="An abstract."):
    return PaperRecord(source="openalex", title=title, abstract=abstract)


def answers(i, population="yes", intervention="yes", outcome="yes"):
    return {"id": i, "population": population, "intervention": intervention, "outcome": outcome,
            "reason": "r", "study_type": "randomized_trial"}


def service(replies, mode="criteria"):
    provider = FakeProvider("fake", replies)
    return ScreeningService(LlmGateway([provider], sleep=no_sleep), mode=mode), provider


def score(has_abstract=True, **given):
    return criteria_relevance(CriteriaScreening(id=0, reason="r", study_type="other", **given), ASKED, has_abstract)


def test_code_turns_answers_into_the_old_scale():
    assert score(population="yes", intervention="yes", outcome="yes") == 10
    assert score(population="yes", intervention="partly", outcome="yes") == 8       # combined intervention: 6-8
    assert score(population="yes", intervention="yes", outcome="no") == 6           # another outcome: still relevant
    assert score(population="no", intervention="yes", outcome="yes") == 4           # animals: below the gate
    assert score(population="no", intervention="no", outcome="yes") == 0            # two "no"s: not relevant
    assert score(population="yes", intervention="yes") == 9                         # left out = unclear
    assert score(False, population="yes", intervention="yes", outcome="yes") == 8   # no 9-10 on a title alone


async def test_criteria_are_asked_once_per_brief_and_answers_become_scores():
    screener, provider = service([CRITERIA,
                                  json.dumps({"results": [answers(0), answers(1, population="no"), answers(9)]}),
                                  json.dumps({"results": [answers(0, outcome="partly")]})])
    first = await screener.screen(BRIEF, [paper("Creatine in older men"), paper("Creatine in rats")])
    second = await screener.screen(BRIEF, [paper("Creatine and grip in older women")])
    assert provider.calls == 3                           # criteria once, then one batch per round
    assert first[0].relevance == 10 and first[1].relevance == 4 and 9 not in first
    assert "population no" in first[1].reason
    assert second[0].relevance == 8


async def test_a_failed_criteria_call_screens_the_old_way():
    old = json.dumps({"results": [{"id": 0, "relevance": 7, "reason": "r", "study_type": "cohort"}]})
    screener, provider = service(["not json"] * 3 + [old])
    results = await screener.screen(BRIEF, [paper("Creatine in older men")])
    assert results[0].relevance == 7


async def test_score_mode_never_asks_for_criteria():
    old = json.dumps({"results": [{"id": 0, "relevance": 7, "reason": "r", "study_type": "cohort"}]})
    screener, provider = service([old], mode="score")
    await screener.screen(BRIEF, [paper("Creatine in older men")])
    assert provider.calls == 1


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        service([], mode="vibes")
