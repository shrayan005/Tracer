"""Review-based recall cases (30 Nov 2026): case loading, the holdout split, leakage exclusion.
Fakes only: no tokens, no network, no database."""

from datetime import datetime, timezone

import pytest
import yaml

from app.domain.schemas import Candidate, FoundBy, PaperRecord, PaperScreening, ResearchPlan, TrustAssessment
from app.evals import cases as cases_module
from app.evals import labels as labels_module
from app.evals import recall as r
from app.evals.cases import (CasePaper, EvalCase, ReviewCaseSpec, build_review_case, choose_cases, holdout_banner,
                             leakage_for, load_case, load_review_specs, split_cases, why_not_primary)
from app.evals.runner import Services
from app.services.discovery_service import SearchOutcome

TRUST = TrustAssessment(level=5, label="high", reasons=["meta-analysis"])
URL = "https://openalex.org/"


def work(wid, title, year=2015, type_="article", doi=None):
    return {"id": URL + wid, "display_name": title, "publication_year": year, "type": type_,
            "doi": f"https://doi.org/{doi}" if doi else None}


REVIEW = {**work("W9", "Caffeine and cycling: a meta-analysis", 2024, "review", "10.1/rev"),
          "referenced_works": [URL + w for w in ("W1", "W2", "W3", "W4", "W5", "W6")]}
REFERENCES = [work("W1", "Caffeine improves 20-km time trial", doi="10.1/a"),
              work("W2", "Caffeine ergogenic effects: a systematic review", type_="review"),
              work("W3", "Caffeine and cycling: an editorial view", type_="editorial"),
              work("W4", "Measuring inconsistency in meta-analyses", 2003),
              work("W5", "Adenosine receptors in mice"),
              work("W6", "Caffeine trial published later", 2025)]
CITING = [work("W20", "A later review citing the meta-analysis", 2025, "review"),
          work("W1", "Caffeine improves 20-km time trial", doi="10.1/a")]     # a gold paper: never excluded


class FakeOpenAlex:
    def __init__(self):
        self.calls = []

    async def __call__(self, url, params):
        self.calls.append((url, params))
        if url.endswith("/W9"):
            return REVIEW
        if params["filter"].startswith("openalex_id:"):
            return {"results": REFERENCES}
        return {"results": CITING if params["cursor"] == "*" else [], "meta": {"next_cursor": "next"}}


SPEC = ReviewCaseSpec(name="caffeine", review="W9", query="does caffeine help cycling time trials",
                      field="sports nutrition", field_family="sport_biomechanics", holdout=True,
                      drops={"W5": "background (animal)"})


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(cases_module, "CASES_DIR", tmp_path / "cases")
    monkeypatch.setattr(labels_module, "GOLD_DIR", tmp_path / "gold")
    return tmp_path


def topic_case(name="creatine", holdout=False, papers=None) -> EvalCase:
    papers = papers if papers is not None else [
        CasePaper(key=1, label="(A, 2017)", study_type="meta_analysis", base_trust=TRUST,
                  paper=PaperRecord(source="db", title="Creatine meta-analysis", openalex_id="W100")),
        CasePaper(key=2, label="(B, 2003)", study_type="randomized_trial", base_trust=TRUST,
                  paper=PaperRecord(source="db", title="Creatine trial", openalex_id="W101"))]
    return EvalCase(name=name, topic_id=1, topic="creatine older adults", brief="b", field_family="biomedical",
                    frozen_at=datetime(2026, 11, 23, tzinfo=timezone.utc), papers=papers, holdout=holdout)


# ---------- case loading ----------

def test_old_case_files_load_with_the_new_fields_defaulted():
    data = topic_case().model_dump(mode="json")
    for key in ("holdout", "field", "source_reviews", "leakage", "gold_drops", "openalex"):
        data.pop(key)
    case = EvalCase.model_validate(data)
    assert case.holdout is False and case.recall_only is False and case.leakage == []


def test_primary_study_rules():
    assert why_not_primary(work("W1", "Caffeine trial"), 2024, {}) is None
    assert why_not_primary(work("W1", "Caffeine trial", 2025), 2024, {}) == "published after the review"
    assert why_not_primary(work("W1", "x", type_="letter"), 2024, {}) == "type: letter"
    assert "review" in why_not_primary(work("W1", "A Meta Analysis Study of caffeine"), 2024, {})
    assert "methods" in why_not_primary(work("W1", "Reliability of the PEDro scale"), 2024, {})
    assert why_not_primary(work("W1", "Caffeine trial"), 2024, {"W1": "background"}) == "background"


async def test_build_review_case_gold_leakage_and_cache(dirs):
    fake = FakeOpenAlex()
    case, gold = await build_review_case(SPEC, get=fake)
    assert [g["openalex_id"] for g in gold if g["include"]] == ["W1"]
    reasons = {g["openalex_id"]: g.get("why") for g in gold}
    assert reasons["W5"] == "background (animal)" and reasons["W6"] == "published after the review"
    assert reasons["W2"] == "type: review" and reasons["W3"] == "type: editorial"
    # leakage: the review + works citing it, but never a gold paper
    assert [x["openalex_id"] for x in case.leakage] == ["W9", "W20"]
    assert case.leakage[0]["doi"] == "10.1/rev"

    loaded = load_case("caffeine")
    assert loaded.recall_only and loaded.holdout and loaded.source_reviews == ["W9"]
    assert loaded.openalex["review"]["id"].endswith("W9")              # raw responses cached in the case
    data = yaml.safe_load((dirs / "gold" / "recall_caffeine.yaml").read_text(encoding="utf-8"))
    assert data["reviewed"] is True and data["holdout"] is True and "HOLDOUT" in data["how_to"]
    assert labels_module.load_recall_gold("caffeine") == [g for g in gold if g["include"]]

    calls = len(fake.calls)                                             # rebuilding uses the cache: no network
    await build_review_case(SPEC.model_copy(update={"drops": {}}), get=fake)
    assert len(fake.calls) == calls
    assert {g["openalex_id"] for g in labels_module.load_recall_gold("caffeine")} == {"W1", "W5"}


