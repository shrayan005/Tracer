"""
Frozen eval cases: a topic's selected papers saved as a file, so eval runs never depend on today's
search results, a source outage or a changed database. Same input -> any change in scores comes from
the code, prompt or model being tested.

Cases contain the papers' extracted full text, so they live in evals/cases/ (git-ignored, like
data/files): fine on your machine, not for publishing. Gold labels (evals/gold/) are small and in git.

Two kinds of case:
    topic case    frozen from a researched topic (freeze): papers + full text + screened candidates
    review case   recall-only, built from ONE recent systematic review in OpenAlex (build_review_case,
                  30 Nov 2026): a plain question a user would type, no papers; gold = the review's referenced
                  works filtered to primary studies (evals/gold/recall_<case>.yaml). The raw OpenAlex
                  responses are cached in the case file, so the gold rebuilds the same way offline.
                  The specs (query, review, holdout, manual drops) are in evals/gold/review_cases.yaml.

HOLDOUT. A case with `holdout: true` is a test set: do NOT tune search, ranking or prompts on its numbers
(and do not read its gold list to get ideas). The eval CLI runs dev cases by default; `--split holdout`
or `--split all` runs them on purpose, and every scorecard that includes one says so in its first line.

LEAKAGE. A review case stores its source review and every work citing it (`leakage`). The search-recall
suite removes those from the search results and blocks source calls about them: chasing the review's
references would trivially "find" the gold. Gold papers themselves are never excluded.
"""

import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from app.config import ROOT_DIR
from app.domain.schemas import FieldFamily, PaperRecord, ResearchPlan, TrustAssessment
from app.repositories.document_repository import DocumentRepository
from app.repositories.paper_repository import to_record
from app.repositories.topic_repository import TopicRepository
from app.services.fulltext_context import PaperText, paper_text
from app.services.research_service import ResearchService

CASES_DIR = ROOT_DIR / "evals" / "cases"


class CasePaper(BaseModel):
    key: int                               # the paper's database id when frozen (stable label for gold files)
    label: str                             # in-text citation
    paper: PaperRecord
    study_type: str
    base_trust: TrustAssessment
    sections: list[tuple[str, str | None, str]] = Field(default_factory=list)   # empty: abstract only

    def text(self) -> PaperText | None:
        return paper_text(self.sections) if self.sections else None


class ScreenedCandidate(BaseModel):
    """A paper the LLM screened when the topic was researched (step 6.5: the screening eval re-screens these)."""
    key: int                               # database id when frozen
    paper: PaperRecord
    relevance: int                         # the AI's score at the time
    reason: str = ""
    study_type: str = "other"


class EvalCase(BaseModel):
    name: str                              # e.g. "triceps"
    topic_id: int
    topic: str
    brief: str
    field_family: FieldFamily
    frozen_at: datetime
    papers: list[CasePaper]
    candidates: list[ScreenedCandidate] = Field(default_factory=list)   # empty in cases frozen before 6.5
    plan: ResearchPlan | None = None       # the topic's search plan: search evals reuse it (no planner noise)
    # ---- review cases (30 Nov 2026); the defaults keep older case files loading ----
    holdout: bool = False                  # test set: never tune on it (module docstring)
    field: str = ""                        # human label for reports: "sports science", "education", ...
    source_reviews: list[str] = Field(default_factory=list)   # OpenAlex ids whose references are the gold
    leakage: list[dict] = Field(default_factory=list)          # {openalex_id, doi, title, why}: kept out of search
    gold_drops: dict[str, str] = Field(default_factory=dict)   # reference id -> why it is not an included study
    openalex: dict = Field(default_factory=dict)               # cached raw OpenAlex responses (reproducible gold)

    @property
    def recall_only(self) -> bool:
        """A review case: a query + gold, no papers (suites other than search-recall skip it)."""
        return not self.papers and bool(self.source_reviews)


def case_path(name: str) -> Path:
    return CASES_DIR / f"{name}.json"


def ids_path(name: str) -> Path:
    """{frozen key: database id} written by `restore` (the database was rebuilt since the case was frozen)."""
    return CASES_DIR / f"{name}.ids.json"


