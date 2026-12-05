"""Papers from the sources, the search plan, screening, trust and per-paper summaries."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator


# ---------- Papers ----------

class PaperRecord(BaseModel):
    """
    One paper as returned by ONE source, converted to a common shape.
    Every source client returns these, so services never see API-specific formats.
    """
    source: str                                  # openalex / europepmc / arxiv / semantic_scholar
    title: str

    # identifiers: a paper can have several; any one of them can identify it
    doi: str | None = None
    openalex_id: str | None = None
    s2_id: str | None = None                     # Semantic Scholar id
    pmid: str | None = None                      # PubMed id
    arxiv_id: str | None = None

    # descriptive information
    authors: list[str] = Field(default_factory=list)
    venue: str | None = None                     # journal / conference name
    venue_type: str | None = None                # journal / conference / repository / preprint
    publication_type: str | None = None          # article / review / preprint
    pub_types: list[str] = Field(default_factory=list)   # official index tags, lowercase (PubMed via Europe PMC,
                                                         # Semantic Scholar), e.g. "randomized controlled trial"
    year: int | None = None
    published_date: date | None = None
    abstract: str | None = None
    tldr: str | None = None                      # Semantic Scholar's one-line summary

    # signals we'll use later for ranking and trust
    citation_count: int | None = None
    influential_citation_count: int | None = None
    is_open_access: bool | None = None
    is_retracted: bool = False

    # links
    pdf_url: str | None = None
    landing_url: str | None = None

    found_by_query: str | None = None            # which search query found it


class FoundBy(BaseModel):
    """Which source and which query found a paper."""
    source: str
    query: str


class Candidate(BaseModel):
    """One unique paper after merging duplicates from all sources and queries."""
    paper: PaperRecord
    found_by: list[FoundBy] = Field(default_factory=list)



class ResearchPlan(BaseModel):
    """The LLM's plan for searching a topic (planning step)."""
    field: str = Field(description="main academic field, e.g. 'sports science', 'computer science', 'economics'")
    is_biomedical: bool = Field(description="true if the topic belongs to medicine, biology, health, "
                                            "physiology or sports science")
    is_cs_math_physics: bool = Field(description="true if the topic belongs to computer science, AI, "
                                                 "mathematics, statistics or physics")
    research_brief: str = Field(description="one or two sentences: what the user wants to learn")
    queries: list[str] = Field(min_length=1, max_length=6,
                               description="3 to 5 short search queries (3-8 words each) covering "
                                           "different angles; use technical terms and synonyms")


class SearchReview(BaseModel):
    """The search agent's decision after looking at one round of search results."""
    gaps: str = Field(description="one sentence: which kinds of relevant studies seem to be missing")
    done: bool = Field(description="true if more searching would most likely find nothing new")
    # no max_length here: an LLM that suggests 4 queries should not trigger a retry; code keeps 3
    new_queries: list[str] = Field(default_factory=list,
                                   description="0 to 3 NEW short search queries (2-5 words) aimed at the gaps")


class DiscoveryResult(BaseModel):
    """What the discovery step returns to the caller (CLI / API)."""
    topic_id: int
    plan: ResearchPlan
    sources_used: list[str]
    raw_results: int                              # before removing duplicates
    unique_papers: int                            # after removing duplicates
    per_source: dict[str, int]                    # results per source
    errors: list[str]                             # sources/queries that failed (not fatal)
    candidates: list[Candidate]
    paper_ids: list[int] = Field(default_factory=list)   # database id of each candidate (same order)
    agent_queries: list[str] = Field(default_factory=list)   # extra queries the search agent ran
    agent_rounds: list[dict] = Field(default_factory=list)   # the agent's decision per extra round

# ---------- Selection ----------

StudyType = Literal[
    "meta_analysis", "systematic_review", "narrative_review", "randomized_trial", "cohort",
    "case_control", "cross_sectional", "case_report", "lab_experiment", "computational",
    "theoretical", "other",
    # set by CODE when a "randomised trial" label meets a full text that reports no randomisation (study_type.py)
    "non_randomized_trial", "single_arm_trial",
]


