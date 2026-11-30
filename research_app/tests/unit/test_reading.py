"""One reading per paper (summary + analysis in one call): schema, conversion, checks and the service with a fake LLM."""

import json

from app.domain.errors import ProviderRejected
from app.domain.schemas import PaperReading, PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.fulltext_context import paper_text
from app.services.reading_service import READING_PROMPT, ReadingService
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
