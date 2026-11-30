"""
Restore frozen eval cases into the database (python -m app.evals restore).

Why: suites that search the DATABASE (ask, ask-agent) need the case's papers and passages there. When the database
is rebuilt (it was on 24 Nov 2026), the ids a case was frozen with point at nothing, or at other papers, and
every search finds nothing. The case files still hold everything needed: each paper's record and full text.

    papers     each case paper is put back, or found again: by DOI / OpenAlex / PubMed id (shared papers,
               like a research run would), else by the id restored last time (if it still has that title)
    passages   rebuilt from the FROZEN sections (the text the gold was labelled on) and embedded, unless the
               paper already has passages of the current index version (then nothing is spent)
    id map     evals/cases/<case>.ids.json: {frozen key: database id}. Gold files keep the frozen keys;
               the suites translate them (cases.db_ids), so no label is ever rewritten.
"""

import asyncio
import json
from dataclasses import dataclass, field

from app.common.logging import get_logger
from app.domain.errors import ProviderError
from app.evals.cases import EvalCase, ids_path
from app.repositories.chunk_repository import ChunkRepository
from app.repositories.models import Paper
from app.repositories.paper_repository import PaperRepository
from app.services.chunking import chunk_paper

log = get_logger(__name__)
MAX_WAITS = 6                      # embedding limit hits we wait out (the free tier asks to wait ~a minute)


@dataclass
class Restored:
    case: str
    papers: int = 0
    reused_passages: int = 0       # papers that already had current passages (nothing embedded)
    embedded: int = 0              # passages embedded now
    empty: list[str] = field(default_factory=list)   # papers with no text at all (no full text, no abstract)


async def restore_case(case: EvalCase, unit_of_work, embedder, index_version: str, say=print) -> Restored:
    result = Restored(case.name)
    if case.recall_only:                  # review cases have no papers: nothing to put back (no ids file either)
        return result
    previous = _read_ids(case.name)
    ids: dict[int, int] = {}
    for p in case.papers:
        async with unit_of_work() as session:
            papers = PaperRepository(session)
            known = await session.get(Paper, previous[p.key]) if p.key in previous else None
            if known is not None and known.title == p.paper.title:
                ids[p.key] = known.id                                 # restored before and still there
            else:
                ids[p.key] = (await papers.upsert_from_record(p.paper)).id
    result.papers = len(ids)
    _write_ids(case.name, ids)                                        # saved now: a failed embed keeps the ids

    async with unit_of_work() as session:
        versions = await ChunkRepository(session).versions(list(ids.values()))
    for p in case.papers:
        paper_id = ids[p.key]
        if versions.get(paper_id) == index_version:
            result.reused_passages += 1
            continue
        passages = chunk_paper(p.sections, p.paper.abstract)
        if not passages:
            result.empty.append(p.label)
            continue
        vectors = await _embed([x.text for x in passages], embedder, say)
        async with unit_of_work() as session:
            await ChunkRepository(session).replace(paper_id, passages, vectors, index_version)
        result.embedded += len(passages)
        say(f"  {case.name} · {p.label}: {len(passages)} passages")
    return result


async def _embed(texts: list[str], embedder, say) -> list[list[float]]:
    for attempt in range(MAX_WAITS + 1):
        try:
            return await embedder.embed(texts, "document")
        except ProviderError as e:
            wait = getattr(e, "retry_after", None)
            if wait and wait > 15 * 60:              # the DAILY quota: waiting minutes won't help, say when
                hours = wait / 3600
                raise SystemExit(f"Gemini's daily embedding quota is used up (it asks to wait {hours:.0f} h). "
                                 "Run restore again then: what is done so far is kept and skipped.") from None
            if attempt == MAX_WAITS or not getattr(e, "retryable", False):
                raise
            wait = min(max(wait or 30, 5), 90)
            say(f"  embedding limit reached: waiting {wait:.0f} s ...")
            await asyncio.sleep(wait)
    raise AssertionError("unreachable")


def _read_ids(name: str) -> dict[int, int]:
    path = ids_path(name)
    return {int(k): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()} if path.exists() else {}


def _write_ids(name: str, ids: dict[int, int]) -> None:
    ids_path(name).write_text(json.dumps({str(k): v for k, v in ids.items()}, indent=1), encoding="utf-8")
