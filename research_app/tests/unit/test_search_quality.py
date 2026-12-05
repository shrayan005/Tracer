"""Search quality (30 Nov 2026): the screening budget (enough x shortlist, yield stop) and the recall eval's
per-stage loss table. Fakes only: no tokens, no network, no database."""

from datetime import datetime, timezone

import yaml

from app.common.progress import quiet
from app.config import Settings
from app.domain.schemas import Candidate, FoundBy, PaperRecord, PaperScreening, TrustAssessment
from app.evals import labels as labels_module
from app.evals import recall as r
from app.evals.cases import CasePaper, EvalCase, ScreenedCandidate
from app.services.research_service import ResearchService, screen_adaptive
from app.services.selection import ScoredPaper


class CountingScreener:
    """Relevance 8 for titles starting with 'good', 2 otherwise; `fail` = calls that return nothing."""

    def __init__(self, fail: set[int] = frozenset()):
        self.calls, self.fail = [], fail

    async def screen(self, brief, papers, protect=None):
        self.calls.append(len(papers))
        if len(self.calls) - 1 in self.fail:
            return {}
        return {i: PaperScreening(id=i, relevance=8 if p.title.startswith("good") else 2, reason="r",
                                  study_type="randomized_trial") for i, p in enumerate(papers)}


def titles(*blocks: tuple[int, int]) -> list[PaperRecord]:
    """(good, bad) blocks in order, e.g. (12, 8), (2, 8): 12 relevant then 8 not, then 2 relevant ..."""
    out = []
    for good, bad in blocks:
        out += [PaperRecord(source="x", title=f"good {len(out) + i}") for i in range(good)]
        out += [PaperRecord(source="x", title=f"bad {len(out) + i}") for i in range(bad)]
    return out


# ---------- the screening budget ----------

async def test_a_thin_later_round_stops_screening():
    screener = CountingScreener()
    papers = titles((10, 10), (6, 4), (2, 8), (9, 1))          # round 3 has 2 of 10 relevant: under 30%
    results, attempted = await screen_adaptive(screener, "b", papers, first=20, step=10, enough=36, min_yield=0.3)
    assert screener.calls == [20, 10, 10] and attempted == 40   # the last 10 were never sent to the LLM


async def test_the_first_round_never_triggers_the_yield_stop():
    screener = CountingScreener()
    papers = titles((0, 20), (8, 2))                            # a thin first round: still worth a second
    _, attempted = await screen_adaptive(screener, "b", papers, first=20, step=10, enough=36, min_yield=0.3)
    assert screener.calls == [20, 10] and attempted == 30


async def test_a_failed_batch_does_not_stop_screening():
    screener = CountingScreener(fail={1})                       # the 2nd call returns no verdicts at all
    papers = titles((10, 10), (5, 5), (5, 5))
    _, attempted = await screen_adaptive(screener, "b", papers, first=20, step=10, enough=36, min_yield=0.3)
    assert screener.calls == [20, 10, 10] and attempted == 40


async def test_the_pipeline_screens_until_its_enough_factor():
    async def unit_of_work():                                   # never used by _screen_adaptive
        raise AssertionError
    papers = titles((20, 0), (10, 0), (10, 0), (10, 0))         # everything relevant
    old = ResearchService(None, CountingScreener(), None, unit_of_work, screen_first=20, screen_step=10,
                          select_max=10)
    _, attempted = await old._screen_adaptive("b", papers, quiet)
    assert attempted == 20                                      # 1x the shortlist (10): the old stop
    new = ResearchService(None, CountingScreener(), None, unit_of_work, screen_first=20, screen_step=10,
                          select_max=10, screen_enough_factor=3, screen_min_yield=0.3)
    _, attempted = await new._screen_adaptive("b", papers, quiet)
    assert attempted == 30                                      # 3x the shortlist relevant after 30 papers


def test_the_measured_defaults():
    s = Settings(database_url="postgresql://x")
    assert (s.search_agent_rounds, s.prefilter_keep, s.screen_step) == (2, 60, 10)
    assert (s.screen_enough_factor, s.screen_min_yield) == (3, 0.3)


# ---------- the recall eval's per-stage loss table ----------

TRUST = TrustAssessment(level=3, label="moderate", reasons=["x"])


def cand(title, *queries, **kw):
    return Candidate(paper=PaperRecord(source="openalex", title=title, **kw),
                     found_by=[FoundBy(source="openalex", query=q) for q in queries or ("creatine older men",)])


