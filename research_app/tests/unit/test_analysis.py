"""Per-paper analysis (step 5.1): schema, quote verification and the service with a fake LLM."""

import json

import pytest
from pydantic import ValidationError

from app.domain.errors import ProviderRejected
from app.domain.schemas import PaperAnalysis, PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.analysis_service import ANALYSIS_BUDGET, AnalysisService, verify
from app.services.fulltext_context import build_context, paper_text
from tests.fakes import FakeProvider

SOURCE = ("Ten untrained women trained for four weeks. Peak torque increased after training (p = 0.040). "
          "Participants were randomly assigned to the two groups. The authors declare no conflict of interest.")
CLAIM_QUOTE = "Peak torque increased after training (p = 0.040)"


def fact(value="not reported", quote=None):
    return {"value": value, "quote": quote}


def analysis_json(claims=None, **facts) -> str:
    appraisal = {"sample_size": 10, "sample_size_quote": "Ten untrained women trained for four weeks",
                 "sex": "female", "duration": "under 3 months",
                 **{name: fact() for name in ("control_group", "randomized", "blinded", "statistics_reported",
                                              "effect_sizes", "conflicts_declared", "data_available")}}
    appraisal.update(facts)
    claims = claims if claims is not None else [
        {"outcome": "peak torque", "factor": "training (before vs after)", "population": "10 untrained women",
         "direction": "increase", "magnitude": "p = 0.040", "quote": CLAIM_QUOTE}]
    return json.dumps({"claims": claims, "appraisal": appraisal})


# ---------- schema ----------

def test_schema_limits():
    PaperAnalysis.model_validate_json(analysis_json())
    assert PaperAnalysis.model_validate_json(analysis_json(claims=[])).claims == []     # no result of its own: allowed
    bad = json.loads(analysis_json())
    bad["claims"][0]["direction"] = "much bigger"
    with pytest.raises(ValidationError):
        PaperAnalysis.model_validate(bad)                                                # only known directions


# ---------- verify ----------

def test_verified_analysis_has_no_flags():
    analysis = PaperAnalysis.model_validate_json(analysis_json(
        randomized=fact("yes", "Participants were randomly assigned to the two groups")))
    assert verify(analysis, SOURCE) == []
    assert analysis.appraisal.randomized.value == "yes"


def test_invented_claim_quote_is_flagged_but_kept():
    analysis = PaperAnalysis.model_validate_json(analysis_json(claims=[
        {"outcome": "x", "factor": "y", "population": "z", "direction": "increase",
         "quote": "Strength doubled in every single participant of the study"}]))
    assert verify(analysis, SOURCE) == ["claim 1: quote not found in the paper"]
    assert len(analysis.claims) == 1


def test_yes_without_quote_becomes_not_reported_with_a_flag():
    analysis = PaperAnalysis.model_validate_json(analysis_json(blinded=fact("yes", "Assessors were blinded")))
    assert verify(analysis, SOURCE) == ["blinded: 'yes' not supported by a quote -> not reported"]
    assert analysis.appraisal.blinded.value == "not reported"


def test_no_without_quote_quietly_becomes_not_reported_but_quoted_no_stays():
    analysis = PaperAnalysis.model_validate_json(analysis_json(
        control_group=fact("no"),
        conflicts_declared=fact("no", "The authors declare no conflict of interest")))
    assert verify(analysis, SOURCE) == []
    assert analysis.appraisal.control_group.value == "not reported"
    assert analysis.appraisal.conflicts_declared.value == "no"


def test_sample_size_without_quote_is_flagged():
    analysis = PaperAnalysis.model_validate_json(analysis_json(sample_size=25, sample_size_quote=None))
    assert verify(analysis, SOURCE) == ["sample size 25: no supporting quote"]


# ---------- the service (since 30 Nov 2026: the SAME single reading call as the pipeline's reading step) ----------

