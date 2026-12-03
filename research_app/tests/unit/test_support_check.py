"""Local support check (draft writer v2, 5a): label order from the model's config, order kept despite length-sorted
batches, one load per checker, clear errors the pipeline can catch, verdict thresholds, and the support-check eval's
pairs + metrics. Fake models only: no ONNX, no network."""

from types import SimpleNamespace

import numpy as np
import pytest

from app.domain.schemas import Claim
from app.evals import support_eval as se
from app.services import support_check as sc
from app.services.support_check import (OnnxNli, Support, SupportChecker, SupportCheckUnavailable, label_slots,
                                        verdict)


class FakeNli:
    """Entailment when every word of the hypothesis is in the premise; contradiction when the premise says "not"."""

    def __init__(self):
        self.batches: list[int] = []

    def predict(self, pairs):
        self.batches.append(len(pairs))
        out = []
        for premise, hypothesis in pairs:
            if " not " in f" {premise} ":
                out.append(Support(0.05, 0.05, 0.9))
            elif set(hypothesis.lower().split()) <= set(premise.lower().split()):
                out.append(Support(0.9, 0.05, 0.05))
            else:
                out.append(Support(0.1, 0.8, 0.1))
        return out


def settings(contradict=0.5, entail=0.5):
    return SimpleNamespace(support_contradict_threshold=contradict, support_entail_threshold=entail)


def checker(model=None, **kw):
    return SupportChecker("fake/nli", model_file="x.onnx", cache_dir="nowhere", max_tokens=256,
                          factory=(lambda: model) if model else kw.pop("factory"), **kw)


# ---------- labels ----------

def test_label_order_is_read_from_the_model_config_not_assumed():
    assert label_slots({"0": "contradiction", "1": "entailment", "2": "neutral"}) == \
        {"contradict": 0, "entail": 1, "neutral": 2}                       # Xenova/nli-deberta-v3-*
    assert label_slots({"0": "entailment", "1": "neutral", "2": "contradiction"}) == \
        {"entail": 0, "neutral": 1, "contradict": 2}                       # DeBERTa-v3-base-mnli-fever-anli
    binary = label_slots({"0": "entailment", "1": "not_entailment"})
    assert sc.to_support([0.3, 0.7], binary) == Support(entail=0.3, neutral=0.7, contradict=0.0)
    with pytest.raises(ValueError, match="no entailment label"):
        label_slots({"0": "positive", "1": "negative"})


def test_onnx_model_feeds_only_the_inputs_the_graph_has_and_maps_the_logits():
    class Enc:
        def __init__(self, n):
            self.ids, self.attention_mask, self.type_ids = [1] * n, [1] * n, [0] * n

    class Session:
        def run(self, _, feed):
            self.feed = feed
            return [np.array([[5.0, 0.0, 0.0], [0.0, 0.0, 5.0]])]

    model = object.__new__(OnnxNli)
    model.tokenizer = SimpleNamespace(encode_batch=lambda pairs: [Enc(3) for _ in pairs])
    model.session, model.inputs = Session(), {"input_ids", "attention_mask"}
    model.slots = label_slots({"0": "contradiction", "1": "entailment", "2": "neutral"})
    first, second = model.predict([("p", "h"), ("p2", "h2")])
    assert set(model.session.feed) == {"input_ids", "attention_mask"}      # no token_type_ids for this graph
    assert first.contradict > 0.98 and second.neutral > 0.98
    assert abs(first.entail + first.neutral + first.contradict - 1) < 1e-9


# ---------- the checker ----------

async def test_scores_come_back_in_the_callers_order_and_the_model_loads_once():
    model, loads = FakeNli(), []
    check = SupportChecker("fake/nli", model_file="x", cache_dir="d", max_tokens=256, batch=2,
                           factory=lambda: loads.append(1) or model)
    assert await check.score([]) == [] and loads == []                     # nothing to check: no load
    pairs = [("creatine did not change strength at all in this long sentence", "creatine changed strength"),
             ("strength rose", "strength rose"),
             ("a b c", "x y")]
    scores = await check.score(pairs)
    assert [verdict(s, settings()) for s in scores] == ["contradicted", "supported", "unclear"]
    assert model.batches == [2, 1]
    await check.score([("a", "a")])
    assert loads == [1]


async def test_a_model_that_cannot_load_raises_a_clear_error_and_is_not_retried_at_once():
    calls = []

    def missing():
        calls.append(1)
        raise FileNotFoundError("data/models/nli: no such file")
    check = SupportChecker("fake/nli", model_file="x", cache_dir="d", max_tokens=256, factory=missing)
    with pytest.raises(SupportCheckUnavailable, match="FileNotFoundError"):
        await check.score([("a", "b")])
    with pytest.raises(SupportCheckUnavailable, match="no such file"):
        await check.score([("a", "b")])
    assert calls == [1]                                                     # remembered, not re-downloaded per call


