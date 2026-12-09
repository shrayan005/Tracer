"""Research ideas: evidence list, code checks, guide (sample size, checklist), similar work, Markdown."""

import json
import math
from datetime import datetime, timezone

import pytest

from app.domain.errors import NotReadyError
from app.domain.schemas import (Appraisal, AnalyzedPaper, Claim, Connection, ConnectionMember, EvidenceGaps, Fact,
                                IdeaDraft, PaperAnalysis, PaperRecord, ReportPaper, ResearchPlan, ResearchReport,
                                SharedLimitation, TopicIdeas, TrustAssessment)
from app.integrations.llm.gateway import LlmGateway
from app.presentation.ideas_markdown import render_ideas
from app.services.idea_evidence import build_evidence, future_sentences, render_evidence
from app.services.idea_guide import build_guide, checklist, from_papers, sample_size
from app.services.idea_service import IdeaService, check_ideas, topic_check
from tests.fakes import FakeProvider


async def no_sleep(_):
    return None


def fact(value="not reported"):
    return Fact(value=value, quote="q" if value == "yes" else None)


def analysed(claims, n=10, sex="male", effect="not reported", blinded="not reported") -> AnalyzedPaper:
    appraisal = Appraisal(sample_size=n, sex=sex, duration="single session", control_group=fact("yes"),
                          randomized=fact(), blinded=fact(blinded), statistics_reported=fact("yes"),
                          effect_sizes=fact(effect), conflicts_declared=fact(), data_available=fact())
    return AnalyzedPaper(analysis=PaperAnalysis(claims=claims, appraisal=appraisal), based_on="full text")


def claim(outcome="time trial", factor="caffeine vs placebo", direction="increase", magnitude=None, quote="q"):
    return Claim(outcome=outcome, factor=factor, population="trained cyclists", direction=direction,
                 magnitude=magnitude, quote=quote)


def rp(pid: int, analysis: AnalyzedPaper | None, level=3, doi=None, study_type="randomized_trial") -> ReportPaper:
    paper = PaperRecord(source="db", title=f"Paper {pid}", authors=[f"Author{pid} A"], year=2020, doi=doi)
    return ReportPaper(rank=pid, paper_id=pid, paper=paper, relevance=9, relevance_reason="", study_type=study_type,
                       trust=TrustAssessment(level=level, label="moderate", reasons=[]), score=0.5, score_parts={},
                       summary=None, apa="", in_text=f"(Author{pid}, 2020)", bibtex_key=f"k{pid}", bibtex="",
                       analysis=analysis)


def make_report(connections=None, gaps=True) -> ResearchReport:
    papers = [rp(1, analysed([claim(magnitude="d = 0.62"), claim(outcome="RPE", direction="no difference")])),
              rp(2, analysed([claim(outcome="power output", magnitude="+3%")], n=14), level=4),
              rp(3, analysed([claim(outcome="heart rate", factor="dose", direction="association"),
                             claim(outcome="lactate", direction="no difference")], n=8)),
              rp(4, None)]
    if connections is None:
        connections = [
            Connection(question="Does caffeine improve time-trial performance?", relation="mixed",
                       finding="two find faster times, one no change", why_differ="different doses",
                       members=[ConnectionMember(paper=1, claim=0, stance="supports"),
                                ConnectionMember(paper=2, claim=0, stance="no effect")]),
            Connection(question="Agreed question?", relation="agree", finding="all agree",
                       members=[ConnectionMember(paper=1, claim=1, stance="supports"),
                                ConnectionMember(paper=3, claim=1, stance="supports")])]
    g = EvidenceGaps(n_papers=3, gaps=["Small samples: median n = 10 (range 8–14).", "No study reports effect sizes."],
                     shared_limitations=[SharedLimitation(theme="small sample",
                                                          papers=["(Author1, 2020)", "(Author2, 2020)"])])
    return ResearchReport(topic_id=7, topic="caffeine and endurance", plan=ResearchPlan(
        field="sport", is_biomedical=True, is_cs_math_physics=False, research_brief="Caffeine and endurance.",
        queries=["caffeine"]), field_family="biomedical", sources_used=[], counts={}, timings_s={}, warnings=[],
        papers=papers, connections=connections, gaps=g if gaps else None)