def reading_json(claims=None, **facts) -> str:
    """What the reading call returns: the analysis plus the summary half (and a statement per claim)."""
    data = json.loads(analysis_json(claims, **facts))
    for c in data["claims"]:
        c["statement"] = "Peak torque increased after training."
    return json.dumps({"tldr": "t", "objective": "o", "methods": "m", "limitations": [], **data})


def make_service(script):
    provider = FakeProvider("a", script)

    async def no_sleep(_s):
        pass

    return AnalysisService(LlmGateway([provider], max_retries=0, sleep=no_sleep)), provider


def paper(abstract=SOURCE, title="Training study"):
    return PaperRecord(source="x", title=title, abstract=abstract)


async def test_full_text_uses_the_analysis_budget_with_backmatter():
    sections = [("methods", "Methods", "Ten untrained women trained for four weeks."),
                ("results", "Results", "Peak torque increased after training (p = 0.040)."),
                ("backmatter", "Conflicts", "The authors declare no conflict of interest."),
                ("references", "References", "1. Smith")]
    service, provider = make_service([reading_json()])
    results, warnings = await service.analyze({5: paper(abstract=None)}, {5: paper_text(sections)})
    assert warnings == [] and results[5].based_on == "full text" and results[5].flags == []
    prompt = provider.last_kwargs["messages"][1]["content"]
    assert "## Backmatter\nThe authors declare" in prompt          # in the analysis, not in summaries
    assert "1. Smith" not in prompt


async def test_abstract_only_and_no_text():
    service, provider = make_service([reading_json()])
    results, _ = await service.analyze({1: paper(), 2: paper(abstract="too short")})
    assert results[1].based_on == "abstract"
    assert 2 not in results and provider.calls == 1                # no text: no LLM call


async def test_one_failure_does_not_stop_the_others():
    service, _ = make_service([ProviderRejected("a", "bad request"), reading_json()])
    results, warnings = await service.analyze({1: paper(title="First"), 2: paper(title="Second")})
    assert len(results) == 1 and len(warnings) == 1 and "could not read" in warnings[0]


async def test_the_analysis_comes_from_the_reading_prompt():
    from app.services.analysis_service import READING_PROMPT
    service, provider = make_service([reading_json()])
    await service.analyze({1: paper()})
    assert provider.last_kwargs["messages"][0]["content"].startswith(READING_PROMPT.format(what="title and abstract"))


def test_analysis_version_is_a_hash_of_the_prompt_schema_and_budget(monkeypatch):
    from app.domain.schemas import PaperReading
    from app.services import analysis_service as a
    version = f"r{a.READING_VERSION}-" + a.prompt_hash(a.READING_PROMPT, a.WHAT, PaperReading.model_json_schema(),
                                                       a.ANALYSIS_BUDGET)
    assert a.ANALYSIS_VERSION == version and len(version) <= 20                   # fits paper_analyses.version
    edited = a.prompt_hash(a.READING_PROMPT + " ", a.WHAT, PaperReading.model_json_schema(), a.ANALYSIS_BUDGET)
    assert edited != version.split("-", 1)[1]                                     # an edited prompt: a new version
    assert a.prompt_hash({"b": 1, "a": 2}) == a.prompt_hash({"a": 2, "b": 1})      # stable (key order)


def test_build_context_with_a_custom_budget():
    sections = [("methods", "M", "m" * 50), ("backmatter", "B", "b" * 50)]
    assert "## Backmatter" not in build_context(sections)               # summary budget: no backmatter
    assert "## Backmatter" in build_context(sections, ANALYSIS_BUDGET)


# ---------- code backs up statistics / effect sizes (stability eval, 26 Nov 2026) ----------

def backup_paper(based_on="full text", **facts):
    from app.domain.schemas import AnalyzedPaper, PaperAnalysis
    names = ("control_group", "randomized", "blinded", "statistics_reported", "effect_sizes",
             "conflicts_declared", "data_available")
    appraisal = {"sample_size": 64, "sex": "mixed", "duration": "single session",
                 **{n: {"value": facts.get(n, "not reported")} for n in names}}
    return AnalyzedPaper(based_on=based_on, analysis=PaperAnalysis(appraisal=appraisal, claims=[
        {"factor": "sleep loss (before vs after)", "outcome": "accuracy", "direction": "decrease", "population": "adults",
         "quote": "q"}]))