async def test_a_failure_while_scoring_is_the_same_catchable_error():
    class Broken:
        def predict(self, pairs):
            raise RuntimeError("ONNX: bad input")
    with pytest.raises(SupportCheckUnavailable, match="bad input"):
        await checker(Broken()).score([("a", "b")])

    class Short:
        def predict(self, pairs):
            return []
    with pytest.raises(SupportCheckUnavailable, match="0 scores for 1 pairs"):
        await checker(Short()).score([("a", "b")])


def test_verdict_thresholds():
    s = Support(entail=0.6, neutral=0.0, contradict=0.4)
    assert verdict(s, settings(contradict=0.5, entail=0.5)) == "supported"
    assert verdict(s, settings(contradict=0.3, entail=0.5)) == "contradicted"   # contradiction is checked first
    assert verdict(s, settings(contradict=0.5, entail=0.7)) == "unclear"


def test_who_said_it_is_taken_out_of_the_sentence():
    assert sc.claim_text("As Tay et al. observed, efficient models are crucial for long sequences.") == \
        "Efficient models are crucial for long sequences."
    assert sc.claim_text("Khan et al. explained that results intrigued the vision community.") == \
        "Results intrigued the vision community."
    assert sc.claim_text("Strength rose by 10% (Smith et al., 2020) [3].") == "Strength rose by 10%."
    assert sc.claim_text("Transformers gained attention, as noted by Tay et al.") == "Transformers gained attention."
    assert sc.claim_text("Leg strength (in kg) increased.") == "Leg strength (in kg) increased."   # not a citation
    assert sc.claim_text("Bazi et al. proposed a scene-classification method.") == \
        "The authors proposed a scene-classification method."             # the quote says "we propose"
    assert sc.claim_text("Using a randomized, double-blind design, Pasman et al. found that performance did not "
                         "change.") == "Performance did not change."
    assert sc.claim_text("Pooling trials, Chilibeck et al. conducted a meta-analysis.") == \
        "Pooling trials, the authors conducted a meta-analysis."


def test_settings_have_the_support_block():
    from app.config import Settings
    fields = Settings.model_fields
    assert fields["support_check"].default == "flag"
    for name in ("support_model", "support_model_file", "support_contradict_threshold", "support_entail_threshold"):
        assert name in fields


# ---------- the support-check eval ----------

def claim(**over):
    base = dict(outcome="leg strength", factor="creatine vs placebo", population="older adults", direction="increase",
                magnitude="p < 0.05", quote="Leg strength increased more with creatine than placebo (p < 0.05).")
    return Claim.model_validate(base | over)


def test_claims_become_plain_sentences():
    assert se.claim_sentence(claim()) == "In older adults, leg strength increased with creatine vs placebo (p < 0.05)."
    assert se.claim_sentence(claim(direction="no difference", magnitude="not reported")) == \
        "In older adults, leg strength did not differ for creatine vs placebo."
    assert se.claim_sentence(claim(), "core") == "Leg strength increased with creatine vs placebo."
    assert se.claim_sentence(claim(), "core", population=True) == "In older adults, leg strength increased with " \
                                                                   "creatine vs placebo."


def test_window_adds_the_sentences_around_the_quote():
    para = "Methods were standard. Strength rose by 10%. This was not significant. Data are shown in Table 2."
    assert se.window("Strength rose by 10%.", para) == \
        "Methods were standard. Strength rose by 10%. This was not significant."
    assert se.window("not in it", para) == "not in it"
    assert se.premise("quote", "q", para) == "q"


def row(uid, human, **over):
    c = claim(**over)
    return {"id": uid, "human": human, "quote": c.quote, "paragraph": c.quote, "claim_data": c.model_dump()}


def test_planted_errors_come_only_from_supported_items():
    pairs = se.build_pairs([row("a-1-1", "supports"), row("b-2-1", "supports", direction="association"),
                            row("c-3-1", "partly")])
    planted = [(p.uid, p.planted) for p in pairs if p.planted]
    assert ("a-1-1-opposite", "opposite") in planted
    assert ("b-2-1-opposite", "opposite") in planted                  # association -> no difference
    assert not any(uid.startswith("c-3-1") for uid, _ in planted)
    swapped = next(p for p in pairs if p.uid == "a-1-1-quote")
    assert swapped.sentence == pairs[0].sentence and swapped.planted == "wrong quote"


async def test_the_eval_counts_false_alarms_and_caught_errors():
    labelled = [row("a-1-1", "supports", quote="older adults leg strength increased with creatine vs placebo"),
                row("b-2-1", "opposite", quote="leg strength did not change")]
    for r in labelled:
        r["paragraph"] = r["quote"]
        r["claim_data"]["quote"] = r["quote"]
    check = checker(FakeNli())
    metrics, details = await se.measure(check, settings(), kinds=("quote",), forms=("full",), labelled=labelled)
    assert metrics["full.quote.labelled"] == 2
    assert metrics["full.quote.false_contradicted_on_supported"] == 0.0
    assert metrics["full.quote.flagged_on_doubtful"] == 1.0                 # the "opposite" item is not passed
    assert metrics["full.quote.planted_wrong_population_caught"] == 1.0
    assert "full.quote.ms_per_pair" in metrics
    assert any("confusion" in d for d in details) and any("sweep" in d for d in details)
