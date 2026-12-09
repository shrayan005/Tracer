"""
Research ideas, step 4: the "HOW TO DO IT" GUIDE, built by CODE (no LLM call), so it can't invent anything.

    steps            a template per study design (policy as data: DESIGNS), with the idea's own population,
                     factor, comparison and outcomes filled in
    from_papers      counted facts of the papers the idea builds on: designs, typical sample size, durations, sexes
    outcomes         what those papers measured (reuse their measures, so the new results can be compared)
    checklist        what most of the topic's studies did NOT report (from gap_service's counts): report it
    sample size      a power calculation, ONLY from an effect size (Cohen's d / Hedges' g) a linked paper reports;
                     otherwise a note saying why there is none (a pilot study, or the smallest effect that matters)
    reading          the linked papers, most trusted first
"""

import math
import re
import statistics
from collections import Counter
from statistics import NormalDist

from app.domain.ideas import EvidenceItem, GuideStep, IdeaDraft, IdeaGuide, SampleSize
from app.domain.reports import ReportPaper
from app.services.gap_service import _mostly_people, paper_facts, profile

ALPHA, POWER = 0.05, 0.80
MIN_EFFECT = 0.1          # smaller |d| than this gives absurd sample sizes: treated as "no usable effect size"
MAX_OUTCOMES = 8

