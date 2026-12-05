"""The research report, the single-paper detail view and the topic list."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.analysis import AnalyzedPaper, Connection, EvidenceGaps
from app.domain.ideas import TopicIdeas
from app.domain.papers import FieldFamily, PaperRecord, ResearchPlan, StudyType, SummarizedPaper, TrustAssessment


# ---------- Research report (step 3.6) ----------

class ReportPaper(BaseModel):
    """One selected paper with everything the report shows about it."""
    rank: int
    paper_id: int
    paper: PaperRecord
    relevance: int
    relevance_reason: str
    study_type: StudyType
    trust: TrustAssessment                   # quality-adjusted (5.2) if analysed, else the design-based trust
    score: float
    score_parts: dict[str, float]
    summary: SummarizedPaper | None          # None if the summary call failed
    apa: str
    in_text: str
    bibtex_key: str
    bibtex: str
    base_trust: TrustAssessment | None = None        # design-only trust, when quality changed it (milestone 5)
    analysis: AnalyzedPaper | None = None             # claims + appraisal (milestone 5)
    uploaded: bool = False                           # the user's own uploaded PDF (rated like the others)
    filename: str | None = None                      # ... and the file's name
    document_id: int | None = None                   # its stored file the topic's owner may open (PDF viewer)
    pdf: bool = False                                # ... and it is a PDF ("View PDF"); False: none, or XML


class SearchAgentRound(BaseModel):
    """One extra search round the search agent decided on (saved in the topic's run_stats)."""
    round: int
    gaps: str
    done: bool
    new_queries: list[str] = Field(default_factory=list)
    new_papers: int = 0


class ResearchReport(BaseModel):
    """The result of the research pipeline, rebuilt from the database (so it is always reproducible)."""
    topic_id: int
    topic: str
    created_at: datetime | None = None
    plan: ResearchPlan
    field_family: FieldFamily
    sources_used: list[str]
    counts: dict[str, int]                   # found / prefiltered / screened / selected
    timings_s: dict[str, float]              # seconds per stage
    warnings: list[str]
    papers: list[ReportPaper]
    connections: list[Connection] = Field(default_factory=list)        # milestone 5 (old reports: empty)
    gaps: EvidenceGaps | None = None
    synthesis_flags: list[str] = Field(default_factory=list)
    ideas: TopicIdeas | None = None                                     # research ideas (made on request)
    search_agent: list[SearchAgentRound] = Field(default_factory=list)   # old reports / agent off: empty


# ---------- Single-paper detail view (step 5.7) ----------

class SectionInfo(BaseModel):
    kind: str
    title: str | None
    characters: int


class DocumentInfo(BaseModel):
    """The full text a paper was read from (steps 4.3/4.4)."""
    content_type: str                # application/pdf or application/xml
    source_url: str | None
    size_bytes: int
    page_count: int | None
    status: str                      # stored / extracted / failed
    error: str | None = None
    sections: list[SectionInfo] = Field(default_factory=list)


class PaperDetail(BaseModel):
    """Everything known about ONE selected paper of a topic."""
    topic_id: int
    topic: str
    field_family: FieldFamily
    n_papers: int
    paper: ReportPaper
    connections: list[Connection] = Field(default_factory=list)   # only the ones this paper is part of
    labels: dict[int, str] = Field(default_factory=dict)          # paper_id -> in-text citation
    ranks: dict[int, int] = Field(default_factory=dict)           # paper_id -> rank (for links)
    document: DocumentInfo | None = None                          # None: abstract only


# ---------- Topic list (step 7.2) ----------

class TopicSummary(BaseModel):
    """One row of 'my topics'."""
    id: int
    query: str
    field: str | None = None
    created_at: datetime
    has_results: bool                # False: still running, or the research failed
    papers: int                      # selected papers
    analysed: bool                   # connections + gaps done (milestone 5)
