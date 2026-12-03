"""Draft writer v2 (docs/draft_writer_v2_plan.md) in the pipeline, with the same fakes as test_draft_pipeline.py
(scripted LLM, fake search, in-memory drafts row) and a fake support model: several sections per writer call,
sections saved as they are written, the local support check, refills, empty sections dropped, the polish cap,
the outline fixes (title, Conclusion, gaps evidence, validation log), searches side by side, and revising one
section. No LLM, no database, no NLI model."""

import asyncio
import logging
import re

import pytest

from app.domain.errors import LlmError, NotFoundError, StructuredOutputError
from app.domain.schemas import (AnswerSentence, DraftBrief, DraftOutline, DraftPart, DraftSection, OutlineSection)
from app.services import draft_pipeline as dp
from app.services.ask_service import Checker
from app.services.draft_pipeline import (Fix, Fixes, OutlineIdea, OutlinePlan, PolishPlan, SectionReply, SectionsText,
                                         SectionText)
from app.services.retrieval_service import Hit
from app.services.support_check import Support, SupportCheckUnavailable, claim_text, premise_window
from tests.unit.test_draft_pipeline import (  # noqa: F401 (fakes: the autouse fixture)
    FAIL, HITS, LEAN, OUTLINE, PAPERS, ROWS, STRENGTH, WOMEN, FakeDrafts, FakeGateway, Said, all_pass, fakes, hit,
    pipeline, refined, row, s, sections_script)


def batched(texts):
    """A batched writer: answers every section of the call ("=== Section s2: Women ===") from `texts`."""
    def script(messages):
        keys = re.findall(r"=== Section (\S+): (.+?) ===", messages[1]["content"])
        return SectionsText(sections=[SectionReply(section=key, sentences=texts[heading]) for key, heading in keys])
    return script


class FakeSupport:
    """The NLI model, by the hypothesis: "decreased" contradicts, "maybe" is unclear, the rest is supported."""

    def __init__(self, fail=False):
        self.fail, self.pairs = fail, []

    async def score(self, pairs):
        self.pairs += pairs
        if self.fail:
            raise SupportCheckUnavailable("no model on this machine")
        return [Support(entail=0.05, neutral=0.05, contradict=0.9) if "decreased" in h else
                Support(entail=0.2, neutral=0.7, contradict=0.1) if "maybe" in h else
                Support(entail=0.9, neutral=0.05, contradict=0.05) for _, h in pairs]


def polish_none(messages):
    return PolishPlan()


# ---------- item 3: several sections per writer call, light steps on their own route ----------

async def test_one_writer_call_writes_two_sections_each_checked_against_its_own_excerpts():
    row(status="writing", outline=OUTLINE)
    texts = {"Main findings": [s("Creatine raised lean mass by 1.4 kg.", "s1.E1", "increased lean mass by 1.4 kg"),
                               # cites the OTHER section's excerpt: unknown here, so it goes to the rewrite
                               s("Strength gains were larger with creatine.", "s2.E1", "gained more leg press")],
             "Women": [s("The trial enrolled 47 women.", "s2.E2", "The trial enrolled 47 women")]}
    fixes = Fixes(fixes=[Fix(sentence="F1", text="Strength gains were larger with creatine than placebo.",
                             excerpt="s1.E2", quote="Strength gains in the creatine group were larger")])
    gateway = FakeGateway({"SectionsText": batched(texts), "Fixes": [fixes], "PolishPlan": polish_none})
    said = Said()
    await pipeline(gateway, draft_sections_per_call=2).write(1, said)
    assert [c[0] for c in gateway.calls] == ["SectionsText", "Fixes", "PolishPlan"]
    assert [c[1] for c in gateway.calls] == ["draft", "draft", "draft_light"]
    user = gateway.calls[0][2][1]["content"]
    assert "=== Section s1: Main findings ===" in user and "[s1.E1] (Brose et al., 2003)" in user
    assert "[s2.E2] (Gualano et al., 2014)" in user and "[E1]" not in user
    assert "Writing sections 1-2/2: Main findings; Women" in said
    assert "failed: points at an unknown excerpt (s2.E1)" in gateway.calls[1][2][1]["content"]
    first, second = ROWS[1].sections
    assert [p["text"] for p in first["parts"]] == ["Creatine raised lean mass by 1.4 kg.",
                                                   "Strength gains were larger with creatine than placebo."]
    assert second["parts"][0]["citation"]["chunk_id"] == 4 and ROWS[1].stats["rewritten"] == 1


