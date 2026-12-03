"""The draft eval (draft writer v2, item 1): the REAL DraftPipeline and the real LlmGateway, with a scripted provider
(it answers by prompt), fake search and an in-memory drafts table. Checks the per-stage counting, the grounding and
coverage numbers, the judge, the drafts row (status, "[eval]" title) and the topic checks. No network, no database."""

import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.domain.errors import NotFoundError
from app.domain.schemas import AnswerSentence, DraftBrief, DraftSection
from app.evals import draft_eval as de
from app.evals.draft_eval import (DraftJudgement, Judged, StageMeter, content_words, draft_cases, failed_first,
                                  point_covered, sample_claims, stage_of, written)
from app.evals.runner import Services
from app.integrations.llm.gateway import LlmGateway
from app.integrations.llm.providers import ProviderResponse
from app.repositories.document_repository import PaperFiles
from app.services import draft_pipeline as dp
from app.services.ask_service import AskService
from app.services.draft_pipeline import (BatchAnswers, DraftPipeline, Fix, Fixes, LeadSentence, OutlineIdea, OutlinePlan,
                                         PerspectiveIdea, PerspectivePlan, PolishPlan, QuestionAnswer, SectionReply,
                                         SectionsText, SectionText, Transition)
from app.services.retrieval_service import Hit

PAPERS = {10: (1, "(Brose et al., 2003)"), 20: (2, "(Gualano et al., 2014)"), 30: (3, "(Yao et al., 2020)")}
LEAN = "Creatine (5 g/d) increased lean mass by 1.4 kg in older men after 14 weeks of training."
STRENGTH = "Strength gains in the creatine group were larger than in the placebo group."
WOMEN = "Older women who took creatine gained more leg press strength than women on placebo."
ENROLLED = "The trial enrolled 47 women aged 65 years or older."


def hit(cid, pid, text):
    return Hit(chunk_id=cid, paper_id=pid, kind="results", title=None, text=text, score=1.0)


HITS = {"Main findings": [hit(1, 10, LEAN), hit(2, 10, STRENGTH)], "Women": [hit(3, 20, WOMEN), hit(4, 20, ENROLLED)]}


def s(text, excerpt, quote):
    return AnswerSentence(text=text, excerpt=excerpt, quote=quote)


OUTLINE = OutlinePlan(title="Creatine and ageing muscle", sections=[
    OutlineIdea(heading="Main findings", goal="what was found", points=["lean mass in older men", "dancing ability"],
                papers=[1]),
    OutlineIdea(heading="Women", goal="results in women", points=["leg press strength in women"], papers=[2])])
MAIN = SectionText(sentences=[
    s("Creatine increased lean mass by 1.4 kg in older men.", "E1", "increased lean mass by 1.4 kg"),
    s("Strength rose by 25% with creatine.", "E2", "Strength gains in the creatine group"),         # 25: not there
    s("Creatine raised lean mass in older men.", "E1", "increased lean mass by 1.4 kg"),            # a repeat: dropped
    s("Strength gains were larger with creatine than placebo.", "E2", STRENGTH)])
WOMEN_TEXT = SectionText(sentences=[
    s("Older women gained more leg press strength with creatine than with placebo.", "E1",
      "Older women who took creatine gained more leg press strength"),
    s("The trial enrolled 47 women aged 65 or older.", "E2", "The trial enrolled 47 women aged 65 years or older")])
# the pipeline adds the template's Conclusion (the refined OUTLINE has none); its search finds the Main findings hits
CONCLUSION = SectionText(sentences=[
    s("Taken together, creatine increased lean mass in older men.", "E1", "increased lean mass by 1.4 kg in older men")])
TEXTS = {"Main findings": MAIN, "Women": WOMEN_TEXT, "Conclusion": CONCLUSION}
FIXES = Fixes(fixes=[Fix(sentence="F1", text="Strength gains in the creatine group exceeded placebo.", excerpt="E2",
                         quote="Strength gains in the creatine group were larger")])
