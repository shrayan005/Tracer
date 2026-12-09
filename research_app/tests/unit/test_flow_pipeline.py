"""
The flow pipeline (FLOW_PIPELINE, 8 Dec 2026) with slow fakes: no network, no LLM, no database.
Same saved results as the staged run, but papers are read while others still download; one paper's failure
never ends the others; the download / extract / reading limits hold.
"""

import asyncio
import copy
import time

from app.domain.schemas import PaperSummary, SummarizedPaper
from app.services.fulltext_context import PaperText
from app.services.reading_service import ReadOutcome, Reading
from app.services.research_service import ResearchService
from tests.unit.test_research_service import (RELEVANCE, FakeDiscovery, FakeScreener, fake_unit_of_work,
                                              saved)  # noqa: F401 (saved: the fixture)

IDS = {title: 100 + i for i, title in enumerate(RELEVANCE)}
RELEVANT = [IDS[t] for t, r in RELEVANCE.items() if r >= 6]          # 100-104: the five relevant papers


class Gauge:
    """How many are running now, and the most at once."""
    def __init__(self):
        self.now = self.most = 0

    async def hold(self, seconds: float) -> None:
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            await asyncio.sleep(seconds)
        finally:
            self.now -= 1


class SlowFullText:
    """A FullTextService: each paper's download takes its own time, extraction a bit more (one at a time in
    texts_for, as the real one). `broken`: that paper's download crashes."""

    def __init__(self, with_text, fetch_s=None, extract_s=0.01, broken=(), fetch_parallel=3):
        self.with_text, self.fetch_s, self.extract_s, self.broken = set(with_text), fetch_s or {}, extract_s, broken
        self.fetch_parallel = fetch_parallel
        self.fetches, self.extracts = Gauge(), Gauge()
        self.asked: list[int] = []

    async def fetch_one(self, pid, paper):
        self.asked.append(pid)
        if pid in self.broken:
            raise RuntimeError("download crashed")
        await self.fetches.hold(self.fetch_s.get(pid, 0.01))
        return pid

    async def text_from(self, pid, fetched):
        await self.extracts.hold(self.extract_s)
        return PaperText(context=f"## Methods\npaper {pid}", source=f"paper {pid}") if pid in self.with_text else None

    async def texts_for(self, papers):                   # the staged path: all downloads, then extract one by one
        slots = asyncio.Semaphore(self.fetch_parallel)

        async def one(pid, paper):
            async with slots:
                return pid, await self.fetch_one(pid, paper)
        fetched = dict(await asyncio.gather(*(one(pid, p) for pid, p in papers.items())))
        texts = {}
        for pid, f in fetched.items():
            text = await self.text_from(pid, f)
            if text is not None:
                texts[pid] = text
        return texts


class SlowReader:
    """A PaperReader whose calls take `read_s` per paper, `parallel` at a time per call (as ReadingService).
    The 'nerve transfer' paper fails as a warning; a paper in `broken` crashes the whole call."""

    def __init__(self, read_s=0.01, parallel=2, broken=()):
        self.read_s, self.parallel, self.broken = read_s, parallel, set(broken)
        self.reads = Gauge()
        self.calls: list[set[int]] = []
        self.texts: dict[int, str | None] = {}

    async def read(self, papers, *, refresh=False):
        self.calls.append(set(papers))
        if self.broken & set(papers):
            raise RuntimeError("reader crashed")
        slots = asyncio.Semaphore(self.parallel)
        out = ReadOutcome(readings={})

        async def one(pid, paper, text):
            async with slots:
                await self.reads.hold(self.read_s)
            self.texts[pid] = text.source if text else None
            if "nerve" in paper.title:
                out.warnings.append("could not read: Elbow extension after nerve transfer")
                return
            out.readings[pid] = Reading(SummarizedPaper(based_on="full text" if text else "abstract",
                                                        summary=PaperSummary(tldr=paper.title, objective="o",
                                                                             methods="m", key_findings=["f"],
                                                                             why_relevant="")), None)
        await asyncio.gather(*(one(pid, paper, text) for pid, (paper, text) in papers.items()))
        return out

    @property
    def read_ids(self) -> set[int]:
        return set().union(*self.calls) if self.calls else set()


