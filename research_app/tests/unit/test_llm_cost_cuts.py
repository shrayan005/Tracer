"""LLM cost cuts (30 Nov 2026): reuse of connections / gap write-ups for unchanged inputs, a stable prompt prefix
for Ask (provider prompt caching), and cached-token counts recorded from the providers' usage data."""

import json
from types import SimpleNamespace

from app.domain.errors import ProviderRejected
from app.domain.schemas import EvidenceGaps
from app.integrations.llm.gateway import CACHED_NOTE, LlmGateway, cache_key
from app.integrations.llm.providers import ProviderResponse, cached_tokens
from app.services.connection_service import ConnectionService
from app.services.gap_service import GapService
from app.services.synthesis_service import LLM_CACHE, stored_llm_cache
from tests.fakes import FakeProvider
from tests.unit.test_connections import PAPERS, analyzed
from tests.unit.test_gaps import PAPERS as GAP_PAPERS


async def no_sleep(_s):
    pass


GROUPING = json.dumps({"groups": [{"question": "Does training increase strength?", "finding": "both found gains",
                                   "members": [{"claim_id": "P1.C1", "stance": "supports"},
                                               {"claim_id": "P2.C1", "stance": "supports"}]}]})
WRITE_UP = json.dumps({"summary": "Samples are small and no study reports blinding.",
                       "next_studies": ["A larger, blinded study."]})


# ---------- connections: reuse for the same prompt ----------

async def test_connections_are_reused_when_papers_and_claims_are_unchanged():
    provider = FakeProvider("a", [GROUPING])
    service = ConnectionService(LlmGateway([provider], sleep=no_sleep))
    first, flags, entry = await service.connect_reusing("brief", PAPERS, None)
    assert provider.calls == 1 and entry is not None and entry["provider"] == "a"

    again, again_flags, again_entry = await service.connect_reusing("brief", PAPERS, entry)
    assert provider.calls == 1                                           # no second LLM call
    assert [c.model_dump() for c in again] == [c.model_dump() for c in first] and again_flags == flags
    assert again_entry["key"] == entry["key"]


async def test_a_changed_claim_brief_or_model_asks_again():
    provider = FakeProvider("a", [GROUPING, GROUPING, GROUPING])
    service = ConnectionService(LlmGateway([provider], sleep=no_sleep))
    _, _, entry = await service.connect_reusing("brief", PAPERS, None)
    changed = [PAPERS[0], (102, "(Stasinaki et al., 2018)", "lab_experiment",
                           analyzed(("training (before vs after)", "1-RM", "decrease"))), *PAPERS[2:]]
    await service.connect_reusing("brief", changed, entry)
    await service.connect_reusing("another brief", PAPERS, entry)
    assert provider.calls == 3
    prompt = [{"role": "user", "content": "x"}]
    key = cache_key("connect-1", "a", "a-model", prompt, EvidenceGaps)
    assert key == cache_key("connect-1", "a", "a-model", [dict(prompt[0])], EvidenceGaps)
    assert key != cache_key("connect-1", "a", "a-model-2", prompt, EvidenceGaps)      # another model
    assert key != cache_key("connect-2", "a", "a-model", prompt, EvidenceGaps)        # another prompt version


async def test_a_fallback_models_grouping_is_not_stored():
    routed = FakeProvider("groq", [ProviderRejected("groq", "bad")])
    fallback = FakeProvider("gemini", [GROUPING])
    service = ConnectionService(LlmGateway([routed, fallback], sleep=no_sleep, routes={"connect": ["groq"]}))
    connections, flags, entry = await service.connect_reusing("brief", PAPERS, None)
    assert connections and entry is None                                 # next run tries groq again
    assert any("made by gemini" in f for f in flags)


async def test_no_call_when_fewer_than_two_papers_have_claims():
    provider = FakeProvider("a", [])
    service = ConnectionService(LlmGateway([provider], sleep=no_sleep))
    no_claims = (106, "(Empty, 2020)", "lab_experiment", analyzed())
    assert await service.connect_reusing("brief", [PAPERS[0], no_claims], None) == ([], [], None)
    assert await service.connect("brief", [PAPERS[0], no_claims]) == ([], [])
    assert provider.calls == 0


async def test_connect_without_reuse_always_asks():                       # evals measure the model every time
    provider = FakeProvider("a", [GROUPING, GROUPING])
    service = ConnectionService(LlmGateway([provider], sleep=no_sleep))
    await service.connect("brief", PAPERS)
    await service.connect("brief", PAPERS)
    assert provider.calls == 2


# ---------- gap write-up: reuse for the same counted gaps ----------