POLISH = PolishPlan(lead=[LeadSentence(text="Creatine added lean mass in older men.", restates="S1")],
                    duplicates=["S3"],                  # S3 = the strength sentence: dropped as a repeat
                    transitions=[Transition(section="s2", text="Women responded as well.")])
PERSPECTIVES = PerspectivePlan(perspectives=[PerspectiveIdea(name="clinician", questions=[
    "Main findings: does creatine add lean mass?", "Main findings: is it safe for the kidneys?"])])
ANSWERS = BatchAnswers(answers=[
    QuestionAnswer(question="Q1", answered=True, sentences=[s("It added 1.4 kg.", "E1", "increased lean mass by 1.4 kg")]),
    QuestionAnswer(question="Q2", answered=False)])


def writer_reply(messages) -> str:
    """The draft model, by prompt: what each pipeline step would get back."""
    system, user = messages[0]["content"], messages[-1]["content"]
    if system.startswith("You plan a written"):
        return PERSPECTIVES.model_dump_json()
    if system.startswith("You answer several questions"):
        return ANSWERS.model_dump_json()
    if system.startswith("You refine the outline"):
        return OUTLINE.model_dump_json()
    if system.startswith("You write sections"):          # a batched writer call (draft_sections_per_call = 2)
        return SectionsText(sections=[SectionReply(section=key, sentences=TEXTS[heading].sentences)
                                      for key, heading in re.findall(r"=== Section (\S+): (.+?) ===", user)]
                            ).model_dump_json()
    if system.startswith("You write ONE section"):
        return next(text for heading, text in TEXTS.items() if f"This section: {heading}" in user).model_dump_json()
    if system.startswith("Code checked some sentences"):
        return FIXES.model_dump_json()
    if system.startswith("You polish"):
        return POLISH.model_dump_json()
    raise AssertionError(f"unexpected prompt: {system[:60]}")


def judge_reply(messages) -> str:
    """The judge: first call skips item 4 (it gets a second, claims-only call); P9 is not a point (ignored)."""
    user = messages[-1]["content"]
    if "THE WHOLE DRAFT" in user:
        return json.dumps({"items": [{"id": 1, "verdict": "supported", "reason": "says it"},
                                     {"id": 2, "verdict": "Partly", "reason": "overstates"},
                                     {"id": 3, "verdict": "not supported", "reason": "not in it"}],
                           "flow": 4, "flow_reason": "clear order, one repeat",
                           "points": [{"id": "P1", "covered": True}, {"id": "p2", "covered": False},
                                      {"id": "P3", "covered": True}, {"id": "P9", "covered": True}]})
    return json.dumps({"items": [{"id": 1, "verdict": "supported", "reason": "ok"}], "flow": 0})


class ByPrompt:
    """A provider that answers by looking at the prompt (the pipeline runs sections side by side, so a fixed
    script order would not be reliable)."""

    def __init__(self, name, reply):
        self.name, self.model, self.reply, self.prompts = name, f"{name}-model", reply, []

    async def chat(self, messages, *, max_tokens, temperature, json_mode):
        self.prompts.append(messages)
        return ProviderResponse(text=self.reply(messages), finish_reason="stop", input_tokens=10, output_tokens=5,
                                thinking_tokens=2)

    def cost(self, input_tokens, output_tokens):
        return None


async def no_sleep(_s):
    pass


# ---------- in-memory drafts table + fakes for the pipeline's reads ----------

ROWS: dict[int, SimpleNamespace] = {}


class FakeDrafts:
    def __init__(self, session):
        pass

    async def create(self, *, user_id, topic_id, brief):
        draft_id = len(ROWS) + 1
        ROWS[draft_id] = SimpleNamespace(id=draft_id, user_id=user_id, topic_id=topic_id, brief=brief,
                                         status="outlining", title=None, outline=None, perspectives=[], lead=[],
                                         sections=[], references=[], stats={}, error=None, job_id=None)
        return ROWS[draft_id]

    async def get(self, draft_id):
        return ROWS.get(draft_id)

    async def update(self, draft_id, **fields):
        for name, value in fields.items():
            setattr(ROWS[draft_id], name, value)


