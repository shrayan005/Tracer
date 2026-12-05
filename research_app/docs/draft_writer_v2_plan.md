# Draft writer v2: shared plan (3 Dec 2026)

> Update 2026-12-05: built (committed ebf5ff4). Differences from this plan: `draft_max_refills` defaults to 0, not 2
> (measured, see `docs/draft_eval_baseline.md` "After v2"); the support model IS now downloaded by
> `python -m app.cli models fetch` (when SUPPORT_CHECK is not "off"); `draft_rerank` (default false) was added later.

Seven improvements to the draft writer (see `docs/draft_writer_contract.md` for v1). Each agent edits ONLY the
files it owns. Never touch, revert or reformat the user's unrelated uncommitted changes in
`app/services/research_service.py`, `tests/integration/test_mcp_oauth.py` and `tests/unit/test_research_service.py`.
Never commit. Commands run in WSL:
`wsl -e bash -lc 'cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate && ...'`
(Postgres on 5433, app on 8010; API keys in research_app/.env). House rule: "the LLM proposes, code checks";
comments explain WHY, with measured numbers where there are any.

## Phase 1 (in parallel)

### 1. Draft eval (owner: eval agent)
`python -m app.evals run draft [--cases ...] [--depth quick|deep] [--length short|medium] [--type ...]`
New file `app/evals/draft_eval.py`, registered as a suite (runner.py / `__main__.py` get the small additions it
needs). For each case it makes a draft from the case's topic (brief from the options), runs outline + write
straight through `DraftPipeline` (no user edit), then scores it:
- cost: LLM calls, tokens, seconds (total and per stage: perspectives, outline, sections, rewrite, polish)
- grounding: sentences written, checked (passed code checks first time), rewritten, removed, flagged; grounding
  rate = checked ÷ written
- coverage: papers cited ÷ papers in the topic; outline points with at least one sentence
- judge (independent judge gateway, `get_judge_gateway`): for a sample of claims, does the quote support the
  sentence (supported / partly / not); and one flow score 1-5 for the whole draft (structure, repeats, links)
The scorecard is saved like the other suites, so `python -m app.evals compare A.json B.json` works.

### 2. Live baseline, quick AND deep (owner: eval agent)
Run the eval on the CURRENT code (before phase 2 changes it) for 1-2 cases, quick and deep (deep has never run
live). Write `docs/draft_eval_baseline.md`: the numbers, where time and calls go (llm_calls rows / job_spans),
and whether deep beat quick. Keep the scorecard JSON files: phase 3 compares against them.

