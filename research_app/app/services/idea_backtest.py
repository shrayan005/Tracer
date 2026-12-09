"""
Ideas backtest (8 Dec 2026): if we only knew the literature up to year Y, would the Ideas step propose studies that
real researchers went on to publish after Y?

    1 past       CODE   OpenAlex search with a date cutoff (to_publication_date Y-12-31), checked again in code;
                        the local cross-encoder keeps the papers closest to the case question       0 LLM calls
    2 evidence   CODE   a time-frozen evidence list from those papers' ABSTRACTS: the authors' future-work
                        sentences [F], one result sentence per paper [R], counted gaps [G]           0 LLM calls
    3 ideas      LLM    the real Ideas prompt + code checks (IdeaService.build_prompt / checked)      1 call
    3b baseline  CODE   what an expert would predict without the Ideas step: pool the trials in a meta-analysis,
                        and one step up the design ladder for the top past papers (survey -> cohort -> randomised
                        trial; a trial -> a longer, larger trial)                                    0 LLM calls
    3c ungrounded LLM   the same model asked for studies with NO evidence (question only): what the evidence adds.
                        It has the same leakage as the ideas, so ideas vs ungrounded is a fair pair  1 call
    4 future     CODE   per idea, OpenAlex for papers published in (Y, Y + horizon] with the idea's own
                        search_query; leaks removed (below); the cross-encoder keeps the 3 closest  0 LLM calls
    5 judge      LLM    optional, all arms shuffled (so it can't tell them apart), at most JUDGE_MAX_STUDIES
                        studies a call: does each later paper carry out the proposed study? STRICT (9 Dec 2026): a
                        match needs carries_out AND same question, population and design, a quote of >= 6 words
                        from the ABSTRACT that is not just the title (grounding.quote_found), AND code must find
                        the idea's design in the abstract (DESIGN_MARKERS). Rejections keep their reason. 1-2 calls
                        Judge off: a match is a cross-encoder score >= the "close published work" line (a hint).

Leakage guards (the model may have READ the "future" papers in training):
    a  a later paper that IS one of the past papers (same DOI / OpenAlex id / title: a preprint published later),
       or that a past paper CITES (it existed before Y), is removed before scoring
    b  an idea that names a year after Y, or the surname of an author of its later papers who is not an author of
       a past paper, is FLAGGED; the metrics are also given without flagged ideas (hit_rate_clean)
    c  the scorecard says which model made the ideas and that its training data probably ends after Y: no code can
       remove what the model knows, so a hit is an upper bound
"""

import asyncio
import random
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from app.common.logging import get_logger
from app.domain.errors import AllProvidersBusy, SourceError
from app.domain.ideas import EvidenceItem, IdeaDraft, IdeaDrafts
from app.domain.papers import FieldFamily, PaperRecord
from app.services.grounding import quote_found
from app.services.idea_evidence import MAX_FUTURE, MAX_SINGLE, SENTENCE_END, future_sentences

log = get_logger(__name__)

PAST_PER_QUERY = 25       # OpenAlex results per case query (before the cutoff)
PAST_PAPERS = 15          # papers the evidence is built from (closest to the question, cross-encoder)
FUTURE_RESULTS = 25       # OpenAlex results per idea (after the cutoff)
CANDIDATES = 3            # later papers kept per idea (cross-encoder top 3) = k of precision@k
MIN_QUOTE_WORDS = 6       # a judge quote shorter than this proves nothing ("caffeine improved performance")
JUDGE_PURPOSE = "ideas_backtest_judge"
JUDGE_MAX_STUDIES = 6     # studies per judge call (Groq free: 8k tokens a minute, so one call must stay well below)
JUDGE_ABSTRACT_CHARS = 700
TITLE_SHARE = 0.7         # a quote whose words are mostly the title's is the title, not evidence of the study
ARMS = ("grounded", "ungrounded", "baseline")

