"""Ideas backtest: date cutoff, frozen evidence, leakage guards, judge quotes checked by code, metrics, baseline,
the LLM call budget, and the suite end to end (fake OpenAlex, fake cross-encoder, scripted LLM)."""

import json

import httpx

from app.domain.ideas import IdeaDraft
from app.domain.schemas import PaperRecord
from app.evals import ideas_backtest as suite_module
from app.evals.runner import Services
from app.integrations.llm.gateway import LlmGateway
from app.integrations.sources.openalex import OpenAlexClient
from app.services.idea_backtest import (BacktestCase, BacktestOptions, BacktestVerdicts, CallBudget, Candidate,
                                        CandidateVerdict, IdeaBacktester, ScoredIdea, apply_verdicts, arm_metrics,
                                        baseline_ideas, check_quote, paper_design, frozen_evidence, leak_flags, split_leaks,
                                        identity_keys)
from app.services.idea_service import IdeaService
from tests.fakes import FakeProvider

FUTURE = "Future studies should test time-restricted eating in women over twelve months."
RESULT = "Time-restricted eating significantly reduced body weight compared with usual eating."
LATER_ABSTRACT = ("We randomised 120 women with obesity to time-restricted eating or usual care for twelve months "
                  "and measured body weight and insulin sensitivity.")


async def no_sleep(_):
    return None


def paper(title, year, *, abstract=None, doi=None, oa=None, authors=("Ana Smith",)) -> PaperRecord:
    return PaperRecord(source="openalex", title=title, year=year, doi=doi, openalex_id=oa, authors=list(authors),
                       abstract=abstract if abstract is not None else f"{title}. {RESULT} {FUTURE}")


class FakeDatedSearch:
    """OpenAlex with dates: returns `past` for searches with only year_to, `later` for year_from searches.
    It IGNORES the dates on purpose (a sloppy source), so code's own date checks are tested."""

    def __init__(self, past, later, refs=None):
        self.past, self.later, self.refs, self.calls = past, later, refs or {}, []

    async def search(self, query, limit, **kwargs):
        self.calls.append((query, kwargs))
        return self.later if kwargs.get("year_from") else self.past

    async def reference_lists(self, ids):
        return {i: self.refs.get(i, []) for i in ids}


class WordReranker:
    """A cross-encoder stand-in: the share of the question's words found in the passage, times 10."""

    async def scores(self, question, passages):
        words = {w for w in question.lower().split() if len(w) > 3}
        return [10 * sum(w in p.lower() for w in words) / max(1, len(words)) for p in passages]


def draft(**kw) -> IdeaDraft:
    base = dict(title="Twelve-month trial in women", question="Does time-restricted eating reduce body weight in "
                "women over twelve months?", kind="new_population", based_on=["F1"], population="women with obesity",
                intervention="time-restricted eating", comparison="usual care", outcomes=["body weight"],
                design="randomized_trial", why="F1 asks for it.", search_query="time-restricted eating women trial")
    return IdeaDraft(**(base | kw))


def case(**kw) -> BacktestCase:
    return BacktestCase(**({"name": "tre", "question": "time-restricted eating and body weight",
                            "queries": ["time-restricted eating"], "field_family": "biomedical", "cutoff": 2018,
                            "horizon": 5} | kw))


def make_tester(past, later, replies, refs=None) -> tuple[IdeaBacktester, FakeProvider, FakeDatedSearch]:
    provider = FakeProvider("a", replies)
    search = FakeDatedSearch(past, later, refs)
    ideas = IdeaService(LlmGateway([provider], sleep=no_sleep), None, None)
    return IdeaBacktester(ideas, search, WordReranker(), local_line=5.0), provider, search


def proposals(*ideas) -> str:
    return json.dumps({"ideas": [i.model_dump() for i in ideas]})


# ---------- the date cutoff ----------

async def test_openalex_sends_the_date_filters():
    seen = []

    def handler(request):
        seen.append(request.url.params["filter"])
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = OpenAlexClient(http)
        await client.search("q", 5)
        await client.search("q", 5, year_to=2018)
        await client.search("q", 5, year_from=2019, year_to=2023)
    assert seen[0] == "type:article|review|preprint"                     # no cutoff: normal search unchanged
    assert seen[1].endswith(",to_publication_date:2018-12-31") and "publication_year" not in seen[1]
    assert ",publication_year:>2018" in seen[2] and seen[2].endswith("to_publication_date:2023-12-31")