# (label, reporting guideline, steps). {population} {intervention} {comparison} {outcomes} are filled in by code.
DESIGNS: dict[str, tuple[str, str | None, list[tuple[str, str]]]] = {
    "randomized_trial": ("Randomised controlled trial", "CONSORT", [
        ("Register first", "Register the trial and its main outcome before recruiting (e.g. ClinicalTrials.gov, OSF)."),
        ("Recruit", "Who to recruit: {population}. Write down who is included and excluded, and why."),
        ("Randomise", "Assign participants at random to the intervention ({intervention}) or the comparison "
                      "({comparison}), with the order hidden from whoever recruits."),
        ("Blind", "Keep participants and the people measuring outcomes unaware of the group where possible "
                  "(e.g. a placebo that looks the same)."),
        ("Measure", "Measure the outcomes ({outcomes}) before and after, with the same methods in both groups."),
        ("Analyse", "Compare the groups on the registered main outcome; report effect sizes with confidence "
                    "intervals, not only p-values."),
        ("Share", "Publish the results whatever they show, with the data and analysis code.")]),
    "crossover_trial": ("Randomised crossover trial", "CONSORT (crossover extension)", [
        ("Register first", "Register the study and its main outcome before recruiting."),
        ("Recruit", "Who to recruit: {population}. Each person tries both conditions."),
        ("Randomise the order", "Give the two conditions ({intervention}; {comparison}) in a random order, "
                                "with a wash-out period long enough for any effect to wear off."),
        ("Blind", "Make the conditions look the same where possible (e.g. a placebo)."),
        ("Measure", "Measure the outcomes ({outcomes}) in every session, the same way and at the same time of day."),
        ("Analyse", "Use a paired analysis; check for order and carry-over effects; report effect sizes."),
        ("Share", "Publish the data and analysis code.")]),
    "lab_experiment": ("Controlled laboratory experiment", None, [
        ("Plan", "Write down the hypothesis, main outcome and analysis before collecting data (pre-registration)."),
        ("Recruit", "Who or what to study: {population}."),
        ("Conditions", "Compare the condition ({intervention}) with the comparison ({comparison}), in a random "
                       "or counterbalanced order."),
        ("Measure", "Measure the outcomes ({outcomes}) with calibrated equipment and a fixed protocol."),
        ("Analyse", "Report effect sizes with confidence intervals and the variation between participants."),
        ("Share", "Publish the data and analysis code.")]),
    "cohort": ("Prospective cohort study", "STROBE", [
        ("Define the cohort", "The cohort: {population}. Record each member's exposure at the start: "
                              "{intervention} (exposed) vs {comparison} (not exposed)."),
        ("Follow up", "Follow the cohort long enough for the outcomes ({outcomes}) to change; record who drops "
                      "out and why."),
        ("Confounders", "Measure the things that could explain both exposure and outcome (for people e.g. age, "
                        "sex and health; for firms, regions or countries e.g. size, income and prices)."),
        ("Analyse", "Adjust for the confounders; report effect sizes with confidence intervals."),
        ("Share", "Publish the data and analysis code where consent allows.")]),
    "cross_sectional": ("Cross-sectional study", "STROBE", [
        ("Sample", "Draw a sample that represents the group you want to describe: {population}."),
        ("Measure", "At one time point, measure the factor ({intervention}), the comparison ({comparison}) and "
                    "the outcomes ({outcomes})."),
        ("Analyse", "Report associations with confidence intervals; say clearly that one time point can't show "
                    "cause and effect."),
        ("Share", "Publish the data and analysis code.")]),
    "systematic_review": ("Systematic review", "PRISMA", [
        ("Register", "Register the protocol (e.g. PROSPERO or OSF) with the question, criteria and search plan."),
        ("Question", "Define it as population ({population}), intervention ({intervention}), comparison "
                     "({comparison}) and outcomes ({outcomes})."),
        ("Search", "Search at least two databases with a written search string; also check the reference lists "
                   "of the papers found."),
        ("Screen", "Two people screen titles, abstracts and full texts independently; record the reasons for "
                   "every exclusion."),
        ("Appraise", "Rate each study's risk of bias with a tool that fits its design (e.g. RoB 2 for "
                     "randomised trials, ROBINS-I for non-randomised studies, a checklist for qualitative or "
                     "economic studies)."),
        ("Synthesise", "Summarise the results by outcome; explain where and why the studies disagree.")]),
    "meta_analysis": ("Systematic review with meta-analysis", "PRISMA", [
        ("Register", "Register the protocol (e.g. PROSPERO) with the question and the planned analysis."),
        ("Question", "Population {population}; intervention {intervention}; comparison {comparison}; "
                     "outcomes {outcomes}."),
        ("Search and screen", "Search several databases; two people screen independently."),
        ("Extract", "Extract means, standard deviations and sample sizes for every outcome; contact authors "
                    "when they are missing."),
        ("Pool", "Pool effect sizes with a random-effects model; report heterogeneity (I²) and look for "
                 "publication bias."),
        ("Explore", "Use subgroups or meta-regression to test why results differ (e.g. population, dose, duration).")]),
    "benchmark": ("Benchmark / comparative evaluation", None, [
        ("Setup", "Fix the datasets, metrics ({outcomes}) and compute budget before running anything."),
        ("Baselines", "Compare the method ({intervention}) with the comparison ({comparison}) and the strongest "
                      "published baselines, re-run under the same conditions."),
        ("Repeat", "Run every configuration with several random seeds; report the mean and the spread."),
        ("Ablate", "Remove one part at a time to show which part causes the gain."),
        ("Share", "Release the code, configuration and trained models.")]),
    "qualitative": ("Qualitative study", "COREQ", [
        ("Sample", "Choose participants purposefully, to cover different views: {population}."),
        ("Collect", "Run semi-structured interviews or focus groups on the subject ({intervention}); record "
                    "and transcribe them."),
        ("Analyse", "Code the transcripts (e.g. thematic analysis), with two coders for part of the data."),
        ("Report", "Report the themes with quotes, and how the researchers' own views were handled.")]),
    # economics, trade and policy (9 Dec 2026): a past event or a policy is studied in data and documents
    "time_series": ("Time-series analysis", None, [
        ("Data", "Assemble a long, consistent series of the outcomes ({outcomes}) for {population}, from one "
                 "source throughout (e.g. official trade statistics)."),
        ("Define the change", "Fix the event or period to test ({intervention}) and what it is compared with "
                              "({comparison}) before looking at the results."),
        ("Model", "Fit a model that allows for trend and seasonality (e.g. segmented regression or ARIMA); add "
                  "a comparison series the event did not affect, if one exists."),
        ("Robustness", "Check that the result holds with other time windows, data sources and model choices."),
        ("Share", "Publish the data series and analysis code.")]),
    "policy_analysis": ("Policy analysis", None, [
        ("Documents", "Collect the policy documents on the subject ({intervention}): laws, treaties, "
                      "notifications, and the earlier analyses of them."),
        ("Stakeholders", "Interview or survey the people affected ({population}), e.g. officials, firms and "
                         "civil society."),
        ("Compare", "Compare the current arrangement with the alternative ({comparison}) item by item, with "
                    "criteria written down first (e.g. cost, access, fairness)."),
        ("Evidence", "Back each recommendation with data on the outcomes ({outcomes}) where it exists, and "
                     "say where it does not."),
        ("Report", "Report the documents used, who was interviewed and how, and the recommendations.")]),
    "other": ("Study", None, [
        ("Plan", "Write down the question, the main outcome and the analysis before collecting data."),
        ("Study", "Who or what to study: {population}. Factor: {intervention}. Compared with: {comparison}."),
        ("Measure", "Measure the outcomes ({outcomes}) the same way the earlier papers did, so the results can "
                    "be compared."),
        ("Report", "Report effect sizes with confidence intervals and share the data and code.")]),
}