# Words an abstract uses for a design (code's check of the judge's "same design"). Designs without markers
# ("other") rely on the judge alone.
DESIGN_MARKERS: dict[str, str] = {
    "randomized_trial": r"randomi[sz]|\bRCT\b|randomly (assigned|allocated)|controlled trial",
    "crossover_trial": r"cross-?over",
    "cohort": r"\bcohort|prospective|longitudinal|follow(ed)?[- ]up|\bfollowed\b|retrospective",
    "cross_sectional": r"cross-?sectional|survey|questionnaire",
    "systematic_review": r"systematic(ally)? review|scoping review|review of (the )?literature",
    "meta_analysis": r"meta-?analy",
    "lab_experiment": r"experiment|in vitro|laboratory|exposed|exposure",
    "benchmark": r"benchmark|dataset|evaluat|outperform|\bBLEU\b|accuracy",
    "qualitative": r"interview|focus group|qualitative|thematic",
}
# One step up the evidence ladder: what the next study on a paper usually is (the heuristic baseline).
NEXT_DESIGN: dict[str, str] = {"cross_sectional": "cohort", "cohort": "randomized_trial", "qualitative": "cohort",
                               "lab_experiment": "randomized_trial", "crossover_trial": "randomized_trial",
                               "randomized_trial": "randomized_trial", "systematic_review": "meta_analysis",
                               "meta_analysis": "randomized_trial", "benchmark": "benchmark"}
DESIGN_WORDS: dict[str, str] = {"randomized_trial": "randomized controlled trial", "cohort": "prospective cohort",
                                "meta_analysis": "meta-analysis", "benchmark": "benchmark evaluation"}

RESULT = re.compile(r"\b(significantly|increased|decreased|improved|reduced|associated with|outperform\w*|"
                    r"higher|lower|greater|no (significant )?(difference|effect))\b", re.IGNORECASE)
YEAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
ET_AL = re.compile(r"\b([A-Z][A-Za-z'-]{2,}) et al\b")
WORD = re.compile(r"[a-z][a-z-]{2,}")
STOPWORDS = set("""a about above after again against all also among an and any are as at be because been before being
below between both but by can could did do does doing during each few for from further had has have having here how
however if in into is it its itself more most no nor not of off on once only or other our out over own same should so
some such than that the their them then there these they this those through to too under until up very was we were what
when where which while who whom why will with within would you your
study studies result results effect effects using used use based method methods data analysis participants significant
significantly group groups compared between among found showed show shows suggest suggests paper research review
aim aimed objective conclusion conclusions background purpose findings evidence present current new two three one
however may might well associated increase increased decrease decreased reduced improved
higher lower total mean""".split())

# Gaps code can count in abstracts, per field: (pattern, what is rarely mentioned). Fields without a table: no G items.
GAP_PATTERNS: dict[str, list[tuple[str, str]]] = {
    "biomedical": [(r"randomi[sz]ed", "a randomised design"), (r"\b(women|female)", "women or female participants"),
                   (r"\b(older|elderly|aged \d)", "older adults"), (r"(long-term|follow-up|months)", "a follow-up")],
    "sport_biomechanics": [(r"randomi[sz]ed", "a randomised design"), (r"\b(women|female)", "female athletes"),
                           (r"(injur)", "injury outcomes"), (r"(long-term|weeks|months)", "a training period")],
    "cs": [(r"(open[- ]source|code is available|github)", "released code"),
           (r"(real[- ]world|deployment|in the wild)", "a real-world evaluation"),
           (r"(benchmark|baseline)", "a comparison with baselines")],
}


# ---------- options, cases, budget ----------

class BacktestCase(BaseModel):
    """One backtest case (evals/gold/ideas_backtest.yaml)."""
    name: str
    question: str                                  # the research brief the ideas are asked for
    queries: list[str] = Field(min_length=1)       # OpenAlex searches for the past papers
    field_family: FieldFamily = "general"
    field: str = ""                                # human label: "education", "machine translation" ...
    cutoff: int                                    # the last year whose papers may be used
    horizon: int = 5                               # later papers searched in (cutoff, cutoff + horizon]
    split: Literal["dev", "holdout"] = "dev"
    note: str = ""