def test_the_real_specs_have_enough_cases_and_three_holdouts():
    specs = load_review_specs()
    assert len(specs) >= 6 and len({s.name for s in specs}) == len(specs)
    assert sum(s.holdout for s in specs) == 3
    assert len({s.field for s in specs}) >= 4                           # mixed fields


# ---------- the holdout split ----------

def test_split_and_choose_cases():
    dev, held = topic_case("creatine"), topic_case("vitd", holdout=True)
    review = EvalCase(name="bfr", topic_id=0, topic="q", brief="q", field_family="general",
                      frozen_at=datetime(2026, 11, 30, tzinfo=timezone.utc), papers=[], source_reviews=["W9"])
    assert split_cases([dev, held]) == [dev]
    assert split_cases([dev, held], "holdout") == [held]
    assert split_cases([dev, held], "all") == [dev, held]
    with pytest.raises(ValueError):
        split_cases([dev], "test")

    chosen, notes = choose_cases([dev, held, review], "dev", suite="search-recall")
    assert chosen == [dev, review] and "vitd" in notes[0]
    with pytest.raises(ValueError, match="--split holdout"):              # naming a held-out case is not enough
        choose_cases([held], "dev", named=True)
    assert choose_cases([held], "holdout", named=True)[0] == [held]
    chosen, notes = choose_cases([dev, review], "dev", suite="smoke")       # recall-only cases need search-recall
    assert chosen == [dev] and "bfr" in notes[-1]

    assert holdout_banner([dev]) is None
    assert "do not tune" in holdout_banner([dev, held]) and "vitd" in holdout_banner([dev, held])


# ---------- leakage exclusion in the search-recall suite ----------

def test_topic_cases_keep_their_own_reviews_out():
    assert [x["openalex_id"] for x in leakage_for(topic_case())] == ["W100"]


class FakeScreener:
    async def screen(self, brief, papers, protect=None):
        return {i: PaperScreening(id=i, relevance=8, reason="r", study_type="randomized_trial")
                for i, p in enumerate(papers)}


class FakeDiscovery:
    """Finds the gold study AND the leaked papers (the review, a paper citing it), like citation chasing would."""
    def __init__(self):
        self.excluded = None

    async def search_only(self, topic, plan=None, exclude_seeds=None):
        self.excluded = exclude_seeds
        plan = plan or ResearchPlan(field="x", is_biomedical=True, is_cs_math_physics=False, research_brief="b",
                                    queries=["caffeine cycling"])
        found = [PaperRecord(source="openalex", title="Caffeine improves 20-km time trial", openalex_id="W1"),
                 PaperRecord(source="openalex", title="Caffeine and cycling: a meta-analysis", doi="10.1/REV"),
                 PaperRecord(source="openalex", title="A later review citing the meta-analysis", openalex_id="W20")]
        candidates = [Candidate(paper=p, found_by=[FoundBy(source="openalex", query="q")]) for p in found]
        return SearchOutcome(plan, ["openalex"], found, candidates, [])


async def test_search_recall_removes_leaks_marks_holdout_and_pins_the_plan(dirs, monkeypatch):
    await build_review_case(SPEC, get=FakeOpenAlex())
    case = load_case("caffeine")
    monkeypatch.setattr(r, "prefilter", lambda cands, queries, keep: list(cands)[:keep])
    discovery = FakeDiscovery()
    metrics, details = await r.search_recall([case], Services(analysis=None, screener=FakeScreener(),
                                                              discovery=discovery))
    assert {p.openalex_id or p.doi for p in discovery.excluded} == {"W9", "W20"}   # chasing told to skip them
    assert metrics["caffeine_candidates"] == 1                           # only the gold study is left
    assert metrics["recall_found"] == 1.0
    header = next(d for d in details if d.startswith("CASE caffeine"))
    assert "HOLDOUT" in header and "2 of them were found and removed" in header
    assert any("lower bound" in d for d in details)
    assert load_case("caffeine").plan.queries == ["caffeine cycling"]   # pinned: the next run reuses it


async def test_search_recall_reports_dev_and_holdout_apart(dirs, monkeypatch):
    await build_review_case(SPEC, get=FakeOpenAlex())
    await build_review_case(SPEC.model_copy(update={"name": "caffeine_dev", "holdout": False}), get=FakeOpenAlex())
    monkeypatch.setattr(r, "prefilter", lambda cands, queries, keep: list(cands)[:keep])
    metrics, _ = await r.search_recall([load_case("caffeine"), load_case("caffeine_dev")],
                                       Services(analysis=None, screener=FakeScreener(), discovery=FakeDiscovery()))
    assert metrics["dev_recall_found"] == 1.0 and metrics["holdout_recall_found"] == 1.0


def test_drop_leaks_matches_by_id_doi_or_title():
    leaks = [PaperRecord(source="eval", title="The Review", openalex_id="W9", doi="10.1/x")]
    papers = [PaperRecord(source="s", title="a", openalex_id="W9"), PaperRecord(source="s", title="b", doi="10.1/X"),
              PaperRecord(source="s", title="the review"), PaperRecord(source="s", title="gold", openalex_id="W1")]
    outcome = SearchOutcome(None, [], list(papers), [Candidate(paper=p, found_by=[]) for p in papers], [])
    assert r.drop_leaks(outcome, leaks) == 3
    assert [c.paper.title for c in outcome.candidates] == ["gold"] and len(outcome.records) == 1