# ---------- evidence ----------

def test_future_sentences_found_once_and_limited():
    texts = ["Caffeine helped. Future studies should test women and longer events in the field.",
             "Future studies should test women and longer events in the field. It remains unclear whether "
             "habitual intake changes the response to a dose. Further research is needed on timing of the dose."]
    found = future_sentences(texts, limit=2)
    assert found == ["Future studies should test women and longer events in the field.",
                     "It remains unclear whether habitual intake changes the response to a dose."]
    assert future_sentences(["Caffeine improved performance by a small margin in this group."]) == []


def test_evidence_list_ids_and_kinds():
    items = build_evidence(make_report(), {2: ["Future research should include women athletes in trials."]})
    ids = [i.id for i in items]
    assert ids == ["G1", "G2", "L1", "C1", "A1", "R1", "F1"]
    by_id = {i.id: i for i in items}
    assert by_id["L1"].papers == [1, 2]
    assert by_id["C1"].papers == [1, 2] and "different doses" in by_id["C1"].text
    assert by_id["A1"].kind == "agreement" and by_id["A1"].papers == [1, 3]               # the agree group
    assert by_id["A1"].text == "2 papers agree on: Agreed question? (all agree)."
    # single-study results: claims in no group (papers 1 and 2: all grouped; paper 3: its first claim)
    assert by_id["R1"].papers == [3] and "heart rate" in by_id["R1"].text
    assert by_id["F1"].text.startswith("(Author2, 2020) suggests")
    text = render_evidence(items)
    assert "Where the papers disagree:\n[C1]" in text


def test_single_study_results_of_any_direction_directional_first():
    """A descriptive finding ('other') or a null result only one paper reports is evidence too (9 Dec 2026)."""
    survey = claim(outcome="main source of household income", factor="informal cross-border trade",
                   direction="other")
    report = make_report(connections=[])
    report.papers = [rp(1, analysed([survey, claim(outcome="trade volume", direction="decrease")])),
                     rp(2, analysed([survey]), level=2)]
    singles = [i for i in build_evidence(report) if i.kind == "single_study"]
    assert [s.papers for s in singles] == [[1], [2]]
    assert "trade volume" in singles[0].text and "(decrease" in singles[0].text      # paper 1: the directional one
    assert singles[1].text.startswith("Only (Author2, 2020) reports this about informal cross-border trade")
    assert "(other" not in singles[1].text


def test_future_sentences_include_policy_recommendations():
    texts = ["We recommend that the rules of origin clause be simplified for small exporters at the border. "
             "The treaty should be amended to include a dispute settlement mechanism between the two countries. "
             "It is suggested that both governments publish monthly informal trade estimates. "
             "Doctors recommend 400 mg of caffeine a day at most."]
    found = future_sentences(texts, limit=5)
    assert len(found) == 3 and not any("Doctors" in s for s in found)


# ---------- checks ----------

def idea(**kw) -> IdeaDraft:
    base = dict(title="Dose trial", question="Does dose change the effect?", kind="resolve_disagreement",
                based_on=["C1", "G2"], population="trained women", intervention="3 vs 6 mg/kg caffeine",
                comparison="placebo", outcomes=["time trial"], design="crossover_trial",
                why="The papers give mixed answers (C1).", search_query="caffeine dose time trial women")
    return IdeaDraft(**(base | kw))


def test_check_ideas_drops_unknown_ids_and_invented_numbers():
    evidence = build_evidence(make_report())
    text = render_evidence(evidence)
    kept, flags = check_ideas([idea(based_on=["[c1]", "X9"]), idea(title="Ghost", based_on=["Z1"]),
                               idea(title="Liar", why="Effects were 37.5% larger in C1.")], evidence, text, 5)
    assert [k.title for k in kept] == ["Dose trial"] and kept[0].based_on == ["C1"]
    assert any("unknown evidence ids removed" in f and "X9" in f for f in flags)
    assert any("cites no real evidence" in f and "Ghost" in f for f in flags)
    assert any("37.5" in f and "Liar" in f for f in flags)