@dataclass
class BacktestOptions:
    cutoff: int | None = None      # override every case's cutoff year
    horizon: int | None = None     # override every case's horizon
    max_ideas: int = 5
    judge: bool = True
    ungrounded: bool = True        # the no-evidence LLM arm (1 call per case)
    budget: int = 20               # LLM calls at most for the whole run (free tiers!)
    papers: int = PAST_PAPERS


class CallBudget:
    """At most `limit` LLM calls (one complete_structured each; the gateway's own retries are not counted)."""

    def __init__(self, limit: int):
        self.limit, self.used = max(0, limit), 0

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


MAX_BUSY_WAIT_S = 90.0


async def patient(call, *, wait_max: float = MAX_BUSY_WAIT_S):
    """Run an LLM call; if every provider is at a short per-minute limit, wait it out once and try again.
    Free tiers (Groq: 8k tokens a minute) make back-to-back cases hit this; a daily limit (free_in None) still fails."""
    try:
        return await call()
    except AllProvidersBusy as e:
        if e.free_in is None or e.free_in > wait_max:
            raise
        log.info("providers busy, waiting %.0f s before one retry", e.free_in + 2)
        await asyncio.sleep(e.free_in + 2)
        return await call()


# ---------- what is scored ----------

@dataclass
class Candidate:
    """A later paper for one idea."""
    work: PaperRecord
    score: float                                   # cross-encoder: idea question vs title + abstract
    verdict: str | None = None                     # carries_out / related / unrelated (None: not judged)
    quote: str = ""
    quote_ok: bool | None = None                   # the judge's quote is in the abstract (checked by code)
    reason: str = ""
    rejected: str = ""                             # why code did not count the judge's carries_out
    match: bool = False                            # set by code: a checked carries_out (or the local line)


@dataclass
class ScoredIdea:
    arm: str                                       # grounded / baseline
    idea: IdeaDraft
    cutoff: int
    candidates: list[Candidate] = field(default_factory=list)
    excluded: int = 0                              # later papers removed as leaks (guard a)
    leak_flags: list[str] = field(default_factory=list)      # guard b
    search_failed: bool = False

    @property
    def matches(self) -> list[Candidate]:
        return [c for c in self.candidates if c.match]

    @property
    def hit(self) -> bool:
        return bool(self.matches)

    @property
    def years_to_first(self) -> int | None:
        years = [c.work.year for c in self.matches if c.work.year]
        return min(years) - self.cutoff if years else None


@dataclass
class CaseResult:
    case: str
    cutoff: int
    horizon: int
    papers: int = 0
    evidence: list[EvidenceItem] = field(default_factory=list)
    ideas: list[ScoredIdea] = field(default_factory=list)
    judged: bool = False
    notes: list[str] = field(default_factory=list)
    skipped: str | None = None


# ---------- pure helpers ----------

def norm_title(title: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def identity_keys(w: PaperRecord) -> set[str]:
    """Every key one paper can be recognised by: DOI, OpenAlex id, normalised title."""
    keys = {f"doi:{w.doi}" if w.doi else "", f"oa:{w.openalex_id}" if w.openalex_id else "",
            f"t:{norm_title(w.title)}" if norm_title(w.title) else ""}
    return keys - {""}


def in_years(w: PaperRecord, first: int | None, last: int | None) -> bool:
    """Published in [first, last] (None: open end). A paper without a year never passes a date filter."""
    if w.year is None:
        return first is None and last is None
    return (first is None or w.year >= first) and (last is None or w.year <= last)


def surname(author: str) -> str:
    return author.replace(",", " ").split()[-1] if author.strip() else ""


def paper_label(w: PaperRecord) -> str:
    first = surname(w.authors[0]) if w.authors else "Anonymous"
    return f"{first}{' et al.' if len(w.authors) > 1 else ''} {w.year or 'n.d.'}"


def keywords(text: str, top: int = 6, skip: set[str] | None = None) -> list[str]:
    counts = Counter(t for t in WORD.findall(text.lower()) if t not in STOPWORDS and t not in (skip or set()))
    return [w for w, _ in counts.most_common(top)]


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_END.split(" ".join((text or "").split())) if s.strip()]


