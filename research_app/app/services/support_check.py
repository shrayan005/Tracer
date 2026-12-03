"""
Local support check (draft writer v2, item 5a): does a quote actually SUPPORT the sentence that cites it?

The code checks (grounding.py, ask_service.Checker) prove the quote is really in the paper and the numbers match,
but not that the quote says what the sentence says: "creatine did NOT improve strength" quoted for "creatine
improved strength" passes them. A small NLI model (natural language inference: premise -> hypothesis is
entailment / neutral / contradiction) reads both and catches that, on this machine's CPU, with no quota.

    SupportChecker   (premise, hypothesis) pairs -> Support(entail, neutral, contradict) probabilities.
                     Loaded on first use from LOCAL_MODEL_DIR (downloaded there once, like the FastEmbed models);
                     ONNX Runtime + tokenizers only (no PyTorch); runs in a worker thread, one batch at a time.
    verdict()        Support -> "supported" / "unclear" / "contradicted" with the settings' thresholds.

How to call it (measured, `python -m app.evals run support-check`, docs/draft_writer_v2_plan.md "5a results"):
premise = premise_window(quote, passage), hypothesis = claim_text(sentence). A high contradiction score is the
useful signal (0 false alarms on 18 labelled-supported claims, 16 of 19 flipped claims caught); a low entailment
score is NOT proof of a bad quote: about half of real, code-checked draft sentences come out "unclear".
"""

import asyncio
import json
import math
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from app.common.logging import get_logger
from app.common.tracing import annotate, span

log = get_logger(__name__)

DEFAULT_MODEL = "Xenova/nli-deberta-v3-xsmall"
DEFAULT_FILE = "onnx/model_quantized.onnx"
MAX_TOKENS = 256          # premise + hypothesis; a longer premise is cut at its end
BATCH = 8                 # pairs per model run (a batch is padded to its longest pair: pairs are length-sorted)
RETRY_LOAD_AFTER = 300.0  # seconds: a failed load (no network for the first download...) is not retried sooner

Verdict = Literal["supported", "unclear", "contradicted"]


class SupportCheckUnavailable(RuntimeError):
    """The NLI model could not be loaded or run. Callers treat the check as skipped (support stays None)."""


@dataclass(frozen=True)
class Support:
    entail: float
    neutral: float
    contradict: float


class NliModel(Protocol):
    def predict(self, pairs: Sequence[tuple[str, str]]) -> list[Support]: ...


def _softmax(row: Sequence[float]) -> list[float]:
    top = max(row)
    exps = [math.exp(x - top) for x in row]
    total = sum(exps)
    return [e / total for e in exps]


def label_slots(id2label: dict) -> dict[str, int]:
    """Which logit is which: read from the model's config.json, never assumed (the deberta NLI models put
    contradiction first, MNLI's own order is entailment first). A 2-label model (entailment / not_entailment)
    has no contradiction slot: its "not" side counts as neutral."""
    slots: dict[str, int] = {}
    for index, label in id2label.items():
        name = str(label).lower()
        if "contradict" in name:
            slots["contradict"] = int(index)
        elif "entail" in name and not name.startswith("not"):
            slots["entail"] = int(index)
        else:
            slots["neutral"] = int(index)
    if "entail" not in slots:
        raise ValueError(f"no entailment label in {id2label}")
    return slots


def to_support(probs: Sequence[float], slots: dict[str, int]) -> Support:
    get = (lambda key: float(probs[slots[key]]) if key in slots else 0.0)
    return Support(entail=get("entail"), neutral=get("neutral"), contradict=get("contradict"))


