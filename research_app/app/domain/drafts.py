"""The draft writer (Write tab)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.chat import AnswerPart


# ---------- Draft writer (STORM-style: brief -> perspectives -> outline -> sections -> checks -> polish) ----------

DraftType = Literal["literature_review", "explainer", "research_proposal", "policy_brief"]
DraftAudience = Literal["general", "students", "experts"]
DraftLength = Literal["short", "medium", "long"]
DraftDepth = Literal["quick", "deep"]            # deep = perspective questions answered first, in batches, from retrieved passages
CitationStyle = Literal["apa", "mla", "harvard"]
DraftStatus = Literal["outlining", "outline_ready", "writing", "done", "failed"]


class DraftBrief(BaseModel):
    """What the user wants written (step 1). Fixed choices keep every draft within free-tier limits."""
    type: DraftType = "literature_review"
    audience: DraftAudience = "students"
    length: DraftLength = "medium"
    depth: DraftDepth = "quick"
    citation_style: CitationStyle = "apa"
    focus: str | None = Field(default=None, max_length=300, description="optional angle, e.g. 'effects in women'")


class PerspectiveQuestion(BaseModel):
    """One question from one viewpoint (deep mode), and its CHECKED answer (batched draft call)."""
    perspective: str                 # "clinician", "skeptical methodologist", ...
    question: str
    answer: str = ""                 # plain text of the checked answer ("" = not answered)
    answered: bool = False
    chunk_ids: list[int] = Field(default_factory=list)   # passages the answer cites (become section evidence)


class OutlineSection(BaseModel):
    """One section of the outline; the user may rename, reorder, delete or add sections before writing."""
    key: str = Field(max_length=20)                       # stable id ("s1"); a new section from the UI: "new-..."
    heading: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=500)         # what the section should do
    points: list[str] = Field(default_factory=list, max_length=8)      # key points to cover
    paper_ids: list[int] = Field(default_factory=list)    # papers assigned to it (empty = search all papers)


class DraftOutline(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    sections: list[OutlineSection] = Field(min_length=1, max_length=12)


class DraftPart(AnswerPart):
    """One sentence of the draft. A claim cites a passage whose quote and numbers code checked (like Ask);
    a transition is a short linking sentence with no facts or numbers of its own (no citation needed)."""
    kind: Literal["claim", "transition"] = "claim"


class DraftSection(BaseModel):
    key: str
    heading: str
    parts: list[DraftPart] = Field(default_factory=list)
    removed: int = 0                 # sentences dropped: they still failed the check after one rewrite


class DraftStats(BaseModel):
    sentences: int = 0
    checked: int = 0                 # claims that passed every check
    flagged: int = 0                 # claims kept but marked (shown with their flags, never hidden)
    removed: int = 0
    rewritten: int = 0
    papers_cited: int = 0
    papers_uncited: list[int] = Field(default_factory=list)   # topic papers the draft never cites


class DraftInfo(BaseModel):
    id: int
    topic_id: int
    status: DraftStatus
    brief: DraftBrief
    title: str | None = None
    perspectives: list[PerspectiveQuestion] = Field(default_factory=list)
    outline: DraftOutline | None = None
    lead: list[DraftPart] = Field(default_factory=list)       # the summary paragraph at the top (polish step)
    sections: list[DraftSection] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)      # the cited papers, in brief.citation_style
    stats: DraftStats = Field(default_factory=DraftStats)
    job_id: int | None = None        # the job working on it now (or last)
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class DraftSummary(BaseModel):
    """One row of a topic's drafts list."""
    id: int
    topic_id: int
    status: DraftStatus
    type: DraftType
    title: str | None = None
    created_at: datetime
    updated_at: datetime