def frozen_evidence(papers: list[PaperRecord], field_family: str) -> list[EvidenceItem]:
    """The evidence list from the past papers' abstracts only (code, no LLM). papers: most relevant first;
    an item's `papers` are positions in that list (1-based)."""
    items: list[EvidenceItem] = []
    abstracts = [(i, p) for i, p in enumerate(papers, 1) if p.abstract]
    n = len(abstracts)
    for pattern, label in GAP_PATTERNS.get(field_family, []) if n >= 3 else []:
        count = sum(bool(re.search(pattern, p.abstract, re.IGNORECASE)) for _, p in abstracts)
        if count <= n / 3:                     # gap_service's rule: a third or fewer mention it
            items.append(EvidenceItem(id=f"G{sum(i.kind == 'gap' for i in items) + 1}", kind="gap",
                                      text=f"Only {count} of {n} abstracts mention {label}."))
    singles = 0
    for i, p in abstracts:
        if singles >= MAX_SINGLE:
            break
        hit = next((s for s in sentences(p.abstract) if 40 <= len(s) <= 400 and RESULT.search(s)), None)
        if hit:
            singles += 1
            items.append(EvidenceItem(id=f"R{singles}", kind="single_study", papers=[i], quote=hit,
                                      text=f"A result {paper_label(p)} reports (abstract): \"{hit}\""))
    future = 0
    for i, p in abstracts:
        for s in future_sentences([p.abstract]):
            if future >= MAX_FUTURE:
                break
            future += 1
            items.append(EvidenceItem(id=f"F{future}", kind="future_work", papers=[i], quote=s,
                                      text=f"{paper_label(p)} suggests: \"{s}\""))
    return items


def paper_design(text: str) -> str | None:
    """The design an abstract names (the most specific first), None: none found."""
    for design in ("meta_analysis", "systematic_review", "crossover_trial", "randomized_trial", "cohort",
                   "cross_sectional", "qualitative", "benchmark", "lab_experiment"):
        if re.search(DESIGN_MARKERS[design], text or "", re.IGNORECASE):
            return design
    return None


def baseline_ideas(question: str, papers: list[PaperRecord], n: int, field_family: str = "general") -> list[IdeaDraft]:
    """What an expert would predict without the Ideas step (code, no LLM): pool the trials in a meta-analysis when
    there are some, then one step up the design ladder for the past papers, most relevant first. Falls back to the
    authors' own future-work sentences."""
    if n <= 0:
        return []
    asked = keywords(question, top=8)
    designs = [paper_design(p.abstract or "") for p in papers]
    out: list[IdeaDraft] = []
    trials = sum(d in ("randomized_trial", "crossover_trial") for d in designs)
    if trials >= 3 and field_family != "cs":
        out.append(_baseline(f"Meta-analysis: {question[:60]}", f"Pooled across trials: {question}", "meta_analysis",
                             " ".join(asked[:4] + ["meta-analysis"]), "pool_trials", "the populations of the trials"))
    seen: set[str] = set()
    for p, d in zip(papers, designs):
        if len(out) >= n:
            break
        nxt = NEXT_DESIGN.get(d or "", "benchmark" if field_family == "cs" else "randomized_trial")
        topic = " ".join(keywords(p.title or "", top=5))
        if not topic or topic in seen:
            continue
        seen.add(topic)
        longer = " (longer and larger)" if d == nxt else ""
        out.append(_baseline(f"{DESIGN_WORDS.get(nxt, nxt.replace('_', ' '))}{longer}: {(p.title or '')[:60]}",
                             f"A {nxt.replace('_', ' ')}{longer} of what {paper_label(p)} studied: {p.title}", nxt,
                             " ".join(keywords(p.title or "", top=4) + [DESIGN_WORDS.get(nxt, nxt.replace('_', ' '))]),
                             "design_step", f"as in {paper_label(p)}"))
    for p in papers:
        for sent in future_sentences([p.abstract or ""], limit=1):
            if len(out) < n:
                query = " ".join(asked[:3] + keywords(sent, top=4, skip=set(asked)))
                out.append(_baseline(f"Future work: {sent[:70]}", sent, "other", query, "future_work", "as in the papers"))
    return out[:n]


