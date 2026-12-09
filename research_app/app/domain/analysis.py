"""Per-paper analysis and reading, connections between papers, and research gaps (milestone 5)."""

from typing import Literal

from pydantic import BaseModel, Field

from app.domain.papers import Finding, PaperSummary


# ---------- Paper analysis (milestone 5) ----------

Direction = Literal["increase", "decrease", "no difference", "association", "other"]
FactValue = Literal["yes", "no", "not reported", "not applicable"]


class Claim(BaseModel):
    """One result of a study, written so it can be compared with other papers' results."""
    outcome: str = Field(description="what was measured, e.g. 'long head EMG amplitude'")
    factor: str = Field(description="what was varied or compared, e.g. 'narrow vs wide grip' or "
                                    "'training (before vs after)'")
    population: str = Field(description="who or what was studied, e.g. '10 healthy young men'")
    direction: Direction = Field(description="how the outcome changed with the factor")
    magnitude: str | None = Field(default=None, description="size as reported, e.g. '+18.5%', 'p < 0.05'")
    quote: str = Field(description="exact passage from the paper that states this result")


class Fact(BaseModel):
    value: FactValue
    quote: str | None = Field(default=None, description="exact passage that shows it (needed for 'yes')")


class Appraisal(BaseModel):
    """How the study was done: the facts a quality checklist asks for (scored by code in 5.2)."""
    sample_size: int | None = Field(description="number of participants/subjects analysed; null if not applicable")
    sample_size_quote: str | None = None
    sex: Literal["male", "female", "mixed", "not reported", "not applicable"]
    duration: Literal["single session", "under 3 months", "3 months or more", "not applicable", "not reported"]
    control_group: Fact = Field(description="a control or comparison group/condition")
    randomized: Fact = Field(description="participants or conditions randomly assigned/ordered")
    blinded: Fact = Field(description="participants or assessors blinded")
    statistics_reported: Fact = Field(description="statistical tests with p-values or confidence intervals")
    effect_sizes: Fact = Field(description="effect sizes reported (e.g. Cohen's d, eta squared)")
    conflicts_declared: Fact = Field(description="a conflict-of-interest / competing-interests statement")
    data_available: Fact = Field(description="data or code availability statement")


class PaperAnalysis(BaseModel):
    """What the LLM returns for ONE paper (step 5.1)."""
    # 0 allowed: a paper with no result of its own. Forced to give one, the model wrote a placeholder claim
    # ("not reported -> not reported", 26 Nov 2026, Lyons et al. 2023); code also drops such claims (analysis_service)
    claims: list[Claim] = Field(min_length=0, max_length=6)
    appraisal: Appraisal


class AnalyzedPaper(BaseModel):
    """The analysis plus what CODE found when checking it."""
    analysis: PaperAnalysis
    based_on: Literal["full text", "abstract"]
    flags: list[str] = Field(default_factory=list)


# ---------- One reading per paper: summary + analysis in ONE call (cost cut, 26 Nov 2026) ----------

NO_RESULT = "no result of its own reported"     # the summary's only finding when a paper states no result itself

class ReadClaim(Claim):
    """A claim plus one plain sentence: the summary's key findings are built from the SAME results, so the model
    copies each quote once instead of twice."""
    statement: str = Field(description="the result in one plain-English sentence, e.g. 'Narrow grip increased "
                                       "long head EMG by 18.5% compared with wide grip'")