def db_ids(case: EvalCase) -> dict[int, int]:
    """Frozen paper key -> its id in TODAY's database (identity when the case was never restored).
    Only suites that search the database need this; gold files keep the frozen keys."""
    import json
    path = ids_path(case.name)
    restored = {int(k): v for k, v in json.loads(path.read_text(encoding="utf-8")).items()} if path.exists() else {}
    return {p.key: restored.get(p.key, p.key) for p in case.papers}


def save_case(case: EvalCase) -> Path:
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    path = case_path(case.name)
    path.write_text(case.model_dump_json(indent=1), encoding="utf-8")
    return path


def load_case(name: str) -> EvalCase:
    path = case_path(name)
    if not path.exists():
        raise FileNotFoundError(f"no eval case '{name}' (freeze one with: python -m app.evals freeze <topic> {name})")
    return EvalCase.model_validate_json(path.read_text(encoding="utf-8"))


SPLITS = ("dev", "holdout", "all")


def split_cases(cases: list[EvalCase], split: str = "dev") -> list[EvalCase]:
    """dev = every case NOT held out (the default: what you may tune on); holdout = only held-out cases."""
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r} (use one of: {', '.join(SPLITS)})")
    return [c for c in cases if split == "all" or c.holdout == (split == "holdout")]


def choose_cases(cases: list[EvalCase], split: str = "dev", named: bool = False,
                 suite: str = "") -> tuple[list[EvalCase], list[str]]:
    """The cases a run uses + notes to print. Named cases (--cases) must still fit the split, so a held-out
    case never runs by accident; recall-only cases are left out of suites that need papers."""
    chosen = split_cases(cases, split)
    if named and len(chosen) < len(cases):
        other = [c.name for c in cases if c not in chosen]
        raise ValueError(f"{', '.join(other)}: not in the '{split}' split"
                         + (" (held-out test cases: add --split holdout or --split all on purpose)"
                            if split == "dev" else ""))
    notes = []
    if not named and split == "dev" and any(c.holdout for c in cases):
        notes.append(f"held-out cases left out: {', '.join(c.name for c in cases if c.holdout)} (--split holdout/all)")
    if suite != "search-recall" and any(c.recall_only for c in chosen):
        notes.append(f"recall-only cases left out of '{suite}': "
                     + ", ".join(c.name for c in chosen if c.recall_only))
        chosen = [c for c in chosen if not c.recall_only]
    return chosen, notes


def holdout_banner(cases: list[EvalCase]) -> str | None:
    """The first scorecard line when a run includes held-out cases."""
    held = [c.name for c in cases if c.holdout]
    return (f"HOLDOUT cases in this run: {', '.join(held)}. These are TEST cases: report their numbers, do not "
            "tune search, ranking or prompts on them.") if held else None


def leakage_for(case: EvalCase) -> list[dict]:
    """Papers a search must not use for this case: the stored leakage list; for a topic case whose gold was
    borrowed from its own reviews (creatine), those systematic reviews / meta-analyses."""
    if case.leakage:
        return case.leakage
    return [{"openalex_id": p.paper.openalex_id, "doi": p.paper.doi, "title": p.paper.title, "why": "source review"}
            for p in case.papers if p.study_type in ("meta_analysis", "systematic_review")]


def list_cases() -> list[str]:
    return sorted(p.stem for p in CASES_DIR.glob("*.json") if not p.name.endswith(".ids.json"))         if CASES_DIR.exists() else []


async def freeze(research: ResearchService, topic_id: int, name: str, user_id: int | None = None,
                 force: bool = False) -> EvalCase:
    """Copy a researched topic's selected papers (with their extracted sections) and every screened
    candidate into a case file. Gold files refer to cases, so replacing one needs force=True."""
    if case_path(name).exists() and not force:
        raise FileExistsError(f"eval case '{name}' already exists (gold labels may refer to it; use --force)")
    report = await research.load(topic_id, user_id)
    papers = []
    async with research.unit_of_work() as session:
        screened = [ScreenedCandidate(key=paper.id, paper=to_record(paper), relevance=link.relevance,
                                      reason=link.relevance_reason or "", study_type=link.study_type or "other")
                    for link, paper in await TopicRepository(session).screened(topic_id)]
        documents = DocumentRepository(session)
        for p in report.papers:
            usable = [d for d in await documents.for_paper(p.paper_id) if d.status == "extracted"]
            best = min(usable, key=lambda d: d.content_type != "application/xml") if usable else None
            sections = [(s.kind, s.title, s.text) for s in await documents.sections(best.id)] if best else []
            papers.append(CasePaper(key=p.paper_id, label=p.in_text, paper=p.paper, study_type=p.study_type,
                                    base_trust=p.base_trust or p.trust, sections=sections))
    case = EvalCase(name=name, topic_id=report.topic_id, topic=report.topic, brief=report.plan.research_brief,
                    field_family=report.field_family, frozen_at=datetime.now(timezone.utc), papers=papers,
                    candidates=screened, plan=report.plan)
    save_case(case)
    return case