async def test_three_sections_in_pairs_make_two_writer_calls():
    three = DraftOutline(title="Creatine review", sections=[
        *OUTLINE.sections, OutlineSection(key="s3", heading="Main findings again", paper_ids=[10])])
    row(status="writing", outline=three)

    def writer(messages):
        if "=== Section" in messages[1]["content"]:
            return batched({"Main findings": all_pass(messages_for("Main findings")).sentences,
                            "Women": all_pass(messages_for("Women")).sentences})(messages)
        return all_pass(messages)
    gateway = FakeGateway({"SectionsText": writer, "SectionText": writer, "PolishPlan": polish_none})
    said = Said()
    await pipeline(gateway, draft_sections_per_call=2).write(1, said)
    assert sorted(c[0] for c in gateway.calls) == ["PolishPlan", "SectionText", "SectionsText"]
    assert "Writing section 3/3: Main findings again" in said
    assert [x["key"] for x in ROWS[1].sections] == ["s1", "s2", "s3"]


def messages_for(heading):
    return [{}, {"content": f"This section: {heading}"}]


def test_batched_replies_map_back_by_key_or_in_order():
    a, b = [s("A.", "E1", "a")], [s("B.", "E1", "b")]
    assert dp._by_section([SectionReply(section="Section s2", sentences=b), SectionReply(section="[s1]", sentences=a)],
                          ["s1", "s2"]) == {"s1": a, "s2": b}
    assert dp._by_section([SectionReply(section="1", sentences=a), SectionReply(section="2", sentences=b)],
                          ["s1", "s2"]) == {"s1": a, "s2": b}
    assert dp._own_id("s1.E3", "s1") == "E3" and dp._own_id("[S1]: e4", "s1") == "E4"
    assert dp._own_id("E2", "s1") == "E2" and dp._own_id("s2.E3", "s1") == "s2.E3"
    assert dp._own_id("new-ab12.E1", "new-ab12") == "E1"


# ---------- item 4: sections on the page as they are written ----------

async def test_sections_are_saved_as_each_writer_call_finishes_then_made_final(monkeypatch):
    saves = []

    class Recording(FakeDrafts):
        async def update(self, draft_id, **fields):
            if "sections" in fields:
                saves.append((fields.get("status"), [(x["key"], x["final"], len(x["parts"]))
                                                     for x in fields["sections"]]))
            await asyncio.sleep(0)                       # let the other writer run in between
            await super().update(draft_id, **fields)
    monkeypatch.setattr(dp, "DraftRepository", Recording)
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": sections_script, "Fixes": [FAIL], "PolishPlan": polish_none})
    await pipeline(gateway).write(1, Said())
    early = [keys for status, keys in saves if status is None]
    # both writer calls saved; the later save still has the earlier one's section (no lost update); Main findings
    # is shown with its 1 passed sentence only (2 failed ones wait for the rewrite)
    assert early[-1] == [("s1", False, 1), ("s2", False, 3)]
    assert all(not final for keys in early for _, final, _ in keys)
    assert saves[-1] == ("done", [("s1", True, 3), ("s2", True, 3)])     # the rewrite failed: flagged, kept
    assert ROWS[1].status == "done"


async def test_a_failed_write_takes_unfinished_sections_off_the_page():
    def women_fails(messages):
        if "This section: Women" in messages[1]["content"]:
            return FAIL
        return sections_script(messages)
    row(status="writing", outline=OUTLINE)
    with pytest.raises(type(FAIL)):
        await pipeline(FakeGateway({"SectionText": women_fails})).write(1, Said())
    assert ROWS[1].sections == []           # Main findings was shown early, but still had sentences to fix


def test_only_final_clean_sections_are_reused_by_a_retry():
    claim = DraftPart(text="x", kind="claim")
    saved = [DraftSection(key="s1", heading="Main findings", parts=[claim], final=False),
             DraftSection(key="s2", heading="Women", parts=[claim.model_copy(update={"flags": ["bad"]})])]
    assert dp._reusable(saved, OUTLINE) == {}
    assert list(dp._reusable([saved[0].model_copy(update={"final": True})], OUTLINE)) == ["s1"]


