"""The design label checked against the full text (Gabel et al. 2018: 'randomised trial' that was single-arm)."""

from app.domain.schemas import AnalyzedPaper, Fact, PaperAnalysis
from app.services.study_type import checked_design

NAMES = ("control_group", "randomized", "blinded", "statistics_reported", "effect_sizes",
         "conflicts_declared", "data_available")


def analyzed(based_on="full text", **facts) -> AnalyzedPaper:
    appraisal = {"sample_size": 23, "sex": "mixed", "duration": "under 3 months",
                 **{n: {"value": facts.get(n, "not reported"), "quote": "q" if facts.get(n) == "yes" else None}
                    for n in NAMES}}
    return AnalyzedPaper(based_on=based_on, analysis=PaperAnalysis(appraisal=appraisal, claims=[]))


def test_a_randomised_trial_without_quoted_randomisation_is_relabelled():
    design, note = checked_design("randomized_trial", [], analyzed())
    assert design == "single_arm_trial" and "no randomisation and no control group" in note
    assert checked_design("randomized_trial", [], analyzed(control_group="yes"))[0] == "non_randomized_trial"
    assert checked_design("randomized_trial", [], analyzed(randomized="yes")) == ("randomized_trial", None)


def test_the_label_stays_when_the_evidence_cannot_judge_it():
    assert checked_design("randomized_trial", ["Randomized Controlled Trial"], analyzed())[0] == "randomized_trial"
    assert checked_design("randomized_trial", [], analyzed(based_on="abstract"))[0] == "randomized_trial"
    assert checked_design("randomized_trial", [], None)[0] == "randomized_trial"
    assert checked_design("cohort", [], analyzed())[0] == "cohort"


def test_trust_comes_from_the_checked_design():
    from app.domain.schemas import PaperRecord, TrustAssessment
    from app.services.synthesis_service import SynthesisInput, design_trust
    paper = PaperRecord(source="x", title="Safety of 8-h TRF", year=2018, citation_count=111)
    rct = TrustAssessment(level=5, label="high", reasons=["randomized trial", "well cited (12/yr)"])
    p = SynthesisInput(paper_id=320, label="(Gabel et al., 2018)", study_type="randomized_trial", paper=paper,
                       base_trust=rct)
    trust = design_trust(p, analyzed(), "biomedical")
    assert trust.level == 3 and trust.reasons[0].startswith("labelled a randomised trial")   # single-arm 2, +1 cited
    assert design_trust(p, analyzed(randomized="yes"), "biomedical") is rct


def test_the_check_is_repeatable_on_its_own_label():
    # the report loader relabels first; analyze then sees "single_arm_trial" and must still judge it the same way
    assert checked_design("single_arm_trial", [], analyzed())[0] == "single_arm_trial"
    assert checked_design("single_arm_trial", [], analyzed(randomized="yes")) == ("randomized_trial", None)


def test_a_lost_plus_minus_sign_does_not_break_a_quote():
    from app.services.grounding import quote_found
    text = "Energy intake decreased from baseline (1676  114 kcal/d) to week 12 (1335  162 kcal/d)."   # PDF lost the ±
    assert quote_found("from baseline (1676 ± 114 kcal/d) to week 12 (1335 ± 162 kcal/d)", text)