def test_trace_gives_every_lost_gold_paper_its_stage_and_reason():
    names = ["Creatine in older men selected", "Creatine in older women shortlisted", "Creatine review not picked",
             "Creatine screened out", "Creatine never screened", "Creatine dropped by the prefilter"]
    candidates = [cand(n) for n in names]
    kept = candidates[:5]                                       # the prefilter keeps 5
    papers = [c.paper for c in kept]
    screenings = {i: PaperScreening(id=i, relevance=rel, reason=f"why {i}", study_type="randomized_trial")
                  for i, rel in enumerate([9, 8, 7, 3])}        # 4 screened; index 3 is not relevant
    shortlist = [ScoredPaper(i, papers[i], screenings[i], TRUST, 0.9 - i / 10, {}) for i in (0, 1)]
    gold = [{"title": n} for n in names] + [{"title": "Creatine supplementation never found in older adults"}]
    traces = r.trace_gold(gold, candidates, ["creatine older men"], kept, screened=4, screenings=screenings,
                          shortlist=shortlist, select_max=1, field="biomedical", per_query=15)
    lost = {t.gold["title"]: (t.lost_at, t.reason) for t in traces}
    assert lost[names[0]][0] is None
    assert lost[names[1]] == ("SELECTION", "shortlist place 2, the selection keeps 1 (before the full-text preference)")
    assert lost[names[2]][0] == "SHORTLIST" and "7/10" in lost[names[2]][1]
    assert lost[names[3]] == ("SCREENING", "3/10: why 3")
    assert lost[names[4]] == ("NOT SCREENED", "prefilter rank 5; screening stopped after 4 papers")
    assert lost[names[5]][0] == "PREFILTER" and "keeps 5" in lost[names[5]][1]
    search = lost["Creatine supplementation never found in older adults"]
    assert search[0] == "SEARCH" and 'closest query "creatine older men" has 2 of its 3 words' in search[1]
    assert r.stage_counts(traces) == {"found": 6, "prefiltered": 5, "screened": 4, "relevant": 3,
                                      "shortlisted": 2, "selected": 1}
    table = r.loss_table("creatine", "reviews", traces)
    assert table[0] == ("LOSS TABLE · creatine (7 gold, reviews): found 6 → prefiltered 5 → screened 4 → "
                        "relevant 3 → shortlisted 2 → selected 1")
    assert table[1] == ("LOSSES · creatine: SEARCH 1, PREFILTER 1, NOT SCREENED 1, SCREENING 1, SHORTLIST 1, "
                        "SELECTION 1")
    assert table[2].startswith("LOST AT SEARCH")               # earliest losses first


def triceps_case() -> EvalCase:
    return EvalCase(name="triceps", topic_id=1, topic="biomechanics of triceps", brief="b",
                    field_family="sport_biomechanics", frozen_at=datetime(2026, 11, 23, tzinfo=timezone.utc),
                    papers=[CasePaper(key=1, label="(A, 2020)", study_type="lab_experiment", base_trust=TRUST,
                                      paper=PaperRecord(source="db", title="Triceps heads"))],
                    candidates=[ScreenedCandidate(key=k, paper=PaperRecord(source="db", title=t, doi=d), relevance=5)
                                for k, t, d in [(7, "Triceps heads in extension", "10.1/a"),
                                                (8, "Triceps surae stiffness", None)]])


def test_a_case_without_a_recall_file_uses_your_relevant_screening_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(labels_module, "GOLD_DIR", tmp_path)
    path = tmp_path / "screening.yaml"
    path.write_text(yaml.safe_dump({"cases": [{"case": "triceps", "reviewed": True, "papers": [
        {"key": 7, "gold": "relevant"}, {"key": 8, "gold": "not relevant"}]}]}), encoding="utf-8")
    monkeypatch.setattr(r, "load_screening_gold", lambda: labels_module.load_screening_gold(path))
    gold, kind = r.gold_for(triceps_case())
    assert kind == "screening labels" and [g["title"] for g in gold] == ["Triceps heads in extension"]
    # the same labels score the live screening: one true positive, one false positive
    papers = [PaperRecord(source="openalex", title="Triceps Heads in Extension", doi="10.1/A"),
              PaperRecord(source="openalex", title="Triceps surae stiffness"),
              PaperRecord(source="openalex", title="An unlabelled paper")]
    verdicts = {i: PaperScreening(id=i, relevance=8, reason="r", study_type="other") for i in range(3)}
    assert r.labelled_screening(triceps_case(), papers, verdicts) == {"labelled": 2, "tp": 1, "fp": 1, "fn": 0}