def test_backup_turns_an_unquoted_statistic_and_effect_size_into_yes_with_the_papers_sentence():
    from app.services.analysis_service import backup_facts
    sections = [("introduction", "Intro", "Earlier work found p < 0.01 and Cohen's d = 0.9."),     # other studies
                ("methods", "Statistics", "Data were analysed with a two-way ANOVA. Alpha was set at 0.05."),
                ("results", "Results", "Accuracy fell after sleep loss (p = 0.003, partial eta-squared = 0.21).")]
    analyzed = backup_paper()
    analyzed.flags = ["statistics_reported: 'yes' not supported by a quote -> not reported", "claim 1: quote not found"]
    assert backup_facts(analyzed, sections) == ["statistics_reported", "effect_sizes"]
    assert analyzed.flags == ["claim 1: quote not found"]                    # the answered warning is gone
    a = analyzed.analysis.appraisal
    assert a.statistics_reported.value == "yes" and a.statistics_reported.quote == "Data were analysed with a two-way ANOVA."
    assert a.effect_sizes.quote.startswith("Accuracy fell after sleep loss")            # not the Introduction's
    assert backup_facts(analyzed, sections) == []                                        # idempotent


def test_backup_finds_a_control_group_but_not_a_denied_one():
    from app.services.analysis_service import backup_facts
    placebo = [("methods", "Methods", "6mg/kg of caffeine was given to the caffeine (CA) group and 1.0mL of water "
                                      "was administered to the placebo (PL) group in the same way.")]
    analyzed = backup_paper()
    analyzed.flags = ["control_group: 'yes' not supported by a quote -> not reported"]
    assert backup_facts(analyzed, placebo) == ["control_group"]
    assert analyzed.analysis.appraisal.control_group.quote.endswith("placebo (PL) group in the same way.")
    assert analyzed.flags == []
    no_treatment = [("methods", "Design", "Participants were compared with a no-treatment control group.")]
    assert backup_facts(backup_paper(), no_treatment) == ["control_group"]
    for denied in ("This study had no control group.", "The trial was run without a placebo condition.",
                   "Results were controlled for age and sex."):
        assert backup_facts(backup_paper(), [("methods", "M", denied)]) == [], denied
    assert backup_facts(backup_paper(control_group="no"), placebo) == []           # an explicit no stays


def test_backup_leaves_no_not_applicable_and_abstract_only_papers_alone():
    from app.services.analysis_service import backup_facts
    sections = [("results", "Results", "Groups differed (p < 0.05; Cohen's d = 0.8).")]
    review = backup_paper(statistics_reported="not applicable", effect_sizes="no")
    assert backup_facts(review, sections) == []
    assert backup_facts(backup_paper(based_on="abstract"), sections) == []
    nothing = backup_paper()
    assert backup_facts(nothing, [("results", "Results", "Accuracy was higher after sleep.")]) == []


def test_backup_finds_control_animals_and_shared_data_but_not_a_refusal():
    from app.services.analysis_service import backup_facts
    tudor = backup_paper()
    assert "control_group" in backup_facts(tudor, [("results", "Results",
        "Mice were sleep deprived for 5 hours while control mice were left undisturbed.")])
    newbury = backup_paper()
    sections = [("introduction", "Intro", "Motifs were compared with a tool (https://github.com/x/tomtom)."),
                ("methods", "Data Analysis", "All analysis code can be found at osf.io/5gjvs/")]
    assert "data_available" in backup_facts(newbury, sections)
    assert newbury.analysis.appraisal.data_available.quote == "All analysis code can be found at osf.io/5gjvs/"
    tool_only = backup_paper()                     # a third-party GitHub link in Methods is not this paper's data
    assert "data_available" not in backup_facts(tool_only, [("methods", "M", "We used Tomtom (https://github.com/x).")])
    refused = backup_paper()
    assert "data_available" not in backup_facts(refused, [("backmatter", "Data availability",
        "The data are not publicly available due to privacy restrictions.")])
    on_request = backup_paper()
    assert "data_available" in backup_facts(on_request, [("backmatter", "Data availability",
        "The datasets are available on reasonable request from the corresponding author.")])


