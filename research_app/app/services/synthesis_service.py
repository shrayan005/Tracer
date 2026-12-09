"""
Milestone 5 for one topic (step 5.5): analyse -> quality -> connect -> gaps -> save.

    analyse   per paper: REUSE the stored analysis (paper_analyses) unless it was made with an older
              prompt version, or it came from the abstract and a full text exists now
    quality   adjusted trust = apply_quality(BASE trust, ...): always from the design-based trust,
              so running this twice can never lower a paper twice
    connect   claims of all papers -> checked connections (with claim snapshots)
    gaps      counted gaps + checked write-up
    save      paper_analyses, topic_papers.adjusted_trust, topic_syntheses
"""

from app.common.progress import Progress, quiet
from app.common.tracing import span
from dataclasses import dataclass, field

from app.domain.schemas import AnalyzedPaper, Connection, EvidenceGaps, FieldFamily, PaperRecord, TrustAssessment
from app.repositories.analysis_repository import AnalysisRepository
from app.repositories.session import UnitOfWork
from app.repositories.topic_repository import TopicRepository
from app.services.analysis_service import (ANALYSIS_VERSION, AnalysisService, backup_facts,
                                           drop_placeholder_claims, keep_proven_facts, recheck_claim_quotes)
from app.services.connection_service import CONNECT_FAILED, ConnectionService
from app.services.fulltext_context import PaperText
from app.services.gap_service import WRITE_UP_FAILED, GapService, paper_facts
from app.services.quality import apply_quality
from app.services.synthesis_call import CombinedSynthesis
from app.services.study_type import checked_design
from app.services.trust import assess_trust



def design_of(p: "SynthesisInput", analyzed: AnalyzedPaper | None) -> str:
    """The study design after the full-text check (a 'randomised trial' that reports no randomisation is not one)."""
    return checked_design(p.study_type, p.paper.pub_types, analyzed)[0]


def design_trust(p: "SynthesisInput", analyzed: AnalyzedPaper, field_name: FieldFamily) -> TrustAssessment:
    """The design-based trust, from the CHECKED design: the screening label's trust, unless the full text showed the
    design was weaker; then trust from the real design, with the reason first."""
    design, note = checked_design(p.study_type, p.paper.pub_types, analyzed)
    if note is None:
        return p.base_trust
    fixed = assess_trust(p.paper, design, field_name)
    return fixed.model_copy(update={"reasons": [note] + fixed.reasons})


def keep_previous_on_failure(previous, connections: list[Connection], connection_flags: list[str],
                             gaps: EvidenceGaps) -> tuple[list[Connection], list[str], EvidenceGaps]:
    """A failed LLM call must not wipe a good earlier result (measured 26 Nov 2026: a re-run during a rate limit
    saved topic 2259 with no connections and no gap write-up, over a run that had both).
      connections  the call failed -> the previous groups stay, with a flag saying so
      write-up     the call failed -> the previous write-up stays, but ONLY if it was written for the same counted
                   gaps (otherwise it could describe a gap that is no longer there)"""
    if previous is None:
        return connections, connection_flags, gaps
    if CONNECT_FAILED in connection_flags and previous.connections:
        connections = [Connection.model_validate(c) for c in previous.connections]
        connection_flags = [f for f in connection_flags if f != CONNECT_FAILED] + [
            "connections kept from the previous run: the LLM call failed this time"]
    old = EvidenceGaps.model_validate(previous.gaps) if previous.gaps else None
    if WRITE_UP_FAILED in gaps.flags and old is not None and old.write_up is not None and old.gaps == gaps.gaps:
        gaps.write_up = old.write_up
        gaps.flags = [f for f in gaps.flags if f != WRITE_UP_FAILED] + [
            "gap write-up kept from the previous run (same counted gaps): the LLM call failed this time"]
    return connections, connection_flags, gaps


# Skip recomputation when nothing changed (30 Nov 2026). Connections (1 call per topic, ~2.4k tokens on groq) and the
# gap write-up (1 call, ~0.6k) are asked again by every analyze run, even when the papers and their claims are the
# same. The model's raw answers are stored with the synthesis, under the gaps JSON (no extra table or column:
# EvidenceGaps ignores the key when read), each keyed by a hash of its exact prompt + prompt version + model
# (cache_key). A later run with the same key reuses the answer and re-runs every code check on it.
LLM_CACHE = "llm_cache"