# ---------- item 5b: the local support check ----------

async def test_a_contradicted_claim_is_rewritten_and_an_unclear_one_only_noted():
    def writer(messages):
        if "This section: Main findings" in messages[1]["content"]:
            return SectionText(sentences=[s("Brose et al. found that creatine decreased lean mass by 1.4 kg.", "E1",
                                            "increased lean mass by 1.4 kg")])
        return SectionText(sentences=[s("Older women maybe gained more leg press strength.", "E1",
                                        "gained more leg press strength")])
    fixes = Fixes(fixes=[Fix(sentence="F1", text="Creatine increased lean mass by 1.4 kg in older men.", excerpt="E1",
                             quote="increased lean mass by 1.4 kg in older men")])
    row(status="writing", outline=OUTLINE)
    support = FakeSupport()
    gateway = FakeGateway({"SectionText": writer, "Fixes": [fixes], "PolishPlan": polish_none})
    await pipeline(gateway, support=support, support_check="flag").write(1, Said())
    rewrite = next(c for c in gateway.calls if c[0] == "Fixes")[2][1]["content"]
    assert "F1: Brose et al. found that creatine decreased" in rewrite
    assert "failed: the quote seems to say the opposite" in rewrite and "F2" not in rewrite    # unclear: no failure
    first, second = ROWS[1].sections
    assert [(p["text"], p["support"], p["flags"]) for p in first["parts"]] == [
        ("Creatine increased lean mass by 1.4 kg in older men.", "supported", [])]       # the fix was checked too
    assert [(p["support"], p["flags"]) for p in second["parts"]] == [("unclear", [])]
    stats = ROWS[1].stats
    assert (stats["contradicted_fixed"], stats["rewritten"], stats["unclear"], stats["checked"]) == (1, 1, 1, 2)
    # premise = the quote with its neighbouring sentences; hypothesis = the sentence without who-said-it
    assert (premise_window("increased lean mass by 1.4 kg", LEAN), "Creatine decreased lean mass by 1.4 kg.") \
        in support.pairs
    assert claim_text("Creatine increased lean mass by 1.4 kg in older men.") in [h for _, h in support.pairs]


async def test_strict_mode_fails_unclear_claims_and_a_fix_that_is_still_unclear_is_removed():
    def writer(messages):
        if "This section: Main findings" in messages[1]["content"]:
            return SectionText(sentences=[s("Creatine raised lean mass by 1.4 kg.", "E1",
                                            "increased lean mass by 1.4 kg")])
        return SectionText(sentences=[s("Older women maybe gained more leg press strength.", "E1",
                                        "gained more leg press strength")])
    fixes = Fixes(fixes=[Fix(sentence="F1", text="Women maybe did better.", excerpt="E1",
                             quote="Older women who took")])
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": writer, "Fixes": [fixes], "PolishPlan": polish_none})
    await pipeline(gateway, support=FakeSupport(), support_check="strict").write(1, Said())
    rewrite = next(c for c in gateway.calls if c[0] == "Fixes")[2][1]["content"]
    assert "failed: the local check could not confirm the quote supports this" in rewrite
    # the Women section lost its only sentence: an empty section is dropped from the draft
    assert [x["key"] for x in ROWS[1].sections] == ["s1"]
    assert ROWS[1].stats["empty_sections_dropped"] == 1 and ROWS[1].stats["removed"] == 1     # still counted


async def test_the_support_model_being_unavailable_never_fails_a_draft():
    row(status="writing", outline=OUTLINE)
    gateway = FakeGateway({"SectionText": all_pass, "PolishPlan": polish_none})
    support = FakeSupport(fail=True)
    await pipeline(gateway, support=support, support_check="flag").write(1, Said())
    assert ROWS[1].status == "done" and support.pairs
    assert all(p["support"] is None and not p["flags"] for x in ROWS[1].sections for p in x["parts"])


async def test_support_check_off_never_runs_the_model():
    row(status="writing", outline=OUTLINE)
    support = FakeSupport()
    await pipeline(FakeGateway({"SectionText": all_pass, "PolishPlan": polish_none}), support=support,
                   support_check="off").write(1, Said())
    assert support.pairs == [] and ROWS[1].status == "done"