### 5a. Local support check (owner: NLI agent)
New file `app/services/support_check.py`: a local NLI model (ONNX through onnxruntime + tokenizers +
huggingface_hub, which are already installed for FastEmbed: NO new dependencies, no torch). Candidate:
`Xenova/nli-deberta-v3-xsmall` (or a better small ONNX NLI model if you find one). Interface:
```python
@dataclass(frozen=True)
class Support:
    entail: float; neutral: float; contradict: float
class SupportChecker:
    def __init__(self, model_name: str | None = None) ...      # lazy: loads on first use
    async def score(self, pairs: list[tuple[str, str]]) -> list[Support]   # (premise, hypothesis); batched, in a thread
def verdict(s: Support, settings) -> Literal["supported", "unclear", "contradicted"]
```
Settings (config.py, one block): `support_check: Literal["off", "flag", "strict"] = "flag"`,
`support_model`, `support_contradict_threshold`, `support_entail_threshold`. Measure it against the user's own
labels in `evals/gold/judge_check.yaml` (and the grounding suite's planted errors if useful), and pick the
thresholds from that: report accuracy, false alarms on supported claims, caught planted errors, ms per pair.
Add an eval suite `support-check` for this measurement (new file `app/evals/support_eval.py`). Unit tests with a
fake model. Do NOT wire it into the draft pipeline: phase 2 does that.

## Phase 2 (in parallel, after phase 1)

### Backend (owner: backend agent): `draft_pipeline.py`, `draft_templates.py`, `draft_service.py`,
`drafts_controller.py`, `app/domain/schemas.py` (Draft writer section), `job_service.py`, `worker.py`,
`config.py` (draft settings), their tests, then `research_web/openapi.json` + `src/api/schema.d.ts` regen.

3. **Fewer calls**: setting `draft_sections_per_call` (default 2): one writer call writes several sections, each
   shown with its own excerpts; checks still per section. And purpose `"draft_light"` for perspective plan,
   outline refine and polish (llm_routes default `["groq"]`), so light steps use a different free-tier quota
   than section writing (`"draft"` → gemini).
4. **Sections appear as they are written**: after a writer call is checked, its sections are saved to the
   draft at once (status still "writing"), so `GET /api/drafts/{id}` returns them. `DraftSection` gets
   `final: bool = True`; a section saved before its rewrite/polish has `final=False`. A failed write's retry
   reuses only `final=True` sections that have no failed sentences (as before).
5b. **Support check in drafts**: after code checks pass, each claim's (quote, sentence) goes through
   `SupportChecker`. "contradicted" → treated like a failed check (goes to the one rewrite, with the flag text
   "the quote seems to say the opposite"); "unclear" → in "strict" mode also a failure, in "flag" mode kept with
   a soft note `support: "unclear"` on the part. `DraftPart` gets `support: Literal["supported","unclear",
   "contradicted"] | None = None`; `DraftStats` gets `unclear: int = 0`, `contradicted_fixed: int = 0`.
   The model being unavailable never fails a draft (support stays None, a warning is logged).
6. **Refill thin sections**: after the check (before the shared rewrite), a section with fewer than `lo` kept
   sentences, or with outline points no sentence covers, gets a refill: one code-only search per uncovered
   point (k=4, over ALL the topic's papers, not only the section's), new excerpts appended, and ONE more writer
   call for those points only. At most `draft_max_refills` (default 2) refill calls per draft. Progress line:
   "Section 3 had little evidence: searching for 2 more points".
7. **Revise one section**: `POST /api/drafts/{id}/sections/{key}/revise` body
   `{"instruction": "expand" | "simplify" | "shorten" | "more_technical" | "custom", "custom": str | null (≤300)}`
   → 202 `DraftInfo` with `job_id`; 409 unless status "done"; 404 unknown key; 429 budget. New status
   `"revising"` (busy like writing). Job params `{"draft_id","topic_id","stage":"revise","section":key,
   "instruction":...,"custom":...}`. Pipeline `revise(draft_id, key, instruction, custom, progress)`: the
   section's evidence pack again (+ its current cited passages), ONE writer call given the current text and the
   instruction, the same checks + support check, at most one rewrite call, then the section is replaced,
   duplicates of OTHER sections dropped by `_same`, references + stats recomputed (code), status "done".
   A failure puts the status back to "done" with the old section kept, and `error` set.

### Web (owner: web agent): `research_web/src/**` except the generated `src/api/schema.d.ts`
- While writing (status "writing" or "revising"), on each job progress event refetch the draft and render the
  sections already saved (non-final ones with a subtle "checking…" label). Keep DraftProgress.
- `support === "unclear"` parts get a soft dotted underline + tooltip "The local check could not confirm the
  quote supports this"; stats line shows `unclear` when > 0.
- On a done draft: each section heading gets a "Revise" menu (Expand / Simplify / Shorten / More technical /
  Custom… with a text box ≤300 chars) → POST revise, show progress, refetch on done. Status text for
  "revising": "Revising…".
- Unit tests (vitest) for the new pure helpers; `npm run build` and `npm test` pass.

## Phase 3
Run the draft eval again on the same cases, quick and deep, compare with the baseline, and write the results
into `docs/draft_eval_baseline.md` (a "After v2" section).

## 5a results

Measured 3 Dec 2026 on CPU (8 cores, WSL). Command: `python -m app.evals run support-check` (scorecard
`evals/results/20261203-092145-support-check.md`). For comparing models without the database:
`python -m app.evals.support_eval --model M --file F [--premise ...] [--form ...] [--drafts]`.

**Data.** The 26 labelled items of `evals/gold/judge_check.yaml` (18 supports, 5 partly, 1 does not support,
1 other study, 1 opposite). NOTE: the file says these labels were proposed by Claude, not by the user
(`labeled_by: claude`, 7 marked `label_sure: false`). Each claim is turned into a sentence two ways: "full" (as a
draft writes it: "In older adults, leg strength increased with creatine vs placebo (p < 0.05).") and "core"
(outcome + direction + factor only). Planted errors from the 18 "supports" items: 18 flipped direction, 18 wrong
population, 18 another paper's quote. Plus all 513 cited claim sentences of the finished drafts in the database
(unlabelled; they all passed the code checks).

**Model.** `Xenova/nli-deberta-v3-xsmall`, `onnx/model_quantized.onnx` (84 MB; label order read from config.json:
0 contradiction, 1 entailment, 2 neutral). Compared on the same pairs: the same model in fp32 (same results, ~2x
slower), `Xenova/nli-deberta-v3-small` quantized (165 MB: caught fewer flipped claims, 13 vs 15 of 18), and
`Xenova/DeBERTa-v3-base-mnli-fever-anli` quantized (233 MB, ~2-3x slower: said "supported" much more often, 320
vs 178 of 480 draft sentences, but passed all 8 doubtful labelled items and caught 11 of 18 flipped claims).
xsmall quantized is the fastest and the best at catching contradictions, so it is the one used.

**Premise.** Quote alone vs the quote with the sentence before and after it (`premise_window`, ≤700 chars) vs the
paragraph. Window wins: flipped claims caught 12 (quote) → 15 (window) → 11 (paragraph, + 1 false alarm on a
supported claim). The hypothesis should be `claim_text(sentence)` (author attribution removed: "Bazi et al.
proposed" → "The authors proposed", "Pasman et al. found that X" → "X"): on the 513 draft sentences, "supported"
112 → 239 and "contradicted" 12 → 7.

**Thresholds: contradict 0.5, entail 0.5.** Contradiction never fired on a labelled "supports" item at any value
from 0.3 to 0.9; the labelled "opposite" item scores 0.70 (caught at 0.5, missed at 0.8). Entailment barely moves
with the threshold (0.3-0.8 pass the same 5 of 18 supported items).

Confusion matrix, core sentence + window premise (label → supported / unclear / contradicted):

| label | supported | unclear | contradicted |
|---|---|---|---|
| supports (18) | 5 | 13 | **0** |
| partly (5) | 1 | 4 | 0 |
| does not support (1) | 0 | 1 | 0 |
| other study (1) | 1 | 0 | 0 |
| opposite (1) | 0 | 0 | **1** |
| planted opposite (18) | 0 | 3 | **15** |
| planted wrong population (18) | 0 | 18 | 0 |
| planted wrong quote (18) | 0 | 13 | 5 |

- False alarms on supported claims: **0 of 18** "contradicted"; but 13 of 18 "unclear".
- Planted errors caught: 51 of 54 (94%): opposite 15/18 "contradicted"; wrong population 18/18 and wrong quote
  18/18 not "supported" (they come out "unclear", the same verdict most good sentences get, so this is weak).
- With the "full" sentence (population + numbers, what drafts write) the model calls nothing "supported" (0/18
  with the quote) and catches only 7/18 flipped claims: details the quote does not repeat make it "neutral".
- Real drafts (513 sentences, window + claim_text): 239 supported (47%), 267 unclear (52%), 7 contradicted
  (1.4%). Reading the 7: 5 have a real problem (a result the quote does not state, whose passage even says the
  results are "equivocal"; "digital health" for "medical imaging"; "higher reproducibility" for "high"; a garbled
  paraphrase; a claim about "different survey efforts" from a sentence about one survey) and 2 are false alarms
  ("Performance during the VO2max test was measured as time to exhaustion", c 0.75; "the authors proposed" vs a
  3-word quote, c 0.83). At 0.8 the first false alarm goes, but so does the labelled "opposite".
- Speed: 20-30 ms per pair with the quote, 35-80 ms with the window (it varied with other jobs on the machine;
  quiet runs: 33-37 ms), batches of 8 in a worker thread; first load ~4-5 s (+ a one-time 84 MB download).

**For phase 2.** Use "contradicted" as the failure signal (`premise_window(quote, citation.passage)`,
`claim_text(part.text)`). Treat "unclear" as weak: about half of good, code-checked sentences get it, so a visible
underline on every unclear part would mark half the draft, and "strict" mode would send about half the sentences
to the rewrite. Consider showing it only as an aggregate count, or not at all, until a better model exists. The
model is not in `python -m app.cli models fetch` (that command is outside 5a's files): it downloads on first use
into `local_model_dir`; with no network and no copy, `SupportChecker.score` raises `SupportCheckUnavailable`
(retried after 5 minutes).