class PaperReading(BaseModel):
    """What the LLM returns for ONE paper when the summary and the analysis are asked in one call.
    No research brief goes in, so it is a property of the PAPER (reusable by every topic)."""
    tldr: str = Field(description="one plain-English sentence with the main result")
    objective: str = Field(description="what the study set out to find")
    methods: str = Field(description="design, participants (how many, who), what was measured and how")
    claims: list[ReadClaim] = Field(min_length=0, max_length=6)
    limitations: list[str] = Field(default_factory=list,
                                   description="limitations the authors themselves state; empty if none")
    appraisal: Appraisal

    def to_summary(self) -> PaperSummary:
        """The old summary shape, built by CODE: key findings = the first 4 claims (same quotes).
        why_relevant stays empty: the screening reason already says why the paper is in a topic."""
        findings = [Finding(statement=c.statement, quote=c.quote) for c in self.claims[:4]]
        return PaperSummary(tldr=self.tldr, objective=self.objective, methods=self.methods,
                            key_findings=findings or [Finding(statement=NO_RESULT)],
                            limitations=self.limitations, why_relevant="")

    def to_analysis(self) -> PaperAnalysis:
        return PaperAnalysis(claims=[Claim(**c.model_dump(exclude={"statement"})) for c in self.claims],
                             appraisal=self.appraisal.model_copy(deep=True))


class BatchedReading(PaperReading):
    """One paper's reading inside a batch of abstract-only papers (Read v2): the same fields plus its id."""
    id: int = Field(description="the paper's id exactly as given in its <paper id=...> tag")


class ReadingBatch(BaseModel):
    results: list[BatchedReading]


# ---------- Connections between papers (step 5.3) ----------

Stance = Literal["supports", "opposes", "no effect"]
Relation = Literal["agree", "contradict", "mixed"]


class GroupMember(BaseModel):
    claim_id: str = Field(description="id of a claim from the list, e.g. 'P3.C2'")
    stance: Stance = Field(description="how this claim answers the group's question")


class ClaimGroup(BaseModel):
    """What the LLM proposes: claims from different papers that answer one question."""
    question: str = Field(description="ONE yes/no question every member answers (name the factor and the outcome)")
    members: list[GroupMember] = Field(min_length=2)
    finding: str = Field(description="one sentence: what these papers say together")
    why_differ: str | None = Field(default=None, description="if the papers disagree: the most likely reasons, "
                                   "using only differences shown in the data")


class Connections(BaseModel):
    """What the LLM returns for a whole topic (step 5.3)."""
    groups: list[ClaimGroup] = Field(default_factory=list, max_length=8)


class ConnectionMember(BaseModel):
    paper: int                      # the caller's key for the paper (e.g. its database id)
    claim: int                      # index of the claim in that paper's analysis (0-based)
    stance: Stance
    claim_snapshot: Claim | None = None     # the claim as it was when connected (survives a re-analysis)


class Connection(BaseModel):
    """A CHECKED group: the relation is computed by code, members point at real papers and claims."""
    question: str
    relation: Relation
    finding: str
    why_differ: str | None = None
    members: list[ConnectionMember]


# ---------- Research gaps (step 5.4) ----------

class GapWriteUp(BaseModel):
    """What the LLM writes from the counted facts (it may not add gaps or numbers)."""
    summary: str = Field(description="2-4 sentences: what the evidence base is missing, using ONLY the facts given")
    next_studies: list[str] = Field(default_factory=list, max_length=4,
                                    description="concrete study ideas that would fill these gaps")


class SynthesisAnswer(BaseModel):
    """Connections + the gap write-up from ONE call (SYNTHESIS_ONE_CALL): the two answers side by side; code checks
    each exactly as it checks the separate calls' answers."""
    gaps: GapWriteUp = Field(description="TASK 1: the write-up of the counted gaps")
    groups: list[ClaimGroup] = Field(default_factory=list, max_length=8,
                                     description="TASK 2: the groups of comparable claims")


class SharedLimitation(BaseModel):
    theme: str                       # e.g. "small sample"
    papers: list[str]                # in-text citations of the papers whose authors admit it


class EvidenceGaps(BaseModel):
    """What this body of evidence is missing: found by code, optionally written up by the LLM."""
    n_papers: int
    gaps: list[str]
    notes: list[str] = Field(default_factory=list)   # about what THIS APP could read, not gaps in the research
    shared_limitations: list[SharedLimitation] = Field(default_factory=list)
    papers_with_limitations: int = 0
    write_up: GapWriteUp | None = None
    flags: list[str] = Field(default_factory=list)