class FakeDocuments:
    def __init__(self, session):
        pass

    async def paper_files(self, user_id, paper_ids):
        return PaperFiles({}, {})


class FakePapers:
    def __init__(self, session):
        pass

    async def get(self, paper_id):
        from app.domain.schemas import PaperRecord
        return PaperRecord(source="x", title=f"Paper {paper_id}", authors=["Ann Author"], year=2020)


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    ROWS.clear()
    for module in (dp, de):
        monkeypatch.setattr(module, "DraftRepository", FakeDrafts)
    monkeypatch.setattr(dp, "DocumentRepository", FakeDocuments)
    monkeypatch.setattr(dp, "PaperRepository", FakePapers)
    monkeypatch.setattr(dp, "to_record", lambda paper: paper)

    async def chunks(self, chunk_ids):                      # the perspective answers' passages (a db read)
        return [hit(1, 10, LEAN)] if chunk_ids else []
    monkeypatch.setattr(dp.DraftPipeline, "_chunks", chunks)


def services(brief, writer=None, judge=None, prepared=3):
    @asynccontextmanager
    async def unit_of_work():
        yield None

    async def topic_papers(topic_id, user_id):
        return dict(PAPERS)

    async def cards(topic_id, paper_ids):
        return {}

    async def search(query, paper_ids, k):
        return next((h for heading, h in HITS.items() if query.startswith(heading)), HITS["Main findings"])

    async def readiness(topic_id, user_id):
        return SimpleNamespace(papers=3, prepared=prepared, passages=40)

    async def load(topic_id, user_id):
        if topic_id != 3:
            raise NotFoundError(f"topic {topic_id} does not exist")
        return SimpleNamespace(topic="creatine in older adults", connections=[], gaps=None, papers=[])

    asker = SimpleNamespace(_topic_papers=topic_papers, _cards=cards, retrieval=SimpleNamespace(search=search),
                            excerpts=AskService.excerpts, readiness=readiness)
    writer = writer or ByPrompt("gemini", writer_reply)
    judge = judge or ByPrompt("groq", judge_reply)
    pipeline = DraftPipeline(unit_of_work, asker, SimpleNamespace(load=load), LlmGateway([writer], sleep=no_sleep))
    return Services(analysis=None, judge=LlmGateway([judge], sleep=no_sleep), drafter=pipeline, user_id=7,
                    draft_brief=brief)


def case(topic_id=3):
    return draft_cases([str(topic_id)])[0]


# ---------- the whole suite ----------

