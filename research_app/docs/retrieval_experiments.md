# Which passages an answer reads (4 Dec 2026)

What was tried to get the right passage to the LLM, how it was measured, and what is now on by default.

## Measuring by the fact, not the paper

The old checks only asked whether the right **paper** was cited or retrieved. The ask eval scored 100% retrieval, and
the reranker "didn't help" (1 Dec, [local_models.md](local_models.md)). But the right paper's *wrong* passage still
counted, and so did an answer citing the right paper with the wrong number.

So each gold question now has `mentions`: the fact itself, e.g. `re:(?<![\d.])5 ?g` for "5 g/d".

- [evals/gold/ask.yaml](../evals/gold/ask.yaml): the original 13 questions, facts added.
- [evals/gold/ask_extra.yaml](../evals/gold/ask_extra.yaml): 20 new questions, mostly about full-text papers. The
  right passage then has to be picked among 25–129, where ask.yaml was mostly abstracts. Total: 33 questions, 29
  with a fact, 4 unanswerable.

New metrics in the `ask` suite ([app/evals/ask_eval.py](../app/evals/ask_eval.py)):

| Metric | Meaning |
|---|---|
| `evidence_recall` | the fact is in a passage of an expected paper **that was sent to the LLM** |
| `facts_correct` | answered, cites an expected paper, **and states the fact** |
| `passages_per_question`, `chars_per_question` | what is sent |

`python -m app.evals run ask-retrieval` runs the search half only. It makes no LLM call, so many settings can be
compared for free. Use `--k N` to change the passages per answer.

## Results

One question = 0.034. Two runs of the same setting gave 0.79 and 0.83, so differences under about 0.07 are noise.

**Free sweep** (`ask-retrieval`, 29 facts):

| Setting | Evidence | Chars sent |
|---|---|---|
| fixed k=8 (old default) | 0.83 | 6.8k |
| k=12 / k=15 | 0.90 | 9.1k / 9.7k |
| refill (per-paper cap) | 0.83 | 6.9k |
| neighbours 1×3 / 2×3 | 0.90 / 0.93 | 8.7k / 9.8k |
| reranker | 0.93 | 6.5k |
| reranker, dynamic k 3–8 @0.1 | 0.93 | 4.7k |
| reranker, dynamic k 3–12 @0.1, keep fused order | 0.86 | 5.1k |
| reranker + neighbours 1×3 | 1.00 | 8.4k |
| **reranker (top 15) + dynamic k 3–12 @0.1 + neighbours 1×3 + refill** | **1.00** | **7.2k** |

**With answers** (`ask`, gemini-3.5-flash-lite):

| Setting | Facts correct | Tokens / question |
|---|---|---|
| fixed k=8 (old) | 0.79, 0.79, 0.79, 0.83 | 2,460 |
| k=12 | 0.76 | 3,030 |
| dynamic k 3–8 | 0.79 | 1,920 |
| reranker + neighbours 1×3 | 0.97 | 2,870 |
| **new defaults** | **1.00, 0.97** | **2,545 (+4%)** |

Results files: `evals/results/20261204-0910*` to `-0952*-ask.*`. The last four (`094437`, `094654`, `095008`,
`095234`) are old, new, old, new, with the final gold.

## What it showed

- **More passages is not better.** k=12 sent 21% more tokens and answered no better (0.76). It gets more facts to
  the LLM (0.90) but also more distractors.
- **The reranker helps once you measure the passage.** Fact passages are ranked first in 22 of 29 questions. The
  1 Dec benchmark could not see this.
- **The reranker's order matters.** Keeping the fused order and using its scores only for the cut lost facts (0.86).
- **Dynamic k saves tokens at the same quality.** At relevance 0.1, 48 of 50 fact passages were kept and about half
  of the others dropped. At 0.5 facts were lost.
- **Small-to-big fills the rest.** 2 of the facts that were still missing sat in the passage next to the hit.
- **Refill** changed nothing here (only 2 questions name a paper, and those papers have 3 passages). It fixes the
  named-paper case by design (3 → 8 places), so it is on.
- **Semantic chunking lost** ([app/evals/chunking_eval.py](../app/evals/chunking_eval.py), meaning search only,
  same 29 facts). It stays an eval-only function (`chunking.semantic_split`). Papers are already cut per section,
  which is good structural chunking.

  | Chunks | Evidence@8 | + rerank |
  |---|---|---|
  | fixed (stored) | 0.76 | 0.93 |
  | semantic, cut at lowest 10% / 20% / 30% | 0.72 / 0.72 / 0.69 | 0.83 / 0.90 / 0.90 |

## Cost

- **Tokens:** +4% per answer.
- **Search time:** the reranker runs on CPU. 30 candidates took about 1.7 s per question (old search: 15 ms). 15
  candidates take about 0.7 s and still get every fact to the LLM. Below 15, facts were lost.
- **LLM time:** answers were no slower (2.6 s vs 3.3 s per question, with fewer passages on easy questions).
- **Model:** the reranker needs `python -m app.cli models fetch` once (80 MB). Without it, search falls back to the
  fused order and the fixed k.

## Settings (all in [app/config.py](../app/config.py))

`RERANK_ENABLED=true`, `RERANK_CANDIDATES=15`, `DYNAMIC_K=true` (`DYNAMIC_K_MIN=3`, `DYNAMIC_K_MAX=12`,
`DYNAMIC_K_MIN_RELEVANCE=0.1`), `NEIGHBOR_PASSAGES=1`, `NEIGHBOR_TOP=3`, `PER_PAPER_REFILL=true`.
To get the old behaviour back: `RERANK_ENABLED=false NEIGHBOR_PASSAGES=0 PER_PAPER_REFILL=false`.

The reranker, dynamic k and neighbours apply to Ask (Short and Detailed) only: that is what was measured. The draft
writer (25+ searches a draft, about +0.7 s each with the reranker), the agent and the Search page keep the fused order
and their fixed k; they get refill only.

Update 2026-12-05: the draft writer can now use the reranker too (`DRAFT_RERANK`, default **false**: measured
worse for drafts, quote check first time 0.98 -> 0.88; see the comment in `app/config.py`). A ColBERT benchmark
(`python -m app.evals.colbert_eval`) tied the cross-encoder at a fraction of the time but is not wired in.

## Caveats

- **Small sample:** 29 facts over 2 topics. Abstract-only papers have 1–4 passages, where these settings matter
  little.
- **New gold not reviewed:** ask_extra.yaml was written by a labelling agent. Every quote and pattern was checked
  against the stored passages, but no person has reviewed it (`reviewed: false`).
- **One label looks wrong:** ask.yaml's kidney question expects Michalak et al. (2741), but its stored abstract never
  mentions the kidneys.
