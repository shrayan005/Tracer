"""
Trust assessment: how strong is a paper as EVIDENCE? Transparent rules in code (not the LLM),
so every result is consistent and explained.

Field-aware: what counts as strong evidence differs by field. In medicine a randomized trial beats
a lab experiment; in maths a proof (theoretical) IS the evidence; in CS, arXiv preprints and
benchmark (computational) studies are normal. So each field family has its own table.

Base level from the study design, then modifiers: retracted -> 0, preprint -> minus the field's
penalty, well cited (>= 10 citations/year) -> +1. The study type comes from LLM screening (3.1).
A fuller quality appraisal (checklists: sample size, blinding...) comes in milestone 5.
"""

import re
from datetime import date

from app.domain.schemas import FieldFamily, PaperRecord, ResearchPlan, StudyType, TrustAssessment

LEVELS_BY_FIELD: dict[str, dict[str, int]] = {
    "biomedical": {        # medicine, clinical biology: the classic evidence hierarchy
        "meta_analysis": 5, "systematic_review": 5, "non_randomized_trial": 3, "single_arm_trial": 2, "randomized_trial": 4, "cohort": 3, "case_control": 3,
        "cross_sectional": 2, "lab_experiment": 2, "computational": 2, "narrative_review": 2,
        "case_report": 1, "theoretical": 1, "other": 1,
    },
    # sports science, biomechanics, exercise science: questions about HOW the body moves are answered
    # in the lab (EMG, force plates, motion capture) and with musculoskeletal models, so controlled
    # lab experiments and models are normal, solid evidence there (unlike for "does treatment X work?").
    "sport_biomechanics": {
        "meta_analysis": 5, "systematic_review": 5, "non_randomized_trial": 3, "single_arm_trial": 2, "randomized_trial": 4, "lab_experiment": 3,
        "computational": 3, "cohort": 3, "case_control": 3, "cross_sectional": 3, "narrative_review": 2,
        "theoretical": 2, "case_report": 1, "other": 1,
    },
    "cs": {                # computer science / AI: benchmarks and experiments are the main evidence
        "meta_analysis": 4, "systematic_review": 4, "computational": 4, "non_randomized_trial": 3, "single_arm_trial": 2, "randomized_trial": 4,
        "lab_experiment": 3, "theoretical": 3, "narrative_review": 3, "cohort": 3, "case_control": 3,
        "cross_sectional": 2, "case_report": 1, "other": 2,
    },
    "physics_math": {      # physics, maths, statistics: proofs and experiments are the evidence
        "theoretical": 4, "lab_experiment": 4, "meta_analysis": 4, "systematic_review": 4,
        "computational": 3, "narrative_review": 3, "non_randomized_trial": 2, "single_arm_trial": 2, "randomized_trial": 3, "cohort": 2, "case_control": 2,
        "cross_sectional": 2, "case_report": 1, "other": 2,
    },
    # economics, sociology, politics, law, history ...: observational designs with good identification (panels,
    # instrumental variables, time series) are the normal evidence, so they are not "very low". Measured 9 Dec 2026
    # (Docker topic 8, remittances and household consumption in Nepal, field "economics" run as "general"): a
    # time-series econometrics paper was screened as "other" and so got trust 1 "very low".
    "social_science": {
        "meta_analysis": 5, "systematic_review": 5, "non_randomized_trial": 3, "single_arm_trial": 2, "randomized_trial": 4, "cohort": 3, "case_control": 3,
        "cross_sectional": 3, "lab_experiment": 3, "computational": 3, "narrative_review": 2,
        "theoretical": 2, "case_report": 1, "other": 2,
    },
    "general": {           # psychology, education and everything else
        "meta_analysis": 5, "systematic_review": 5, "non_randomized_trial": 3, "single_arm_trial": 2, "randomized_trial": 4, "cohort": 3, "case_control": 3,
        "cross_sectional": 3, "lab_experiment": 3, "computational": 3, "narrative_review": 2,
        "theoretical": 2, "case_report": 1, "other": 1,
    },
}
# arXiv preprints are the normal way to publish in CS, physics and maths: no penalty there. Working papers (NBER,
# SSRN, IZA, World Bank) are the normal first release in economics and much of social science: no penalty either.
PREPRINT_PENALTY: dict[str, int] = {"biomedical": 1, "sport_biomechanics": 1, "general": 1,
                                    "cs": 0, "physics_math": 0, "social_science": 0}