async def test_past_papers_are_cut_by_code_too_and_deduplicated():
    past = [paper("TRE pilot", 2016, doi="10.1/a"), paper("TRE pilot", 2016, doi="10.1/a"),   # duplicate
            paper("TRE trial from the future", 2021, doi="10.1/f"),                # the source ignored the date
            paper("No abstract", 2015, abstract=""), paper("Undated", None)]
    t, _, search = make_tester(past, [], [])
    papers, notes = await t.past_papers(case(), 2018, 10)
    assert [p.title for p in papers] == ["TRE pilot"] and not notes
    assert search.calls == [("time-restricted eating", {"year_to": 2018})]


def test_frozen_evidence_from_abstracts():
    papers = [paper(f"Paper {i}", 2015 + i, abstract=f"{RESULT} {FUTURE}") for i in range(4)]
    evidence = frozen_evidence(papers, "biomedical")
    kinds = [e.kind for e in evidence]
    assert "single_study" in kinds and "future_work" in kinds
    f1 = next(e for e in evidence if e.id == "F1")
    assert f1.quote == FUTURE and f1.papers == [1]
    # 4 abstracts mention women (the future sentence), none a randomised design -> a counted gap
    assert any(e.kind == "gap" and "randomised" in e.text and "0 of 4" in e.text for e in evidence)
    assert not any(e.kind == "gap" and "women" in e.text for e in evidence)
    assert not [e for e in frozen_evidence(papers, "general") if e.kind == "gap"]   # no gap table for this field


# ---------- leakage guards ----------

def test_later_papers_that_are_or_are_cited_by_past_papers_are_removed():
    past = [paper("TRE pilot study", 2017, doi="10.1/a", oa="W1")]
    keys = set().union(*(identity_keys(p) for p in past)) | {"oa:W9"}         # W9: a past paper cites it
    later = [paper("TRE pilot study", 2020),                                  # same title: the preprint, published
             paper("Other", 2021, doi="10.1/a"), paper("Cited", 2020, oa="W9"), paper("New", 2022, oa="W5")]
    kept, removed = split_leaks(later, keys)
    assert [w.title for w in kept] == ["New"] and removed == 3


def test_ideas_naming_later_years_or_authors_are_flagged():
    clean = draft(why="Smith et al. 2017 ask for it.")
    assert leak_flags(clean, 2018, {"Garcia"}, {"Smith"}) == []
    leaky = draft(why="As Garcia et al. showed in 2021, a 2016 pilot was small; Kowalski found the same.")
    flags = leak_flags(leaky, 2018, {"Kowalski", "Garcia"}, {"Smith"})
    assert any("2021" in f for f in flags) and not any("2016" in f for f in flags)
    assert any("Garcia et al." in f for f in flags) and any("Kowalski" in f for f in flags)
    assert sum("Garcia" in f for f in flags) == 1                              # not flagged twice


# ---------- the judge's quotes ----------

def test_judge_quotes_are_checked_by_code():
    later = paper("A twelve-month trial", 2021, abstract=LATER_ABSTRACT)
    ideas = [ScoredIdea("grounded", draft(), 2018, candidates=[Candidate(later, 8.0), Candidate(later, 7.0)]),
             ScoredIdea("baseline", draft(), 2018, candidates=[Candidate(later, 6.0)])]
    order = [1, 0]                                                             # study 1 = ideas[1], study 2 = ideas[0]
    verdicts = BacktestVerdicts(verdicts=[
        CandidateVerdict(study=2, paper=1, verdict="carries_out", reason="same trial", same_question=True, same_population=True, same_design=True, 
                         quote="randomised 120 women with obesity to time-restricted eating"),
        CandidateVerdict(study=2, paper=2, verdict="carries_out", reason="invented", same_question=True, same_population=True, same_design=True, 
                         quote="a large trial of time-restricted eating in women proved it works"),
        CandidateVerdict(study=1, paper=1, verdict="carries_out", reason="too short", same_question=True, same_population=True, same_design=True, quote="twelve months"),
        CandidateVerdict(study=1, paper=4, verdict="related", reason="", quote="")])
    notes = apply_verdicts(ideas, order, verdicts)
    first, second = ideas[0].candidates
    assert first.match and first.quote_ok
    assert not second.match and second.quote_ok is False                       # an invented quote never counts
    assert not ideas[1].candidates[0].match                                    # a 2-word quote proves nothing
    assert len(notes) == 1 and "paper 4" in notes[0]
    assert check_quote("We randomised 120 women with obesity", later)
    assert not check_quote("A twelve-month trial. We randomised 120 women", later)     # the title is not the abstract


