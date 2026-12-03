"""
Support-check suite (draft writer v2, item 5a): how well does the LOCAL NLI model (app/services/support_check.py)
tell a quote that supports a sentence from one that does not?

    python -m app.evals run support-check          scorecard (no LLM calls: the model runs on this machine)
    python -m app.evals.support_eval [--model M --file F] [--premise quote|window|paragraph] [--drafts]
                                                   the same measurement printed (compare models); no database
                                                   unless --drafts (the real draft sentences, unlabelled)

Items: the labelled judge-check items (evals/gold/judge_check.yaml: claim, quote, paragraph, label) with the
claim turned into a plain sentence (what a draft sentence looks like), plus planted errors made from the items
labelled "supports", whose right answer is known:
    opposite          the claim's direction flipped (increased -> decreased)     caught if "contradicted"
    wrong population  the claim about "elderly men with heart failure"           caught if not "supported"
    wrong quote       another paper's quote as the evidence                      caught if not "supported"
Premises compared: the quote alone, the quote with the sentences around it ("window"), the paragraph (cut around
the quote). Thresholds are swept so the settings can be picked from the numbers.
"""

import argparse
import asyncio
import time
from dataclasses import dataclass
from types import SimpleNamespace

from app.config import get_settings
from app.domain.schemas import Claim
from app.evals.cases import EvalCase
from app.evals.grounding import FLIP, WRONG_POPULATION
from app.evals.labels import load_labels
from app.evals.runner import Services, SuiteResult, suite
from app.services.support_check import Support, SupportChecker, claim_text, find_quote, premise_window, verdict