# words in the plan's field name that mean "lab-based movement science"
SPORT_BIOMECHANICS_WORDS = ("sport", "exercise", "biomechanic", "kinesiolog", "movement science",
                            "motor control", "ergonomic")
# word starts in the plan's field name that mean "social science" (matched at a word start: "geograph" is not
# "biogeography"). Added 9 Dec 2026 after Docker topic 8 (see LEVELS_BY_FIELD above and gap_service.GAP_RULES).
SOCIAL_SCIENCE_WORDS = ("econom", "financ", "accounting", "business", "management", "sociolog", "social science",
                        "politic", "polic", "public admin", "international relations", "law", "legal", "criminolog",
                        "histor", "geograph", "urban", "development studies", "demograph", "anthropolog")
# psychology and education run experiments ON PEOPLE, where blinding, effect sizes and participants' sex matter:
# they stay "general" even when the name also has a social-science word ("education policy", "behavioural economics")
PEOPLE_EXPERIMENT_WORDS = ("psycholog", "educat", "cognitiv", "behavio")
_SOCIAL_SCIENCE = re.compile(r"\b(" + "|".join(map(re.escape, SOCIAL_SCIENCE_WORDS)) + ")")
LABELS = {5: "high", 4: "high", 3: "moderate", 2: "low", 1: "very low"}
WELL_CITED_PER_YEAR = 10


def field_family(plan: ResearchPlan) -> FieldFamily:
    """Which table to use, from the research plan (step 2.9)."""
    name = plan.field.lower()
    if any(w in name for w in SPORT_BIOMECHANICS_WORDS):   # checked first: the planner marks it biomedical
        return "sport_biomechanics"
    if plan.is_biomedical:
        return "biomedical"
    if plan.is_cs_math_physics:
        return "physics_math" if any(w in name for w in ("math", "physic", "statistic")) else "cs"
    if _SOCIAL_SCIENCE.search(name) and not any(w in name for w in PEOPLE_EXPERIMENT_WORDS):
        return "social_science"
    return "general"


def citations_per_year(paper: PaperRecord, today: date | None = None) -> float | None:
    """Citations divided by age, so old and new papers can be compared fairly."""
    if paper.citation_count is None or not paper.year:
        return None
    years = max((today or date.today()).year - paper.year, 0) + 1   # a paper from this year counts as 1 year
    return paper.citation_count / years


def assess_trust(paper: PaperRecord, study_type: StudyType | None, field: FieldFamily = "general",
                 today: date | None = None) -> TrustAssessment:
    if paper.is_retracted:
        return TrustAssessment(level=0, label="retracted", reasons=["RETRACTED: do not rely on it"])

    design = study_type or "other"
    level = LEVELS_BY_FIELD[field].get(design, 1)
    reasons = [design.replace("_", " ")]

    is_preprint = paper.publication_type == "preprint" or paper.venue_type == "preprint"
    if is_preprint and PREPRINT_PENALTY[field]:
        level -= PREPRINT_PENALTY[field]
        reasons.append("preprint (not peer-reviewed yet)")
    elif is_preprint:
        reasons.append("preprint (normal in this field)")

    per_year = citations_per_year(paper, today)
    if per_year is not None and per_year >= WELL_CITED_PER_YEAR:
        level += 1
        reasons.append(f"well cited ({per_year:.0f}/yr)")
    elif per_year is not None:
        reasons.append(f"{paper.citation_count} citation{'' if paper.citation_count == 1 else 's'}")

    if not paper.abstract:
        reasons.append("no abstract (judged from title)")

    level = max(1, min(level, 5))          # keep it within 1..5 (0 is reserved for retracted)
    return TrustAssessment(level=level, label=LABELS[level], reasons=reasons)