def _baseline(title: str, question: str, design: str, query: str, how: str, population: str) -> IdeaDraft:
    return IdeaDraft(title=title, question=question, kind="new_question", based_on=[how], population=population,
                     intervention="as in the question", comparison="as in the papers", outcomes=["as in the papers"],
                     design=design, why=f"baseline ({how})", search_query=query)


UNGROUNDED = """Propose up to {n} new research studies on this question: {question}
Field: {field}. Use only what you know about this field up to the end of {cutoff}; do not use later work.
For every study give the fields asked for. Put ["none"] in based_on (there is no evidence list)."""


def idea_text(idea: IdeaDraft) -> str:
    return " ".join([idea.title, idea.question, idea.population, idea.intervention, idea.comparison,
                     " ".join(idea.outcomes), idea.why, idea.search_query])


def leak_flags(idea: IdeaDraft, cutoff: int, later_authors: set[str], past_authors: set[str]) -> list[str]:
    """Guard b: does the idea name something it could only know from after the cutoff?"""
    text = idea_text(idea)
    flags = [f"names the year {y}, after the cutoff {cutoff}" for y in sorted({int(m) for m in YEAR.findall(text)})
             if y > cutoff]
    named = {m for m in ET_AL.findall(text) if m not in past_authors}
    flags += [f"names \"{m} et al.\" (not an author of a past paper)" for m in sorted(named)]
    words = set(re.findall(r"\b[A-Z][A-Za-z'-]{3,}\b", text))
    later_only = (later_authors - past_authors) & (words - named)
    flags += [f"names {a}, an author of a later paper" for a in sorted(later_only)]
    return flags


def split_leaks(works: list[PaperRecord], past_keys: set[str]) -> tuple[list[PaperRecord], int]:
    """Guard a: drop later papers that are a past paper or that a past paper cites."""
    kept = [w for w in works if not identity_keys(w) & past_keys]
    return kept, len(works) - len(kept)


def check_quote(quote: str, work: PaperRecord) -> bool:
    """The judge's quote must be the ABSTRACT's own words, at least MIN_QUOTE_WORDS long, and not mostly the title
    (a title says what a paper is about, not that it ran the proposed study)."""
    words = WORD.findall((quote or "").lower())
    if len((quote or "").split()) < MIN_QUOTE_WORDS or not work.abstract or not quote_found(quote, work.abstract):
        return False
    title = set(WORD.findall((work.title or "").lower()))
    return not words or sum(w in title for w in words) / len(words) < TITLE_SHARE


def design_found(design: str, work: PaperRecord) -> bool:
    """Code's check of "same design": the abstract names the idea's design (no markers for it: True)."""
    pattern = DESIGN_MARKERS.get(design)
    return pattern is None or bool(re.search(pattern, work.abstract or "", re.IGNORECASE))


