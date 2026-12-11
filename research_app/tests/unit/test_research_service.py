"""
The research pipeline with fakes: no network, no LLM, no database.
Checks that results are saved for the RIGHT paper ids and that failures become warnings.
"""

import asyncio
import time
from contextlib import asynccontextmanager

import pytest

from app.common.progress import quiet
from app.domain.schemas import (Candidate, DiscoveryResult, FoundBy, PaperRecord, PaperScreening,
                                PaperSummary, ResearchPlan, SummarizedPaper)
from app.services import research_service
from app.services.fulltext_context import PaperText
from app.services.reading_service import ReadOutcome, Reading
from app.services.research_service import ResearchService

PLAN = ResearchPlan(field="sports science", is_biomedical=True, is_cs_math_physics=False,
                    research_brief="How the triceps extends the elbow.", queries=["triceps elbow extension"])

# title -> relevance the fake screener gives it
RELEVANCE = {
    "Triceps elbow extension torque": 9,
    "Triceps elbow extension EMG in athletes": 8,
    "Triceps muscle architecture ultrasound": 7,
    "Elbow extension after nerve transfer": 6,
    "Triceps tendon anatomy and extension": 6,
    "Swimming shoulder injuries": 1,
}


def discovery_result() -> DiscoveryResult:
    candidates = [Candidate(paper=PaperRecord(source="x", title=t, abstract=f"{t}. " * 10, year=2020,
                                              citation_count=10),
                            found_by=[FoundBy(source="openalex", query="q")]) for t in RELEVANCE]
    return DiscoveryResult(topic_id=7, plan=PLAN, sources_used=["openalex"], raw_results=6, unique_papers=6,
                           per_source={"openalex": 6}, errors=["europepmc / 'q': timed out after 20s"],
                           candidates=candidates, paper_ids=[100 + i for i in range(len(candidates))])


class FakeDiscovery:
    async def discover(self, topic, user_id, say=None):
        assert user_id == 3
        return discovery_result()


class FakeScreener:
    async def screen(self, brief, papers, protect=None):
        return {i: PaperScreening(id=i, relevance=RELEVANCE[p.title], reason="r", study_type="lab_experiment")
                for i, p in enumerate(papers)}


class FakeSummarizer:
    """A PaperReader: reads every paper except the 'nerve transfer' one, which 'fails'; papers whose id is in
    `stored` are 'reused' (no call). Remembers the full texts it got (by paper id) and the refresh flag."""

    def __init__(self, stored=()):
        self.texts, self.refresh, self.stored = None, None, set(stored)

    async def read(self, papers, *, refresh=False):
        self.texts = {pid: text for pid, (_, text) in papers.items() if text is not None}
        self.refresh = refresh
        out = ReadOutcome(readings={})
        for pid, (p, _) in papers.items():
            if "nerve" in p.title:
                out.warnings.append("could not read: Elbow extension after nerve transfer")
                continue
            out.readings[pid] = Reading(SummarizedPaper(based_on="abstract", summary=PaperSummary(
                tldr=p.title, objective="o", methods="m", key_findings=["f"], why_relevant="")), None)
            if pid in self.stored and not refresh:
                out.reused.add(pid)
        return out


class FakeTopicRepository:
    saved: dict = {}

    def __init__(self, session):
        pass

    async def load_links(self, topic_id):
        self.saved["links_loaded"] = topic_id
        return 0

    async def save_screening(self, topic_id, paper_id, **kwargs):
        self.saved.setdefault("screening", {})[paper_id] = kwargs

    async def save_selection(self, topic_id, paper_id, **kwargs):
        self.saved.setdefault("selection", {})[paper_id] = kwargs

    async def save_run(self, topic_id, **kwargs):
        self.saved["run"] = (topic_id, kwargs)


@asynccontextmanager
async def fake_unit_of_work():
    yield None


@pytest.fixture
def saved(monkeypatch):
    FakeTopicRepository.saved = {}
    monkeypatch.setattr(research_service, "TopicRepository", FakeTopicRepository)
    return FakeTopicRepository.saved