PREMISES = ("quote", "window", "paragraph")
FORMS = ("full", "core")                 # how a claim is written as a sentence (claim_sentence)
SHOW_MISSES = ("core", "window")         # list the missed planted opposites of this form + premise
VERDICT_NAMES = ("supported", "unclear", "contradicted")
HUMAN = ("supports", "partly", "does not support", "other study", "opposite")
PARAGRAPH_CHARS = 1200      # the paragraph around the quote (the model then cuts it at MAX_TOKENS)
SWEEP = (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
VERB = {"increase": "increased", "decrease": "decreased", "no difference": "did not differ",
        "association": "was associated with", "other": "changed"}


@dataclass
class Pair:
    uid: str
    human: str | None           # the label (None for planted errors)
    planted: str | None         # "opposite" / "wrong population" / "wrong quote" / None
    sentence: str               # hypothesis
    quote: str
    paragraph: str


def claim_sentence(c: Claim, form: str = "full", population: bool = False) -> str:
    """A claim as a plain sentence. full = what a draft would write: "In older adults, leg strength increased
    with creatine vs placebo (p < 0.05)."; core = only outcome, direction and factor ("Leg strength increased with
    creatine vs placebo."): the quote rarely repeats the population (it is in the Methods), and NLI reads a detail
    the quote does not state as "neutral". population=True keeps the population in a core sentence (the planted
    wrong-population errors)."""
    factor = c.factor.strip()
    joiner = " " if c.direction == "association" else " with " if c.direction != "no difference" else " for "
    body = f"{c.outcome} {VERB.get(c.direction, 'changed')}{joiner}{factor}"
    if form == "core":
        return f"In {c.population}, {body}." if population else f"{body[:1].upper()}{body[1:]}."
    size = f" ({c.magnitude})" if c.magnitude and c.magnitude.strip().lower() != "not reported" else ""
    return f"In {c.population}, {body}{size}."


# ---------- premises ----------

def window(quote: str, paragraph: str) -> str:
    return premise_window(quote, paragraph)


def paragraph_premise(quote: str, paragraph: str, max_chars: int = PARAGRAPH_CHARS) -> str:
    if len(paragraph) <= max_chars:
        return paragraph
    at = max(0, find_quote(quote, paragraph))
    start = max(0, min(at - max_chars // 3, len(paragraph) - max_chars))
    return paragraph[start:start + max_chars]


def premise(kind: str, quote: str, paragraph: str) -> str:
    if kind == "quote":
        return quote
    if kind == "window":
        return window(quote, paragraph)
    return paragraph_premise(quote, paragraph)


# ---------- items ----------

def build_pairs(labelled: list[dict], form: str = "full") -> list[Pair]:
    """Labelled items + planted errors from the ones labelled "supports"."""
    pairs: list[Pair] = []
    for row in labelled:
        c = Claim.model_validate(row["claim_data"])
        pairs.append(Pair(row["id"], row["human"], None, claim_sentence(c, form), row["quote"], row["paragraph"]))
    good = [p for p, row in zip(pairs, labelled) if row["human"] == "supports"]
    for n, (p, row) in enumerate(((p, r) for p, r in zip(pairs, labelled) if r["human"] == "supports")):
        c = Claim.model_validate(row["claim_data"])
        if c.direction in FLIP:
            pairs.append(Pair(f"{p.uid}-opposite", None, "opposite",
                              claim_sentence(c.model_copy(update={"direction": FLIP[c.direction]}), form),
                              p.quote, p.paragraph))
        pairs.append(Pair(f"{p.uid}-population", None, "wrong population",
                          claim_sentence(c.model_copy(update={"population": WRONG_POPULATION}), form, population=True),
                          p.quote, p.paragraph))
        # another paper's evidence: the next "supports" item from a different paper
        paper = p.uid.rsplit("-", 1)[0]
        other = next((g for g in good[n + 1:] + good[:n] if g.uid.rsplit("-", 1)[0] != paper), None)
        if other:
            pairs.append(Pair(f"{p.uid}-quote", None, "wrong quote", p.sentence, other.quote, other.paragraph))
    return pairs


# ---------- measuring ----------

def _share(n: int, d: int) -> float:
    return n / d if d else 0.0


def caught(pair: Pair, v: str) -> bool:
    return v == "contradicted" if pair.planted == "opposite" else v != "supported"


def summarize(pairs: list[Pair], scores: list[Support], settings, tag: str = "") -> tuple[dict[str, float], list[str]]:
    """Metrics + confusion matrix for one premise kind at the settings' thresholds."""
    verdicts = [verdict(s, settings) for s in scores]
    real = [(p, v) for p, v in zip(pairs, verdicts) if p.planted is None]
    planted = [(p, v) for p, v in zip(pairs, verdicts) if p.planted]
    supported = [v for p, v in real if p.human == "supports"]
    doubtful = [v for p, v in real if p.human != "supports"]
    metrics = {
        f"{tag}labelled": float(len(real)),
        # on the items labelled "supports": how often the check raises a false alarm
        f"{tag}false_contradicted_on_supported": _share(supported.count("contradicted"), len(supported)),
        f"{tag}not_supported_on_supported": _share(len(supported) - supported.count("supported"), len(supported)),
        # on the items labelled anything else (partly, does not support, other study, opposite)
        f"{tag}flagged_on_doubtful": _share(len(doubtful) - doubtful.count("supported"), len(doubtful)),
        # supported vs not, as a yes/no decision against the label
        f"{tag}accuracy_supported_or_not": _share(
            sum((v == "supported") == (p.human == "supports") for p, v in real), len(real)),
        f"{tag}planted_caught": _share(sum(caught(p, v) for p, v in planted), len(planted)),
    }
    for kind in ("opposite", "wrong population", "wrong quote"):
        of_kind = [(p, v) for p, v in planted if p.planted == kind]
        if of_kind:
            metrics[f"{tag}planted_{kind.replace(' ', '_')}_caught"] = _share(sum(caught(p, v) for p, v in of_kind),
                                                                              len(of_kind))
    rows = [f"{tag or ''}confusion (label -> supported / unclear / contradicted):"]
    for label in HUMAN:
        vs = [v for p, v in real if p.human == label]
        if vs:
            rows.append(f"  {label:17} " + " / ".join(str(vs.count(name)) for name in VERDICT_NAMES))
    for kind in ("opposite", "wrong population", "wrong quote"):
        vs = [v for p, v in planted if p.planted == kind]
        if vs:
            rows.append(f"  planted {kind:9} " + " / ".join(str(vs.count(name)) for name in VERDICT_NAMES))
    return metrics, rows


def sweep(pairs: list[Pair], scores: list[Support]) -> list[str]:
    """For each threshold: contradiction alarms on "supports" items vs opposites caught; and entailment: share of
    "supports" items called supported vs share of doubtful + planted (not opposite) items called supported."""
    sup = [s for p, s in zip(pairs, scores) if p.human == "supports"]
    bad = [s for p, s in zip(pairs, scores) if (p.planted or p.human) not in ("supports", "opposite")]
    opp = [s for p, s in zip(pairs, scores) if "opposite" in (p.planted, p.human)]
    rows = ["  t    | contradict>=t: false alarm on supports / opposites caught | "
            "entail>=t: supports passed / doubtful+planted passed"]
    for t in SWEEP:
        rows.append(f"  {t:.1f}  | {sum(s.contradict >= t for s in sup):2}/{len(sup)}"
                    f"  {sum(s.contradict >= t for s in opp):2}/{len(opp)}"
                    f"                                  | {sum(s.entail >= t for s in sup):2}/{len(sup)}"
                    f"  {sum(s.entail >= t for s in bad):2}/{len(bad)}")
    return rows


async def measure(checker: SupportChecker, settings, kinds=PREMISES, forms=FORMS,
                  labelled: list[dict] | None = None) -> tuple[dict[str, float], list[str]]:
    """Every sentence form x premise kind. Metric names: "<form>.<premise>.<metric>"."""
    labelled = labelled if labelled is not None else load_labels()
    metrics: dict[str, float] = {}
    details = [f"model: {checker.model_name} · thresholds: contradict {settings.support_contradict_threshold} / "
               f"entail {settings.support_entail_threshold}"]
    for form in forms:
        pairs = build_pairs(labelled, form)
        if form == forms[0]:
            details.append(f"{sum(p.planted is None for p in pairs)} labelled + {sum(bool(p.planted) for p in pairs)}"
                           " planted pairs per form")
            await checker.score([(pairs[0].quote, pairs[0].sentence)])      # load the model outside the timing
        for kind in kinds:
            started = time.perf_counter()
            scores = await checker.score([(premise(kind, p.quote, p.paragraph), p.sentence) for p in pairs])
            ms = (time.perf_counter() - started) * 1000 / len(pairs)
            tag = f"{form}.{kind}."
            m, rows = summarize(pairs, scores, settings, tag=tag)
            metrics |= m | {f"{tag}ms_per_pair": round(ms, 1)}
            details += [f"--- sentence: {form} · premise: {kind} ({ms:.0f} ms/pair) ---", *rows,
                        "  sweep:", *sweep(pairs, scores)]
            for p, s in zip(pairs, scores):
                v = verdict(s, settings)
                if (p.human == "supports" and v == "contradicted") or (p.planted == "opposite" and v != "contradicted"
                                                                        and (form, kind) == SHOW_MISSES):
                    details.append(f"  {'MISSED opposite' if p.planted else 'FALSE ALARM'} {p.uid}: {v} "
                                   f"(e {s.entail:.2f} n {s.neutral:.2f} c {s.contradict:.2f}) — {p.sentence[:90]}")
    return metrics, details


# ---------- real draft sentences (no labels: how often would the check speak up?) ----------

async def draft_pairs() -> list[Pair]:
    """Every cited claim of the finished drafts in the database: (sentence, quote, passage). These all passed the
    code checks, so most should be supported: the share called "contradicted" is mostly false alarms."""
    from sqlalchemy import select

    from app.repositories.models import Draft
    from app.repositories.session import session_scope
    async with session_scope() as session:
        rows = (await session.execute(select(Draft.id, Draft.lead, Draft.sections)
                                      .where(Draft.status == "done").order_by(Draft.id))).all()
    out = []
    for draft_id, lead, sections in rows:
        groups = [("lead", lead or [])] + [(s.get("key", "?"), s.get("parts", [])) for s in sections or []]
        for key, parts in groups:
            for n, part in enumerate(parts):
                cite = part.get("citation") or {}
                if part.get("kind", "claim") == "claim" and cite.get("quote"):
                    out.append(Pair(f"draft {draft_id} · {key} · {n}", None, None, part["text"], cite["quote"],
                                    cite.get("passage") or cite["quote"]))
    return out


async def measure_drafts(checker: SupportChecker, settings, pairs: list[Pair],
                         kinds=("quote", "window")) -> tuple[dict[str, float], list[str]]:
    metrics: dict[str, float] = {"drafts.sentences": float(len(pairs))}
    details = [f"--- real draft sentences ({len(pairs)}, unlabelled; all passed the code checks) ---"]
    for kind in kinds:
        for cleaned in (False, True):
            tag = f"drafts.{kind}{'.no_attribution' if cleaned else ''}"
            started = time.perf_counter()
            scores = await checker.score([(premise(kind, p.quote, p.paragraph),
                                           claim_text(p.sentence) if cleaned else p.sentence) for p in pairs])
            ms = (time.perf_counter() - started) * 1000 / len(pairs)
            vs = [verdict(s, settings) for s in scores]
            for name in VERDICT_NAMES:
                metrics[f"{tag}.{name}"] = _share(vs.count(name), len(vs))
            metrics[f"{tag}.ms_per_pair"] = round(ms, 1)
            details.append(f"  {tag}: " + " / ".join(f"{name} {vs.count(name)}" for name in VERDICT_NAMES)
                           + f" ({ms:.0f} ms/pair)")
            if kind == "window" and cleaned:     # the premise + sentence the pipeline should use
                details += [f"  CONTRADICTED {p.uid} (c {s.contradict:.2f}): {claim_text(p.sentence)[:120]} <- "
                            f"\"{p.quote[:120]}\"" for p, s, v in zip(pairs, scores, vs) if v == "contradicted"]
    return metrics, details


@suite("support-check")
async def support_check(cases: list[EvalCase], services: Services) -> SuiteResult:
    """The local NLI model against the labelled judge-check items + planted errors, then the verdicts it would give
    the real draft sentences in the database. Uses no cases and no LLM."""
    checker, settings = SupportChecker(), get_settings()
    metrics, details = await measure(checker, settings)
    drafts = await draft_pairs()
    if drafts:
        m, d = await measure_drafts(checker, settings, drafts)
        metrics |= m
        details += d
    return metrics, details


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.evals.support_eval")
    parser.add_argument("--model", default=None)
    parser.add_argument("--file", default=None, help="ONNX file in the model repo, e.g. onnx/model.onnx")
    parser.add_argument("--premise", nargs="+", choices=PREMISES, default=list(PREMISES))
    parser.add_argument("--form", nargs="+", choices=FORMS, default=list(FORMS), help="how claims become sentences")
    parser.add_argument("--contradict", type=float, default=None)
    parser.add_argument("--entail", type=float, default=None)
    parser.add_argument("--drafts", action="store_true", help="also the real draft sentences (needs the database)")
    args = parser.parse_args()
    s = get_settings()
    settings = SimpleNamespace(
        support_contradict_threshold=args.contradict if args.contradict is not None else s.support_contradict_threshold,
        support_entail_threshold=args.entail if args.entail is not None else s.support_entail_threshold)
    checker = SupportChecker(args.model, model_file=args.file)
    started = time.perf_counter()

    async def both():
        metrics, details = await measure(checker, settings, kinds=args.premise, forms=tuple(args.form))
        if args.drafts:
            m, d = await measure_drafts(checker, settings, await draft_pairs())
            metrics, details = metrics | m, details + d
        return metrics, details
    metrics, details = asyncio.run(both())
    print("\n".join(details))
    for k, v in metrics.items():
        print(f"{k:55} {v:.3f}")
    print(f"total {time.perf_counter() - started:.1f}s (model load included)")


if __name__ == "__main__":
    main()
