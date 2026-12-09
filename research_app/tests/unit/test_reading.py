"""One reading per paper (summary + analysis in one call): schema, conversion, checks and the service with a fake LLM."""

import json

from app.domain.errors import ProviderRejected
from app.domain.schemas import NO_RESULT, PaperReading, PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.fulltext_context import paper_text
from app.services.reading_service import ABSTRACT_FALLBACK_FLAG, READING_PROMPT, ReadingService
from tests.fakes import FakeProvider

SOURCE = ("Ten untrained women trained for four weeks. Peak torque increased after training (p = 0.040). "
          "Participants were randomly assigned to the two groups. The authors declare no conflict of interest.")
CLAIM_QUOTE = "Peak torque increased after training (p = 0.040)"
FACT_NAMES = ("control_group", "randomized", "blinded", "statistics_reported", "effect_sizes",
              "conflicts_declared", "data_available")


def claim(quote=CLAIM_QUOTE, statement="Peak torque increased after four weeks of training (p = 0.040).", **kw):
    return {"outcome": "peak torque", "factor": "training (before vs after)", "population": "10 untrained women",
            "direction": "increase", "magnitude": "p = 0.040", "statement": statement, "quote": quote, **kw}


def reading_json(claims=None, **facts) -> str:
    appraisal = {"sample_size": 10, "sample_size_quote": "Ten untrained women trained for four weeks",
                 "sex": "female", "duration": "under 3 months",
                 **{n: {"value": "not reported", "quote": None} for n in FACT_NAMES}}
    appraisal.update(facts)
    return json.dumps({"tldr": "Training raised peak torque.", "objective": "effect of training on torque",
                       "methods": "10 women, 4 weeks of training", "limitations": ["small sample"],
                       "claims": [claim()] if claims is None else claims, "appraisal": appraisal})


def make_service(script):
    provider = FakeProvider("a", script)

    async def no_sleep(_s):
        pass

    return ReadingService(LlmGateway([provider], max_retries=0, sleep=no_sleep)), provider


def paper(abstract=SOURCE, title="Training study"):
    return PaperRecord(source="x", title=title, abstract=abstract)


# ---------- the prompt and the schema ----------

def test_prompt_keeps_the_analysis_rules_and_asks_for_statements():
    assert "statement (the same result in one plain-English sentence" in READING_PROMPT
    assert "control_group: a group or condition WITHOUT the intervention" in READING_PROMPT   # analysis rules kept
    assert "tldr:" in READING_PROMPT and "Research brief" not in READING_PROMPT              # topic-independent


def test_conversion_to_the_old_shapes_shares_the_quotes():
    reading = PaperReading.model_validate_json(reading_json())
    summary, analysis = reading.to_summary(), reading.to_analysis()
    assert summary.key_findings[0].quote == analysis.claims[0].quote == CLAIM_QUOTE           # one quote, used twice
    assert summary.key_findings[0].statement.startswith("Peak torque increased")
    assert summary.limitations == ["small sample"] and summary.why_relevant == ""
    assert not hasattr(analysis.claims[0], "statement")                                         # plain Claim again


def test_no_claims_still_gives_a_valid_summary():
    summary = PaperReading.model_validate_json(reading_json(claims=[])).to_summary()
    assert summary.key_findings[0].statement == "no result of its own reported"


async def test_no_claims_gives_no_false_quote_warning():
    service, _ = make_service([reading_json(claims=[])])
    r = (await service.read({1: paper()}))[0][1]
    assert r.summary.flags == []                       # code's placeholder finding needs no quote


def test_prompt_forbids_shortened_quotes():
    assert 'never\n  shorten it with "..."' in READING_PROMPT


def test_prompt_asks_for_every_result_as_its_own_claim():   # eval run 3: 13 claims vs the old analysis's 18
    assert "never merge several results into one claim" in READING_PROMPT


# ---------- the service ----------

async def test_one_call_gives_both_with_both_checks():
    service, provider = make_service([reading_json(
        randomized={"value": "yes", "quote": "Participants were randomly assigned to the two groups"})])
    results, warnings = await service.read({1: paper()})
    r = results[1]
    assert warnings == [] and provider.calls == 1                                   # ONE call for both
    assert r.summary.based_on == r.analysis.based_on == "abstract"
    assert r.summary.flags == [] and r.analysis.flags == []
    assert r.analysis.analysis.appraisal.randomized.value == "yes"
    assert "Research brief" not in provider.last_kwargs["messages"][0]["content"]


async def test_invented_quote_is_flagged_in_both_shapes():
    service, _ = make_service([reading_json(claims=[claim(quote="Strength doubled in every participant")])])
    r = (await service.read({1: paper()}))[0][1]
    assert any("quote not found" in f for f in r.summary.flags)
    assert "claim 1: quote not found in the paper" in r.analysis.flags


async def test_invented_number_in_a_statement_is_flagged():
    service, _ = make_service([reading_json(claims=[claim(statement="Peak torque rose by 37.5%.")])])
    r = (await service.read({1: paper()}))[0][1]
    assert "number not found in the paper: 37.5" in r.summary.flags


async def test_placeholder_claims_are_dropped_from_both():
    bad = claim(outcome="not reported", factor="not reported", quote="x", statement="not reported")
    service, _ = make_service([reading_json(claims=[bad, claim()])])
    r = (await service.read({1: paper()}))[0][1]
    assert len(r.analysis.analysis.claims) == 1 and len(r.summary.summary.key_findings) == 1
    assert "1 placeholder claim dropped (no result stated)" in r.analysis.flags
    assert not any(f.startswith("claim 2") for f in r.analysis.flags)          # no stale numbering


