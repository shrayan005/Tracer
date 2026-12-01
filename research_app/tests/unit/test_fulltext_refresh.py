"""
`fulltext refresh` with fakes (no network, no LLM, no database): which papers are fetched again, that ONLY the papers
that gained a full text are re-read, that a paper's new summary reaches every topic that selected it, that only the
changed papers are re-indexed (refresh), and that --dry-run makes no LLM call.

    topic 1: paper 10 (full text, read from it)   paper 11 (abstract only; found now via openalex-location)
             paper 12 (abstract only; still nothing free)
    topic 2: paper 11 (shared with topic 1)        paper 13 (abstract only; found now via core)
    topic 3: paper 14 (full text, read from it): nothing changes here
"""

from types import SimpleNamespace

import pytest

from app.domain.fulltext import ExtractionResult, FetchResult
from app.domain.schemas import PaperRecord, PaperSummary, SummarizedPaper
from app.services.fulltext_context import PaperText
from app.services.fulltext_refresh import FullTextRefresher, Selected
from app.services.reading_service import ReadOutcome, Reading

FOUND = {11: "openalex-location", 13: "core"}       # paper -> route that works now; 12 has none


def selected(topic_id, paper_id, based_on="abstract"):
    return Selected(topic_id, paper_id, PaperRecord(source="db", title=f"Paper {paper_id}", abstract="a" * 300),
                    reason=f"relevant to topic {topic_id}", summary_based_on=based_on)


ROWS = [selected(1, 10, "full text"), selected(1, 11), selected(1, 12), selected(2, 11), selected(2, 13),
        selected(3, 14, "full text")]


class FakeStore:
    def __init__(self, rows=ROWS, readable=(10, 14), abstract_indexed=(11, 13)):
        self.rows, self.text = rows, set(readable)
        self.indexed_abstract = set(abstract_indexed)
        self.summaries: dict[tuple[int, int], dict] = {}

    async def selected(self, topic_id):
        return [r for r in self.rows if topic_id is None or r.topic_id == topic_id]

    async def readable(self, paper_ids):
        return {pid for pid in paper_ids if pid in self.text}

    async def reading_based_on(self, paper_ids):
        return {pid: "full text" if pid in (10, 14) else "abstract" for pid in paper_ids}

    async def texts(self, paper_ids):
        return {pid: PaperText(context="c", source="s") for pid in paper_ids if pid in self.text}

    async def save_summary(self, topic_id, paper_id, summary):
        self.summaries[(topic_id, paper_id)] = summary

    async def has_synthesis(self, topic_id):
        return True

    async def abstract_indexed(self, paper_ids):
        return [pid for pid in paper_ids if pid in self.indexed_abstract]

    async def tokens_since(self, since):
        return 0


class FakeFetcher:
    def __init__(self, store):
        self.store, self.asked, self.retry = store, None, None

    async def fetch_many(self, papers, *, retry_failed=False):
        self.asked, self.retry = set(papers), retry_failed
        return {pid: FetchResult(paper_id=pid, document_id=pid * 100, via=FOUND[pid]) if pid in FOUND
                else FetchResult(paper_id=pid, failures=["unpaywall: no open-access copy"]) for pid in papers}