def stored_llm_cache(previous) -> dict:
    """{"connect": entry, "gaps": entry} saved with the previous synthesis ({} if none)."""
    gaps = previous.gaps if previous is not None else None
    cache = gaps.get(LLM_CACHE) if isinstance(gaps, dict) else None
    return dict(cache) if isinstance(cache, dict) else {}


@dataclass
class SynthesisInput:
    """One selected paper, with everything milestone 5 needs."""
    paper_id: int
    label: str                       # in-text citation
    study_type: str
    paper: PaperRecord
    base_trust: TrustAssessment      # design-based trust from selection (never the adjusted one)
    text: PaperText | None = None    # full text, if we have it
    limitations: list[str] = field(default_factory=list)   # stated by the authors (summary)


@dataclass
class Stored:
    version: str
    based_on: str
    analysis: AnalyzedPaper


def needs_analysis(stored: Stored | None, paper: SynthesisInput) -> bool:
    """Re-analyse if: never analysed, made with another prompt version, or a full text appeared since."""
    return (stored is None or stored.version != ANALYSIS_VERSION
            or (stored.based_on != "full text" and paper.text is not None))


class SynthesisService:
    def __init__(self, analyzer: AnalysisService, connector: ConnectionService, gap_finder: GapService,
                 unit_of_work: UnitOfWork, combined: CombinedSynthesis | None = None):
        self.analyzer = analyzer
        self.connector = connector
        self.gap_finder = gap_finder
        self.unit_of_work = unit_of_work
        self.combined = combined          # SYNTHESIS_ONE_CALL: connections + gap write-up in one call (else None)

    async def run(self, topic_id: int, brief: str, field_name: FieldFamily, papers: list[SynthesisInput], *,
                  refresh: bool = False, progress: Progress | None = None, keep_stored: bool = False) -> list[str]:
        """Analyse, connect and find gaps for a topic's selected papers; save everything.
        keep_stored=True: every stored analysis is used as it is, even an outdated one (no LLM call per paper):
        only connections + gaps are redone (`fulltext refresh`, after re-reading just the papers that changed).
        Returns warnings (also stored with the synthesis)."""
        say = progress or quiet
        with span("analyse papers", papers=len(papers)):
            analyses, warnings = await self.analyse(topic_id, field_name, papers, refresh=refresh, progress=say,
                                                    keep_stored=keep_stored)
        analysed = [p for p in papers if p.paper_id in analyses]
        async with self.unit_of_work() as session:
            previous = await TopicRepository(session).get_synthesis(topic_id)
        cached = {} if refresh else stored_llm_cache(previous)
        inputs = [(p.paper_id, p.label, design_of(p, analyses[p.paper_id]), analyses[p.paper_id]) for p in analysed]
        facts = [paper_facts(p.label, design_of(p, analyses[p.paper_id]), analyses[p.paper_id], p.limitations)
                 for p in analysed]
        combined = None
        if self.combined is not None:                 # SYNTHESIS_ONE_CALL: both tasks in one call (synthesis_call.py)
            await say("connecting the papers and finding gaps in the evidence...")
            with span("connections + gaps"):
                combined = await self.combined.run(brief, inputs, facts, field_name, cached.get("synthesis"))
        entries: dict[str, dict | None] = {}
        if combined is not None:
            connections, connection_flags, gaps = combined.connections, combined.connection_flags, combined.gaps
            entries["synthesis"] = combined.entry
            reused = ["connections and gap write-up"] if combined.reused else []
        else:                                         # the separate calls (also when only one task needs a call)
            await say("connecting the papers...")
            with span("connections"):
                connections, connection_flags, entries["connect"] = await self.connector.connect_reusing(
                    brief, inputs, cached.get("connect"))
            await say("finding gaps in the evidence...")
            with span("gaps"):
                gaps, entries["gaps"] = await self.gap_finder.find_reusing(brief, facts, field_name,
                                                                           cached.get("gaps"))
            reused = [label for purpose, label in (("connect", "connections"), ("gaps", "gap write-up"))
                      if entries[purpose] is not None
                      and entries[purpose]["key"] == (cached.get(purpose) or {}).get("key")]
        if reused:
            await say(f"{' and '.join(reused)}: same papers and claims as the last run, reused (no LLM call)")

        connections, connection_flags, gaps = keep_previous_on_failure(previous, connections, connection_flags, gaps)

        flags = warnings + connection_flags
        # entries are keyed by their exact prompt, so an older entry kept next to a newer result is never misused
        llm_cache = stored_llm_cache(previous) | {k: v for k, v in entries.items() if v is not None}
        async with self.unit_of_work() as session:
            await TopicRepository(session).save_synthesis(
                topic_id, connections=[c.model_dump(mode="json") for c in connections],
                gaps=gaps.model_dump(mode="json") | {LLM_CACHE: llm_cache}, flags=flags)
        return flags

    async def analyse(self, topic_id: int, field_name: FieldFamily, papers: list[SynthesisInput], *,
                      refresh: bool = False, progress: Progress | None = None, keep_stored: bool = False
                      ) -> tuple[dict[int, AnalyzedPaper], list[str]]:
        """The per-paper part: analyse (or reuse) each paper and save its adjusted trust. Used by run(), and
        on its own for ONE uploaded paper (connections and gaps are redone separately, if at all)."""
        say = progress or quiet
        ids = [p.paper_id for p in papers]
        async with self.unit_of_work() as session:
            rows = await AnalysisRepository(session).get_many(ids)
            stored = {pid: Stored(row.version, row.based_on, AnalyzedPaper.model_validate(row.analysis))
                      for pid, row in rows.items()}

        todo = [p for p in papers if refresh or (p.paper_id not in stored if keep_stored
                                                 else needs_analysis(stored.get(p.paper_id), p))]
        await say(f"analysing {len(papers)} papers ({len(papers) - len(todo)} reused)...")
        fresh, warnings = await self.analyzer.analyze({p.paper_id: p.paper for p in todo},
                                                      {p.paper_id: p.text for p in todo if p.text is not None})
        for p in todo:                    # a re-analysis may only add evidence, never lose a proven fact
            if p.paper_id in fresh and p.paper_id in stored:
                abstract = p.paper.abstract or ""
                source = f"{abstract}\n\n{p.text.source}" if p.text is not None else abstract
                keep_proven_facts(fresh[p.paper_id], stored[p.paper_id].analysis, source)
        analyses = {pid: s.analysis for pid, s in stored.items()} | fresh     # a failed re-analysis keeps the old
        # stored analyses get code's checks too (deterministic, no LLM call): placeholder claims dropped, and the
        # backup of statistics / effect sizes / control group / data from the full text
        backed_up = set()
        for p in papers:
            if p.paper_id in stored and p.paper_id not in fresh:
                a = analyses[p.paper_id]
                changed = drop_placeholder_claims(a)
                if p.text is not None:
                    changed += backup_facts(a, p.text.sections)
                    if a.based_on == "full text":     # the text may have been re-extracted since (better quotes)
                        changed += recheck_claim_quotes(a, f"{p.paper.abstract or ''}\n\n{p.text.source}")
                if changed:
                    backed_up.add(p.paper_id)

        async with self.unit_of_work() as session:
            for pid, analyzed in fresh.items():
                await AnalysisRepository(session).save(pid, analyzed, ANALYSIS_VERSION)
            for pid in backed_up:                                              # keeps the version it was made with
                await AnalysisRepository(session).save(pid, analyses[pid], stored[pid].version)
            topics = TopicRepository(session)
            for p in papers:
                if p.paper_id in analyses:
                    a = analyses[p.paper_id]
                    adjusted = apply_quality(design_trust(p, a, field_name), a.analysis.appraisal, field_name,
                                             a.based_on)
                    await topics.save_adjusted_trust(topic_id, p.paper_id, adjusted.model_dump())
        return analyses, warnings