def test_placeholder_claims_are_dropped_and_a_paper_may_have_none():
    from app.domain.schemas import AnalyzedPaper, PaperAnalysis
    from app.services.analysis_service import drop_placeholder_claims
    lyons = backup_paper()
    lyons.analysis.claims[0].factor, lyons.analysis.claims[0].outcome = "not reported", "Not reported."
    lyons.flags = ["claim 1: quote not found in the paper"]
    assert drop_placeholder_claims(lyons) == ["1 placeholder claim dropped (no result stated)"]
    assert lyons.analysis.claims == [] and lyons.flags == ["1 placeholder claim dropped (no result stated)"]
    two = backup_paper()                                   # claim 1 a placeholder, claim 2 real: its flag renumbered
    two.analysis.claims = [two.analysis.claims[0].model_copy(update={"outcome": "not reported"}),
                           two.analysis.claims[0]]
    two.flags = ["claim 1: quote not found in the paper", "claim 2: quote not found in the paper"]
    drop_placeholder_claims(two)
    assert two.flags[0] == "claim 1: quote not found in the paper" and len(two.analysis.claims) == 1
    stored = AnalyzedPaper.model_validate(lyons.model_dump(mode="json"))     # reloads fine with no claims
    assert stored.analysis.claims == [] and drop_placeholder_claims(stored) == []
    assert drop_placeholder_claims(backup_paper()) == []                     # a real claim stays


def test_a_re_analysis_keeps_facts_the_old_one_proved():
    from app.domain.schemas import Fact
    from app.services.analysis_service import keep_proven_facts
    source = "Participants were randomly assigned to TSD or a normally rested control group."
    old = backup_paper()
    old.analysis.appraisal.randomized = Fact(value="yes", quote="Participants were randomly assigned to TSD")
    old.analysis.appraisal.control_group = Fact(value="yes", quote="a normally rested control group")
    old.analysis.appraisal.blinded = Fact(value="yes", quote="assessors were blinded")      # quote no longer found
    new = backup_paper(control_group="not applicable", blinded="not reported")
    assert keep_proven_facts(new, old, source) == ["control_group", "randomized"]
    a = new.analysis.appraisal
    assert a.randomized.value == a.control_group.value == "yes" and a.blinded.value == "not reported"
    quoted_no = backup_paper()                            # an explicit, quoted "no" in the new run wins
    quoted_no.analysis.appraisal.randomized = Fact(value="no", quote="Participants were randomly assigned")
    keep_proven_facts(quoted_no, old, source)
    assert quoted_no.analysis.appraisal.randomized.value == "no"


def test_stored_claim_warnings_are_rechecked_against_the_current_text():
    from app.services.analysis_service import recheck_claim_quotes
    a = backup_paper()
    a.analysis.claims[0].quote = "Resting metabolic rate did not change over time"
    a.flags = ["claim 1: quote not found in the paper", "sample size 23: no supporting quote"]
    fixed_text = "Results. Resting metabolic rate did not change over time."
    assert recheck_claim_quotes(a, fixed_text) != []
    assert a.flags == ["sample size 23: no supporting quote"]                    # other warnings untouched
    assert recheck_claim_quotes(a, fixed_text) == []                             # nothing left to change
    assert recheck_claim_quotes(a, "Resting metabolic - 72 rate did not change") != []       # broken again: warned
    assert a.flags[-1] == "claim 1: quote not found in the paper"