def test_kind_must_fit_the_evidence():
    """Docker topic 7: 'resolve the disagreement' between two results that agree, and a review pooling 3 singles."""
    report = make_report(connections=[])
    report.papers = [rp(i, analysed([claim(outcome=f"outcome {i}")])) for i in (1, 2, 3)]
    evidence = build_evidence(report)                       # G1 G2 L1 R1 R2 R3: no disagreement
    text = render_evidence(evidence)
    kept, flags = check_ideas([idea(title="Settle", kind="resolve_disagreement", based_on=["R1", "R2"]),
                               idea(title="Pool", kind="pool_evidence", design="meta_analysis",
                                    based_on=["G1", "R1", "R2", "R3"])], evidence, text, 5)
    settle, pool = kept
    assert settle.kind == "new_question" and any("Settle" in f and "no disagreement" in f for f in flags)
    assert pool.design == "systematic_review" and pool.kind == "pool_evidence"
    assert any("Pool" in f and "R1, R2, R3" in f and "can't be pooled" in f for f in flags)
    # with a disagreement cited, nothing changes
    kept, flags = check_ideas([idea(design="meta_analysis")], build_evidence(make_report()), text, 5)
    assert kept[0].kind == "resolve_disagreement" and kept[0].design == "meta_analysis" and flags == []


def test_an_agreement_can_be_pooled_but_not_settled():
    """Docker topic 8: three remittance -> consumption estimates agreed; pooling them is a sound meta-analysis."""
    evidence = build_evidence(make_report())                 # C1 (mixed) and A1 (agree)
    text = render_evidence(evidence)
    assert "Questions several papers answer the same way (results that could be pooled):\n[A1]" in text
    kept, flags = check_ideas([idea(title="Pool", kind="pool_evidence", design="meta_analysis", based_on=["A1", "G1"],
                                    why="Two papers agree (A1)."),
                               idea(title="Settle", kind="resolve_disagreement", based_on=["A1"],
                                    why="Two papers agree (A1).")], evidence, text, 5)
    pool, settle = kept
    assert pool.design == "meta_analysis" and pool.kind == "pool_evidence"
    assert settle.kind == "new_question"
    assert flags == ['"Settle": kind changed to new question (it cites no disagreement [C] to resolve)']


# ---------- guide ----------

def test_sample_size_from_reported_effect_size():
    papers = make_report().papers
    paired = sample_size("crossover_trial", papers)
    z = 1.959964 + 0.841621
    assert paired.effect_size == 0.62 and paired.source == "(Author1, 2020)"
    assert paired.per_group == math.ceil((z / 0.62) ** 2) + 1 == paired.total
    parallel = sample_size("randomized_trial", papers)
    assert parallel.per_group == math.ceil(2 * (z / 0.62) ** 2) + 1 and parallel.total == 2 * parallel.per_group
    assert sample_size("meta_analysis", papers) is None                          # no power calc for a review
    none = sample_size("randomized_trial", [rp(9, analysed([claim(magnitude="+5%")]))])
    assert none.per_group is None and "pilot" in none.note


def test_guide_fills_template_and_counts_linked_papers():
    report = make_report()
    evidence = build_evidence(report)
    guide = build_guide(idea(), evidence, report.papers)
    assert guide.design_label == "Randomised crossover trial" and guide.reporting_guideline.startswith("CONSORT")
    assert any("trained women" in s.detail for s in guide.steps)
    assert guide.from_papers[0].startswith("2 linked studies")                   # C1 -> papers 1 and 2
    assert "median n = 12" in guide.from_papers[1]
    assert guide.reading == [2, 1]                                               # most trusted first
    assert any("Report effect sizes" in c for c in guide.report_checklist)
    assert checklist("systematic_review", report.papers) == [c for c in checklist("systematic_review", report.papers)
                                                             if "blinded" not in c]