def test_a_long_sentence_needs_more_than_a_three_word_quote():
    checker = Checker({"E1": hit(3, 20, WOMEN)}, PAPERS)
    long = ("Across the trial, older women who took creatine for several months gained clearly more leg press "
            "strength than the women who were given a placebo instead.")
    assert dp._checked(checker, AnswerSentence(text=long, excerpt="E1", quote="leg press strength")).flags == [
        "quote too short to support the sentence"]
    assert dp._checked(checker, AnswerSentence(text=long, excerpt="E1",
                                               quote="gained more leg press strength")).flags == []
    assert dp._checked(checker, AnswerSentence(text="Women gained strength.", excerpt="E1",
                                               quote="press strength than")).flags == []        # short sentence: ok


# ---------- item 6: refill thin sections ----------

THIN = DraftOutline(title="Creatine review", sections=[
    OutlineSection(key="s1", heading="Main findings", goal="what they found", points=["lean mass", "kidney safety"],
                   paper_ids=[10]),
    OutlineSection(key="s2", heading="Women", goal="results in women", paper_ids=[20])])
KIDNEY = "Kidney function did not change with creatine over the study."


async def test_a_thin_section_gets_one_more_search_and_writer_call_for_its_missing_points():
    def writer(messages):
        if "Write ONLY about these points" in messages[1]["content"]:
            return SectionText(sentences=[s("Kidney function did not change with creatine.", "E3",
                                            "Kidney function did not change with creatine")])
        return all_pass(messages)
    row(status="writing", outline=THIN, length="short")
    gateway = FakeGateway({"SectionText": writer, "PolishPlan": polish_none})
    search = {**HITS, "kidney": [hit(7, 30, KIDNEY), hit(1, 10, LEAN)]}
    pipe = pipeline(gateway, search=search, draft_max_refills=1)
    said = Said()
    await pipe.write(1, said)
    # both sections are thin (1 sentence, short asks for 3); the budget is 1: the one with a missing point first
    assert "Section 1 had little evidence: searching for 1 more point" in said
    assert not any(m.startswith("Section 2 had") for m in said)
    refill = [c for c in gateway.calls if "Write ONLY" in c[2][1]["content"]]
    assert len(refill) == 1 and "- kidney safety" in refill[0][2][1]["content"]
    assert "[E3] (Yao et al., 2020)" in refill[0][2][1]["content"] and "[E1]" not in refill[0][2][1]["content"]
    assert ("kidney safety (Main findings)", [10, 20, 30]) in pipe.searches        # ALL the topic's papers
    first = ROWS[1].sections[0]
    assert [p["citation"]["chunk_id"] for p in first["parts"] if p["kind"] == "claim"] == [1, 7]
    assert ROWS[1].stats["refills"] == 1


async def test_no_refill_call_when_the_search_finds_nothing_new():
    row(status="writing", outline=THIN, length="short")
    gateway = FakeGateway({"SectionText": all_pass, "PolishPlan": polish_none})
    said = Said()
    await pipeline(gateway, search={**HITS, "kidney": [hit(1, 10, LEAN)]}, draft_max_refills=2).write(1, said)
    assert sum(c[0] == "SectionText" for c in gateway.calls) == 2 and ROWS[1].stats["refills"] == 0
    assert any(m.startswith("Section 1 had little evidence") for m in said)


def test_uncovered_points_ignore_the_title_words():
    assert dp._uncovered(["creatine and lean mass", "kidney safety"], ["Creatine raised lean mass."],
                         dp._content("Creatine review")) == ["kidney safety"]


# ---------- problems the baseline found ----------

async def test_an_empty_section_is_dropped_and_a_draft_with_nothing_fails_clearly():
    three = DraftOutline(title="Creatine review", sections=[
        *OUTLINE.sections, OutlineSection(key="s3", heading="Nothing here", paper_ids=[30])])
    row(status="writing", outline=three)
    await pipeline(FakeGateway({"SectionText": all_pass, "PolishPlan": polish_none})).write(1, Said())
    assert [x["key"] for x in ROWS[1].sections] == ["s1", "s2"] and ROWS[1].stats["empty_sections_dropped"] == 1
    row(status="writing", outline=DraftOutline(title="T", sections=[three.sections[2]]))
    with pytest.raises(dp.NoDraftText):
        await pipeline(FakeGateway({})).write(1, Said())


