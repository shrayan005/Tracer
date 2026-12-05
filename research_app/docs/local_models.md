# Local embeddings (FastEmbed)

Tracer can embed text with a small model on this machine's CPU instead of Gemini's API: no key, no quota, and no
network after a one-time download. Built 1 Dec 2026 because job 2582's timeline spent **69% of a research run
waiting for Gemini's free embedding quota** (90 texts a minute). Code: `app/integrations/embeddings/local.py`.

## Setup

```
python -m app.cli models fetch      # once: downloads bge-small (67 MB) + the reranker (80 MB) into data/models
```
(Update 2026-12-05: it now also downloads the draft writer's support-check NLI model, ~85 MB, unless
`SUPPORT_CHECK=off`.)

| Setting | What it does |
|---|---|
| `SCREENING_EMBEDDING_PROVIDER` | default `local`: the screening gate + semantic ranking use bge-small |
| `EMBEDDING_PROVIDER` | default `local` (since 1 Dec 2026): passages + questions use bge-small too. `gemini` = the API; after switching either way, run `python -m app.cli reindex` |
| `LOCAL_EMBEDDING_MODEL`, `LOCAL_EMBEDDING_DIMENSIONS` | default `BAAI/bge-small-en-v1.5`, 384 |
| `RERANK_ENABLED=true` | a cross-encoder re-orders a search's 15 best passages and scores them for dynamic k (on since 4 Dec: [retrieval_experiments.md](retrieval_experiments.md)) |

## The benchmark (`python -m app.evals.embedding_eval`, no LLM calls)

Same 3,693 passages for every model. Gold = the ask eval's 24 question targets. Titles = each of the 112 papers'
titles searched over all passages.

| model | final recall@8 | final MRR | meaning-only MRR | titles hit@1 | speed | peak memory |
|---|---|---|---|---|---|---|
| Gemini (API) | 0.958 | **0.830** | **0.830** | **0.920** | 1.5/s (free quota) | n/a |
| bge-small | 0.958 | 0.801 | 0.749 | 0.804 | **8–12/s** | ~0.6–1.5 GB |
| bge-base | 0.958 | 0.801 | 0.752 | 0.786 | 3.1/s | ~2.2 GB |
| any + reranker | 0.958 | 0.79 | | | | |

What it showed:

- **Gemini is better at meaning search.** The keyword half of the hybrid search hides most of the gap: final recall
  is the same, final MRR is 0.80 vs 0.83.
- **bge-base is no better than bge-small** and is 2.6× slower, so it isn't worth it on this CPU.
- **The reranker didn't help** on this benchmark. It made Gemini's order slightly worse. (4 Dec: this benchmark only checks
  for the right *paper*. Checked by the fact itself, the reranker clearly helps: [retrieval_experiments.md](retrieval_experiments.md).)
- **Speed:** a batch is padded to its longest text, so sorting texts by length first doubled the speed
  (5.8 → 11.6/s), and batch 8 beat 32 while using half the memory.

## Why the split (1 Dec 2026, before Ask went local too: see Decision below)

Two separate sets of vectors are involved:
- **topic vs paper:** the screening gate, and ranking 150 candidates before screening. This is heavy, runs inside
  every research run, and is where the quota waits were.
- **question vs passage:** Ask, plus indexing a topic's passages.

The local model handled the first, so no research run waits on the quota. At first Gemini kept the second, where it
searches better and a question costs just one embedding. (Since d18721d both are local: Decision, below.)

## Measured end to end (1 Dec 2026)

**Search-recall eval** (6 topics, 146 known-relevant papers), run back to back:

| | selected recall | sent to the LLM | time | tokens |
|---|---|---|---|---|
| Gemini | 0.226 | 201 | 297 s | 62.4k |
| local bge-small | 0.205 | 170 | 204 s | 55.7k |

Gemini's own run that morning selected 0.192, so the gap is within run-to-run noise.

**A real research job on a new topic** (job 2695, beetroot juice and running), with local screening and ranking:
- Ranking took **7.1 s** (150 papers embedded locally in 5.9 s), against **2 min 34 s** in job 2582.
- The report was saved after about 1.5 minutes.
- What's left is Gemini's quota in *prepare for questions* (embedding the passages Ask searches): about 2 minutes,
  after the report is saved. `EMBEDDING_PROVIDER=local` would remove that, at the cost of weaker meaning search in
  Ask (see the benchmark).

## Screening gate thresholds

Similarities sit on each model's own scale, so thresholds never carry over. The benchmark sets them with the rule that
set Gemini's: include from just above the best-scoring "not relevant" labelled paper, exclude just below the
worst-scoring "relevant" one. Run on Gemini, it reproduces 0.644 / 0.715. bge-small: **include ≥ 0.824, exclude
< 0.673, borderline 0.748**. That decides 30% of the labelled papers without an LLM call (Gemini: 32%).

## Mixing models safely

- Every passage stores `index_version` (model + chunker), and a search compares only vectors of the current model.
- A paper counts as "prepared" only when the current model indexed it.
- Since migration `c4e8a1f7b2d9` the vector column takes any size. The HNSW index was dropped because `EXPLAIN`
  showed searches never used it: they filter to a topic's ~300 passages first and sort them exactly (10 ms).

## Decision (1 Dec 2026)

Everything runs locally now: the user switched Ask to bge-small as well, accepting the benchmark's weaker meaning
search (MRR 0.75 vs 0.83) in exchange for no quota. `cli reindex` re-embedded 127 papers (4,147 passages) in
7 min 55 s; a live question on topic 9196 returned the same three papers and checked quotes as with Gemini, in 2.1 s.