# ---------- review cases: gold = one systematic review's included studies (30 Nov 2026) ----------

OPENALEX_WORKS = "https://api.openalex.org/works"
REVIEW_SPECS = ROOT_DIR / "evals" / "gold" / "review_cases.yaml"
WORK_FIELDS = "id,doi,display_name,publication_year,type"
PRIMARY_TYPES = {"article", "preprint", "dissertation"}      # OpenAlex types an included study can have
NOT_PRIMARY = re.compile(r"\b(review|reviews|meta[- ]?analy\w*|systematic|umbrella|bibliometric|guidelines?|consensus|"
                         r"position stand|statement|protocol|prisma|grade|risk of bias|cochrane|handbook|editorial|"
                         r"commentary|erratum|correction|recommendations?|preface)\b", re.I)
METHODS = re.compile(r"\b(scale|inventory|questionnaire|psychometric\w*|validation|validity|reliability|"
                     r"observer agreement|heterogeneity|statistical|effect sizes?|funnel plot|publication bias|"
                     r"power analysis|measuring inconsistency)\b", re.I)
MAX_CITING = 1000                     # works citing the review kept out of search (a recent review has far fewer)

Get = Callable[[str, dict], Awaitable[dict]]      # (url, params) -> JSON; injected in tests


class ReviewCaseSpec(BaseModel):
    name: str
    review: str                       # OpenAlex id of the systematic review / meta-analysis
    query: str                        # what a user would type (NOT the review's title)
    field: str                        # human label, e.g. "sports science"
    field_family: FieldFamily = "general"
    holdout: bool = False
    drops: dict[str, str] = Field(default_factory=dict)   # reference id -> why (background study, other topic)


def load_review_specs(path: Path = REVIEW_SPECS) -> list[ReviewCaseSpec]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [ReviewCaseSpec.model_validate(c) for c in data.get("cases", [])]


def _short(openalex_url: str | None) -> str:
    return (openalex_url or "").rstrip("/").rsplit("/", 1)[-1]


def _doi(raw: str | None) -> str | None:
    return raw.lower().removeprefix("https://doi.org/") if raw else None


async def openalex_get(url: str, params: dict) -> dict:
    """The real fetcher: httpx + the configured OpenAlex key (free, no LLM)."""
    import httpx

    from app.config import get_settings
    from app.integrations.sources.base import http_get
    key = get_settings().openalex_api_key
    async with httpx.AsyncClient() as client:
        response = await http_get(client, "openalex", url, params={**params, **({"api_key": key} if key else {})},
                                  timeout=60, retries=2)
        return response.json()


async def fetch_review(review_id: str, get: Get = openalex_get) -> dict:
    """The raw OpenAlex responses a review case needs: the review, its references, the works citing it."""
    review = await get(f"{OPENALEX_WORKS}/{review_id}", {"select": WORK_FIELDS + ",referenced_works"})
    ids = [_short(w) for w in review.get("referenced_works") or []]
    references = []
    for start in range(0, len(ids), 50):
        page = await get(OPENALEX_WORKS, {"filter": "openalex_id:" + "|".join(ids[start:start + 50]),
                                          "per-page": 50, "select": WORK_FIELDS})
        references += page.get("results", [])
    citing, cursor = [], "*"
    while cursor and len(citing) < MAX_CITING:
        page = await get(OPENALEX_WORKS, {"filter": f"cites:{review_id}", "per-page": 200, "cursor": cursor,
                                          "select": WORK_FIELDS})
        citing += page.get("results", [])
        cursor = (page.get("meta") or {}).get("next_cursor") if page.get("results") else None
    return {"review": review, "references": references, "citing": citing[:MAX_CITING],
            "fetched_at": datetime.now(timezone.utc).isoformat()}