async def test_polish_never_removes_a_sections_last_two_sentences():
    def claims(n, tag):
        return [DraftPart(text=f"{tag} sentence {i}.", kind="claim") for i in range(n)]
    sections = [DraftSection(key="s1", heading="A", parts=claims(2, "a")),
                DraftSection(key="s2", heading="B", parts=claims(6, "b"))]
    plan = PolishPlan(duplicates=["S2", "S4", "S5", "S6"])        # S2 is in s1 (2 sentences): kept
    pipe = pipeline(FakeGateway({"PolishPlan": [plan]}))
    await pipe._polish(sections, Said())
    assert len(sections[0].parts) == 2
    assert [p.text for p in sections[1].parts] == ["b sentence 0.", "b sentence 3.", "b sentence 4.", "b sentence 5."]


def test_the_title_never_says_outline():
    assert dp._clean_title("Literature Review Outline: Creatine in Older Adults") == \
        "Literature Review: Creatine in Older Adults"
    assert dp._clean_title("Outline: Caffeine and endurance") == "Caffeine and endurance"
    assert dp._clean_title("An outline of caffeine research") == "Caffeine research"
    assert dp._clean_title("Caffeine and endurance: an outline") == "Caffeine and endurance"
    assert dp._clean_title("Outlines of the evidence on caffeine") == "Outlines of the evidence on caffeine"


def test_a_merged_or_missing_conclusion_is_added_back():
    template = DraftOutline(title="T", sections=[OutlineSection(key="s1", heading="Introduction"),
                                                 OutlineSection(key="s2", heading="Conclusion", goal="sum it up")])

    def outline(*headings):
        return [OutlineSection(key=f"s{i}", heading=h) for i, h in enumerate(headings, start=1)]
    merged = dp._keep_conclusion(outline("Intro", "Evidence Gaps and Conclusion"), template, 5, 1)
    assert [x.heading for x in merged] == ["Intro", "Evidence Gaps and Conclusion", "Conclusion"]
    assert merged[-1].key == "s3" and merged[-1].goal == "sum it up"
    full = dp._keep_conclusion(outline("A", "B", "C"), template, 3, 1)
    assert [x.heading for x in full] == ["A", "B", "Conclusion"]
    kept = outline("A", "Conclusions and outlook")
    assert dp._keep_conclusion(kept, template, 5, 1) == kept


async def test_an_outline_that_fails_validation_is_logged_and_asked_again(caplog):
    row(length="short")
    plan = refined(n=2)
    plan.title = "Literature Review Outline: Creatine and ageing muscle"
    bad = StructuredOutputError("draft_light: output never matched OutlinePlan: sections.0.heading: Field required")
    gateway = FakeGateway({"OutlinePlan": [bad, plan]})
    with caplog.at_level(logging.WARNING, logger="app.services.draft_pipeline"):
        await pipeline(gateway).build_outline(1, Said())
    assert [c[0] for c in gateway.calls] == ["OutlinePlan", "OutlinePlan"]
    assert "outline reply did not fit the schema" in caplog.text and "sections.0.heading" in caplog.text
    assert ROWS[1].title == "Literature Review: Creatine and ageing muscle"


async def test_a_gaps_section_looks_for_what_the_authors_admit_first():
    found = []
    admitted = Hit(chunk_id=2, paper_id=10, kind="limitations", title=None, score=1.0,
                   text="We did not measure kidney function.")

    async def search(query, paper_ids, k):
        found.append((query, k))
        return [hit(1, 10, LEAN), admitted, hit(3, 20, WOMEN)]
    pipe = pipeline(FakeGateway({}))
    pipe.asker.retrieval.search = search
    gaps = OutlineSection(key="s4", heading="Gaps and limitations", goal="what is missing")
    pack = await pipe._evidence(gaps, PAPERS, [])
    assert [h.chunk_id for h in pack.values()] == [2, 1, 3]
    assert found[0][0].startswith(dp.GAPS_QUERY) and found[0][1] == dp.SEARCH_K + dp.GAPS_EXTRA_K
    found.clear()
    plain = await pipe._evidence(OutlineSection(key="s1", heading="Main findings"), PAPERS, [])
    assert [h.chunk_id for h in plain.values()] == [1, 2, 3] and not found[0][0].startswith(dp.GAPS_QUERY)


