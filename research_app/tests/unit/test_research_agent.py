"""The research agent's loop (Ask -> Agent) with a scripted LLM, fake search and fake section reads: every stop
rule, the code checks on its actions, and that a failed answer check sends it back to look for evidence."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.domain.errors import AllProvidersFailed
from app.domain.schemas import AgentDecision, AnswerDraft, AnswerSentence
from app.services import research_agent as ra
from app.services.ask_service import AskService
from app.services.research_agent import ResearchAgent
from app.services.retrieval_service import Hit

DOSE = "Participants took creatine monohydrate daily for twelve weeks of resistance training."
WOMEN = "In older women creatine increased leg press strength more than placebo did."
METHODS = "Thirty older women were randomly assigned to creatine or placebo groups before training."
PAPERS = {10: (1, "(Brose et al., 2003)"), 20: (2, "(Gualano et al., 2014)")}
CARDS = {10: "(Brose et al., 2003) · Creatine in older adults · randomised trial · 2003",
         20: "(Gualano et al., 2014) · Creatine in older women · randomised trial · 2014"}


def hit(cid, pid, text, kind="results"):
    return Hit(chunk_id=cid, paper_id=pid, kind=kind, title=None, text=text, score=1.0)


def go(action, **kw):
    return AgentDecision(thought=kw.pop("thought", f"I will {action}"), action=action, **kw)


def says(*sentences, answered=True, missing=None):
    return AnswerDraft(answered=answered, missing=missing,
                       sentences=[AnswerSentence(text=t, excerpt=e, quote=q) for t, e, q in sentences])


class FakeAsker:
    """What the agent uses from AskService: the gateway (decisions), retrieval, the answer writer."""

    def __init__(self, decisions, drafts, search=None):
        self.decisions, self.drafts = list(decisions), list(drafts)
        self.search_results = search or {}
        self.searches, self.prompts = [], []
        self.gateway = SimpleNamespace(complete_structured=self._decide)
        self.retrieval = SimpleNamespace(search=self._search)

    async def _decide(self, messages, schema, *, purpose, max_tokens):
        assert purpose == "agent"
        self.prompts.append(list(messages))
        step = self.decisions.pop(0)
        if isinstance(step, Exception):
            raise step
        return step, None

    async def _search(self, query, paper_ids, k):
        self.searches.append((query, paper_ids))
        return self.search_results.get(query, [])

    async def draft_answer(self, question, hits, papers, history, length):
        self.answer_passages = [h.chunk_id for h in hits]
        return self.drafts.pop(0)

    excerpts = staticmethod(AskService.excerpts)

    @asynccontextmanager
    async def unit_of_work(self):
        yield None


class FakeChunks:
    def __init__(self, session):
        pass

    async def kinds(self, paper_ids):
        return {10: ["abstract", "methods", "results"], 20: ["abstract", "methods", "results"]}

    async def section(self, paper_id, kind, limit=4):
        if (paper_id, kind) == (20, "methods"):
            return [SimpleNamespace(id=30, paper_id=20, kind="methods", title="Methods", text=METHODS)]
        return []


@pytest.fixture(autouse=True)
def fake_chunks(monkeypatch):
    monkeypatch.setattr(ra, "ChunkRepository", FakeChunks)


async def run(asker, **kw):
    events, result = [], None
    async for event, data in ResearchAgent(asker, **kw).run("What dose helps older women?", PAPERS, CARDS):
        if event == "result":
            result = data
        else:
            events.append(data)
    return events, result


async def test_searches_then_answers_and_stops_when_every_sentence_passes():
    asker = FakeAsker([go("search", query="creatine dose older women"), go("answer")],
                      [says(("Creatine helped older women.", "E1", "creatine increased leg press strength"))],
                      search={"creatine dose older women": [hit(1, 20, WOMEN), hit(2, 10, DOSE)]})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps] == ["search", "answer", "check"]
    assert steps[0]["input"] == "creatine dose older women" and steps[0]["result"] == "2 new passages from 2 papers"
    assert steps[2]["result"] == "all 1 sentences passed ✓"
    assert answer.detail == "agent" and answer.answered and not answer.parts[0].flags
    assert answer.parts[0].citation.paper_id == 20 and len(answer.steps) == 3
    opening = asker.prompts[0][1]["content"]                     # the agent sees the papers + their sections
    assert "[2] (Gualano et al., 2014) · Creatine in older women" in opening and "sections: abstract, methods" in opening


async def test_a_failed_check_sends_it_back_for_evidence_and_the_better_answer_wins():
    bad = says(("Thirty women took part.", "E1", "thirty women were enrolled"))          # quote not in E1
    good = says(("Thirty older women were randomised.", "E2", "Thirty older women were randomly assigned"))
    asker = FakeAsker([go("search", query="creatine women"), go("answer"),
                       go("read_section", paper=2, section="methods"), go("answer")], [bad, good],
                      search={"creatine women": [hit(1, 20, WOMEN)]})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps] == ["search", "answer", "check", "read_section", "answer", "check"]
    assert steps[2]["result"] == "1 of 1 sentences failed"
    feedback = asker.prompts[2][-1]["content"]                   # what the agent was told after the failed check
    assert "quote not found" in feedback and "answer again" in feedback
    assert steps[3]["input"] == "paper 2 · methods" and steps[3]["result"] == "read 1 passage"
    assert asker.answer_passages == [1, 30]                      # answer 2 used ALL passages seen, in order
    assert not answer.parts[0].flags and answer.parts[0].citation.chunk_id == 30


async def test_code_refuses_repeated_searches_and_unknown_papers():
    asker = FakeAsker([go("search", query="creatine dose"), go("search", query="Creatine  DOSE"),
                       go("read_section", paper=7, section="methods")],
                      [says(("Creatine was taken daily.", "E1", "creatine monohydrate daily"))],
                      search={"creatine dose": [hit(2, 10, DOSE)]})
    steps, _ = await run(asker, max_answers=1)
    assert [s["result"] for s in steps[:3]] == ["1 new passage from 1 paper", "repeated search: not run", "no paper 7"]
    assert asker.searches == [("creatine dose", [10, 20])]       # the repeat was never run
    assert steps[3]["action"] == "answer"                         # 2 refused steps in a row = no progress: answer


async def test_a_missing_section_is_refused_with_the_sections_that_exist():
    asker = FakeAsker([go("read_section", paper=1, section="tables"), go("read_section", paper=2, section="methods"),
                       go("answer")],
                      [says(("Thirty older women were randomised.", "E1", "Thirty older women were randomly assigned"))])
    steps, answer = await run(asker)
    assert [s["result"] for s in steps[:2]] == ["no tables section", "read 1 passage"]
    told = [m["content"] for m in asker.prompts[1] if m["role"] == "user"][-1]
    assert "Its sections: abstract, methods, results" in told
    assert not answer.parts[0].flags


async def test_two_empty_tool_steps_force_an_answer():
    asker = FakeAsker([go("search", query="vitamin k"), go("search", query="menaquinone")],
                      [says(answered=False, missing="the papers don't mention vitamin K")])
    steps, answer = await run(asker, max_answers=1)
    assert [s["action"] for s in steps] == ["search", "search", "answer", "check"]
    assert "searched enough" in steps[2]["thought"]              # code decided, not the model
    assert not answer.answered and answer.missing


async def test_the_step_budget_is_enforced_by_code():
    asker = FakeAsker([go("search", query=f"q{i}") for i in range(10)],
                      [says(("Creatine was taken daily.", "E1", "creatine monohydrate daily"))],
                      search={f"q{i}": [hit(100 + i, 10, DOSE)] for i in range(10)})
    steps, answer = await run(asker, max_steps=4)
    assert [s["action"] for s in steps] == ["search", "search", "search", "answer", "check"]
    assert answer.answered


async def test_a_model_failure_answers_with_what_was_found():
    asker = FakeAsker([go("search", query="creatine women"), AllProvidersFailed([])],
                      [says(("Creatine helped older women.", "E1", "creatine increased leg press strength"))],
                      search={"creatine women": [hit(1, 20, WOMEN)]})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps] == ["search", "answer", "check"] and answer.answered


async def test_after_two_failed_answers_it_stops_and_keeps_the_better_one():
    worse = says(("A.", "E1", "not in the text"), ("B.", "E1", "also not in it"))
    better = says(("Creatine helped older women.", "E1", "creatine increased leg press strength"),
                  ("C.", "E1", "invented"))
    asker = FakeAsker([go("search", query="creatine women"), go("answer"), go("search", query="creatine dose"),
                       go("answer"), go("search", query="x")],
                      [worse, better], search={"creatine women": [hit(1, 20, WOMEN)],
                                               "creatine dose": [hit(2, 10, DOSE)]})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps].count("answer") == 2      # MAX_ANSWERS, then stop
    assert sum(bool(p.flags) for p in answer.parts) == 1         # the better of the two, flags still shown


async def test_no_second_answer_without_new_passages():
    """Measured in the eval: with nothing new found, a second answer was the same answer again (wasted call)."""
    asker = FakeAsker([go("search", query="protein powder"), go("answer"), go("search", query="supplement brands"),
                       go("answer")], [], search={})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps] == ["search", "answer", "check", "search"]   # 2nd "answer": nothing new
    assert not answer.answered                       # no passages at all: "not covered", without an LLM call


async def test_an_answer_before_any_search_is_refused():
    """Measured in the multi-part eval: answering first, from nothing, wasted an answer round."""
    asker = FakeAsker([go("answer"), go("search", query="creatine women"), go("answer")],
                      [says(("Creatine helped older women.", "E1", "creatine increased leg press strength"))],
                      search={"creatine women": [hit(1, 20, WOMEN)]})
    steps, answer = await run(asker)
    assert [s["action"] for s in steps] == ["answer", "search", "answer", "check"]
    assert steps[0]["result"] == "refused: no search yet" and answer.answered
    assert "Search first" in asker.prompts[1][-1]["content"]