async def run_pipeline(fulltext=None, select_max=10, shortlist=12) -> tuple[ResearchService, list[str]]:
    service = ResearchService(FakeDiscovery(), FakeScreener(), FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=select_max, select_min=3, fulltext_shortlist=shortlist,
                              fulltext=fulltext)
    loaded = []

    async def fake_load(topic_id, user_id=None):
        loaded.append((topic_id, user_id))
        return "report"

    service.load = fake_load
    messages = []

    async def collect(message):                 # progress is async (7.1: jobs save it to the database)
        messages.append(message)
    assert await service.research("triceps", 3, progress=collect) == "report"
    assert loaded == [(7, 3)]                # always rebuilt from the database, for the same user
    return service, messages


async def test_results_are_saved_for_the_right_paper_ids(saved):
    await run_pipeline()
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    screening = saved["screening"]
    assert set(screening) == set(ids.values())                    # every screened paper is saved
    assert screening[ids["Swimming shoulder injuries"]]["relevance"] == 1
    assert screening[ids["Triceps elbow extension torque"]]["relevance"] == 9

    selection = saved["selection"]
    assert ids["Swimming shoulder injuries"] not in selection    # relevance 1: not selected
    assert sorted(s["rank"] for s in selection.values()) == list(range(1, len(selection) + 1))
    assert selection[ids["Triceps elbow extension torque"]]["rank"] == 1


async def test_failures_become_warnings_not_crashes(saved):
    _, messages = await run_pipeline()
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    assert saved["selection"][ids["Elbow extension after nerve transfer"]]["summary"] is None

    topic_id, saved_run = saved["run"]
    assert topic_id == 7
    assert saved_run["plan"]["research_brief"] == PLAN.research_brief
    run = saved_run["run_stats"]
    assert "europepmc / 'q': timed out after 20s" in run["warnings"]
    assert "could not read: Elbow extension after nerve transfer" in run["warnings"]
    assert run["counts"] == {"found": 6, "prefiltered": 6, "screened": 6, "skipped": 0,
                             "shortlisted": len(saved["selection"]), "selected": len(saved["selection"]),
                             "full_text": 0, "readings_reused": 0}
    assert set(run["timings_s"]) == {"discovery", "ranking", "screening", "selection", "summaries", "index"}
    assert run["field_family"] == "sport_biomechanics"
    assert messages and messages[-1] == "saved"


async def test_run_stats_explain_the_shortlist(saved):
    await run_pipeline()
    stats = saved["run"][1]["run_stats"]["selection"]
    assert stats["min_relevance"] == 6 and "relevance" in stats["weights"]
    assert len(stats["shortlist"]) == len(saved["selection"])
    assert all(r["selected"] for r in stats["shortlist"])          # no full text step here: shortlist = selection
    assert all("why" in r for r in stats["passed_over"])


# ---------- adaptive screening (stop early) ----------

class CountingScreener:
    """Gives relevance 8 to papers whose title starts with 'good', 2 otherwise; records each call's size."""

    def __init__(self):
        self.calls = []

    async def screen(self, brief, papers, protect=None):
        self.calls.append(len(papers))
        return {i: PaperScreening(id=i, relevance=8 if p.title.startswith("good") else 2, reason="r",
                                  study_type="cohort") for i, p in enumerate(papers)}


def adaptive_service(screener) -> ResearchService:
    return ResearchService(None, screener, None, fake_unit_of_work, screen_first=20, screen_step=20,
                           select_max=10)


def titles(good: int, bad: int) -> list[PaperRecord]:
    return [PaperRecord(source="x", title=f"good {i}") for i in range(good)] + \
           [PaperRecord(source="x", title=f"bad {i}") for i in range(bad)]


async def test_stops_after_first_round_when_enough_are_relevant():
    screener = CountingScreener()
    papers = titles(good=12, bad=28)                      # 40 papers, the first 20 contain 12 relevant ones
    results, attempted = await adaptive_service(screener)._screen_adaptive("b", papers, quiet)
    assert screener.calls == [20]                         # the other 20 were never sent to the LLM
    assert attempted == 20 and len(results) == 20


async def test_screens_more_when_first_round_is_not_enough():
    screener = CountingScreener()
    papers = titles(good=0, bad=15) + titles(good=11, bad=14)   # relevant papers sit in the second half
    results, attempted = await adaptive_service(screener)._screen_adaptive("b", papers, quiet)
    assert screener.calls == [20, 20]
    assert attempted == 40
    assert {papers[i].title for i, s in results.items() if s.relevance >= 6} == {f"good {i}" for i in range(11)}