class PaperScreening(BaseModel):
    """The LLM's judgement of ONE paper's abstract."""
    id: int = Field(description="the paper's id exactly as given in the input")
    relevance: int = Field(ge=0, le=10, description="0 = unrelated, 5 = partly relevant, 10 = exactly on topic")
    reason: str = Field(description="one short sentence explaining the relevance score")
    study_type: StudyType = Field(description="the study design, judged from the title and abstract")


class ScreeningBatch(BaseModel):
    """What the LLM returns for one batch of papers."""
    results: list[PaperScreening]


# ---------- Screening against explicit criteria (Screen v2, 4 Dec 2026) ----------

# no "design": study design already sets a paper's trust, and as a criterion it cost real papers their relevance
# (briefs say "a literature review of ...", and every primary study then failed "is it a review?"; 4 Dec 2026)
CriterionKind = Literal["population", "intervention", "outcome"]
CriterionAnswer = Literal["yes", "partly", "unclear", "no"]


class Criterion(BaseModel):
    """One inclusion criterion derived from the brief, as a yes/no question about a paper."""
    kind: CriterionKind
    question: str = Field(description="a yes/no question about ONE paper, e.g. 'Are the participants adults?'")


class ScreeningCriteria(BaseModel):
    """The brief turned into 2-3 inclusion criteria (at most one per kind)."""
    criteria: list[Criterion] = Field(min_length=1, max_length=3)


class CriteriaScreening(BaseModel):
    """The LLM's answers for ONE paper: one per criterion asked (None = not asked). Code turns them into a score."""
    id: int = Field(description="the paper's id exactly as given in the input")
    population: CriterionAnswer | None = None
    intervention: CriterionAnswer | None = None
    outcome: CriterionAnswer | None = None
    reason: str = Field(description="one short sentence: which criterion fails or is unclear, or why all are met")
    study_type: StudyType = Field(description="the study design, judged from the title and abstract")


class CriteriaScreeningBatch(BaseModel):
    results: list[CriteriaScreening]



TrustLabel = Literal["high", "moderate", "low", "very low", "retracted"]
FieldFamily = Literal["biomedical", "sport_biomechanics", "cs", "physics_math", "general"]


class TrustAssessment(BaseModel):
    """How much to trust a paper as evidence: a level, a label, and the reasons (never a mystery number)."""
    level: int                 # 0 (retracted) .. 5 (strongest)
    label: TrustLabel
    reasons: list[str]


class Finding(BaseModel):
    """One key result, with the passage from the paper that supports it (step 4.5)."""
    statement: str = Field(description="one key result, in plain words")
    quote: str | None = Field(default=None, description="exact passage copied from the paper text that supports it")


class PaperSummary(BaseModel):
    """What the LLM returns for ONE paper (from the full text if we have it, else the abstract)."""
    tldr: str = Field(description="one plain-English sentence with the main result")
    objective: str = Field(description="what the study set out to find")
    methods: str = Field(description="design, participants (how many, who), what was measured and how")
    key_findings: list[Finding] = Field(min_length=1, max_length=5)
    limitations: list[str] = Field(default_factory=list,
                                   description="limitations the authors themselves state; empty if none")
    why_relevant: str = Field(description="one sentence on how the paper relates to the research brief")

    @field_validator("key_findings", mode="before")
    @classmethod
    def _old_format(cls, value):
        """Summaries saved before step 4.5 stored findings as plain strings: keep them readable."""
        return [{"statement": v} if isinstance(v, str) else v for v in value or []]


class SummarizedPaper(BaseModel):
    """A summary plus what CODE knows about it: what it was based on, and any warnings."""
    summary: PaperSummary | None             # None when there was nothing to summarise
    based_on: Literal["full text", "abstract", "title only"]
    flags: list[str] = Field(default_factory=list)


class CitationLink(BaseModel):
    """One selected paper of a topic citing another (the paper map's grey arrows)."""
    citing: int                              # paper id
    cited: int                               # paper id


class CitationLinks(BaseModel):
    """Who cites whom among a topic's selected papers (OpenAlex reference lists). `checked` = papers whose
    reference list could be read (no OpenAlex id: not checked); `available` is False when OpenAlex failed."""
    links: list[CitationLink] = Field(default_factory=list)
    checked: int = 0
    available: bool = True