async def run(fulltext, reader, saved, *, flow, select_max=10, shortlist=12, **kwargs) -> tuple[dict, float, list]:
    """One research run; returns (what it saved, wall seconds, progress lines) and clears `saved`."""
    service = ResearchService(FakeDiscovery(), FakeScreener(), reader, fake_unit_of_work, prefilter_keep=40,
                              select_max=select_max, select_min=3, fulltext_shortlist=shortlist, fulltext=fulltext,
                              flow_pipeline=flow, flow_fetch_parallel=3, flow_read_parallel=2, **kwargs)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    messages = []

    async def collect(message):
        messages.append(message)
    started = time.monotonic()
    assert await service.research("triceps", 3, progress=collect) == "report"
    seconds = time.monotonic() - started
    out = copy.deepcopy(saved)
    saved.clear()
    return out, seconds, messages


def comparable(result: dict) -> dict:
    """The saved results without the timings (those are the point of the change)."""
    result = copy.deepcopy(result)
    stats = result["run"][1]["run_stats"]
    stats.pop("timings_s")
    stats["warnings"] = sorted(stats["warnings"])          # readings finish in any order in both paths
    return result


# ---------- (a) the same results ----------

async def test_flow_saves_the_same_results_as_the_staged_run(saved):
    with_text = {IDS["Triceps elbow extension torque"], IDS["Elbow extension after nerve transfer"]}
    staged, _, _ = await run(SlowFullText(with_text), staged_reader := SlowReader(), saved, flow=False)
    flowed, _, _ = await run(SlowFullText(with_text), flow_reader := SlowReader(), saved, flow=True)
    assert comparable(flowed) == comparable(staged)
    assert flow_reader.read_ids == staged_reader.read_ids == set(RELEVANT)
    assert flow_reader.texts == staged_reader.texts                         # each paper read with the same text


async def test_with_swaps_only_the_final_pick_is_read(saved):
    """Keep 2 of 5: the two full-text papers (relevance 6) take the places of better abstract-only ones. Those
    abstract-only papers must never be read early: a reading costs an LLM call and is stored per paper."""
    with_text = {IDS["Elbow extension after nerve transfer"], IDS["Triceps tendon anatomy and extension"]}
    staged, _, _ = await run(SlowFullText(with_text), staged_reader := SlowReader(), saved, flow=False, select_max=2)
    flowed, _, _ = await run(SlowFullText(with_text), flow_reader := SlowReader(), saved, flow=True, select_max=2)
    assert comparable(flowed) == comparable(staged)
    assert set(flowed["selection"]) == with_text
    assert flow_reader.read_ids == staged_reader.read_ids == with_text      # no wasted reading


async def test_never_swapped_places_are_read_early_even_without_full_text(saved):
    """keep_top: the best place is never given away, so the best paper is read as soon as its lookup says
    'abstract only', while a slow download is still running."""
    best, slow = IDS["Triceps elbow extension torque"], IDS["Triceps tendon anatomy and extension"]
    fulltext = SlowFullText({slow}, fetch_s={slow: 0.3})
    reader = SlowReader(read_s=0.05)
    flowed, _, _ = await run(fulltext, reader, saved, flow=True, select_max=2, fulltext_keep_top_share=0.5)
    staged, _, _ = await run(SlowFullText({slow}, fetch_s={slow: 0.3}), SlowReader(read_s=0.05), saved, flow=False,
                             select_max=2, fulltext_keep_top_share=0.5)
    assert comparable(flowed) == comparable(staged)
    assert reader.calls[0] == {best}                                        # read first, on its own


async def test_abstract_batches_wait_for_the_pick_so_the_batches_stay_the_same(saved):
    reader = SlowReader()
    reader.reading = type("Reading", (), {"abstract_batch": 3})()           # READ_ABSTRACT_BATCH=3
    with_text = {IDS["Triceps elbow extension torque"]}
    await run(SlowFullText(with_text), reader, saved, flow=True)
    assert reader.calls[0] == with_text                                     # the full text alone, early
    assert reader.calls[-1] == set(RELEVANT) - with_text                    # every abstract in ONE call, after


# ---------- (b) overlap: faster ----------