async def test_quick_draft_is_written_measured_and_judged():
    writer, judge = ByPrompt("gemini", writer_reply), ByPrompt("groq", judge_reply)
    metrics, details = await de.draft([case()], services(DraftBrief(length="medium"), writer, judge))

    row = ROWS[1]
    assert row.status == "done" and row.user_id == 7 and row.topic_id == 3
    assert row.title == "[eval] Creatine and ageing muscle"                 # marked, so it is easy to find
    assert row.brief["focus"] is None                                       # the marker never goes into prompts
    # calls by stage: outline 1, two writer calls (Main findings + Women batched, then the added Conclusion alone),
    # ONE rewrite, polish (medium: always polished)
    assert metrics["calls"] == 5 and metrics["tokens"] == 5 * 17
    assert (metrics["calls_outline"], metrics["calls_sections"], metrics["calls_rewrite"], metrics["calls_polish"],
            metrics["calls_perspectives"]) == (1, 2, 1, 1, 0)
    assert metrics["tokens_sections"] == 34 and metrics["seconds"] >= 0
    # grounding: 7 sentences written, 1 exact repeat dropped -> 6; 1 failed (a number), rewritten; polish drops S3
    assert (metrics["written"], metrics["failed_first"], metrics["checked_first"]) == (6, 1, 5)
    assert (metrics["rewritten"], metrics["removed"], metrics["flagged"], metrics["sentences"]) == (1, 0, 0, 5)
    assert metrics["grounding_rate"] == 0.833 and metrics["polish_dropped"] == 1
    assert metrics["lead"] == 1 and metrics["transitions"] == 1
    # coverage: papers 10 and 20 of 3; points: "lean mass" and "leg press strength" yes, "dancing ability" no
    assert metrics["papers_cited_share"] == pytest.approx(0.667, abs=1e-3)
    assert metrics["points_covered_share"] == pytest.approx(0.667, abs=1e-3) and metrics["empty_sections"] == 0
    assert metrics["judge_points_covered_share"] == pytest.approx(0.667, abs=1e-3)       # P1, P3 of P1-P3
    # judge: 4 claims; item 4 skipped by the first reply, judged by a second (claims-only) call
    assert metrics["judged"] == 4 and len(judge.prompts) == 2
    assert (metrics["judge_supported"], metrics["judge_partly"], metrics["judge_not"]) == (0.5, 0.25, 0.25)
    assert metrics["flow"] == 4 and metrics["drafts"] == 1 and metrics["drafts_failed"] == 0
    assert "THE WHOLE DRAFT" in judge.prompts[0][-1]["content"] and "## Women" in judge.prompts[0][-1]["content"]
    assert 'P3 (section "Women"): leg press strength in women' in judge.prompts[0][-1]["content"]
    assert "THE WHOLE DRAFT" not in judge.prompts[1][-1]["content"]
    assert "OUTLINE POINTS" not in judge.prompts[1][-1]["content"]
    text = "\n".join(details)
    assert "brief: literature_review · medium · quick" in details[0] and "search warm-up" in details[1]
    assert 'OUTLINE · topic-3 · s1 "Main findings": 2 sentences, points covered 1/2 (code), 1/2 (judge)' in text
    assert "POLISH REPEAT · topic-3 · S3 in s1: Strength gains were larger with creatine than placebo." in text
    assert "FLOW · topic-3: 4/5" in text and "JUDGED PARTLY" in text and "JUDGED NOT" in text
    assert "STAGES · topic-3: outline 1 calls" in text and "(gemini)" in text
    assert "ODD" not in text and "TIMELINE · topic-3:" in text


async def test_deep_draft_counts_the_perspective_calls():
    metrics, details = await de.draft([case()], services(DraftBrief(length="short", depth="deep")))
    assert metrics["calls_perspectives"] == 2                   # the plan + one batch of answers
    assert metrics["questions"] == 2 and metrics["questions_answered"] == 1
    assert metrics["calls_polish"] == 1                         # deep drafts are always polished
    assert any(d.startswith("PERSPECTIVES · topic-3: 1/2 answered") for d in details)


async def test_validation_retries_count_as_calls_of_their_stage():
    replies = iter(["not json", OUTLINE.model_dump_json()])

    def outline_then_rest(messages):
        if messages[0]["content"].startswith("You refine the outline"):
            return next(replies)
        return writer_reply(messages)

    metrics, _ = await de.draft([case()], services(DraftBrief(length="medium"), ByPrompt("gemini", outline_then_rest)))
    assert metrics["calls_outline"] == 2


async def test_a_failed_draft_is_marked_failed_and_reported():
    def broken(messages):
        if messages[0]["content"].startswith("You write"):
            return "nonsense"                                    # never valid JSON: the section writer fails
        return writer_reply(messages)

    metrics, details = await de.draft([case()], services(DraftBrief(length="medium"), ByPrompt("gemini", broken)))
    assert ROWS[1].status == "failed" and ROWS[1].error.startswith("eval: StructuredOutputError")
    assert metrics["drafts"] == 0 and metrics["drafts_failed"] == 1 and metrics["judged"] == 0
    assert any(d.startswith("FAILED · topic-3") for d in details)


async def test_topics_are_checked_before_any_token_is_spent():
    writer = ByPrompt("gemini", writer_reply)
    with pytest.raises(ValueError, match="topic 99 does not exist"):
        await de.draft([case(3), case(99)], services(DraftBrief(), writer))
    with pytest.raises(ValueError, match="not prepared for questions"):
        await de.draft([case(3)], services(DraftBrief(), writer, prepared=0))
    assert writer.prompts == [] and ROWS == {}