def test_guide_reads_well_with_any_phrase_and_has_policy_designs():
    """Docker topic 7: 'Measure Measurement of traded goods categories, ...' and 'Duration: 2 3 months or more.'"""
    report = make_report()
    for p in report.papers:
        if p.analysis:
            p.analysis.analysis.appraisal.duration = "3 months or more"
    phrase = idea(design="cross_sectional", intervention="Measurement of traded goods categories",
                  comparison="National trade composition averages", population="Remote border districts")
    guide = build_guide(phrase, build_evidence(report), report.papers)
    measure = next(s.detail for s in guide.steps if s.title == "Measure")
    assert measure == ("At one time point, measure the factor (Measurement of traded goods categories), the "
                       "comparison (National trade composition averages) and the outcomes (time trial).")
    assert "Duration: 3 months or more in 2 studies." in guide.from_papers
    cohort = build_guide(idea(design="cohort"), build_evidence(report), report.papers)
    assert not any("training" in s.detail for s in cohort.steps)                 # no sports-only examples
    for design, label in (("time_series", "Time-series analysis"), ("policy_analysis", "Policy analysis")):
        g = build_guide(idea(design=design), build_evidence(report), report.papers)
        assert g.design_label == label and g.sample_size is None and len(g.steps) == 5
        assert all("{" not in s.detail for s in g.steps)


def test_checklist_skips_effect_sizes_without_participants():
    nobody = [rp(i, analysed([claim()], n=None, sex="not applicable")) for i in (1, 2, 3)]
    assert not any("effect sizes" in c for c in checklist("time_series", nobody))
    assert any("effect sizes" in c for c in checklist("randomized_trial", make_report().papers))


def test_designs_that_recruit_people_need_papers_with_people():
    """9 Dec 2026 sweep: green roofs got a 'long-term climatological' randomised trial, the Indus Valley a cohort."""
    roofs = [rp(i, analysed([claim()], n=None, sex="not applicable"), study_type="computational") for i in (1, 2, 3)]
    update, notes = topic_check(idea(kind="longer_study", design="randomized_trial"), roofs)
    assert update == {"design": "time_series"} and "randomised trial" in notes[0] and "no participants" in notes[0]
    update, _ = topic_check(idea(kind="new_question", design="cohort"), roofs)
    assert update == {"design": "other"}
    # studies of people keep their trial
    assert topic_check(idea(), make_report().papers) == ({}, [])


def test_pooling_ideas_warn_when_the_papers_already_include_reviews():
    """9 Dec 2026 sweep: vitamin D (a systematic review and a meta-analysis among 10 papers) got 'a meta-analysis of
    vitamin D and grip strength' with no warning."""
    papers = make_report().papers
    papers[1] = papers[1].model_copy(update={"study_type": "meta_analysis"})
    _, notes = topic_check(idea(kind="pool_evidence", design="meta_analysis"), papers)
    assert notes == ["The papers here already include a systematic review or meta-analysis ((Author2, 2020)): "
                     "check whether it already pools this question before starting."]
    assert topic_check(idea(), papers)[1] == []                     # a trial: no warning


def test_a_downgraded_meta_analysis_loses_the_word_in_its_title():
    report = make_report(connections=[])
    report.papers = [rp(i, analysed([claim(outcome=f"outcome {i}")])) for i in (1, 2)]
    evidence = build_evidence(report)
    kept, _ = check_ideas([idea(title="Meta-Analysis of Remittances", kind="pool_evidence", design="meta_analysis",
                                based_on=["R1"])], evidence, render_evidence(evidence), 5)
    assert kept[0].design == "systematic_review" and kept[0].title == "Systematic Review of Remittances"


def test_a_reviews_result_is_not_worded_as_one_study_and_its_n_is_not_a_sample():
    """9 Dec 2026 sweep (vitamin D): 'Only (Beaudart et al., 2014) tested this ... in 5615 individuals' was a
    meta-analysis, and 'median n = 2687 (range 302-5072)' mixed its pooled n with a trial's."""
    report = make_report(connections=[])
    report.papers = [rp(1, analysed([claim()], n=5072, sex="mixed"), study_type="meta_analysis"),
                     rp(2, analysed([claim(outcome="grip")], n=302, sex="mixed")),
                     rp(3, analysed([claim(outcome="hip")], n=40, sex="mixed"))]
    texts = [e.text for e in build_evidence(report) if e.kind == "single_study"]
    assert texts[0].startswith("Only (Author1, 2020) (a meta-analysis of other studies) reports this:")
    assert texts[1].startswith("Only (Author2, 2020) tested this:")
    lines = from_papers(report.papers)
    assert "Sample size: median n = 171 (range 40–302)." in lines
    assert "Sample size: n = 302 (1 study)." in from_papers(report.papers[:2])


# ---------- the service ----------