async def test_full_text_uses_the_analysis_budget_and_backs_up_facts():
    sections = [("methods", "Methods", "Ten untrained women trained for four weeks. Data were compared with a "
                                       "paired t-test."),
                ("results", "Results", "Peak torque increased after training (p = 0.040)."),
                ("backmatter", "Conflicts", "The authors declare no conflict of interest.")]
    service, provider = make_service([reading_json()])
    r = (await service.read({5: paper(abstract=None)}, {5: paper_text(sections)}))[0][5]
    assert r.analysis.based_on == "full text"
    assert "## Backmatter" in provider.last_kwargs["messages"][1]["content"]   # analysis budget, not summary's
    assert r.analysis.analysis.appraisal.statistics_reported.value == "yes"   # backup_facts found the t-test


async def test_no_text_means_no_call_and_failures_are_warnings():
    service, provider = make_service([ProviderRejected("a", "bad request")])
    results, warnings = await service.read({1: paper(title="First"), 2: paper(abstract="too short")})
    assert results[2].summary.based_on == "title only" and results[2].analysis is None
    assert 1 not in results and warnings == ["could not read: First"] and provider.calls == 1


# ---------- READ_ABSTRACT_FALLBACK (9 Dec 2026): full text with no claims -> read the abstract once more ----------

ABSTRACT = ("Ten untrained women trained for four weeks. Peak torque increased after training (p = 0.040). "
            "This abstract is long enough to be read on its own.")
FULL_SECTIONS = [("methods", "Methods", "Participants were randomly assigned to the two groups. Data were compared "
                                       "with a paired t-test."),
                 ("results", "Results", "A first-stage model of who trained is reported here.")]


def fallback_service(script, on=True):
    service, provider = make_service(script)
    service.abstract_fallback = on
    return service, provider


async def read_full_text(service):
    return await service.read({7: paper(abstract=ABSTRACT)}, {7: paper_text(FULL_SECTIONS)})


async def test_fallback_takes_claims_from_the_abstract_and_keeps_the_full_text_appraisal():
    first = reading_json(claims=[], randomized={"value": "yes",
                                                "quote": "Participants were randomly assigned to the two groups"})
    second = json.loads(reading_json())                          # the abstract reading: one claim, a weaker appraisal
    second["tldr"] = "from the abstract"
    service, provider = fallback_service([first, json.dumps(second)])
    results, warnings = await read_full_text(service)
    r = results[7]
    assert provider.calls == 2 and warnings == []
    assert "title and abstract" in provider.last_kwargs["messages"][0]["content"]       # WHAT["abstract"]
    assert "## Methods" not in provider.last_kwargs["messages"][1]["content"]           # abstract only
    assert [c.quote for c in r.analysis.analysis.claims] == [CLAIM_QUOTE]
    assert r.analysis.analysis.appraisal.randomized.value == "yes"                     # the full text's appraisal
    assert r.analysis.based_on == r.summary.based_on == "full text"
    assert ABSTRACT_FALLBACK_FLAG in r.analysis.flags
    assert not any(f.startswith("claim ") for f in r.analysis.flags)                    # quote verified
    assert r.summary.summary.tldr == "Training raised peak torque."                    # the full text's summary
    assert [f.quote for f in r.summary.summary.key_findings] == [CLAIM_QUOTE]          # rebuilt from the claims


async def test_fallback_claims_are_still_checked():
    service, _ = fallback_service([reading_json(claims=[]),
                                   reading_json(claims=[claim(quote="Strength doubled in every participant")])])
    r = (await read_full_text(service))[0][7]
    assert ABSTRACT_FALLBACK_FLAG in r.analysis.flags
    assert "claim 1: quote not found in the paper" in r.analysis.flags


async def test_fallback_off_makes_no_second_call():
    service, provider = fallback_service([reading_json(claims=[])], on=False)
    r = (await read_full_text(service))[0][7]
    assert provider.calls == 1 and r.analysis.analysis.claims == []
    assert ABSTRACT_FALLBACK_FLAG not in r.analysis.flags


async def test_fallback_not_used_when_the_full_text_has_claims_or_the_abstract_is_short():
    service, provider = fallback_service([reading_json()])
    await read_full_text(service)
    assert provider.calls == 1
    service, provider = fallback_service([reading_json(claims=[])])
    await service.read({7: paper(abstract="too short")}, {7: paper_text(FULL_SECTIONS)})
    assert provider.calls == 1


async def test_fallback_with_no_claims_either_keeps_the_full_text_reading():
    service, provider = fallback_service([reading_json(claims=[]), reading_json(claims=[])])
    r = (await read_full_text(service))[0][7]
    assert provider.calls == 2 and r.analysis.analysis.claims == []
    assert ABSTRACT_FALLBACK_FLAG not in r.analysis.flags
    assert r.summary.summary.key_findings[0].statement == NO_RESULT


async def test_fallback_failure_keeps_the_full_text_reading_with_a_warning():
    service, provider = fallback_service([reading_json(claims=[]), ProviderRejected("a", "bad request")])
    results, warnings = await read_full_text(service)
    r = results[7]
    assert provider.calls == 2 and r.analysis.based_on == "full text" and r.analysis.analysis.claims == []
    assert warnings == ["no claims in the full text, and reading the abstract again failed: Training study"]


def test_descriptive_findings_rule_is_off_by_default_and_only_adds_text():
    """READING_DESCRIPTIVE_FINDINGS (9 Dec 2026): off keeps the measured prompt (and ANALYSIS_VERSION) unchanged."""
    from app.services.analysis_service import DESCRIPTIVE_FINDINGS, reading_prompt
    off, on = reading_prompt(False), reading_prompt(True)
    assert off == READING_PROMPT and DESCRIPTIVE_FINDINGS not in off
    assert on.replace(DESCRIPTIVE_FINDINGS, "") == off
    assert 'direction = "other"' in on