# What the topic's studies rarely report -> what the new study should report (gap_service's fact names)
CHECKLIST = {"blinded": "Say whether participants and assessors were blinded",
             "randomized": "Say how participants or conditions were randomised",
             "control_group": "Include a control group or condition",
             "effect_sizes": "Report effect sizes (e.g. Cohen's d) with confidence intervals",
             "statistics_reported": "Report statistical tests and the variation across runs or participants",
             "data_available": "Share the data and analysis code",
             "conflicts_declared": "Declare conflicts of interest and funding"}
PARTICIPANT_FACTS = ("blinded", "randomized", "control_group")
# Cohen's d / Hedges' g compare groups of PEOPLE: for trade statistics or benchmarks "report effect sizes" is noise
# (9 Dec 2026, topic 7: "none of 5 studies here did" on a trade-policy topic). gap_service skips it the same way.
PEOPLE_ONLY = ("effect_sizes",)
PAIRED = ("crossover_trial", "lab_experiment")
POOLED_DESIGNS = ("meta_analysis", "systematic_review")      # their sample size is the studies they pooled
NO_SAMPLE = ("systematic_review", "meta_analysis", "benchmark", "qualitative", "time_series", "policy_analysis")

EFFECT = re.compile(r"\b(?:cohen'?s\s+d|hedges'?\s+g|d|g)\s*[=:]\s*[-−]?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


def fill(text: str, idea: IdeaDraft) -> str:
    return text.format(population=idea.population, intervention=idea.intervention, comparison=idea.comparison,
                       outcomes=", ".join(idea.outcomes))


def linked_papers(idea: IdeaDraft, evidence: list[EvidenceItem], papers: list[ReportPaper]) -> list[ReportPaper]:
    """The papers the idea's evidence comes from; all papers if it only cites topic-wide gaps (or < 2 papers)."""
    by_id = {e.id: e for e in evidence}
    ids = {pid for eid in idea.based_on if eid in by_id for pid in by_id[eid].papers}
    linked = [p for p in papers if p.paper_id in ids]
    return linked if len(linked) >= 2 else papers


def effect_sizes(papers: list[ReportPaper]) -> list[tuple[float, str]]:
    """(|d or g|, in-text citation) for every effect size the papers' claims state."""
    found = []
    for p in papers:
        if p.analysis is None:
            continue
        for claim in p.analysis.analysis.claims:
            for text in (claim.magnitude or "", claim.quote):
                for match in EFFECT.finditer(text):
                    value = float(match.group(1))
                    if MIN_EFFECT <= value <= 5:
                        found.append((value, p.in_text))
    return found


def sample_size(design: str, papers: list[ReportPaper]) -> SampleSize | None:
    """n for 80% power at alpha 0.05 from the SMALLEST reported effect (the cautious choice)."""
    if design in NO_SAMPLE:
        return None
    effects = effect_sizes(papers)
    if not effects:
        return SampleSize(note="None of these papers reports an effect size (Cohen's d or Hedges' g), so a sample "
                               "size can't be calculated from them. Run a small pilot study first, or base it on "
                               "the smallest effect that would matter in practice.")
    d, source = min(effects)
    z = NormalDist().inv_cdf(1 - ALPHA / 2) + NormalDist().inv_cdf(POWER)
    if design in PAIRED:                       # each person does both conditions: one group, paired test
        n = math.ceil((z / d) ** 2) + 1
        return SampleSize(per_group=n, total=n, effect_size=d, source=source,
                          note=f"{n} participants (each does both conditions) give 80% power at alpha 0.05 "
                               f"if the effect is as large as in {source} (d = {d:g}). A smaller real effect "
                               "needs more people; add about 15% for drop-outs.")
    n = math.ceil(2 * (z / d) ** 2) + 1
    return SampleSize(per_group=n, total=2 * n, effect_size=d, source=source,
                      note=f"{n} per group ({2 * n} in total) give 80% power at alpha 0.05 if the effect is as "
                           f"large as in {source} (d = {d:g}). A smaller real effect needs more people; add "
                           "about 15% for drop-outs.")


def from_papers(papers: list[ReportPaper]) -> list[str]:
    facts = [paper_facts(p.in_text, p.study_type, p.analysis, []) for p in papers if p.analysis is not None]
    if not facts:
        return []
    pr = profile(facts)
    designs = ", ".join(f"{n} {d.replace('_', ' ')}" for d, n in pr.designs.most_common())
    lines = [f"{pr.n_papers} linked {'study' if pr.n_papers == 1 else 'studies'}: {designs}."]
    # a review's n is everyone in the studies it pooled (9 Dec 2026 sweep, vitamin D: "median n = 2687 (range
    # 302–5072)" mixed a 5072-person review with one trial): count the studies that recruited their own sample
    sizes = sorted(f.sample_size for f in facts if f.sample_size is not None and f.study_type not in POOLED_DESIGNS)
    if _mostly_people(pr) and len(sizes) == 1:
        lines.append(f"Sample size: n = {sizes[0]} (1 study).")
    elif _mostly_people(pr) and sizes:
        lines.append(f"Sample size: median n = {statistics.median(sizes):g} (range {sizes[0]}–{sizes[-1]}).")
    known = Counter({k: v for k, v in pr.durations.items() if k not in ("not reported", "not applicable")})
    if known:
        lines.append("Duration: " + ", ".join(f"{d} in {n} {'study' if n == 1 else 'studies'}"
                                              for d, n in known.most_common()) + ".")
    sexes = Counter({k: v for k, v in pr.sexes.items() if k != "not applicable"})
    if _mostly_people(pr) and sexes:
        names = {"male": "men only", "female": "women only", "mixed": "both sexes", "not reported": "sex not reported"}
        lines.append("Participants: " + ", ".join(f"{n} {names.get(s, s)}" for s, n in sexes.most_common()) + ".")
    return lines


def checklist(design: str, all_papers: list[ReportPaper]) -> list[str]:
    """What a third of the topic's studies or fewer reported (the same 1/3 rule as gap_service)."""
    facts = [paper_facts(p.in_text, p.study_type, p.analysis, []) for p in all_papers if p.analysis is not None]
    if not facts:
        return []
    pr = profile(facts)
    out = []
    for fact, text in CHECKLIST.items():
        if fact in PARTICIPANT_FACTS and (design in NO_SAMPLE or not _mostly_people(pr)):
            continue
        if fact in PEOPLE_ONLY and not _mostly_people(pr):
            continue
        applicable, yes = pr.fact_applicable[fact], pr.fact_yes[fact]
        if applicable >= 3 and yes * 3 <= applicable:
            out.append(f"{text}: {'none' if yes == 0 else f'only {yes}'} of {applicable} studies here did.")
    return out


def outcomes_measured(papers: list[ReportPaper]) -> list[str]:
    seen: dict[str, str] = {}
    for p in papers:
        if p.analysis is None:
            continue
        for claim in p.analysis.analysis.claims:
            key = " ".join(claim.outcome.lower().split())
            if key and key not in seen:
                seen[key] = f"{claim.outcome} {p.in_text}"
    return list(seen.values())[:MAX_OUTCOMES]


def build_guide(idea: IdeaDraft, evidence: list[EvidenceItem], papers: list[ReportPaper]) -> IdeaGuide:
    label, guideline, steps = DESIGNS.get(idea.design, DESIGNS["other"])
    linked = linked_papers(idea, evidence, papers)
    reading = sorted(linked, key=lambda p: (-p.trust.level, p.rank))
    return IdeaGuide(
        design_label=label, reporting_guideline=guideline,
        steps=[GuideStep(title=t, detail=fill(d, idea)) for t, d in steps],
        from_papers=from_papers(linked), outcomes_measured=outcomes_measured(linked),
        report_checklist=checklist(idea.design, papers), sample_size=sample_size(idea.design, linked),
        reading=[p.paper_id for p in reading][:6])