async def test_gap_write_up_is_reused_and_still_checked():
    provider = FakeProvider("a", [WRITE_UP])
    service = GapService(LlmGateway([provider], sleep=no_sleep))
    first, entry = await service.find_reusing("brief", GAP_PAPERS, "general", None)
    again, again_entry = await service.find_reusing("brief", GAP_PAPERS, "general", entry)
    assert provider.calls == 1 and again.model_dump() == first.model_dump() and again_entry["key"] == entry["key"]
    # a stored write-up whose numbers are not counted any more would still be caught: the checks run again
    bad = {"key": entry["key"], "output": {"summary": "37% had under 10 people.", "next_studies": []}}
    checked, bad_entry = await service.find_reusing("brief", GAP_PAPERS, "general", bad)
    assert checked.write_up is None and bad_entry is None and provider.calls == 1


async def test_a_rejected_write_up_is_not_stored():
    reply = json.dumps({"summary": "37% of studies had under 10 people.", "next_studies": []})
    service = GapService(LlmGateway([FakeProvider("a", [reply])], sleep=no_sleep))
    gaps, entry = await service.find_reusing("brief", GAP_PAPERS, "general", None)
    assert gaps.write_up is None and entry is None                       # a new write-up may pass next time


def test_the_cache_rides_along_in_the_gaps_json_and_readers_ignore_it():
    stored = EvidenceGaps(n_papers=2, gaps=["g"]).model_dump(mode="json") | {LLM_CACHE: {"connect": {"key": "k"}}}
    assert stored_llm_cache(SimpleNamespace(gaps=stored)) == {"connect": {"key": "k"}}
    assert stored_llm_cache(None) == {} and stored_llm_cache(SimpleNamespace(gaps=None)) == {}
    assert "llm_cache" not in EvidenceGaps.model_validate(stored).model_dump()


# ---------- Ask: the stable part of the prompt comes first ----------

def test_every_answer_setting_shares_the_same_system_prompt_and_the_question_comes_last():
    from app.services.ask_service import DETAILED, SHORT, AnswerLength, AskService
    from app.services.research_agent import AGENT_ANSWER_RULE
    asking = AskService(None, None, None)
    settings = [SHORT, DETAILED, AnswerLength(5, AGENT_ANSWER_RULE, 5000)]
    prompts = [asking._messages("Did it help?", [], {}, [], length) for length in settings]
    assert len({p[0]["content"] for p in prompts}) == 1                  # one prefix for Short, Detailed and Agent
    for prompt, length in zip(prompts, settings):
        assert prompt[-1]["content"].endswith(f"Answer length: {length.rule}\n\nQuestion: Did it help?")


def test_follow_ups_start_with_the_previous_turns_prompt_prefix():
    from app.services.ask_service import AskService
    asking = AskService(None, None, None)
    turn = [SimpleNamespace(role="user", content="Q1"), SimpleNamespace(role="assistant", content="A1")]
    first = asking._messages("Q2", [], {}, turn)
    second = asking._messages("Q3", [], {}, turn + [SimpleNamespace(role="user", content="Q2"),
                                                     SimpleNamespace(role="assistant", content="A2")])
    assert second[:len(first) - 1] == first[:-1]                         # system + history: a shared prefix


# ---------- cached tokens: read from the usage data, recorded in llm_calls ----------

def test_cached_tokens_are_read_from_the_usage_data():
    openai_style = SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=1536))
    assert cached_tokens(openai_style) == 1536
    assert cached_tokens(SimpleNamespace(prompt_tokens_details={"cached_tokens": 64})) == 64
    assert cached_tokens(SimpleNamespace(prompt_tokens_details=None,
                                         model_extra={"cached_content_token_count": 900})) == 900
    assert cached_tokens(SimpleNamespace(prompt_tokens_details=None)) == 0   # Gemini / Groq today
    assert cached_tokens(None) == 0


class CachingProvider(FakeProvider):
    async def chat(self, messages, *, max_tokens, temperature, json_mode):
        self.calls += 1
        return ProviderResponse(text=self.script.pop(0), finish_reason="stop", input_tokens=3000, output_tokens=5,
                                thinking_tokens=0, cached_tokens=2048)


async def test_cached_tokens_are_recorded_as_a_note_on_the_ok_call():
    records = []

    async def sink(record):
        records.append(record)
    await LlmGateway([CachingProvider("a", ["hi"])], usage_sink=sink, sleep=no_sleep).complete(
        [{"role": "user", "content": "x"}], purpose="chat")
    await LlmGateway([FakeProvider("b", ["hi"])], usage_sink=sink, sleep=no_sleep).complete(
        [{"role": "user", "content": "x"}], purpose="chat")
    assert records[0].status == "ok" and records[0].error == f"{CACHED_NOTE}2048"
    assert records[1].error is None                                      # nothing cached: no note