class FakeExtractor:
    def __init__(self, store):
        self.store = store

    async def extract_or_ocr(self, document_id):
        self.store.text.add(document_id // 100)          # the paper now has a readable full text
        return ExtractionResult(document_id=document_id, status="extracted", sections=5)


class FakeReader:
    """A PaperReader that counts what it is asked to read (each paper = one LLM call)."""

    def __init__(self):
        self.asked: list[set[int]] = []

    async def read(self, papers, *, refresh=False):
        self.asked.append(set(papers))
        assert all(text is not None for _, text in papers.values())     # always read FROM the full text
        return ReadOutcome(readings={pid: Reading(SummarizedPaper(based_on="full text", summary=PaperSummary(
            tldr=f"full text of {pid}", objective="o", methods="m", key_findings=["f"], why_relevant="")), None)
            for pid in papers})


class FakeSynthesis:
    def __init__(self):
        self.runs: list[tuple[int, list[int], bool]] = []

    async def run(self, topic_id, brief, field, inputs, *, keep_stored=False, **_):
        self.runs.append((topic_id, [i.paper_id for i in inputs], keep_stored))
        return []


class FakeIndexer:
    def __init__(self):
        self.calls: list[tuple[list[int], bool]] = []

    async def index(self, paper_ids, *, refresh=False, progress=None):
        self.calls.append((list(paper_ids), refresh))
        return SimpleNamespace(indexed=len(paper_ids), passages=40 * len(paper_ids), failed=[])


async def fake_load(topic_id, user_id=None):
    papers = [SimpleNamespace(paper_id=r.paper_id, in_text=f"P{r.paper_id}", study_type="rct", paper=r.paper,
                              base_trust=None, trust="trust", summary=None) for r in ROWS if r.topic_id == topic_id]
    return SimpleNamespace(topic_id=topic_id, papers=papers, plan=SimpleNamespace(research_brief="brief"),
                           field_family="sports science")


def refresher(store=None):
    store = store or FakeStore()
    parts = SimpleNamespace(store=store, fetcher=FakeFetcher(store), extractor=FakeExtractor(store),
                            reader=FakeReader(), synthesis=FakeSynthesis(), indexer=FakeIndexer())
    service = FullTextRefresher(parts.fetcher, parts.extractor, parts.reader, store, load=fake_load,
                                synthesis=parts.synthesis, indexer=parts.indexer)
    return service, parts


async def test_only_papers_without_a_readable_full_text_are_fetched_again_with_retry():
    service, parts = refresher()
    report = await service.refresh()
    assert parts.fetcher.asked == {11, 12, 13}             # 10 and 14 already have one; 11 asked once (2 topics)
    assert parts.fetcher.retry is True                     # new routes: recent failures are tried again
    assert report.tried == 3
    assert report.new_text == {11: "openalex-location", 13: "core"}
    assert set(report.misses) == {12}
    assert report.topics == {1: (1, 2, 3), 2: (0, 2, 2), 3: (1, 1, 1)}


async def test_only_the_papers_that_gained_a_full_text_are_re_read():
    service, parts = refresher()
    report = await service.refresh()
    assert parts.reader.asked == [{11, 13}]                # one call each; 10, 12 and 14 are not read
    assert report.reread == [11, 13]


async def test_a_new_summary_reaches_every_topic_that_selected_the_paper():
    service, parts = refresher()
    report = await service.refresh()
    saved = parts.store.summaries
    assert set(saved) == {(1, 11), (2, 11), (2, 13)}
    assert saved[(1, 11)]["summary"]["why_relevant"] == "relevant to topic 1"    # each topic's own reason
    assert saved[(2, 11)]["summary"]["why_relevant"] == "relevant to topic 2"
    assert saved[(2, 11)]["based_on"] == "full text"
    assert report.updated_topics == [1, 2]
    # connections + gaps for the 2 changed topics only, with every paper of the topic and stored analyses kept
    assert parts.synthesis.runs == [(1, [10, 11, 12], True), (2, [11, 13], True)]
    assert report.resynthesised == [1, 2]


async def test_only_the_changed_papers_are_re_indexed_with_refresh():
    store = FakeStore(abstract_indexed=(11, 12, 13))       # 12 is abstract-indexed too, but has no new text
    service, parts = refresher(store)
    report = await service.refresh()
    assert parts.indexer.calls == [([11, 13], True)]
    assert (report.reindexed, report.passages) == (2, 80)


async def test_a_full_text_fetched_earlier_but_still_read_from_the_abstract_is_picked_up():
    """e.g. a --dry-run fetched it: the next real run must still re-read it (paper 14's topic summary is stale)."""
    rows = [selected(3, 14, "abstract")]
    service, parts = refresher(FakeStore(rows=rows, readable=(14,)))
    report = await service.refresh(3)
    assert parts.fetcher.asked is None and report.tried == 0          # nothing to fetch
    assert parts.reader.asked == [{14}] and report.updated_topics == [3]


async def test_dry_run_fetches_but_makes_no_llm_call():
    service, parts = refresher()
    report = await service.refresh(dry_run=True)
    assert report.new_text == {11: "openalex-location", 13: "core"}
    assert parts.reader.asked == [] and parts.synthesis.runs == [] and parts.indexer.calls == []
    assert parts.store.summaries == {}
    assert report.to_read == [11, 13]
    assert report.estimate_tokens == 2 * 9_000 + 2 * 3_500             # 2 readings + 2 topics' synthesis


@pytest.mark.parametrize("topic_id, fetched", [(1, {11, 12}), (3, None)])
async def test_one_topic_only(topic_id, fetched):
    service, parts = refresher()
    await service.refresh(topic_id)
    assert parts.fetcher.asked == fetched


async def test_distinct_papers_are_counted_once():
    service, _ = refresher()
    report = await service.refresh(dry_run=True)
    assert report.papers == (2, 4, 5)                  # paper 11 is in 2 topics: counted once