async def test_the_judge_failing_keeps_the_draft_numbers():
    judge = ByPrompt("groq", lambda m: "never json")
    metrics, details = await de.draft([case()], services(DraftBrief(length="medium"), judge=judge))
    assert metrics["drafts"] == 1 and metrics["judged"] == 0 and metrics["flow"] == 0
    assert any("judge failed" in d for d in details)


# ---------- the pieces ----------

def test_stage_of_maps_schemas_to_stages_even_when_renamed():
    assert [stage_of(n) for n in ("PerspectivePlan", "BatchAnswers", "OutlinePlan", "SectionText", "Fixes",
                                  "PolishPlan", "SectionsText", "Judgements")] == [
        "perspectives", "perspectives", "outline", "sections", "rewrite", "polish", "sections", "other"]


def test_written_drops_exact_repeats_per_section_and_finds_nested_sections():
    class Batched(BaseModel):                     # a phase-2 style reply: several sections in one call
        sections: list[SectionText]
    replies = [("sections", MAIN), ("sections", Batched(sections=[WOMEN_TEXT, MAIN])),
               ("perspectives", ANSWERS)]                  # perspective answers are not draft sentences
    assert written(replies) == 3 + 2 + 3


def test_failed_first_counts_the_rewrite_requests_lines():
    request = [{"role": "system", "content": "F9: not this"},
               {"role": "user", "content": "## Section s1\nFailed sentences:\nF1: a\n    cited E1\nF2: b"}]
    assert failed_first([("rewrite", request), ("sections", request)]) == 2


def test_point_coverage_ignores_topic_words():
    topic = content_words("caffeine and endurance performance")
    sentences = ["Caffeine at 3 mg/kg improved cycling time-trial power."]
    assert point_covered("Caffeine dose and time-trial power", sentences, topic)
    assert point_covered("Define metrics such as time-trials", sentences, topic)        # hyphens split words
    assert not point_covered("Caffeine and endurance performance in women", sentences, topic)
    assert point_covered("caffeine performance", sentences, topic)            # only topic words: any sentence
    assert not point_covered("caffeine performance", [], topic)


def test_sample_claims_is_seeded_and_in_draft_order():
    from app.domain.schemas import Citation, DraftPart
    cite = Citation(paper_id=1, label="(A, 2020)", section="results", quote="q", chunk_id=1, passage="q")
    sections = [DraftSection(key="s1", heading="H", parts=[DraftPart(text=f"t{i}", citation=cite) for i in range(20)]
                             + [DraftPart(text="link", kind="transition")])]
    a, b = sample_claims(sections, n=12, seed=5), sample_claims(sections, n=12, seed=5)
    assert [j.part.text for j in a] == [j.part.text for j in b] and len(a) == 12
    assert [int(j.part.text[1:]) for j in a] == sorted(int(j.part.text[1:]) for j in a)
    assert all(isinstance(j, Judged) for j in a)


def test_draft_cases_from_the_topics_file(tmp_path):
    path = tmp_path / "draft_topics.yaml"
    path.write_text("topics:\n  caffeine: {topic: 9594, note: caffeine}\n  plain: 12\n", encoding="utf-8")
    cases = draft_cases(None, path)
    assert [(c.name, c.topic_id) for c in cases] == [("caffeine", 9594), ("plain", 12)]
    assert [(c.name, c.topic_id) for c in draft_cases(["44"], path)] == [("topic-44", 44)]
    with pytest.raises(ValueError, match="no draft topic 'nope'"):
        draft_cases(["nope"], path)


async def test_meter_passes_other_attributes_through():
    gateway = LlmGateway([ByPrompt("gemini", writer_reply)], sleep=no_sleep)
    meter = StageMeter(gateway)
    assert meter.providers is gateway.providers
    reply, _ = await meter.complete_structured([{"role": "system", "content": "You polish"},
                                                {"role": "user", "content": "x"}], PolishPlan, purpose="draft")
    assert reply == POLISH and [c.stage for c in meter.calls] == ["polish"] and meter.seconds("polish") >= 0
    assert DraftJudgement().flow == 0