def arm_metrics(ideas: list[ScoredIdea], k: int = CANDIDATES) -> dict[str, float]:
    """hit_rate: ideas with >= 1 match · precision_at_k: matches among the top k later papers (k fixed, missing
    papers count as misses) · years_to_first: median years from the cutoff to the first match (hits only) ·
    leak_flagged / hit_rate_clean: guard b."""
    n = len(ideas)
    clean = [i for i in ideas if not i.leak_flags]
    years = [i.years_to_first for i in ideas if i.years_to_first is not None]
    return {"ideas": n,
            "hit_rate": _rate(sum(i.hit for i in ideas), n),
            "precision_at_k": round(statistics.mean(sum(c.match for c in i.candidates[:k]) / k for i in ideas), 3)
            if n else 0.0,
            "years_to_first": float(statistics.median(years)) if years else 0.0,
            "leak_flagged": n - len(clean),
            "hit_rate_clean": _rate(sum(i.hit for i in clean), len(clean))}


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 3) if whole else 0.0


# ---------- the judge ----------

class CandidateVerdict(BaseModel):
    study: int = Field(description="number of the proposed study")
    paper: int = Field(description="number of the later paper under that study")
    verdict: Literal["carries_out", "related", "unrelated"]
    same_question: bool = Field(False, description="it answers the same main question")
    same_population: bool = Field(False, description="it studies the same kind of population or material")
    same_design: bool = Field(False, description="it uses the proposed design (or a stronger one of the same kind)")
    quote: str = Field("", description="for carries_out: exact words copied from that paper's ABSTRACT (not its "
                                       "title) that show it ran this study with this design; otherwise empty")
    reason: str = Field(description="one short sentence")


class BacktestVerdicts(BaseModel):
    verdicts: list[CandidateVerdict] = Field(default_factory=list)


JUDGE = """You check whether later papers carried out proposed research studies. Be strict.
For EVERY later paper under a study give one verdict:
- carries_out: the paper substantially did THIS study: the same main question AND a comparable design (same kind
  of population, same factor or intervention, same kind of comparison or analysis). A review or meta-analysis counts
  only if the proposed study is itself a review or meta-analysis.
- related: same topic, but a different question, population or design.
- unrelated: anything else.
Also answer same_question, same_population and same_design for every paper (true only when clearly so).
For carries_out, copy into "quote" exact words from that paper's ABSTRACT (at least 6 words) that show it ran this
study with this design, e.g. the sentence that says who was randomised to what. The title does not count. Do not
paraphrase: the quote is checked word for word. When unsure, say related.

{studies}"""


def judge_prompt(ideas: list[ScoredIdea], order: list[int]) -> str:
    blocks = []
    for n, i in enumerate(order, 1):
        s = ideas[i]
        papers = "\n".join(f"    [{k}] {c.work.title} ({c.work.year}): "
                           f"{(c.work.abstract or 'no abstract')[:JUDGE_ABSTRACT_CHARS]}"
                           for k, c in enumerate(s.candidates, 1))
        i = s.idea
        blocks.append(f"Study {n}: {i.question}\n  population: {i.population}; factor: {i.intervention}; compared "
                      f"with: {i.comparison}; design: {i.design.replace('_', ' ')}\n{papers}")
    return JUDGE.format(studies="\n\n".join(blocks))


def apply_verdicts(ideas: list[ScoredIdea], order: list[int], verdicts: BacktestVerdicts) -> list[str]:
    """Write the judge's verdicts onto the candidates; a carries_out counts only with a checked quote.
    Returns notes on verdicts that point at nothing."""
    notes = []
    for v in verdicts.verdicts:
        if not (1 <= v.study <= len(order)) or not (1 <= v.paper <= len(ideas[order[v.study - 1]].candidates)):
            notes.append(f"judge verdict for a study/paper that does not exist (study {v.study}, paper {v.paper})")
            continue
        c = ideas[order[v.study - 1]].candidates[v.paper - 1]
        c.verdict, c.quote, c.reason = v.verdict, v.quote, v.reason
        if v.verdict == "carries_out":
            c.quote_ok = check_quote(v.quote, c.work)
            missing = [name for name, ok in (("question", v.same_question), ("population", v.same_population),
                                             ("design", v.same_design)) if not ok]
            design = ideas[order[v.study - 1]].idea.design
            if missing:
                c.rejected = f"judge: not the same {'/'.join(missing)}"
            elif not c.quote_ok:
                c.rejected = "quote not in the abstract, too short, or just the title"
            elif not design_found(design, c.work):
                c.rejected = f"abstract does not name a {design.replace('_', ' ')}"
            c.match = not c.rejected
    return notes


