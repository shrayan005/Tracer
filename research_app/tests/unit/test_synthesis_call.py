"""Connections + gap write-up in ONE call (SYNTHESIS_ONE_CALL): same checks as the separate calls, one request."""

import json

from app.domain.errors import ProviderRejected
from app.integrations.llm.gateway import LlmGateway
from app.services.connection_service import CONNECT_FAILED
from app.services.gap_service import WRITE_UP_FAILED
from app.services.synthesis_call import CombinedSynthesis
from tests.fakes import FakeProvider
from tests.unit.test_connections import PAPERS
from tests.unit.test_gaps import paper

FACTS = [paper(f"(P{i}, 2020)", n=12) for i in range(5)]        # counted gaps: small samples, no trials, ...
GROUP = {"question": "Does training increase strength?", "finding": "Both papers find more strength.",
         "why_differ": None, "members": [{"claim_id": "P1.C1", "stance": "supports"},
                                         {"claim_id": "P2.C1", "stance": "supports"}]}


def answer(summary="Most studies are small and none is a randomised trial.", studies=("A larger randomised trial.",),
           groups=(GROUP,)) -> str:
    return json.dumps({"groups": list(groups), "gaps": {"summary": summary, "next_studies": list(studies)}})


def combined(script):
    provider = FakeProvider("groq", script)

    async def no_sleep(_s):
        pass

    return CombinedSynthesis(LlmGateway([provider], max_retries=0, sleep=no_sleep)), provider


async def test_one_call_gives_checked_connections_and_write_up():
    svc, provider = combined([answer()])
    out = await svc.run("training and strength", PAPERS, FACTS)
    assert provider.calls == 1
    assert len(out.connections) == 1 and out.connections[0].relation == "agree"
    assert out.gaps.gaps and out.gaps.write_up.next_studies == ["A larger randomised trial."]
    assert out.entry is not None and not out.reused
    prompt = provider.last_kwargs["messages"][-1]["content"]
    assert "TASK 1" in prompt and "TASK 2" in prompt and "P1.C1" in prompt and "Gaps found:" in prompt


async def test_write_up_numbers_are_checked_against_the_gaps_facts_only():
    # 2026 is in the claims part of the prompt (a paper's year), never in the counted gaps: an invented number
    svc, _ = combined([answer(summary="Roberts (2026) is the only recent study.")])
    out = await svc.run("training and strength", PAPERS, FACTS)
    assert out.gaps.write_up is None and any("2026" in f for f in out.gaps.flags)
    assert len(out.connections) == 1                         # the connections half still stands
    assert out.entry is None                                 # not stored: the next run asks again


async def test_the_connections_checks_still_run():
    bad = {**GROUP, "members": [{"claim_id": "P1.C1", "stance": "supports"}, {"claim_id": "P9.C9", "stance": "supports"}]}
    svc, _ = combined([answer(groups=(bad,))])
    out = await svc.run("training and strength", PAPERS, FACTS)
    assert out.connections == [] and any("unknown claim id P9.C9" in f for f in out.connection_flags)


async def test_a_failed_call_fails_both_halves():
    svc, _ = combined([ProviderRejected("groq", "bad request")])
    out = await svc.run("training and strength", PAPERS, FACTS)
    assert out.connections == [] and out.connection_flags == [CONNECT_FAILED]
    assert WRITE_UP_FAILED in out.gaps.flags and out.gaps.gaps and out.entry is None


async def test_the_same_prompt_is_reused_without_a_call():
    svc, provider = combined([answer()])
    first = await svc.run("training and strength", PAPERS, FACTS)
    again = await svc.run("training and strength", PAPERS, FACTS, reuse=first.entry)
    assert provider.calls == 1 and again.reused and len(again.connections) == 1


async def test_only_one_task_needing_a_call_means_the_separate_path():
    svc, provider = combined([])
    assert await svc.run("training and strength", PAPERS[:1], FACTS) is None      # nothing to connect
    strong = [paper(f"(P{i}, 2020)", study_type=t, n=60, duration="3 months or more", control_group="yes",
                    randomized="yes", blinded="yes", effect_sizes="yes", data_available="yes")
              for i, t in enumerate(["randomized_trial", "randomized_trial", "meta_analysis", "cohort"])]
    assert await svc.run("training and strength", PAPERS, strong) is None          # no gaps to write up
    assert provider.calls == 0