def why_not_primary(work: dict, review_year: int | None, drops: dict[str, str]) -> str | None:
    """None = counts as an included primary study; else why it is not gold (rules first, then manual drops)."""
    oid, title, year = _short(work.get("id")), work.get("display_name") or "", work.get("publication_year")
    if review_year and year and year > review_year:
        return "published after the review"
    if work.get("type") not in PRIMARY_TYPES:
        return f"type: {work.get('type')}"
    if NOT_PRIMARY.search(title):
        return "review / guideline / editorial (title)"
    if METHODS.search(title):
        return "methods / measurement paper (title)"
    return drops.get(oid)


def review_gold(case: EvalCase) -> list[dict]:
    """Every reference of the case's review, include true/false + the reason. Uses the CACHE only (offline)."""
    review = case.openalex["review"]
    papers = []
    for w in sorted(case.openalex["references"],
                    key=lambda w: (w.get("publication_year") or 0, w.get("display_name") or "")):
        why = why_not_primary(w, review.get("publication_year"), case.gold_drops)
        entry = {"openalex_id": _short(w.get("id")), "doi": _doi(w.get("doi")), "title": w.get("display_name"),
                 "year": w.get("publication_year"), "type": w.get("type"), "include": why is None}
        if why:
            entry["why"] = why
        papers.append(entry)
    return papers


def review_leakage(case: EvalCase, gold: list[dict]) -> list[dict]:
    """The review itself + every work citing it, minus gold papers (a gold study could cite the review)."""
    gold_ids = {g["openalex_id"] for g in gold if g["include"]}
    review = case.openalex["review"]
    out = [{"openalex_id": _short(review.get("id")), "doi": _doi(review.get("doi")),
            "title": review.get("display_name"), "why": "source review"}]
    out += [{"openalex_id": _short(w.get("id")), "doi": _doi(w.get("doi")), "title": w.get("display_name"),
             "why": "cites the source review"}
            for w in case.openalex["citing"] if _short(w.get("id")) not in gold_ids]
    return out


async def build_review_case(spec: ReviewCaseSpec, get: Get = openalex_get,
                            refresh: bool = False) -> tuple[EvalCase, list[dict]]:
    """Write evals/cases/<name>.json (with the cached OpenAlex data) and evals/gold/recall_<name>.yaml.
    An existing case's cache is reused (no network) unless refresh=True; a pinned search plan is kept."""
    from app.evals.labels import recall_path, write_yaml
    old = load_case(spec.name) if case_path(spec.name).exists() else None
    cached = old.openalex if old and not refresh else {}
    if cached and _short(cached.get("review", {}).get("id")) != spec.review:
        cached = {}                                         # the spec now points at another review
    raw = cached or await fetch_review(spec.review, get)
    keep_plan = old.plan if old and old.topic == spec.query else None
    case = EvalCase(name=spec.name, topic_id=0, topic=spec.query, brief=spec.query, field_family=spec.field_family,
                    frozen_at=datetime.now(timezone.utc), papers=[], plan=keep_plan, holdout=spec.holdout,
                    field=spec.field, source_reviews=[spec.review], gold_drops=spec.drops, openalex=raw)
    gold = review_gold(case)
    case.leakage = review_leakage(case, gold)
    save_case(case)
    review = raw["review"]
    how_to = ("Built by code (app/evals/cases.py, build_review_case) from ONE systematic review's OpenAlex "
              "reference list: include = a primary study (OpenAlex type article/preprint/dissertation; not a "
              "review, guideline, editorial or methods paper; not newer than the review) and not in the spec's "
              "manual `drops`. Change evals/gold/review_cases.yaml and rebuild; do not edit this file by hand."
              + (" HOLDOUT CASE: do not tune on it." if spec.holdout else ""))
    write_yaml(recall_path(spec.name), {
        "how_to": how_to, "case": spec.name, "topic": spec.query, "holdout": spec.holdout,
        "reviews": [f"{review.get('display_name')} ({review.get('publication_year')}, {spec.review})"],
        "reviewed": True, "papers": gold})
    return case, gold