# ---------- the backtest ----------

class IdeaBacktester:
    """Wired in dependencies.get_idea_backtester: the IdeaService (prompt, checks, its gateway), OpenAlex (needs
    search(year_from=, year_to=) and, for guard a, reference_lists), the local cross-encoder."""

    def __init__(self, ideas, search, reranker, *, local_line: float = 7.0):
        self.ideas = ideas
        self.search = search
        self.reranker = reranker
        self.local_line = local_line              # judge off: a match = cross-encoder score >= this

    async def past_papers(self, case: BacktestCase, cutoff: int, n: int) -> tuple[list[PaperRecord], list[str]]:
        """Papers published up to the cutoff (filtered by OpenAlex AND by code), closest to the question first."""
        found = await asyncio.gather(*(self.search.search(q, PAST_PER_QUERY, year_to=cutoff) for q in case.queries),
                                     return_exceptions=True)
        notes, seen, papers = [], set(), []
        for query, works in zip(case.queries, found):
            if isinstance(works, BaseException):
                notes.append(f"past search failed for \"{query}\": {works}")
                continue
            for w in works:
                keys = identity_keys(w)
                if w.abstract and in_years(w, None, cutoff) and not keys & seen:
                    seen |= keys
                    papers.append(w)
        if not papers:
            return [], notes
        scores = await self.reranker.scores(case.question, [f"{w.title}. {w.abstract[:1200]}" for w in papers])
        ranked = [w for _, w in sorted(zip(scores, papers), key=lambda x: -x[0])]
        return ranked[:n], notes

    async def cited_by_past(self, papers: list[PaperRecord]) -> tuple[set[str], str | None]:
        """Guard a, part 2: OpenAlex ids the past papers cite (one request per 50 papers)."""
        lists = getattr(self.search, "reference_lists", None)
        ids = [p.openalex_id for p in papers if p.openalex_id]
        if lists is None or not ids:
            return set(), "past papers' reference lists not checked (no OpenAlex ids or no reference_lists)"
        try:
            refs = await lists(ids)
        except SourceError as e:
            return set(), f"past papers' reference lists not checked: {e}"
        return {f"oa:{r}" for rs in refs.values() for r in rs}, None

    async def later_papers(self, scored: ScoredIdea, first: int, last: int, past_keys: set[str]) -> None:
        """Step 4 for one idea: later papers, leaks removed, the cross-encoder's top CANDIDATES."""
        try:
            works = await self.search.search(scored.idea.search_query, FUTURE_RESULTS, year_from=first, year_to=last)
        except SourceError as e:
            log.warning("ideas backtest: later-paper search failed: %s", e)
            scored.search_failed = True
            return
        works = [w for w in works if w.title and in_years(w, first, last)]
        works, scored.excluded = split_leaks(works, past_keys)
        if not works:
            return
        scores = await self.reranker.scores(scored.idea.question,
                                            [f"{w.title}. {(w.abstract or '')[:1200]}" for w in works])
        ranked = sorted(zip(scores, works), key=lambda x: -x[0])[:CANDIDATES]
        scored.candidates = [Candidate(work=w, score=round(s, 2)) for s, w in ranked]

    async def run_case(self, case: BacktestCase, options: BacktestOptions, budget: CallBudget,
                       judge=None) -> CaseResult:
        cutoff = options.cutoff or case.cutoff
        horizon = options.horizon or case.horizon
        result = CaseResult(case=case.name, cutoff=cutoff, horizon=horizon)
        past, notes = await self.past_papers(case, cutoff, options.papers)
        result.notes += notes
        result.papers = len(past)
        if len(past) < 3:
            result.skipped = f"only {len(past)} past papers with an abstract up to {cutoff}"
            return result
        evidence = frozen_evidence(past, case.field_family)
        result.evidence = evidence
        if not evidence:
            result.skipped = "no evidence in the past abstracts"
            return result

        # 3 the real Ideas prompt and checks, on the frozen evidence
        if not budget.take():
            result.skipped = f"LLM budget used up ({budget.limit} calls) before the ideas call"
            return result
        s = self.ideas
        prompt = s.build_prompt(case.question, case.field_family, len(past), evidence, max_ideas=options.max_ideas)
        drafts, _ = await patient(lambda: s.gateway.complete_structured(
            [{"role": "user", "content": prompt}], IdeaDrafts, purpose="ideas", max_tokens=s.max_tokens))
        grounded, dropped, flags = await s.checked(drafts, evidence, prompt, max_ideas=options.max_ideas)
        result.notes += [f"ideas: {f}" for f in flags] + ([f"ideas: {dropped} dropped by code"] if dropped else [])
        n = len(grounded) or options.max_ideas
        ungrounded: list[IdeaDraft] = []
        if options.ungrounded:
            if budget.take():
                ask = UNGROUNDED.format(n=n, question=case.question, field=case.field or case.field_family,
                                        cutoff=cutoff)
                bare, _ = await patient(lambda: s.gateway.complete_structured(
                    [{"role": "user", "content": ask}], IdeaDrafts, purpose="ideas", max_tokens=s.max_tokens))
                ungrounded = bare.ideas[:n]
            else:
                result.notes.append(f"LLM budget used up ({budget.limit} calls): no ungrounded arm")
        baseline = baseline_ideas(case.question, past, n, case.field_family)
        result.ideas = ([ScoredIdea("grounded", i, cutoff) for i in grounded]
                        + [ScoredIdea("ungrounded", i, cutoff) for i in ungrounded]
                        + [ScoredIdea("baseline", i, cutoff) for i in baseline])

        # 4 later papers (guard a), then guard b
        cited, note = await self.cited_by_past(past)
        if note:
            result.notes.append(note)
        past_keys = set().union(*(identity_keys(p) for p in past)) | cited
        await asyncio.gather(*(self.later_papers(x, cutoff + 1, cutoff + horizon, past_keys) for x in result.ideas))
        past_authors = {surname(a) for p in past for a in p.authors}
        for x in result.ideas:
            later_authors = {surname(a) for c in x.candidates for a in c.work.authors if len(surname(a)) >= 4}
            x.leak_flags = leak_flags(x.idea, cutoff, later_authors, past_authors)

        # 5 judge (all arms shuffled, JUDGE_MAX_STUDIES a call) or the local line
        to_judge = [i for i, x in enumerate(result.ideas) if x.candidates]
        if options.judge and to_judge and judge is not None:
            order = to_judge[:]
            random.Random(0).shuffle(order)
            chunks = [order[i:i + JUDGE_MAX_STUDIES] for i in range(0, len(order), JUDGE_MAX_STUDIES)]
            if budget.limit - budget.used >= len(chunks):
                for chunk in chunks:
                    budget.take()
                    verdicts, _ = await patient(lambda: judge.complete_structured(
                        [{"role": "user", "content": judge_prompt(result.ideas, chunk)}], BacktestVerdicts,
                        purpose=JUDGE_PURPOSE, max_tokens=4000))
                    result.notes += apply_verdicts(result.ideas, chunk, verdicts)
                result.judged = True
                return result
            result.notes.append(f"LLM budget used up ({budget.limit} calls): judged by the local line instead")
        elif options.judge and judge is None:
            result.notes.append("no judge gateway: judged by the local line instead")
        for x in result.ideas:
            for c in x.candidates:
                c.match = c.score >= self.local_line
        return result
