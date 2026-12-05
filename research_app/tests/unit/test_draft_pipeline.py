"""The draft writer's pipeline with a scripted LLM, fake search, a fake research agent and an in-memory drafts
row: outline (quick/deep, LLM fallback, paper numbers), writing (checks, one rewrite, removal), polish (lead
checked, transitions without digits, duplicates), references and stats. No LLM, no database."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.domain.errors import AllProvidersFailed, NotFoundError
from app.domain.schemas import (Answer, AnswerPart, AnswerSentence, Citation, DraftOutline, OutlineSection,
                                PaperRecord)
from app.repositories.document_repository import PaperFiles
from app.services import draft_pipeline as dp
from app.services.ask_service import AskService
from app.services.draft_pipeline import (BatchAnswers, DraftPipeline, Fix, Fixes, LeadSentence, OutlineIdea,
                                         OutlinePlan, PerspectiveIdea, PerspectivePlan, PolishPlan, QuestionAnswer,
                                         SectionText, Transition)
from app.services.retrieval_service import Hit

PAPERS = {10: (1, "(Brose et al., 2003)"), 20: (2, "(Gualano et al., 2014)"), 30: (3, "(Yao et al., 2020)")}
CARDS = {10: "(Brose et al., 2003) · Creatine in older adults", 20: "(Gualano et al., 2014) · Creatine in women",
         30: "(Yao et al., 2020) · HMB review"}
LEAN = "Creatine (5 g/d) increased lean mass by 1.4 kg in older men after 14 weeks of training."
STRENGTH = "Strength gains in the creatine group were larger than in the placebo group."
WOMEN = "Older women who took creatine gained more leg press strength than women on placebo."
ENROLLED = "The trial enrolled 47 women aged 65 years or older."
SAFE = "Adverse events were rare and did not differ between groups."
FAIL = AllProvidersFailed([])


def hit(cid, pid, text):
    return Hit(chunk_id=cid, paper_id=pid, kind="results", title=None, text=text, score=1.0)


HITS = {"Main findings": [hit(1, 10, LEAN), hit(2, 10, STRENGTH)],
        "Women": [hit(3, 20, WOMEN), hit(4, 20, ENROLLED), hit(5, 20, SAFE)]}


def s(text, excerpt, quote):
    return AnswerSentence(text=text, excerpt=excerpt, quote=quote)


class FakeGateway:
    """Scripted structured outputs by schema: a list (next item each call) or a function of the messages."""

    def __init__(self, scripts):
        self.scripts, self.calls = scripts, []

    async def complete_structured(self, messages, schema, *, purpose, max_tokens, **kwargs):
        self.calls.append((schema.__name__, purpose, messages))
        script = self.scripts[schema.__name__]
        item = script(messages) if callable(script) else script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, None


class FakeAgent:
    def __init__(self, answers):
        self.answers, self.questions = answers, []

    async def run(self, question, papers, cards, history, files):
        self.questions.append(question)
        yield "agent", {"n": 1}
        answer = self.answers(question)
        if isinstance(answer, Exception):
            raise answer
        yield "result", answer


ROWS: dict[int, SimpleNamespace] = {}


class FakeDrafts:
    def __init__(self, session):
        pass

    async def get(self, draft_id):
        return ROWS.get(draft_id)

    async def update(self, draft_id, **fields):
        for name, value in fields.items():
            setattr(ROWS[draft_id], name, value)


class FakeDocuments:
    def __init__(self, session):
        pass

    async def upload_names(self, user_id, paper_ids):
        return {}

    async def paper_files(self, user_id, paper_ids):
        # the PDF viewer: paper 10 has a PDF this user may open, paper 20 only its JATS XML
        return PaperFiles({}, {10: (501, True), 20: (502, False)})


RECORDS = {10: PaperRecord(source="x", title="Creatine in older adults", authors=["Adam Brose"], year=2003),
           20: PaperRecord(source="x", title="Creatine in women", authors=["Bruno Gualano"], year=2014)}


class FakePapers:
    def __init__(self, session):
        pass

    async def get(self, paper_id):
        return RECORDS.get(paper_id)


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    ROWS.clear()
    monkeypatch.setattr(dp, "DraftRepository", FakeDrafts)
    monkeypatch.setattr(dp, "DocumentRepository", FakeDocuments)
    monkeypatch.setattr(dp, "PaperRepository", FakePapers)
    monkeypatch.setattr(dp, "to_record", lambda paper: paper)


def row(status="outlining", outline=None, perspectives=None, **brief):
    ROWS[1] = SimpleNamespace(id=1, user_id=7, topic_id=3, status=status, brief=brief, title=None,
                              outline=outline.model_dump() if outline else None, perspectives=perspectives or [],
                              lead=[], sections=[], references=[], stats={})
    return ROWS[1]


def settings(**changes):
    """v1's shape by default (one section per writer call, no refills, no support check), so the older tests keep
    testing what they did; the v2 tests switch each feature on."""
    base = dict(draft_sections_per_call=1, draft_max_refills=0, support_check="off",
                support_contradict_threshold=0.5, support_entail_threshold=0.5)
    return SimpleNamespace(**{**base, **changes})


def pipeline(gateway, agent=None, search=None, support=None, **changes):
    searches = []

    async def topic_papers(topic_id, user_id):
        return dict(PAPERS)

    async def cards(topic_id, paper_ids):
        return CARDS

    async def do_search(query, paper_ids, k):
        searches.append((query, paper_ids))
        return next((hits for heading, hits in (search or HITS).items() if query.startswith(heading)), [])

    @asynccontextmanager
    async def unit_of_work():
        yield None

    asker = SimpleNamespace(_topic_papers=topic_papers, _cards=cards, agent=agent or FakeAgent(lambda q: None),
                            retrieval=SimpleNamespace(search=do_search), excerpts=AskService.excerpts)
    report = SimpleNamespace(topic="creatine in older adults", connections=[
        SimpleNamespace(relation="agree", finding="creatine raises strength", members=[
            SimpleNamespace(paper=10), SimpleNamespace(paper=20), SimpleNamespace(paper=999)])],
        gaps=SimpleNamespace(gaps=["no trials longer than a year"]),
        papers=[SimpleNamespace(paper_id=10, summary=SimpleNamespace(summary=SimpleNamespace(tldr="lean mass rose")))])

    async def load(topic_id, user_id):
        return report

    pipe = DraftPipeline(unit_of_work, asker, SimpleNamespace(load=load), gateway, support=support,
                         settings=settings(**changes))
    pipe.searches = searches
    return pipe


class Said(list):
    async def __call__(self, message):
        self.append(message)


def refined(n=3, papers=(1, 3, 99)):
    return OutlinePlan(title="Creatine and ageing muscle", sections=[
        OutlineIdea(heading=f"Part {i}", goal="cover it", points=["a", " ", "b", "c", "d", "e", "f"], papers=list(papers))
        for i in range(1, n + 1)])


# ---------- stage "outline" ----------

async def test_quick_outline_refines_the_template_and_maps_paper_numbers_back():
    row(length="medium")
    gateway = FakeGateway({"OutlinePlan": [refined(n=15)]})
    said = Said()
    await pipeline(gateway).build_outline(1, said)
    draft = ROWS[1]
    assert [c[:2] for c in gateway.calls] == [("OutlinePlan", "draft_light")]      # a light step: groq's quota
    outline = DraftOutline.model_validate(draft.outline)
    assert draft.status == "outline_ready" and draft.title == "Creatine and ageing muscle"
    assert [s.key for s in outline.sections] == [f"s{i}" for i in range(1, 8)]      # medium: at most 7 sections
    assert outline.sections[-1].heading == "Conclusion"           # the template's Conclusion is never lost
    assert outline.sections[0].paper_ids == [10, 30]                                 # paper 99 doesn't exist: dropped
    assert outline.sections[0].points == ["a", "b", "c", "d", "e"]                   # blank dropped, 5 at most
    prompt = gateway.calls[0][2][1]["content"]
    assert "[2] (Gualano et al., 2014) · Creatine in women" in prompt and "main finding: lean mass rose" in prompt
    assert "agree: creatine raises strength (papers 1, 2)" in prompt and "no trials longer than a year" in prompt
    assert "the app's own count: context only, never a point" in prompt
    assert "Standard outline:\n- Introduction" in prompt
    assert said[-1] == "Outline ready: 7 sections"


async def test_outline_falls_back_to_the_template_when_the_llm_fails():
    row(length="short")
    said = Said()
    await pipeline(FakeGateway({"OutlinePlan": [FAIL]})).build_outline(1, said)
    outline = DraftOutline.model_validate(ROWS[1].outline)
    assert ROWS[1].status == "outline_ready" and outline.sections[0].heading == "Introduction"
    assert outline.title == "A literature review: creatine in older adults"
    assert any("standard outline is used" in m for m in said)


def checked(text, chunk_id, flags=()):
    return AnswerPart(text=text, flags=list(flags), citation=Citation(
        paper_id=10, label="(Brose et al., 2003)", section="results", quote="q", chunk_id=chunk_id))


def batch_script(messages):
    """Answers every question of a batch: one checked sentence, one with a wrong quote (dropped by code)."""
    asked = [line.split(": ", 1)[0] for line in messages[1]["content"].split("Questions:\n")[1].splitlines()]
    return BatchAnswers(answers=[QuestionAnswer(question=q, answered=True, sentences=[
        s("Lean mass rose by 1.4 kg.", "E1", "increased lean mass by 1.4 kg"),
        s("Strength tripled.", "E2", "strength tripled")]) for q in asked])


async def test_deep_outline_answers_perspective_questions_in_batches_and_keeps_only_checked_parts():
    row(depth="deep")
    plan = PerspectivePlan(perspectives=[PerspectiveIdea(name=f"reader {p}", questions=[f"q{p}{i}" for i in range(3)])
                                         for p in range(5)])
    replies = iter([FAIL, None])                         # the first batch fails, the second is answered

    def answers(messages):
        reply = next(replies)
        return reply if reply is not None else batch_script(messages)
    gateway = FakeGateway({"PerspectivePlan": [plan], "BatchAnswers": answers, "OutlinePlan": [refined()]})
    said = Said()
    pipe = pipeline(gateway, search={"q": [hit(1, 10, LEAN), hit(2, 10, STRENGTH)]})
    await pipe.build_outline(1, said)
    # 4 perspectives x 3 = 12 questions, cut to 9: ONE plan call, TWO answer calls (5 + 4), one outline call
    assert [c[0] for c in gateway.calls] == ["PerspectivePlan", "BatchAnswers", "BatchAnswers", "OutlinePlan"]
    assert [c[1] for c in gateway.calls] == ["draft_light", "draft", "draft", "draft_light"]
    assert len(pipe.searches) == 9                       # one search per question (no LLM)
    saved = ROWS[1].perspectives
    assert len(saved) == 9 and not any(q["answered"] for q in saved[:5])    # the failed batch: unanswered
    assert saved[5] == {"perspective": "reader 1", "question": "q12", "answer": "Lean mass rose by 1.4 kg.",
                        "answered": True, "chunk_ids": [1]}            # only the CHECKED sentence is kept
    second = gateway.calls[2][2][1]["content"]
    assert second.endswith("Questions:\nQ1: q12\nQ2: q20\nQ3: q21\nQ4: q22")
    assert "[E1] (Brose et al., 2003) · results" in second and "[E3]" not in second   # pooled without repeats
    assert said[1] == "Answering questions 1-5 of 9 (reader 0, reader 1)"
    assert "Perspectives: 4 of 9 questions answered from the papers" in said
    assert "(reader 1) q12\n  Lean mass rose by 1.4 kg." in gateway.calls[3][2][1]["content"]


async def test_a_batch_with_no_passages_makes_no_llm_call():
    row(depth="deep")
    plan = PerspectivePlan(perspectives=[PerspectiveIdea(name="reader", questions=["q1", "q2"])])
    gateway = FakeGateway({"PerspectivePlan": [plan], "OutlinePlan": [refined()]})
    await pipeline(gateway, search={"nothing": []}).build_outline(1, Said())
    assert [c[0] for c in gateway.calls] == ["PerspectivePlan", "OutlinePlan"]
    assert [q["answered"] for q in ROWS[1].perspectives] == [False, False]


@pytest.mark.parametrize("on", [False, True])
async def test_draft_searches_ask_for_the_reranker_only_when_draft_rerank_is_on(on):
    asked = []

    async def search(query, paper_ids, k=8, rerank=False):
        asked.append(rerank)
        return []
    pipe = pipeline(FakeGateway({}), draft_rerank=on)
    pipe.asker.retrieval = SimpleNamespace(search=search)
    await pipe.search("creatine strength", [10, 20], k=8)
    assert asked == [on]


async def test_quick_outline_runs_no_perspectives_and_status_is_checked():
    row(status="writing")
    with pytest.raises(ValueError):
        await pipeline(FakeGateway({})).build_outline(1, Said())
    with pytest.raises(NotFoundError):
        await pipeline(FakeGateway({})).build_outline(2, Said())


# ---------- stage "write" ----------

OUTLINE = DraftOutline(title="Creatine review", sections=[
    OutlineSection(key="s1", heading="Main findings", goal="what they found", paper_ids=[10]),
    OutlineSection(key="s2", heading="Women", goal="results in women", paper_ids=[20, 12345])])


def sections_script(messages):
    task = messages[1]["content"]
    if "This section: Main findings" in task:
        return SectionText(sentences=[
            s("Creatine raised lean mass by 1.4 kg.", "E1", "increased lean mass by 1.4 kg"),
            s("Strength gains were bigger with creatine.", "E2", "strength rose much more"),           # quote fails
            s("Lean mass rose by 3.2 kg.", "E1", "Creatine (5 g/d) increased lean mass")])              # number fails
    return SectionText(sentences=[
        s("Older women gained more leg press strength.", "E1", "gained more leg press strength"),
        s("The trial enrolled 47 women.", "E2", "The trial enrolled 47 women"),
        s("Side effects were rare.", "E3", "Adverse events were rare")])


FIXES = Fixes(fixes=[Fix(sentence="F1", text="Strength gains were larger with creatine than placebo.", excerpt="E2",
                         quote="Strength gains in the creatine group were larger"),
                     Fix(sentence="F2", text="Lean mass rose by 2.5 kg.", excerpt="E1",
                         quote="Creatine (5 g/d) increased lean mass")])                         # still wrong
POLISH = PolishPlan(
    lead=[LeadSentence(text="Creatine raised lean mass by 1.4 kg!", restates="S1"),            # a copy of S1
          LeadSentence(text="Creatine added 9.9 kg of lean mass.", restates="S1"),             # number not in passage
          LeadSentence(text="Creatine added 1.4 kg of lean mass in older men.", restates="S1"),
          LeadSentence(text="Something else.", restates="S99")],
    duplicates=["S5", "S4"],                         # 5 sentences: at most 1 may go
    transitions=[Transition(section="s1", text="First, the main findings."),                    # first section
                 Transition(section="s2", text="In 2 trials, women did well."),                  # has a digit
                 Transition(section="s2", text="Results in women tell a similar story.")])


async def test_write_checks_rewrites_once_removes_what_still_fails_and_polishes():
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": sections_script, "Fixes": [FIXES], "PolishPlan": [POLISH]})
    said = Said()
    pipe = pipeline(gateway)
    await pipe.write(1, said)
    draft = ROWS[1]
    assert draft.status == "done" and draft.title == "Creatine review"
    assert sorted(c[0] for c in gateway.calls) == ["Fixes", "PolishPlan", "SectionText", "SectionText"]
    assert {c[0]: c[1] for c in gateway.calls} == {"SectionText": "draft", "Fixes": "draft",
                                                   "PolishPlan": "draft_light"}
    assert pipe.searches[1][1] == [20]                   # a section searches its own (existing) papers
    first, second = draft.sections
    assert [p["text"] for p in first["parts"]] == ["Creatine raised lean mass by 1.4 kg.",
                                                   "Strength gains were larger with creatine than placebo."]
    assert first["removed"] == 1 and all(not p["flags"] for p in first["parts"])
    assert second["parts"][0] == {"text": "Results in women tell a similar story.", "citation": None, "flags": [],
                                  "kind": "transition", "support": None, "paragraph": 0}
    assert first["final"] is True and second["final"] is True
    assert [p["text"] for p in second["parts"][1:]] == ["Older women gained more leg press strength.",
                                                        "The trial enrolled 47 women."]      # S5 was a repeat
    assert [p["text"] for p in draft.lead] == ["Creatine added 1.4 kg of lean mass in older men."]
    assert draft.lead[0]["citation"]["chunk_id"] == 1
    # the PDF viewer: each citation knows the paper's stored file (paper 10: a PDF; paper 20: XML only)
    cited = {p["citation"]["paper_id"]: (p["citation"]["document_id"], p["citation"]["pdf"])
             for section in draft.sections for p in section["parts"] if p["citation"]}
    assert cited == {10: (501, True), 20: (502, False)}
    assert draft.references == ["Brose, A. (2003). Creatine in older adults.",
                                "Gualano, B. (2014). Creatine in women."]
    assert draft.stats == {"sentences": 4, "checked": 4, "flagged": 0, "removed": 1, "rewritten": 1, "unclear": 0,
                           "contradicted_fixed": 0, "refills": 0, "empty_sections_dropped": 0,
                           "papers_cited": 2, "papers_uncited": [30], "ideas": 0, "words": 44,
                           "repeats_dropped": 0}
    assert "Writing section 2/2: Women" in said and said[-1].startswith("Draft written: 4 sentences")
    rewrite = next(c for c in gateway.calls if c[0] == "Fixes")[2][1]["content"]
    assert "F1: Strength gains were bigger" in rewrite and "failed: quote not found in the passage" in rewrite


async def test_failed_rewrite_and_polish_keep_the_draft_with_flags_shown():
    row(status="writing", outline=OUTLINE, citation_style="mla")
    gateway = FakeGateway({"SectionText": sections_script, "Fixes": [FAIL], "PolishPlan": [FAIL]})
    said = Said()
    await pipeline(gateway).write(1, said)
    draft = ROWS[1]
    assert draft.status == "done" and draft.lead == []
    assert draft.stats["flagged"] == 2 and draft.stats["removed"] == 0 and draft.stats["sentences"] == 6
    assert draft.references[0] == 'Brose, Adam. "Creatine in older adults." 2003.'
    assert any("no summary" in m for m in said) and any("marked with their problems" in m for m in said)


async def test_perspective_passages_join_the_evidence_of_sections_with_their_paper():
    perspectives = [{"perspective": "p", "question": "q", "answer": "a", "answered": True, "chunk_ids": [9, 1]}]
    row(status="writing", outline=OUTLINE, perspectives=perspectives)
    pipe = pipeline(FakeGateway({}))

    async def chunks(ids):
        assert ids == [9, 1]
        return [hit(9, 20, "A women-only passage."), hit(1, 10, LEAN)]
    pipe._chunks = chunks
    extra = await pipe._chunks([9, 1])
    first = await pipe._evidence(OUTLINE.sections[0], PAPERS, extra)
    second = await pipe._evidence(OUTLINE.sections[1], PAPERS, extra)
    assert [h.chunk_id for h in first.values()] == [1, 2]            # chunk 1 already found: not twice
    assert list(second) == ["E1", "E2", "E3", "E4"] and second["E4"].chunk_id == 9


async def test_write_needs_status_writing_and_an_outline():
    row(status="outline_ready", outline=OUTLINE)
    with pytest.raises(ValueError):
        await pipeline(FakeGateway({})).write(1, Said())
    row(status="writing")
    with pytest.raises(ValueError):
        await pipeline(FakeGateway({})).write(1, Said())


# ---------- fewer calls: no rewrite if nothing failed, one rewrite for all sections, a retry keeps sections ----------

def all_pass(messages):
    task = messages[1]["content"]
    if "This section: Main findings" in task:
        return SectionText(sentences=[s("Creatine raised lean mass by 1.4 kg.", "E1", "increased lean mass by 1.4 kg")])
    return SectionText(sentences=[s("The trial enrolled 47 women.", "E2", "The trial enrolled 47 women")])


async def test_no_rewrite_call_when_every_sentence_passes():
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": all_pass, "PolishPlan": [PolishPlan()]})
    await pipeline(gateway).write(1, Said())
    assert sorted(c[0] for c in gateway.calls) == ["PolishPlan", "SectionText", "SectionText"]
    assert ROWS[1].stats["checked"] == 2 and ROWS[1].stats["rewritten"] == 0


async def test_failed_sentences_of_all_sections_share_one_rewrite_call():
    def both_fail(messages):
        if "This section: Main findings" in messages[1]["content"]:
            return sections_script(messages)                      # F1 (quote) and F2 (number) fail
        return SectionText(sentences=[s("Older women gained more strength.", "E1", "gained more leg press strength"),
                                      s("Side effects were rare.", "E3", "side effects were very rare")])   # F3
    fixes = Fixes(fixes=[*FIXES.fixes, Fix(sentence="F3", text="Adverse events were rare.", excerpt="s2.E3",
                                           quote="Adverse events were rare")])        # section prefix: tolerated
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": both_fail, "Fixes": [fixes], "PolishPlan": [PolishPlan()]})
    await pipeline(gateway).write(1, Said())
    assert [c[0] for c in gateway.calls].count("Fixes") == 1
    prompt = next(c for c in gateway.calls if c[0] == "Fixes")[2][1]["content"]
    assert "## Section s1: Main findings" in prompt and "## Section s2: Women" in prompt
    assert prompt.index("F2: Lean mass rose") < prompt.index("## Section s2") < prompt.index("F3: Side effects")
    first, second = ROWS[1].sections
    assert first["removed"] == 1 and second["removed"] == 0
    assert [p["text"] for p in second["parts"]] == ["Older women gained more strength.", "Adverse events were rare."]
    assert second["parts"][1]["citation"]["chunk_id"] == 5          # checked against section 2's own E3
    assert ROWS[1].stats["rewritten"] == 2 and ROWS[1].stats["flagged"] == 0


async def test_a_failed_write_keeps_finished_sections_and_the_retry_writes_only_the_rest():
    def women_fails(messages):
        if "This section: Women" in messages[1]["content"]:
            return FAIL
        return all_pass(messages)
    row(status="writing", outline=OUTLINE)
    with pytest.raises(type(FAIL)):
        await pipeline(FakeGateway({"SectionText": women_fails})).write(1, Said())
    assert [x["key"] for x in ROWS[1].sections] == ["s1"] and ROWS[1].status == "writing"
    ROWS[1].sections[0]["parts"].insert(0, {"text": "Linking words.", "kind": "transition"})   # from an old polish
    gateway = FakeGateway({"SectionText": all_pass, "PolishPlan": [PolishPlan()]})
    said = Said()
    await pipeline(gateway).write(1, said)
    assert [c[0] for c in gateway.calls] == ["SectionText", "PolishPlan"]          # only "Women" written again
    assert "This section: Women" in gateway.calls[0][2][1]["content"]
    assert "Keeping 1 sections written before; writing the other 1" in said
    first, second = ROWS[1].sections
    assert [p["text"] for p in first["parts"]] == ["Creatine raised lean mass by 1.4 kg."]   # old transition gone
    assert ROWS[1].status == "done" and ROWS[1].stats["sentences"] == 2


async def test_a_section_with_failed_sentences_is_not_kept_by_a_failed_write():
    def women_fails(messages):
        if "This section: Women" in messages[1]["content"]:
            return FAIL
        return sections_script(messages)                          # Main findings has failed sentences
    row(status="writing", outline=OUTLINE)
    with pytest.raises(type(FAIL)):
        await pipeline(FakeGateway({"SectionText": women_fails})).write(1, Said())
    assert ROWS[1].sections == []


def test_own_excerpt_strips_a_section_prefix():
    assert [dp._own_excerpt(x) for x in ["E3", "s2.E3", "[s12]: E4", "S1/E2", " E5 "]] == ["E3", "E3", "E4", "E2", "E5"]


# ---------- polish skipped for a short quick draft with nothing to fix (one LLM call saved) ----------

def linked_short(messages):
    if "This section: Main findings" in messages[1]["content"]:
        return SectionText(sentences=[
            s("Creatine raised lean mass by 1.4 kg.", "E1", "increased lean mass by 1.4 kg"),
            s("Strength gains were larger with creatine.", "E2", "Strength gains in the creatine group were larger")])
    return SectionText(sentences=[s("These benefits extended to older women, who gained more leg press strength.",
                                    "E1", "gained more leg press strength")])


async def test_a_short_quick_draft_with_nothing_to_fix_skips_the_polish_call():
    row(status="writing", outline=OUTLINE, length="short", depth="quick")
    gateway = FakeGateway({"SectionText": linked_short})
    said = Said()
    await pipeline(gateway).write(1, said)
    assert sorted(c[0] for c in gateway.calls) == ["SectionText", "SectionText"]       # no PolishPlan
    assert ROWS[1].status == "done" and ROWS[1].lead == [] and ROWS[1].stats["sentences"] == 3
    assert any(m.startswith("No polish needed") for m in said)


@pytest.mark.parametrize("brief", [{"length": "short", "depth": "deep"}, {"length": "medium", "depth": "quick"}])
async def test_deep_and_longer_drafts_are_always_polished(brief):
    row(status="writing", outline=OUTLINE, **brief)
    gateway = FakeGateway({"SectionText": linked_short, "PolishPlan": [PolishPlan()]})
    await pipeline(gateway).write(1, Said())
    assert [c[0] for c in gateway.calls].count("PolishPlan") == 1


def test_needs_polish_runs_only_the_code_checks():
    from app.domain.schemas import DraftBrief, DraftPart, DraftSection

    def draft(*sections):
        return [DraftSection(key=f"s{i}", heading=f"H{i}", parts=[DraftPart(text=t, kind="claim") for t in texts])
                for i, texts in enumerate(sections, start=1)]
    short = DraftBrief(length="short")
    opening = ["Creatine raised lean mass in older men.", "Strength also improved."]
    good = draft(opening, ["However, women gained less lean mass."], ["Taken together, the effect is small."])
    assert dp._needs_polish(short, good) is False
    assert dp._needs_polish(DraftBrief(length="medium"), good) is True                    # longer: always
    assert dp._needs_polish(short, draft(["Only one opening sentence."], ["However, more."])) is True   # no lead
    # at most ONE later section may start without a linking word (requiring all of them never held: baseline)
    assert dp._needs_polish(short, draft(opening, ["Women gained less lean mass."], ["However, men did."])) is False
    assert dp._needs_polish(short, draft(opening, ["Women gained less lean mass."], ["Men gained more."])) is True
    assert dp._needs_polish(short, draft(opening, ["However, creatine raised lean mass in older men!"])) is True  # repeat
    assert dp._needs_polish(short, draft(opening, *[["Moreover, more."]] * 20)) is True   # too long to skip
    assert dp._needs_polish(short, draft([], [])) is True                                 # nothing written