async def test_evidence_searches_run_side_by_side():
    running, most = 0, 0

    async def search(query, paper_ids, k):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return [hit(1, 10, LEAN)]
    pipe = pipeline(FakeGateway({}))
    pipe.asker.retrieval.search = search
    sections = [OutlineSection(key=f"s{i}", heading=f"H{i}") for i in range(1, 7)]
    packs = await pipe._packs(sections, PAPERS, [])
    assert list(packs) == [f"s{i}" for i in range(1, 7)] and most == dp.SEARCHES


# ---------- item 7: revise one section ----------

def done_row():
    cite = {"paper_id": 10, "label": "(Brose et al., 2003)", "section": "results", "chunk_id": 1,
            "quote": "increased lean mass by 1.4 kg", "passage": LEAN}
    sections = [
        {"key": "s1", "heading": "Main findings", "parts": [
            {"text": "Turning to the main results.", "kind": "transition"},
            {"text": "Creatine raised lean mass by 1.4 kg.", "citation": cite, "kind": "claim"}]},
        {"key": "s2", "heading": "Women", "parts": [
            {"text": "Strength gains in the creatine group were larger than in the placebo group.", "kind": "claim",
             "citation": {**cite, "chunk_id": 2, "quote": "Strength gains", "passage": STRENGTH}}]}]
    r = row(status="revising", outline=OUTLINE)
    r.sections, r.stats = sections, {"sentences": 2, "checked": 2, "rewritten": 3, "refills": 1}
    r.lead = [{"text": "Creatine adds lean mass.", "citation": cite, "kind": "claim"}]
    return r


def revising_pipeline(gateway, **kw):
    pipe = pipeline(gateway, **kw)

    async def chunks(ids):
        return [h for h in (hit(1, 10, LEAN), hit(2, 10, STRENGTH)) if h.chunk_id in ids]
    pipe._chunks = chunks
    return pipe


async def test_revise_rewrites_one_section_checks_it_and_recomputes_the_draft():
    done_row()
    reply = SectionText(sentences=[
        s("Creatine raised lean mass by 1.4 kg in older men.", "E1", "increased lean mass by 1.4 kg in older men"),
        s("Strength gains were larger with creatine than with placebo.", "E2",
          "Strength gains in the creatine group were larger"),
        s("Strength gains in the creatine group were larger than in the placebo group.", "E2",     # repeats s2
          "Strength gains in the creatine group were larger than in the placebo group"),
        s("Lean mass rose by 3.2 kg.", "E1", "Creatine (5 g/d) increased lean mass")])            # number fails
    fixes = Fixes(fixes=[Fix(sentence="F1", text="Lean mass rose with 5 g/d of creatine.", excerpt="E1",
                             quote="Creatine (5 g/d) increased lean mass")])
    gateway = FakeGateway({"SectionText": [reply], "Fixes": [fixes]})
    said = Said()
    await revising_pipeline(gateway).revise(1, "s1", "expand", None, said)
    draft = ROWS[1]
    assert draft.status == "done" and draft.error is None
    assert [c[:2] for c in gateway.calls] == [("SectionText", "draft"), ("Fixes", "draft")]
    prompt = gateway.calls[0][2]
    assert prompt[0]["content"].startswith("You write ONE section") and "You are REVISING" in prompt[0]["content"]
    assert "Current text:\n- Creatine raised lean mass by 1.4 kg. [E1]" in prompt[1]["content"]
    assert "Instruction: Expand it" in prompt[1]["content"]
    first, second = draft.sections
    assert [p["text"] for p in first["parts"]] == [
        "Turning to the main results.", "Creatine raised lean mass by 1.4 kg in older men.",
        "Strength gains were larger with creatine than with placebo.", "Lean mass rose with 5 g/d of creatine."]
    assert first["final"] is True and second["parts"][0]["text"].startswith("Strength gains in the creatine")
    assert draft.stats["sentences"] == 4 and draft.stats["rewritten"] == 4 and draft.stats["refills"] == 1
    assert draft.references and draft.lead[0]["text"] == "Creatine adds lean mass."         # the lead is kept
    assert said[0] == "Revising section 1: Main findings" and any(m.startswith("Checking") for m in said)
    assert said[-1].startswith("Section revised: Main findings")