class OnnxNli:
    """An NLI cross-encoder from the Hugging Face hub, run with ONNX Runtime and the `tokenizers` library."""

    def __init__(self, name: str, file: str = DEFAULT_FILE, cache_dir: str | Path | None = None,
                 threads: int | None = None, max_tokens: int = MAX_TOKENS):
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        from tokenizers import Tokenizer

        patterns = ["config.json", "tokenizer.json", file]
        cache = str(cache_dir) if cache_dir else None
        try:                                    # offline first: the model folder is normally there already
            folder = Path(snapshot_download(name, allow_patterns=patterns, cache_dir=cache, local_files_only=True))
            if not (folder / file).exists():
                raise FileNotFoundError(folder / file)
        except Exception:                       # first use: download (needs the network once)
            folder = Path(snapshot_download(name, allow_patterns=patterns, cache_dir=cache))
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        self.slots = label_slots(config["id2label"])
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        # longest_first: with a short sentence and a long premise only the premise's end is cut (the sentence is
        # kept whole); unlike only_first it never fails when the sentence alone is too long
        self.tokenizer.enable_truncation(max_length=max_tokens, strategy="longest_first")
        pad_id = self.tokenizer.token_to_id("[PAD]")
        self.tokenizer.enable_padding(pad_id=0 if pad_id is None else pad_id, pad_token="[PAD]")
        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(folder / file), options, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}

    def predict(self, pairs: Sequence[tuple[str, str]]) -> list[Support]:
        import numpy as np

        encoded = self.tokenizer.encode_batch([(p, h) for p, h in pairs])
        feed = {"input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64)}
        logits = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        return [to_support(_softmax([float(x) for x in row]), self.slots) for row in logits]


class SupportChecker:
    """Scores (premise, hypothesis) pairs: premise = the quote (with its context), hypothesis = the sentence.
    The model is loaded once, on first use, and shared by every call on this object."""

    def __init__(self, model_name: str | None = None, *, model_file: str | None = None,
                 cache_dir: str | Path | None = None, threads: int | None = None, max_tokens: int | None = None,
                 batch: int = BATCH, factory: Callable[[], NliModel] | None = None):
        if model_name is None or model_file is None or cache_dir is None or max_tokens is None:
            from app.config import get_settings
            s = get_settings()
            model_name = model_name or s.support_model
            model_file = model_file or s.support_model_file
            cache_dir = cache_dir if cache_dir is not None else s.local_model_dir
            threads = threads if threads is not None else s.local_model_threads
            max_tokens = max_tokens or s.support_max_tokens
        self.model_name, self.batch = model_name, batch
        self._factory = factory or (lambda: OnnxNli(model_name, model_file, cache_dir, threads, max_tokens))
        self._model: NliModel | None = None
        self._failed: tuple[float, str] | None = None        # (when, why) of the last failed load
        self._load, self._run = threading.Lock(), threading.Lock()

    def _get(self) -> NliModel:
        with self._load:
            if self._model is not None:
                return self._model
            if self._failed and time.monotonic() - self._failed[0] < RETRY_LOAD_AFTER:
                raise SupportCheckUnavailable(self._failed[1])
            started = time.perf_counter()
            try:
                self._model = self._factory()
            except Exception as e:      # missing files + no network, a broken ONNX file, a missing package...
                why = f"{self.model_name}: {type(e).__name__}: {e}"[:300]
                self._failed = (time.monotonic(), why)
                raise SupportCheckUnavailable(why) from e
            log.info("support model %s loaded in %.1fs", self.model_name, time.perf_counter() - started)
            return self._model

    def _predict(self, pairs: list[tuple[str, str]]) -> list[Support]:
        model = self._get()
        # length-sorted batches (less padding), then back in the caller's order
        order = sorted(range(len(pairs)), key=lambda i: len(pairs[i][0]) + len(pairs[i][1]))
        out: list[Support | None] = [None] * len(pairs)
        with self._run:                 # one batch at a time: ONNX Runtime already uses every core for one
            for start in range(0, len(order), self.batch):
                chunk = order[start:start + self.batch]
                try:
                    scores = model.predict([pairs[i] for i in chunk])
                except Exception as e:
                    raise SupportCheckUnavailable(f"{self.model_name}: {type(e).__name__}: {e}"[:300]) from e
                if len(scores) != len(chunk):
                    raise SupportCheckUnavailable(f"{self.model_name}: {len(scores)} scores for {len(chunk)} pairs")
                for i, s in zip(chunk, scores):
                    out[i] = s
        return out  # type: ignore[return-value]

    async def score(self, pairs: list[tuple[str, str]]) -> list[Support]:
        """(premise, hypothesis) pairs -> one Support each, in the same order. Raises SupportCheckUnavailable."""
        if not pairs:
            return []
        with span(f"support check {len(pairs)} pairs", kind="embed", pairs=len(pairs), model=self.model_name):
            scores = await asyncio.to_thread(self._predict, list(pairs))
            annotate(contradicted=sum(s.contradict >= 0.5 for s in scores))
        return scores


# ---------- what to give the model ----------

WINDOW_CHARS = 700      # quote + neighbours: with a sentence ~ MAX_TOKENS, so the model cuts little or nothing


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def find_quote(quote: str, passage: str) -> int:
    """Where the quote starts in the passage; -1 if it is not there. Quotes are matched loosely by the code checks
    (curly quotes, dashes, spacing), so after an exact miss the normalised texts are compared: that position is
    approximate, which is fine for a window of whole sentences."""
    at = passage.find(quote)
    if at < 0:
        from app.services.grounding import normalize
        at = normalize(passage).find(normalize(quote)[:60])
    return at


def premise_window(quote: str, passage: str, max_chars: int = WINDOW_CHARS) -> str:
    """The premise to check a sentence against: the quote with the sentence before and the sentence after it, cut
    to max_chars around the quote. Measured (3 Dec 2026, 26 labelled items + planted errors): the quote alone
    caught 12 of 18 flipped-direction claims, this window 15-16 (a "not significant" or "in contrast" just outside
    the quote), the whole paragraph 11 with a false alarm (more text, more for a small model to misread)."""
    at = find_quote(quote, passage)
    if at < 0:
        return quote
    before, after = _sentences(passage[:at]), _sentences(passage[at + len(quote):])
    text = (before[-1] + " " if before else "") + quote + (" " + after[0] if after else "")
    if len(text) <= max_chars:
        return text
    start = max(0, text.find(quote[:40]) - (max_chars - len(quote)) // 2)
    return text[start:start + max_chars]


_CITE = re.compile(r"\s*(\([^()]*\b(?:19|20)\d{2}[a-z]?\)|\[\d+(?:[,–-]\s*\d+)*\])")
_LEAD = re.compile(r"^(?:as|according to)\s+[^,]{0,80}?\bet al\.?(?:\s+\w+)?\s*,\s*", re.IGNORECASE)
# an optional leading clause or two ("Using a randomized, double-blind design, Pasman et al. found that ...")
_LEADING = r"(?:[^,]{0,80},\s+){0,2}?"
_SAID = re.compile(rf"^{_LEADING}[A-Z][^,]{{0,60}}?\bet al\.?\s+(?:\w+\s+){{0,2}}?\w+\s+that\s+", re.IGNORECASE)
_SUBJECT = re.compile(rf"^({_LEADING})[A-Z][\w'’-]*(?:\s+(?:and|&)\s+[A-Z][\w'’-]*)?\s+et al\.?\s+")
_TAIL = re.compile(r",?\s+(?:as\s+(?:noted|reported|shown|observed|found|described)\s+by|according\s+to)\s+[^,.]{0,80}?"
                   r"\bet al\.?(?=[.!?]?$)", re.IGNORECASE)


def claim_text(sentence: str) -> str:
    """The sentence without who-said-it, for the NLI hypothesis: "(Smith et al., 2020)", "[3]", "As Tay et al.
    observed, ...", "Khan et al. explained that ...", "..., as noted by Tay et al." go; a sentence that starts
    "Bazi et al. proposed ..." becomes "The authors proposed ...". The quote never names its own authors (it says
    "we"), so NLI read the name as a claim the quote does not make. Measured on 513 real draft sentences (3 Dec
    2026, window premise, thresholds 0.5 / 0.5): "supported" 112 -> 239, "contradicted" 12 -> 7 (5 of those 7 a real
    problem on reading them)."""
    text = _CITE.sub("", sentence).strip()
    text = _SUBJECT.sub(lambda m: m.group(1) + ("the authors " if m.group(1) else "The authors "),
                        _SAID.sub("", _LEAD.sub("", text)))
    text = _TAIL.sub("", text).strip()
    text = text[:1].upper() + text[1:] if text else text
    if text and text[-1] not in ".!?":
        text += "."
    return text or sentence


def verdict(s: Support, settings) -> Verdict:
    """Contradiction first (the one signal precise enough to act on), then entailment; the rest is unclear."""
    if s.contradict >= settings.support_contradict_threshold:
        return "contradicted"
    if s.entail >= settings.support_entail_threshold:
        return "supported"
    return "unclear"
