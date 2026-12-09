"""Research ideas: new studies the topic's papers point to, each with a guide on how to do it.

    EvidenceItem   one numbered fact the ideas must point at (G1 gap, L1 shared limitation, C1 disagreement,
                   A1 agreement, R1 result only one paper reports, F1 the authors' own "future research should ...")
    IdeaDraft      what the LLM proposes for ONE idea (it may only point at evidence ids, never invent them)
    ResearchIdea   the idea after code's checks, plus the guide CODE built and the similar published work found
    TopicIdeas     everything for one topic (stored in topic_syntheses.ideas)
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# agreement (9 Dec 2026): a question several papers answer the same way, the only kind besides a disagreement that
# can be pooled (Docker topic 8: three remittance -> consumption estimates agreed, yet pooling had nothing to cite)
EvidenceKind = Literal["gap", "limitation", "disagreement", "agreement", "single_study", "future_work"]
IdeaKind = Literal["replicate", "resolve_disagreement", "new_population", "longer_study", "better_method",
                   "pool_evidence", "new_question"]
# time_series + policy_analysis (9 Dec 2026): economics and policy questions (trade, treaties, prices) got a
# "prospective cohort" with "record who drops out" for a 2015 border blockade (topic 7, Docker)
IdeaDesign = Literal["randomized_trial", "crossover_trial", "cohort", "cross_sectional", "lab_experiment",
                     "systematic_review", "meta_analysis", "benchmark", "qualitative", "time_series",
                     "policy_analysis", "other"]


class EvidenceItem(BaseModel):
    """One fact from the topic, found by CODE, with an id the LLM must cite."""
    id: str                                        # G1, L1, C1, R1, F1 ...
    kind: EvidenceKind
    text: str
    papers: list[int] = Field(default_factory=list)   # paper ids it comes from (empty: the whole topic, e.g. a gap)
    quote: str | None = None                       # the paper's exact words (future work, single-study result)


class IdeaDraft(BaseModel):
    """What the LLM proposes for one new study."""
    title: str = Field(description="short name for the study, under 12 words")
    question: str = Field(description="ONE testable research question")
    kind: IdeaKind = Field(description="what the study does for the evidence")
    based_on: list[str] = Field(min_length=1, description="ids of the evidence items it builds on, e.g. ['G1','C2']")
    population: str = Field(description="who or what to study")
    intervention: str = Field(description="what is changed, given or compared (the factor)")
    comparison: str = Field(description="what it is compared with (control, other condition, other group)")
    outcomes: list[str] = Field(min_length=1, max_length=5, description="what to measure")
    design: IdeaDesign = Field(description="the study design that best answers the question")
    why: str = Field(description="1-2 sentences: which evidence items make this study needed")
    search_query: str = Field(description="4-8 keywords to search the literature for this exact study")


class IdeaDrafts(BaseModel):
    ideas: list[IdeaDraft] = Field(default_factory=list, max_length=6)


class SimilarWork(BaseModel):
    """A published paper that looks like the proposed study (found by search, scored by a local cross-encoder)."""
    title: str
    year: int | None = None
    doi: str | None = None
    url: str | None = None
    similarity: float                              # cross-encoder score (idea question vs title + abstract)
    in_topic: bool = False                         # one of the topic's own selected papers


class GuideStep(BaseModel):
    title: str
    detail: str


class SampleSize(BaseModel):
    """A sample size computed by CODE from an effect size a linked paper reports (never by the LLM)."""
    per_group: int | None = None                   # None: could not be computed (see note)
    total: int | None = None
    effect_size: float | None = None               # the |d| or |g| used
    source: str | None = None                      # in-text citation of the paper the effect size comes from
    note: str


class IdeaGuide(BaseModel):
    """How to do the study: built by CODE from design templates and the linked papers' counted facts."""
    design_label: str
    reporting_guideline: str | None = None         # CONSORT, PRISMA, STROBE ...
    steps: list[GuideStep] = Field(default_factory=list)
    from_papers: list[str] = Field(default_factory=list)       # counted facts: typical n, durations, designs
    outcomes_measured: list[str] = Field(default_factory=list)  # what the linked papers measured (reuse methods)
    report_checklist: list[str] = Field(default_factory=list)   # what most studies here did NOT report
    sample_size: SampleSize | None = None
    reading: list[int] = Field(default_factory=list)            # paper ids to read first, most trusted first


class ResearchIdea(IdeaDraft):
    """An idea that passed code's checks, with its guide and any similar published work."""
    guide: IdeaGuide
    similar: list[SimilarWork] = Field(default_factory=list)
    possibly_done: bool = False                    # a found paper is very close to this exact study
    novelty_checked: bool = False                  # False: the search failed or is switched off
    flags: list[str] = Field(default_factory=list)


class TopicIdeas(BaseModel):
    """A topic's research ideas (stored in topic_syntheses.ideas)."""
    version: str
    created_at: datetime
    evidence: list[EvidenceItem] = Field(default_factory=list)
    ideas: list[ResearchIdea] = Field(default_factory=list)
    dropped: int = 0                               # ideas the checks removed
    flags: list[str] = Field(default_factory=list)