def test_strict_judge_needs_all_dimensions_an_abstract_quote_and_the_design():
    abstract = ("Time-restricted eating and body weight in women with obesity. We followed 300 women with obesity "
                "for two years and recorded when they ate.")
    later = paper("Time-restricted eating and body weight in women with obesity", 2021, abstract=abstract)
    def verdict(**kw):
        return CandidateVerdict(**({"study": 1, "paper": 1, "verdict": "carries_out", "reason": "",
                                    "same_question": True, "same_population": True, "same_design": True,
                                    "quote": "We followed 300 women with obesity for two years"} | kw))
    def judged(v, design="randomized_trial"):
        ideas = [ScoredIdea("grounded", draft(design=design), 2018, candidates=[Candidate(later, 8.0)])]
        apply_verdicts(ideas, [0], BacktestVerdicts(verdicts=[v]))
        return ideas[0].candidates[0]
    c = judged(verdict())                                       # an RCT idea, but the abstract names no randomisation
    assert not c.match and "randomized trial" in c.rejected
    assert judged(verdict(), design="cohort").match              # "followed ... for two years" is a cohort
    c = judged(verdict(same_population=False), design="cohort")
    assert not c.match and c.rejected == "judge: not the same population"
    c = judged(verdict(quote="Time-restricted eating and body weight in women with obesity"), design="cohort")
    assert not c.match and c.quote_ok is False and "title" in c.rejected       # the title, copied into the abstract
    c = judged(verdict(same_question=False, same_design=False, verdict="related"))
    assert not c.match and not c.rejected                                       # not a carries_out: nothing to reject


# ---------- metrics and baseline ----------

def test_arm_metrics_math():
    def idea(matches_at, year=2021, flags=()):
        cands = [Candidate(paper(f"p{i}", year), 1.0, match=i in matches_at) for i in range(3)]
        return ScoredIdea("grounded", draft(), 2018, candidates=cands, leak_flags=list(flags))

    ideas = [idea({0}, 2021), idea({0, 2}, 2023, flags=["names 2021"]), idea(set()),
             ScoredIdea("grounded", draft(), 2018)]                            # no later papers at all
    m = arm_metrics(ideas, k=3)
    assert m["ideas"] == 4 and m["hit_rate"] == 0.5
    assert m["precision_at_k"] == round((1 / 3 + 2 / 3 + 0 + 0) / 4, 3)
    assert m["years_to_first"] == 4.0                                          # median of 3 and 5
    assert m["leak_flagged"] == 1 and m["hit_rate_clean"] == round(1 / 3, 3)
    assert arm_metrics([])["hit_rate"] == 0.0


def test_baseline_pools_trials_then_steps_up_the_design_ladder():
    trial = "Adults were randomised to a fasting window or usual eating."
    papers = [paper(f"Fasting window trial {n}", 2016, abstract=trial) for n in ("alpha", "beta", "gamma")]
    papers.append(paper("Eating window survey in nurses", 2017, abstract=f"A cross-sectional survey of nurses. {FUTURE}"))
    q = "time-restricted eating and body weight"
    ideas = baseline_ideas(q, papers, 3, "biomedical")
    assert ideas[0].design == "meta_analysis" and ideas[0].based_on == ["pool_trials"]
    assert ideas[1].design == "randomized_trial" and "longer and larger" in ideas[1].question     # trial -> bigger trial
    assert ideas == baseline_ideas(q, papers, 3, "biomedical")                                  # deterministic
    survey_first = baseline_ideas(q, papers[3:], 2, "biomedical")
    assert survey_first[0].design == "cohort"                                                   # survey -> cohort
    assert survey_first[1].based_on == ["future_work"]                                          # then the fallback
    assert baseline_ideas(q, papers, 3, "cs")[0].based_on == ["design_step"]                    # no pooling in cs
    assert baseline_ideas("q", papers, 0) == []
    assert paper_design("We ran a meta-analysis of randomised trials") == "meta_analysis"
    assert paper_design("nothing here") is None


# ---------- the whole case ----------

def past_set():
    return [paper(f"TRE pilot {i}", 2014 + i, doi=f"10.1/{i}", oa=f"W{i}") for i in range(4)]