class FakeEmbedder:
    """Vectors from words: texts about the same thing point the same way."""
    WORDS = ("dose", "women", "heart", "timing")

    async def embed(self, texts, task):
        out = []
        for t in texts:
            v = [1.0 if w in t.lower() else 0.0 for w in self.WORDS] + [0.3]
            length = math.sqrt(sum(x * x for x in v))
            out.append([x / length for x in v])
        return out


class FakeReranker:
    """Scores like a cross-encoder would here: the FakeEmbedder's cosine of the question and each passage."""

    async def scores(self, question, passages):
        [q], vs = await FakeEmbedder().embed([question], "query"), await FakeEmbedder().embed(passages, "document")
        return [sum(a * b for a, b in zip(q, v)) for v in vs]


class FakeSearch:
    def __init__(self, works):
        self.works, self.queries = works, []

    async def search(self, query, limit, **kwargs):
        self.queries.append((query, kwargs))
        return self.works


def proposals(*ideas) -> str:
    return json.dumps({"ideas": [i.model_dump() for i in ideas]})


@pytest.mark.asyncio
async def test_ideas_checked_similar_found_and_reused():
    report = make_report()
    evidence = build_evidence(report)
    replies = proposals(idea(), idea(title="Dose trial again", question="Does the dose change the effect?"),
                        idea(title="Heart rate study", based_on=["R1"], question="Heart rate in a cohort?",
                             design="cohort", kind="replicate", why="Only one paper (R1)."))
    provider = FakeProvider("a", [replies])
    works = [PaperRecord(source="openalex", title="Caffeine dose trial", year=2024, doi="10.9/x",
                         abstract="dose"),
             PaperRecord(source="openalex", title="Paper 1", doi="10.1/1", abstract="heart")]
    report.papers[0].paper.doi = "10.1/1"
    service = IdeaService(LlmGateway([provider], sleep=no_sleep), None, None, FakeEmbedder(), FakeSearch(works),
                          reranker=FakeReranker(), similar_show=0.5, possibly_done=0.9)
    result, entry = await service.ideas_from(report, evidence)
    titles = [i.title for i in result.ideas]
    assert "Dose trial again" not in titles and result.dropped == 1               # merged as a near-duplicate
    dose = next(i for i in result.ideas if i.title == "Dose trial")
    assert dose.possibly_done and dose.similar[0].title.startswith("Caffeine dose") and dose.novelty_checked
    heart = next(i for i in result.ideas if i.title == "Heart rate study")
    assert any(w.in_topic for w in heart.similar) and not heart.possibly_done    # a topic paper never counts
    assert titles[-1] == "Dose trial"                                             # "possibly done" goes last
    # same evidence again: the stored answer is reused, no second LLM call (the script is empty now)
    again, _ = await service.ideas_from(report, evidence, reuse=entry)
    assert provider.calls == 1 and len(again.ideas) == len(result.ideas)
    assert any("reused" in f for f in again.flags)


@pytest.mark.asyncio
async def test_no_search_means_not_checked_and_unanalysed_topic_is_refused():
    report = make_report()
    service = IdeaService(LlmGateway([FakeProvider("a", [proposals(idea())])], sleep=no_sleep), None, None)
    result, _ = await service.ideas_from(report, build_evidence(report))
    assert not result.ideas[0].novelty_checked and result.ideas[0].flags

    async def load(topic_id, user_id):
        return make_report(connections=[], gaps=False)
    with pytest.raises(NotReadyError):
        await IdeaService(LlmGateway([FakeProvider("a", [])], sleep=no_sleep), None, load).generate(7, 1)


def test_markdown_has_idea_guide_and_evidence():
    report = make_report()
    evidence = build_evidence(report)
    from app.domain.schemas import ResearchIdea
    one = ResearchIdea(**idea().model_dump(), guide=build_guide(idea(), evidence, report.papers))
    report.ideas = TopicIdeas(version="ideas-1", created_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
                              evidence=evidence, ideas=[one])
    md = render_ideas(report)
    for part in ("# Research ideas: caffeine and endurance", "## 1. Dose trial", "### How to do it",
                 "- [C1] Papers give mixed answers", "**Sample size:**", "**Read first:** (Author2, 2020)"):
        assert part in md
