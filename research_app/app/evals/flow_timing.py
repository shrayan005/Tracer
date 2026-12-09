"""
Flow pipeline timing (8 Dec 2026): staged vs flow full text + reading, OFFLINE (no network, no LLM, no database).

    python -m app.evals.flow_timing [--runs 20] [--scale 0.01]

Each run makes a made-up shortlist (12 papers + 2 pool papers, keep 10, the best 5 places never swapped) with
random but realistic times, in seconds: a download 0.5-4 (one in five 8-20: a slow publisher), a PDF
extraction 1-3, a reading 6-14 from full text or 4-8 from an abstract; 60% of papers have a free full text.
Both paths then run with the SAME times and the same limits (3 downloads, 1 extraction, 2 readings at a time):

    staged   texts_for(shortlist) -> texts_for(more) -> final pick -> reader.read(all picked)
    flow     FlowRun.look_up(shortlist) -> look_up(more) -> final pick -> FlowRun.read(all picked)

The code is the real code (selection.py, flow_pipeline.py); only the downloads, extractions and readings are
fakes that sleep (`scale` x the seconds above, so a run takes about a second). Prints both times in the
"real" seconds and checks that both paths picked and read the same papers with the same texts.
This measures the idea, not a real run: real downloads and LLM calls vary more (and hit rate limits).
"""

import argparse
import asyncio
import random
import statistics
import time

from app.domain.schemas import PaperRecord, PaperScreening, TrustAssessment
from app.services.flow_pipeline import FlowRun
from app.services.fulltext_context import PaperText
from app.services.reading_service import ReadOutcome, Reading
from app.services.selection import ScoredPaper, full_text_wanted, prefer_full_text

SHORTLIST, POOL, K, KEEP_TOP = 12, 14, 10, 5
FETCH_PARALLEL, READ_PARALLEL = 3, 2


class Times:
    """One run's made-up times (seconds) and which papers have a full text."""

    def __init__(self, rng: random.Random, n: int):
        self.fetch = [rng.uniform(8, 20) if rng.random() < 0.2 else rng.uniform(0.5, 4) for _ in range(n)]
        self.has_text = [rng.random() < 0.6 for _ in range(n)]
        self.extract = [rng.uniform(1, 3) for _ in range(n)]
        self.read_text = [rng.uniform(6, 14) for _ in range(n)]
        self.read_abstract = [rng.uniform(4, 8) for _ in range(n)]


class FakeFullText:
    def __init__(self, times: Times, scale: float):
        self.times, self.scale = times, scale

    async def fetch_one(self, pid: int, paper):
        await asyncio.sleep(self.times.fetch[pid] * self.scale)
        return pid

    async def text_from(self, pid: int, fetched) -> PaperText | None:
        if not self.times.has_text[pid]:
            return None
        await asyncio.sleep(self.times.extract[pid] * self.scale)
        return PaperText(context=f"paper {pid}", source=f"paper {pid}")

    async def texts_for(self, papers: dict) -> dict[int, PaperText]:     # as FullTextService.texts_for
        slots = asyncio.Semaphore(FETCH_PARALLEL)

        async def one(pid, paper):
            async with slots:
                return pid, await self.fetch_one(pid, paper)
        fetched = dict(await asyncio.gather(*(one(pid, p) for pid, p in papers.items())))
        texts = {}
        for pid, f in fetched.items():                                  # one extraction at a time
            if (text := await self.text_from(pid, f)) is not None:
                texts[pid] = text
        return texts


class FakeReader:
    """A PaperReader: one 'LLM call' per paper, READ_PARALLEL at a time within a call (as ReadingService)."""

    def __init__(self, times: Times, scale: float):
        self.times, self.scale = times, scale
        self.got: dict[int, str | None] = {}

    async def read(self, papers: dict, *, refresh: bool = False) -> ReadOutcome:
        slots = asyncio.Semaphore(READ_PARALLEL)
        out = ReadOutcome(readings={})

        async def one(pid, text):
            async with slots:
                seconds = self.times.read_text[pid] if text is not None else self.times.read_abstract[pid]
                await asyncio.sleep(seconds * self.scale)
            self.got[pid] = text.source if text is not None else None
            out.readings[pid] = Reading(None, None)
        await asyncio.gather(*(one(pid, text) for pid, (_, text) in papers.items()))
        return out


def make_pool() -> list[ScoredPaper]:
    trust = TrustAssessment(level=3, label="moderate", reasons=[])
    return [ScoredPaper(index=i, paper=PaperRecord(source="x", title=f"paper {i}"),
                        screening=PaperScreening(id=i, relevance=8, reason="r", study_type="lab_experiment"),
                        trust=trust, score=1.0 - i * 0.01, parts={}) for i in range(POOL)]


async def one_run(times: Times, scale: float, flow: bool) -> tuple[float, list[int], dict]:
    pool, paper_ids = make_pool(), list(range(POOL))
    fulltext, reader = FakeFullText(times, scale), FakeReader(times, scale)
    started = time.monotonic()
    if flow:
        run = FlowRun(fulltext, reader, pool, paper_ids, k=K, keep_top=KEEP_TOP, fetch_parallel=FETCH_PARALLEL,
                      read_parallel=READ_PARALLEL)
        look_up = run.look_up
    else:
        async def look_up(items):
            return await fulltext.texts_for({sp.index: sp.paper for sp in items})
    first = pool[:SHORTLIST]
    by_paper = await look_up(first)
    more = full_text_wanted(pool, {sp.index for sp in first if sp.index in by_paper}, K, start=len(first),
                            margin=None, keep_top=KEEP_TOP)
    if more:
        by_paper |= await look_up(more)
    looked_up = {sp.index for sp in first + more}
    picked = prefer_full_text(pool, {i for i in looked_up if i in by_paper}, K, keep_top=KEEP_TOP).picked
    jobs = {sp.index: (sp.paper, by_paper.get(sp.index)) for sp in picked}
    await (run.read(jobs) if flow else reader.read(jobs))
    return (time.monotonic() - started) / scale, [sp.index for sp in picked], reader.got


async def main(runs: int, scale: float, seed: int) -> None:
    rng = random.Random(seed)
    staged_s, flow_s = [], []
    for _ in range(runs):
        times = Times(rng, POOL)
        s, s_picked, s_read = await one_run(times, scale, flow=False)
        f, f_picked, f_read = await one_run(times, scale, flow=True)
        assert s_picked == f_picked and s_read == f_read, "the flow picked or read different papers"
        staged_s.append(s)
        flow_s.append(f)
    saved = [1 - f / s for s, f in zip(staged_s, flow_s)]
    print(f"{runs} made-up runs (keep {K} of a {SHORTLIST}+{POOL - SHORTLIST} pool; {FETCH_PARALLEL} downloads, "
          f"1 extraction, {READ_PARALLEL} readings at a time); full text + reading only, in 'real' seconds:")
    print(f"  staged  median {statistics.median(staged_s):5.1f} s   (min {min(staged_s):.1f}, max {max(staged_s):.1f})")
    print(f"  flow    median {statistics.median(flow_s):5.1f} s   (min {min(flow_s):.1f}, max {max(flow_s):.1f})")
    print(f"  saved   median {statistics.median(saved):.0%}        (min {min(saved):.0%}, max {max(saved):.0%})")
    print("  same picks and the same texts read in every run: yes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--scale", type=float, default=0.01, help="sleep this many seconds per made-up second")
    parser.add_argument("--seed", type=int, default=8)
    args = parser.parse_args()
    asyncio.run(main(args.runs, args.scale, args.seed))