async def test_run_case_with_judge_scores_both_arms_and_removes_leaks():
    later = [paper("A twelve-month time-restricted eating trial in women", 2021, abstract=LATER_ABSTRACT,
                   authors=["Bea Kowalski"]),
             paper("TRE pilot 1", 2020),                                       # a past paper again: leak
             paper("Too late", 2030)]                                          # outside the horizon
    judge = FakeProvider("judge", [json.dumps({"verdicts": [
        {"study": n, "paper": 1, "verdict": "carries_out", "reason": "same", "same_question": True,
         "same_population": True, "same_design": True,
         "quote": "randomised 120 women with obesity to time-restricted eating"} for n in (1, 2, 3)]})])
    t, provider, search = make_tester(past_set(), later, [proposals(draft()), proposals(draft(based_on=["none"]))],
                                      refs={"W0": ["W77"]})
    budget = CallBudget(5)
    result = await t.run_case(case(), BacktestOptions(max_ideas=2), budget, judge=LlmGateway([judge], sleep=no_sleep))
    assert result.skipped is None and result.judged and budget.used == 3
    assert provider.calls == 2 and judge.calls == 1                            # ideas + ungrounded, one judge call
    grounded = [x for x in result.ideas if x.arm == "grounded"]
    baseline = [x for x in result.ideas if x.arm == "baseline"]
    assert len(grounded) == 1 and len(baseline) == 1                           # the baseline makes as many ideas
    assert [x.arm for x in result.ideas].count("ungrounded") == 1
    assert "body weight" in json.dumps(provider.last_kwargs["messages"])      # the bare call sees only the question
    assert all(x.excluded == 1 and [c.work.year for c in x.candidates] == [2021] for x in result.ideas)
    assert grounded[0].hit and grounded[0].years_to_first == 3
    later_calls = [kw for _, kw in search.calls if kw.get("year_from")]
    assert later_calls and all(kw == {"year_from": 2019, "year_to": 2023} for kw in later_calls)
    assert "Study 1" in json.dumps(judge.last_kwargs["messages"])


async def test_budget_caps_llm_calls():
    later = [paper("A twelve-month time-restricted eating trial in women", 2021, abstract=LATER_ABSTRACT)]
    judge = FakeProvider("judge", [])                                          # must never be called
    t, provider, _ = make_tester(past_set(), later, [proposals(draft())])
    budget = CallBudget(1)
    result = await t.run_case(case(), BacktestOptions(), budget, judge=LlmGateway([judge], sleep=no_sleep))
    assert provider.calls == 1 and judge.calls == 0 and not result.judged
    assert any("budget" in n for n in result.notes)
    assert any(x.hit for x in result.ideas)                                    # the local line decided instead
    again = await t.run_case(case(), BacktestOptions(), budget, judge=None)
    assert again.skipped and "budget" in again.skipped and provider.calls == 1


# ---------- the suite ----------

def test_gold_cases_load_and_are_dev():
    specs = suite_module.load_specs()
    assert 3 <= len(specs) <= 5 and all(s.split == "dev" for s in specs.values())
    assert len({s.field_family for s in specs.values()}) >= 3
    cases = suite_module.backtest_cases()
    assert [c.name for c in cases] == list(specs) and not any(c.holdout for c in cases)


async def test_suite_metrics_and_training_note():
    later = [paper("A twelve-month time-restricted eating trial in women", 2021, abstract=LATER_ABSTRACT)]
    t, provider, _ = make_tester(past_set(), later, [proposals(draft())])
    cases = suite_module.backtest_cases(["time_restricted_eating"])
    services = Services(analysis=None, backtester=t, backtest=BacktestOptions(judge=False, ungrounded=False, budget=3))
    metrics, details = await suite_module.ideas_backtest(cases, services)
    assert metrics["llm_calls"] == 1 and metrics["cases_run"] == 1 and metrics["cases_judged"] == 0
    assert metrics["grounded_ideas"] == 1 and "lift" in metrics and "baseline_hit_rate" in metrics
    assert metrics["ungrounded_ideas"] == 0 and "lift_vs_ungrounded" in metrics and "rejected_design" in metrics
    assert "Leakage" in details[0] and "a a-model" in details[0]
    assert any("grounded HIT" in d or "grounded miss" in d for d in details)


async def test_patient_waits_out_a_short_limit_once_but_not_a_daily_one(monkeypatch):
    import pytest
    from app.domain.errors import AllProvidersBusy
    from app.services import idea_backtest
    slept: list[float] = []

    async def no_sleep(s):
        slept.append(s)
    monkeypatch.setattr(idea_backtest.asyncio, "sleep", no_sleep)

    calls = {"n": 0}

    async def busy_then_ok():
        calls["n"] += 1
        if calls["n"] == 1:
            raise AllProvidersBusy([], "busy", free_in=25)
        return "ok"
    assert await idea_backtest.patient(busy_then_ok) == "ok"
    assert calls["n"] == 2 and slept == [27]

    async def daily():
        raise AllProvidersBusy([], "daily limit", free_in=None)
    with pytest.raises(AllProvidersBusy):
        await idea_backtest.patient(daily)