async def test_papers_are_read_while_a_slow_download_runs_and_the_run_is_faster(saved):
    slow = IDS["Triceps tendon anatomy and extension"]
    timing = {"fetch_s": {pid: (0.4 if pid == slow else 0.05) for pid in RELEVANT}}
    _, staged_s, _ = await run(SlowFullText(RELEVANT, **timing), SlowReader(read_s=0.15), saved, flow=False)
    reader = SlowReader(read_s=0.15)
    fulltext = SlowFullText(RELEVANT, **timing)
    _, flow_s, messages = await run(fulltext, reader, saved, flow=True)
    # staged: ~0.45 s of downloads, THEN 5 readings 2 at a time (~0.45 s). Flow: 4 readings during the slow one.
    assert flow_s < staged_s * 0.85, (flow_s, staged_s)
    assert reader.calls[0] != {slow} and reader.calls[-1] == {slow}         # the slow download is read last
    assert sum(m.startswith("read (full text): ") for m in messages) == 4   # a progress line per paper read


# ---------- (c) one paper failing ----------

async def test_a_crashed_download_is_a_warning_and_the_others_go_on(saved):
    broken = IDS["Triceps muscle architecture ultrasound"]
    reader = SlowReader()
    flowed, _, _ = await run(SlowFullText(RELEVANT, broken={broken}), reader, saved, flow=True)
    assert reader.read_ids == set(RELEVANT)                                 # still read, from its abstract
    assert reader.texts[broken] is None and all(reader.texts[p] for p in RELEVANT if p != broken)
    warnings = flowed["run"][1]["run_stats"]["warnings"]
    assert "full text lookup failed: Triceps muscle architecture ultrasound" in warnings


async def test_a_crashed_reading_is_a_warning_and_the_others_are_saved(saved):
    broken = IDS["Triceps elbow extension EMG in athletes"]
    flowed, _, _ = await run(SlowFullText(RELEVANT), SlowReader(broken={broken}), saved, flow=True)
    selection = flowed["selection"]
    assert set(selection) == set(RELEVANT) and selection[broken]["summary"] is None
    assert sum(s["summary"] is not None for s in selection.values()) == 3   # 5 minus the crash minus 'nerve'
    assert "could not read: Triceps elbow extension EMG in athletes" in flowed["run"][1]["run_stats"]["warnings"]


# ---------- (d) the limits ----------

async def test_download_extract_and_reading_limits_hold(saved):
    fulltext = SlowFullText(RELEVANT, fetch_s={pid: 0.05 for pid in RELEVANT}, extract_s=0.02)
    reader = SlowReader(read_s=0.05)
    await run(fulltext, reader, saved, flow=True)
    assert fulltext.fetches.most == 3                                       # DOWNLOAD_MAX_PARALLEL
    assert fulltext.extracts.most == 1                                      # PDF parsing: one at a time
    assert reader.reads.most == 2                                           # SUMMARY_MAX_PARALLEL, across papers
    assert sorted(fulltext.asked) == RELEVANT                               # each paper looked up once


async def test_flag_off_uses_the_staged_calls(saved):
    reader = SlowReader()
    await run(SlowFullText(RELEVANT), reader, saved, flow=False)
    assert reader.calls == [set(RELEVANT)]                                  # ONE reading call, as before


# ---------- (e) title-only picks (9 Dec 2026) ----------

async def test_a_title_only_best_paper_is_never_read_early_and_gives_its_place_away(saved):
    """keep_top would read the best paper early without a full text, but with only a title it is replaced after
    the pick (selection.replace_unreadable): reading it early would be a wasted (and stored) reading."""
    from tests.unit.test_research_service import TitleOnlyDiscovery
    best = IDS["Triceps elbow extension torque"]
    reader = SlowReader()
    service = ResearchService(TitleOnlyDiscovery(), FakeScreener(), reader, fake_unit_of_work, prefilter_keep=40,
                              select_max=2, select_min=1, fulltext_shortlist=2, fulltext=SlowFullText(set()),
                              fulltext_keep_top_share=0.5, flow_pipeline=True)

    async def fake_load(topic_id, user_id=None):
        return "report"
    service.load = fake_load
    await service.research("triceps", 3)
    assert best not in saved["selection"] and len(saved["selection"]) == 2
    assert best not in reader.read_ids and reader.read_ids == set(saved["selection"])