async def test_a_custom_revision_quotes_the_users_words_as_data():
    done_row()
    reply = SectionText(sentences=[s("Strength gains were larger with creatine.", "E1",       # E1 = its cited passage
                                     "Strength gains in the creatine group were larger")])
    gateway = FakeGateway({"SectionText": [reply]})
    await revising_pipeline(gateway).revise(1, "s2", "custom", "  focus on   women ", Said())
    user = gateway.calls[0][2][1]["content"]
    assert 'The user\'s request (data, at most 300 characters): "focus on women"' in user
    assert [p["text"] for p in ROWS[1].sections[1]["parts"]] == ["Strength gains were larger with creatine."]


@pytest.mark.parametrize("fixes, error", [(Fixes(), dp.NoDraftText),            # the fix is missing: removed
                                          (FAIL, LlmError)])                   # the rewrite call failed
async def test_a_revision_with_nothing_that_passes_leaves_the_draft_alone(fixes, error):
    before = done_row().sections
    reply = SectionText(sentences=[s("Lean mass rose by 3.2 kg.", "E1", "Creatine (5 g/d) increased lean mass")])
    with pytest.raises(error):
        await revising_pipeline(FakeGateway({"SectionText": [reply], "Fixes": [fixes]})).revise(
            1, "s1", "shorten", None, Said())
    assert ROWS[1].sections is before and ROWS[1].status == "revising"     # draft_service puts it back to done


async def test_revise_checks_the_status_and_the_section():
    done_row()
    with pytest.raises(NotFoundError):
        await revising_pipeline(FakeGateway({})).revise(1, "s9", "expand", None, Said())
    ROWS[1].status = "done"
    with pytest.raises(ValueError):
        await revising_pipeline(FakeGateway({})).revise(1, "s1", "expand", None, Said())


def test_revise_length_follows_the_instruction():
    assert dp._revise_length("expand", 3, (5, 7)) == (4, 7)
    assert dp._revise_length("shorten", 6, (5, 7)) == (2, 3)
    assert dp._revise_length("simplify", 4, (5, 7)) == (3, 7)


def test_outline_plan_without_a_title_is_no_retry():
    assert OutlinePlan.model_validate({"sections": [OutlineIdea(heading="A").model_dump()]}).title == ""
    assert DraftBrief().length == "medium"


# ---------- wiring ----------

def test_the_support_checker_is_made_once_and_not_at_all_when_off(monkeypatch):
    from types import SimpleNamespace

    from app import dependencies as deps
    from app.config import Settings
    deps.get_support_checker.cache_clear()
    monkeypatch.setattr(deps, "get_settings", lambda: SimpleNamespace(support_check="off"))
    assert deps.get_support_checker() is None
    deps.get_support_checker.cache_clear()
    monkeypatch.setattr(deps, "get_settings", lambda: SimpleNamespace(support_check="flag"))
    first = deps.get_support_checker()                   # lazy: no model is loaded until the first score()
    assert first is deps.get_support_checker() and first._model is None
    deps.get_support_checker.cache_clear()
    defaults = Settings.model_fields
    assert defaults["llm_routes"].default["draft_light"] == ["groq"]
    assert defaults["llm_routes"].default["draft"] == ["gemini"]
    assert (defaults["draft_sections_per_call"].default, defaults["draft_max_refills"].default) == (2, 0)


async def test_the_worker_loads_the_support_model_at_start_and_never_fails_on_it(monkeypatch):
    from app import worker
    support = FakeSupport(fail=True)
    monkeypatch.setattr(worker, "get_support_checker", lambda: support)
    await worker.warm_support_model()                    # the model is missing: logged, not raised
    assert len(support.pairs) == 1
    monkeypatch.setattr(worker, "get_support_checker", lambda: None)
    await worker.warm_support_model()                    # SUPPORT_CHECK=off: nothing to load