async def test_indexes_map_back_to_the_full_list():
    screener = CountingScreener()
    papers = titles(good=0, bad=20) + titles(good=3, bad=0)     # never enough: screens everything
    results, attempted = await adaptive_service(screener)._screen_adaptive("b", papers, quiet)
    assert screener.calls == [20, 3] and attempted == 23
    assert results[21].relevance == 8 and results[5].relevance == 2      # index 21 = 'good 1', not batch index 1


# ---------- full text (step 4.5) ----------

class FakeFullText:
    """Has a full text for two of the papers (by database id)."""

    def __init__(self, paper_ids):
        self.paper_ids, self.asked = paper_ids, None

    async def texts_for(self, papers):
        self.asked = set(papers)
        return {pid: PaperText(context=f"## Methods\npaper {pid}", source=f"paper {pid}")
                for pid in papers if pid in self.paper_ids}


async def test_full_texts_reach_the_summarizer_for_the_right_papers(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    with_text = {ids["Triceps elbow extension torque"], ids["Triceps muscle architecture ultrasound"]}
    fulltext = FakeFullText(with_text)
    service, messages = await run_pipeline(fulltext)

    assert fulltext.asked == set(saved["selection"])                 # 5 relevant papers: all shortlisted + kept
    received = service.reader.texts                                  # keyed by paper id, holding the right text
    assert {pid: t.source for pid, t in received.items()} == {pid: f"paper {pid}" for pid in with_text}
    counts = saved["run"][1]["run_stats"]["counts"]
    assert counts["full_text"] == 2 and counts["shortlisted"] == 5 and counts["selected"] == 5
    assert "full text" in saved["run"][1]["run_stats"]["timings_s"]
    assert "full text for 2 of 5 selected papers" in messages


async def test_final_pick_prefers_papers_with_a_readable_full_text(saved):
    """Keep 2 of the 5 relevant papers: the two with full text win over better abstract-only ones."""
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    with_text = {ids["Elbow extension after nerve transfer"], ids["Triceps tendon anatomy and extension"]}
    fulltext = FakeFullText(with_text)
    await run_pipeline(fulltext, select_max=2)

    assert len(fulltext.asked) == 5                                   # full text tried for the whole shortlist
    assert set(saved["selection"]) == with_text                       # relevance 6 + full text beat 9, 8, 7
    run = saved["run"][1]["run_stats"]
    assert run["counts"]["full_text"] == 2 and run["counts"]["selected"] == 2
    assert not any("abstract only" in w for w in run["warnings"])


async def test_abstract_only_papers_fill_gaps_with_a_warning(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    await run_pipeline(FakeFullText({ids["Triceps tendon anatomy and extension"]}), select_max=3)

    selection = saved["selection"]
    assert ids["Triceps tendon anatomy and extension"] in selection   # the one with full text is kept
    assert ids["Triceps elbow extension torque"] in selection         # best abstract-only ones fill the rest
    run = saved["run"][1]["run_stats"]
    assert "only 1 of 3 selected papers have a readable free full text; 2 are abstract only" in run["warnings"]


class CountingFullText(FakeFullText):
    """Remembers every lookup round (the pool's papers below the shortlist are a second round, if any)."""

    def __init__(self, paper_ids):
        super().__init__(paper_ids)
        self.rounds = []

    async def texts_for(self, papers):
        self.rounds.append(set(papers))
        return await super().texts_for(papers)


async def pool_pipeline(fulltext, margin) -> ResearchService:
    """Keep 2 papers, the best place is never given away. Pool (scores): shortlist = torque 0.70, architecture
    0.533, nerve transfer 0.517; below it: tendon 0.50, EMG 0.633 (a near-duplicate of torque: it waited)."""
    service = ResearchService(FakeDiscovery(), FakeScreener(), FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=2, select_min=1, fulltext_shortlist=3, fulltext=fulltext,
                              fulltext_pool_extra=2, fulltext_swap_margin=margin, fulltext_keep_top_share=0.5)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    assert service.sizes().pool == 5 and service.sizes().shortlist == 3
    await service.research("triceps", 3)
    return service


async def test_pool_papers_too_far_below_are_not_looked_up(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    tendon, emg = ids["Triceps tendon anatomy and extension"], ids["Triceps elbow extension EMG in athletes"]
    fulltext = CountingFullText({tendon})
    await pool_pipeline(fulltext, margin=0.02)                       # tendon is 0.033 below architecture
    assert len(fulltext.rounds[0]) == 3 and fulltext.rounds[1:] == [{emg}]   # only EMG could still take a place
    assert set(saved["selection"]) == {ids["Triceps elbow extension torque"],
                                       ids["Triceps muscle architecture ultrasound"]}   # the best 2: no swap
    run = saved["run"][1]["run_stats"]
    assert run["full_text"]["looked_up_places"] == [1, 2, 3, 5] and run["full_text"]["swaps"] == []
    assert run["counts"]["shortlisted"] == 5 and len(run["selection"]["shortlist"]) == 5
    assert "only 0 of 2 selected papers have a readable free full text; 2 are abstract only" in run["warnings"]


async def test_a_pool_paper_with_full_text_takes_a_place_within_the_margin(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    torque, tendon = ids["Triceps elbow extension torque"], ids["Triceps tendon anatomy and extension"]
    fulltext = CountingFullText({tendon})
    service = await pool_pipeline(fulltext, margin=0.04)
    assert len(fulltext.rounds) == 2 and fulltext.rounds[1] == {tendon, ids["Triceps elbow extension EMG in athletes"]}
    selection = saved["selection"]
    assert set(selection) == {torque, tendon}
    assert selection[torque]["rank"] == 1 and selection[tendon]["rank"] == 2         # rank still means "best"
    assert set(service.reader.texts) == {tendon}
    run = saved["run"][1]["run_stats"]
    swap, = run["full_text"]["swaps"]
    assert swap["dropped"] == "Triceps muscle architecture ultrasound" and 0 < swap["gap"] <= 0.04
    assert run["full_text"]["looked_up_places"] == [1, 2, 3, 4, 5] and run["counts"]["full_text"] == 1
    assert "only 1 of 2 selected papers have a readable free full text; 1 are abstract only" in run["warnings"]


# ---------- milestone 5 synthesis inside the pipeline (step 5.5) ----------

class FakeSynthesis:
    def __init__(self):
        self.calls = []

    async def run(self, topic_id, brief, field, papers, *, refresh=False, progress=None):
        self.calls.append((topic_id, field, papers))
        return []


async def test_synthesis_runs_once_with_the_selected_papers_and_their_texts(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    synthesis = FakeSynthesis()
    service = ResearchService(FakeDiscovery(), FakeScreener(), FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=10, select_min=3,
                              fulltext=FakeFullText({ids["Triceps elbow extension torque"]}), synthesis=synthesis)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    await service.research("triceps", 3)

    (topic_id, field, papers), = synthesis.calls
    assert topic_id == 7 and field == "sport_biomechanics"
    assert {p.paper_id for p in papers} == set(saved["selection"])          # exactly the selected papers
    with_text = [p.paper_id for p in papers if p.text is not None]
    assert with_text == [ids["Triceps elbow extension torque"]]             # texts are passed along
    assert all(p.base_trust.level >= 0 for p in papers)
    assert "analysis" in saved["run"][1]["run_stats"]["timings_s"]


# ---------- how many papers a run keeps (the user's choice: 5 / 10 / 15 / 20) ----------

def test_sizes_default_is_unchanged_and_other_counts_scale_the_margins():
    service = ResearchService(None, None, None, fake_unit_of_work, prefilter_keep=40, select_max=10,
                              select_min=5, fulltext_shortlist=12, fulltext=object())
    assert service.sizes(None) == service.sizes(10)
    ten = service.sizes(10)
    assert (ten.select_max, ten.shortlist, ten.prefilter_keep, ten.select_min) == (10, 12, 40, 5)
    twenty = service.sizes(20)
    assert (twenty.select_max, twenty.shortlist, twenty.prefilter_keep) == (20, 22, 60)   # 2 spare, 3 per paper
    five = service.sizes(5)
    assert (five.select_max, five.shortlist, five.prefilter_keep, five.select_min) == (5, 7, 40, 5)


async def test_resummarize_saves_new_summaries_and_keeps_the_old_one_of_a_failed_paper(saved, monkeypatch):
    async def save_summary(self, topic_id, paper_id, summary):
        self.saved.setdefault("summary", {})[paper_id] = summary
    monkeypatch.setattr(FakeTopicRepository, "save_summary", save_summary, raising=False)

    class Paper:
        def __init__(self, pid, title):
            self.paper_id, self.paper = pid, PaperRecord(source="x", title=title, abstract=f"{title}. " * 10)
            self.relevance_reason, self.summary = "torque matters", None

    class Report:
        plan = PLAN
        papers = [Paper(1, "Triceps elbow extension torque"), Paper(2, "Elbow extension after nerve transfer")]

    class FakeFullText:
        async def texts_for(self, papers):
            return {1: PaperText(context="## Results\nForce rose.", source="Force rose.")}

    summarizer = FakeSummarizer(stored={1, 2})
    service = ResearchService(FakeDiscovery(), FakeScreener(), summarizer, fake_unit_of_work, fulltext=FakeFullText())

    async def fake_load(topic_id, user_id=None):
        return Report()
    service.load = fake_load
    report, warnings = await service.resummarize(7, 3)
    assert summarizer.refresh is True                       # read again even though a current reading is stored
    assert set(saved["summary"]) == {1}                     # the failed paper (2) is not overwritten
    assert saved["summary"][1]["summary"]["tldr"] == "Triceps elbow extension torque"
    assert saved["summary"][1]["summary"]["why_relevant"] == "torque matters"    # this topic's screening reason
    assert set(summarizer.texts) == {1}                      # full text reached the reader for paper 1
    assert warnings == ["could not read: Elbow extension after nerve transfer"]
    assert "selection" not in saved and "screening" not in saved     # rank, score, screening untouched


# ---------- one reading per paper, reused across topics (30 Nov 2026) ----------

async def test_summaries_come_from_the_reading_with_this_topics_screening_reason(saved):
    await run_pipeline()
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    summary = saved["selection"][ids["Triceps elbow extension torque"]]["summary"]
    assert summary["summary"]["tldr"] == "Triceps elbow extension torque"
    assert summary["summary"]["why_relevant"] == "r"            # the screening reason, not an LLM sentence


async def test_reused_readings_are_counted_and_said(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    reader = FakeSummarizer(stored={ids["Triceps elbow extension torque"], ids["Triceps muscle architecture ultrasound"]})
    service = ResearchService(FakeDiscovery(), FakeScreener(), reader, fake_unit_of_work, prefilter_keep=40,
                              select_max=10, select_min=3)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    messages = []

    async def collect(message):
        messages.append(message)
    await service.research("triceps", 3, progress=collect)
    assert reader.refresh is False
    assert saved["run"][1]["run_stats"]["counts"]["readings_reused"] == 2
    assert any("2 of 5 papers were already read for an earlier topic" in m for m in messages)


async def test_missing_abstracts_are_filled_after_the_prefilter_and_before_screening(saved):
    """The filler gets the kept papers with their database ids, and screening sees what it filled in."""
    from app.services.abstract_service import AbstractFill

    class FakeFiller:
        def __init__(self):
            self.calls = []

        async def fill(self, papers, paper_ids=None):
            self.calls.append(sorted(paper_ids))
            papers[0].abstract = "FILLED FROM PUBMED"
            return AbstractFill(missing=2, fetched=1)

    seen = []

    class SeeingScreener(FakeScreener):
        async def screen(self, brief, papers, protect=None):
            seen.extend(p.abstract for p in papers)
            return await super().screen(brief, papers)

    filler = FakeFiller()
    service = ResearchService(FakeDiscovery(), SeeingScreener(), FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=10, select_min=3, abstracts=filler)
    service.load = lambda topic_id, user_id=None: _report()
    await service.research("triceps", 3)
    assert filler.calls == [list(range(100, 106))]
    assert "FILLED FROM PUBMED" in seen
    counts = saved["run"][1]["run_stats"]["counts"]
    assert (counts["no_abstract"], counts["abstracts_pubmed"]) == (2, 1)


async def _report():
    return "report"


async def test_screening_order_follows_the_semantic_ranking(saved):
    """With an embedding screener, the kept papers are screened in the combined (words + brief similarity)
    order, and run_stats say so; the similarity lifts the on-topic paper with fewest query words to the top."""
    from app.services.prefilter import SemanticRank
    order = []
    sims = {t: 0.5 for t in RELEVANCE} | {"Triceps muscle architecture ultrasound": 0.95}

    class EmbeddingScreener(FakeScreener):
        embedder = object()

        async def similarities(self, brief, papers):
            assert brief == PLAN.research_brief
            return [sims[p.title] for p in papers]

        async def screen(self, brief, papers, protect=None):
            order.extend(p.title for p in papers)
            return await super().screen(brief, papers)

    service = ResearchService(FakeDiscovery(), EmbeddingScreener(), FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=10, select_min=3,
                              semantic_rank=SemanticRank(weight=3.0, pool=None, timeout_s=None))
    service.load = lambda topic_id, user_id=None: _report()
    await service.research("triceps", 3)
    assert order[0] == "Triceps muscle architecture ultrasound"
    assert saved["run"][1]["run_stats"]["ranking"] == {"by": "words + brief similarity", "embedded": 6}


async def test_without_semantic_options_the_word_prefilter_orders_screening(saved):
    await run_pipeline()
    assert saved["run"][1]["run_stats"]["ranking"] == {"by": "words", "embedded": 0}


# ---------- similarities for the selection's tie-break (1 Dec 2026) ----------

async def test_screened_similarities_are_optional_and_never_fail():
    from app.domain.errors import ProviderError
    from app.domain.schemas import PaperRecord, PaperScreening
    from app.services.research_service import screened_similarities
    papers = [PaperRecord(source="x", title=f"p{i}") for i in range(3)]
    screenings = {0: PaperScreening(id=0, relevance=8, reason="r", study_type="cohort"),
                  2: PaperScreening(id=2, relevance=6, reason="r", study_type="cohort")}

    class Embeds:
        embedder = object()
        async def similarities(self, brief, ps):
            return [0.5 + int(p.title[1]) / 10 for p in ps]

    class Fails(Embeds):
        async def similarities(self, brief, ps):
            raise ProviderError("gemini", "quota", status=429)

    assert await screened_similarities(Embeds(), "b", papers, screenings) == {0: 0.5, 2: 0.7}
    assert await screened_similarities(Fails(), "b", papers, screenings) is None
    assert await screened_similarities(object(), "b", papers, screenings) is None     # no embedder


# ---------- preparing for questions WHILE the papers are read (3 Dec 2026) ----------

class SlowReader(FakeSummarizer):
    """Reading takes a moment (an LLM call); notes when it starts and ends."""
    def __init__(self, events, broken=False):
        super().__init__()
        self.events, self.broken = events, broken

    async def read(self, papers, *, refresh=False):
        self.events.append("read start")
        await asyncio.sleep(0.05)
        if self.broken:
            raise RuntimeError("reading crashed")
        self.events.append("read end")
        return await super().read(papers, refresh=refresh)


class FakeIndexer:
    def __init__(self, events, delay=0.01, fail=False):
        self.events, self.delay, self.fail, self.ids = events, delay, fail, None

    async def index(self, paper_ids, *, refresh=False, progress=None):
        self.events.append("index start")
        self.ids = list(paper_ids)
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.events.append("index stopped")
            raise
        if self.fail:
            raise RuntimeError("embedding model crashed")
        self.events.append("index end")


def early_service(reader, indexer, grace=120.0) -> ResearchService:
    service = ResearchService(FakeDiscovery(), FakeScreener(), reader, fake_unit_of_work, prefilter_keep=40,
                              select_max=10, select_min=3, indexer=indexer, index_early_grace_s=grace)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    return service


async def test_papers_are_prepared_for_questions_while_they_are_read(saved):
    events = []
    indexer = FakeIndexer(events)
    await early_service(SlowReader(events), indexer).research("triceps", 3, index=False)
    assert events.index("index start") < events.index("read end")          # at the same time, not after
    assert "index end" in events
    assert set(indexer.ids) == set(saved["selection"])                      # exactly the final papers


async def test_a_slow_preparing_never_holds_up_the_run_after_its_grace(saved):
    events = []
    started = time.monotonic()
    service = early_service(SlowReader(events), FakeIndexer(events, delay=10), grace=0.05)
    assert await service.research("triceps", 3, index=False) == "report"
    assert time.monotonic() - started < 5                                   # stopped, not waited 10 s
    assert "index stopped" in events and saved["selection"]                 # results saved anyway


async def test_a_failed_preparing_never_fails_the_run(saved):
    service = early_service(SlowReader([]), FakeIndexer([], fail=True))
    assert await service.research("triceps", 3, index=False) == "report"


async def test_a_failed_run_stops_the_preparing(saved):
    events = []
    service = early_service(SlowReader(events, broken=True), FakeIndexer(events, delay=10))
    with pytest.raises(RuntimeError, match="reading crashed"):
        await service.research("triceps", 3, index=False)
    await asyncio.sleep(0.01)                                               # let the cancel land
    assert "index stopped" in events


# ---------- title-only picks (9 Dec 2026) ----------

class TitleOnlyDiscovery:
    """The best paper ('torque') has no abstract, as World Development 2018 in Docker topic 8."""

    async def discover(self, topic, user_id, say=None):
        result = discovery_result()
        for c in result.candidates:
            if c.paper.title == "Triceps elbow extension torque":
                c.paper.abstract = None
        return result


async def title_only_run(select_max, fulltext=None, reader=None, **kwargs):
    service = ResearchService(TitleOnlyDiscovery(), FakeScreener(), reader or FakeSummarizer(), fake_unit_of_work,
                              prefilter_keep=40, select_max=select_max, select_min=1, fulltext_shortlist=select_max,
                              fulltext=fulltext, **kwargs)
    service.load = lambda topic_id, user_id=None: _report()
    messages = []

    async def collect(message):
        messages.append(message)
    await service.research("triceps", 3, progress=collect)
    return service, messages


async def test_a_title_only_pick_is_replaced_by_the_next_readable_paper(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    torque, emg = ids["Triceps elbow extension torque"], ids["Triceps elbow extension EMG in athletes"]
    _, messages = await title_only_run(select_max=4)                  # 5 relevant: one readable one to spare
    selection = saved["selection"]
    assert torque not in selection and emg in selection and len(selection) == 4
    assert selection[emg]["rank"] == 4                                # from below the picks: last place
    assert "1 title-only paper (no abstract, no free full text) replaced by the next readable one" in messages
    run = saved["run"][1]["run_stats"]
    assert run["title_only"] == {"replaced": [{"dropped": "Triceps elbow extension torque",
                                               "taken": "Triceps elbow extension EMG in athletes"}], "kept": []}
    assert run["counts"]["title_only_replaced"] == 1
    assert not any("neither an abstract" in w for w in run["warnings"])


async def test_a_title_only_pick_is_kept_with_a_warning_when_no_readable_paper_is_left(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    _, messages = await title_only_run(select_max=5)                  # every relevant paper is already picked
    assert ids["Triceps elbow extension torque"] in saved["selection"] and len(saved["selection"]) == 5
    run = saved["run"][1]["run_stats"]
    assert ('1 selected paper has neither an abstract nor a free full text, and no readable paper was left to take '
            'its place; listed by title only: "Triceps elbow extension torque"') in run["warnings"]
    assert run["title_only"] == {"replaced": [], "kept": ["Triceps elbow extension torque"]}
    assert not any("title-only" in m for m in messages)


async def test_a_title_only_paper_with_a_full_text_keeps_its_place(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    torque = ids["Triceps elbow extension torque"]
    await title_only_run(select_max=4, fulltext=FakeFullText({torque}))
    assert torque in saved["selection"] and saved["selection"][torque]["rank"] == 1
    assert "title_only" not in saved["run"][1]["run_stats"]


async def test_the_replacement_gets_its_own_full_text_lookup(saved):
    ids = {title: 100 + i for i, title in enumerate(RELEVANCE)}
    emg = ids["Triceps elbow extension EMG in athletes"]
    fulltext = FakeFullText({emg})
    service, messages = await title_only_run(select_max=4, fulltext=fulltext)
    assert emg in saved["selection"] and fulltext.asked == {emg}       # it was below the pool: looked up now
    assert set(service.reader.texts) == {emg}                          # ...and read from its full text
    assert saved["run"][1]["run_stats"]["counts"]["full_text"] == 1
    assert "full text for 1 of 4 selected papers" in messages
