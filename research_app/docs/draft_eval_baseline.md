# Draft writer: eval baseline (3 Dec 2026, before v2)

This is the "before" picture of the draft writer (Write tab), measured on the current code before the v2
changes (plan: `docs/draft_writer_v2_plan.md`). Phase 3 runs the same commands again and adds an
"After v2" section here.

## The command

```
python -m app.evals run draft [--cases NAME|TOPIC_ID ...] [--depth quick|deep] [--length short|medium|long] [--type literature_review|explainer|research_proposal|policy_brief]
```
(Update 2026-12-05: `--length full` was added later, for full paper drafts.)

In WSL:
```
wsl -e bash -lc 'cd /mnt/c/Users/Dell/Desktop/LLM/research_app && source ~/.venvs/research_app/bin/activate && python -m app.evals run draft --depth quick --length short'
```

Defaults: every topic in `evals/gold/draft_topics.yaml`, `--depth quick --length short --type literature_review`
(audience "students", APA). Compare two runs with `python -m app.evals compare A.json B.json`. The brief is
saved as the setting `draft_brief`, so `compare` shows it when quick and deep runs are compared.

### What it does (one draft per topic)
1. Checks every topic before spending a token: it must belong to the local user (`local@localhost`, who every
   eval acts as), have research results, and be prepared for questions (the same checks as the Write tab).
2. Creates a real `drafts` row and runs the real pipeline straight through, with no outline edit:
   `build_outline` → status "writing" → `write` → "done". This is what the worker does when you press the buttons.
3. Counts every LLM call under its stage (perspectives, outline, sections, rewrite, polish). It wraps the
   pipeline's gateway and reads which schema each call asks for. Validation retries count too. At the end the
   run's `llm_calls` rows are compared with this count (they matched in every run).
4. Scores the draft (see "How to read the numbers").
5. Asks the **independent judge** (groq `gpt-oss-120b`, never the writer's model, which is gemini flash-lite)
   ONE question per draft: for up to 12 sampled claims (sentence + quote + the passage), is it
   supported / partly / not? Plus one flow score from 1 to 5 for the whole draft, and whether each outline point
   is covered.

**Inputs are topics, not frozen case files.** A draft needs a finished research run: papers, summaries,
connections, gaps and prepared passages. The frozen cases don't have that (the database was rebuilt since
creatine/triceps were frozen, and the review cases have no papers), so `evals/gold/draft_topics.yaml` pins two
topics of the local user by id:

| Name | Topic | Papers |
|---|---|---|
| `caffeine_endurance` | 9594 "caffeine and endurance performance" | 10 (all prepared). Same query as your topic 3965, but the selected papers differ. 3965 belongs to your web account, and eval drafts must belong to the local user. |
| `creatine_older` | 10294 "creatine supplementation in older adults" | 10 (all prepared) |

**The eval drafts are kept.** They belong to the local user, and their title starts with `[eval]`. I did not
mark them through the brief's "focus": the focus is pasted into the prompts and would change what is measured.
Baseline drafts: ids 13-20.

## How to read the numbers

| Metric | Meaning |
|---|---|
| calls, tokens, seconds | per draft (the mean when a run has 2 topics). seconds = outline + write, without the judge |
| calls_/tokens_/seconds_`<stage>` | per stage. A stage's seconds = from its first call's start to its last call's end. Sections run two at a time, so this is wall time, not a sum |
| seconds_code | everything that is not an LLM call: searches (embedding the query), checks, database |
| written | sentences the section writers returned (exact repeats dropped, as the checker drops them) |
| checked_first / failed_first | passed / failed the code check (quote in the passage, numbers in the passage) on the first try |
| grounding_rate | checked_first ÷ written |
| rewritten / removed / flagged | what happened to the failed ones (one shared rewrite call) |
| polish_dropped | sentences polish removed as repeats |
| sentences | claims in the final draft |
| papers_cited_share | papers cited ÷ papers in the topic |
| points_covered_share | outline points with a matching sentence, judged by CODE (word overlap: rough, it undercounts) |
| judge_points_covered_share | the same question, answered by the judge (more realistic) |
| judge_supported / partly / not | shares of the judged claims |
| flow | the judge's 1-5 score (structure, repeats, links) |
| empty_sections | sections that ended with no sentence |

## Results

Five runs, about 221k tokens in total (draft + judge). Every draft finished. The numbers are per draft (a mean
over the 2 topics where a run has 2).

### Cost

| Run (scorecard) | Brief | Drafts | Calls | Tokens | Seconds (outline + write) | Judge tokens |
|---|---|---|---|---|---|---|
| `20261203-090153-draft` | quick · short | 2 | 7 | 17,547 | 10.2 (2.5 + 7.7) * | 10,963 |
| `20261203-090622-draft` | quick · short (repeat) | 2 | 7 | 17,772 | 11.4 (2.7 + 8.7) * | 12,152 |
| `20261203-090341-draft` | **deep** · short | 2 | 10 | 27,348 | 18.7 (9.9 + 8.7) | 12,414 |
| `20261203-090533-draft` | quick · **medium** | 1 (caffeine) | 10 | 27,643 | 15.4 (4.0 + 11.4) * | 7,211 |
| `20261203-085848-draft` | quick · short (trial run, older eval version) | 1 (caffeine) | 7 | 19,295 | 14.7 * | 5,538 |

\* The first draft of these runs includes 3-4 s of loading the local embedding model (see the surprises below).
The deep run's warm-up really loaded it, so its time is clean. The warm-up is fixed now, so future runs are clean.

### Per stage (calls / tokens / seconds, per draft)

| Run | Perspectives | Outline | Sections | Rewrite | Polish | Code (no LLM) |
|---|---|---|---|---|---|---|
| quick short (090153) | – | 1 / 2,173 / 2.5 | 5 / 14,075 / 4.1 | 0 | 1 / 1,300 / 1.4 | 2.3 s |
| quick short (090622) | – | 1 / 2,037 / 2.5 | 5 / 14,534 / 4.1 | 0 | 1 / 1,202 / 1.2 | 3.7 s |
| deep short (090341) | 3 / 7,941 / 5.5 | 1.5 / 4,023 / 3.9 | 4.5 / 14,163 / 3.8 | 0 | 1 / 1,222 / 3.6 | 2.0 s |
| quick medium (090533) | – | 1 / 2,440 / 3.8 | 7 / 20,592 / 6.4 | 1 / 2,451 / 0.9 | 1 / 2,160 / 1.8 | 2.5 s |

### Grounding, coverage, judge

| Run | Written | Checked 1st try | Rewritten / removed / flagged | Grounding rate | Polish dropped | Final sentences | Papers cited | Points (code / judge) | Empty sections | Judge supported / partly / not (n) | Flow |
|---|---|---|---|---|---|---|---|---|---|---|---|
| quick short (090153) | 13.5 | 13.5 | 0 / 0 / 0 | 1.00 | 2 | 11.5 | 0.60 | 0.50 / 0.64 | 0.5 | 1.00 / 0 / 0 (21) | 3.5 |
| quick short (090622) | 13.5 | 13.5 | 0 / 0 / 0 | 1.00 | 0 | 13.5 | 0.70 | 0.48 / 0.68 | 0.5 | 0.92 / 0.08 / 0 (24) | 4.0 |
| deep short (090341) | 13 | 13 | 0 / 0 / 0 | 1.00 | 0.5 | 12.5 | 0.65 | 0.56 / 0.74 | 0 | 0.96 / 0.04 / 0 (24) | 4.0 |
| quick medium (090533) | 34 | 33 | 1 / 0 / 0 | 0.97 | 4 | 30 | 1.00 | 0.48 / 0.71 | 0 | 0.83 / 0.17 / 0 (12) | 4.0 |

Deep perspectives: 6 questions per draft. Caffeine: 6 of 6 answered from the papers. Creatine: 4 of 6 (the
"sceptical methodologist" questions about the meta-analyses and sample sizes found no answer).

### Per draft

| Draft | Topic | Brief | Calls | Tokens | Seconds | Sentences | Sections (empty) | Flow |
|---|---|---|---|---|---|---|---|---|
| 14 | caffeine | quick short | 7 | 17,870 | 12.4 * | 14 | 5 (0) | 4 |
| 15 | creatine | quick short | 7 | 17,224 | 8.0 | 9 | 5 (1: "Gaps and Methodological Limitations") | 3 |
| 19 | caffeine | quick short | 7 | 17,580 | 13.2 * | 14 | 5 (0) | 4 |
| 20 | creatine | quick short | 7 | 17,963 | 9.6 | 13 | 5 (1: "Evidence Gaps and Conclusion") | 4 |
| 16 | caffeine | deep short | 10 | 28,769 | 16.9 | 12 | 4 (0) | 4 |
| 17 | creatine | deep short | 10 | 25,927 | 20.4 | 13 | 5 (0) | 4 |
| 18 | caffeine | quick medium | 10 | 27,643 | 15.4 * | 30 | 7 (0) | 4 |

You measured a quick short literature review on topic 3965 at ~14 s and ~8 calls. Here it is 7 calls, 8-13 s.
The same shape: outline 1 + one per section + polish, plus a rewrite call when a sentence fails.

## Where the time and the calls go

A warm quick short draft (draft 20, creatine, 9.6 s):

```
0.2 s  outline call ............ 2.2 s   (1 call)
2.5 s  gathering evidence ...... 1.8 s   (5 searches, ONE AFTER ANOTHER, no LLM)
4.3 s  5 section writers ....... 4.1 s   (two at a time, ~1.2 s each)
8.4 s  polish .................. 1.1 s   (1 call)
9.6 s  done
```

- **Calls**: 5 of the 7 are section writers (one per section). Short = at most 5 sections, medium 7, long 9.
- **Tokens**: the section writers use about 80% (14.5k of 17.8k). Each writer gets up to 14 excerpts, so a
  writer call is about 2,400-3,300 input tokens and only 80-400 output tokens. The input (the evidence) costs
  the tokens, not the writing.
- **Deep adds** a perspective plan (1 call, ~1.4 s) and ceil(questions ÷ 5) answer batches (2 calls, ~4.5 s,
  ~8k tokens). Its outline call is bigger (it includes the answers). In total +3 calls, +55% tokens,
  about +8 s per draft.
- **The rewrite call** ran once in 8 drafts (medium, 1 failed sentence). The code check almost never fails.
- **Polish** is a call in every draft. The rule that skips it for quick short drafts never applied (see the
  surprises below).
- **Free-tier limits** showed up twice, and both waits were handled by the gateway. (1) Gemini answered 429 after
  20 draft calls in ~35 s (two deep drafts back to back). The polish call waited ~6 s and went through on
  the 3rd try. (2) The groq judge has an 8,000 tokens/minute limit and one judge call is 5.5-7k tokens, so the
  second judge call of a run waits ~26 s. That cost eval time only, not draft time.

## Did deep beat quick?

**Not clearly.** With 2 topics per run, the differences in quality are smaller than the noise between two
identical quick runs:

| | quick (run 1) | quick (run 2, same settings) | deep |
|---|---|---|---|
| judge supported | 1.00 | 0.92 | 0.96 |
| flow | 3.5 | 4.0 | 4.0 |
| points covered (judge) | 0.64 | 0.68 | 0.74 |
| papers cited | 0.60 | 0.70 | 0.65 |
| empty sections per draft | 0.5 | 0.5 | 0 |
| calls / tokens / seconds | 7 / 17.5k / 10.2 | 7 / 17.8k / 11.4 | 10 / 27.3k / 18.7 |

Deep had slightly better point coverage and no empty section (the quick runs had one per run, both in creatine).
That fits the idea that the perspective answers give the outline facts the papers really contain. But with
n = 2 that is a hint, not a result. The cost is certain: +43% calls, +55% tokens, ~+70% time. Lesson for
evals: two runs with the same settings differed by 0.5 flow and 0.08 supported, so a change smaller than that
proves nothing until it is measured on more drafts.

## Surprises (for the backend agent, phase 2; pipeline code NOT changed here)

1. **Empty or thin "Gaps" sections: an outline/evidence mismatch.** `draft_pipeline.py:345-346` puts the topic's
   gaps into the outline prompt. Those gaps are the APP's own counts across the paper set ("Effect sizes
   reported in only 2 of 10 studies", "No study shares its data or code"), so the outline turns them into
   points. The section writer may only write what one PASSAGE supports, and no passage says that. Result:
   creatine's gaps section had 0 sentences in 2 of 3 drafts (once it was merged with the Conclusion, so the
   conclusion vanished too). Caffeine's had exactly 1 sentence in all 5 caffeine drafts. The judge marked
   0/2-1/3 of its points covered. An empty section is still saved and shown as a bare heading
   (`draft_pipeline.py:414` keeps every outline section; `:445` and a writer reply with 0 sentences both give
   an empty one). Item 6 (refill) will not fix this, because the passages don't hold these facts. The app's
   gaps need another way into the draft (e.g. a code-written, clearly labelled sentence), or they should not be
   turned into points.
2. **Very short quotes pass the code check.** `ask_service.py:413` (Checker, used by drafts) only needs the
   quote to be in the passage. "time trial (TT)" (3 words) and "cycled until exhaustion" supported long
   sentences that add much more; the judge called them "partly". This is why grounding_rate is ~1.0 while the
   judge finds 4-17% "partly". A minimum quote length, or the planned support check (item 5), would catch it.
3. **The polish skip never happens.** `draft_pipeline.py:415` / `_needs_polish` (`:649`) skips polish for a quick
   short draft only if EVERY later section starts with a linking word. That held in 0 of 5 quick short drafts,
   so the "saved call" never happened. If the call should be saved, the rule needs to be looser (e.g. most
   sections linked).
4. **Polish removes 0-4 sentences per draft as repeats** (up to a quarter of them, `draft_pipeline.py:567-571`).
   The cap is for the whole draft, not per section, so it can empty a short section. That was not seen for
   certain here, but draft 13 ended with two 1-sentence sections after polish dropped 3 of its 16 sentences. A dropped
   sentence can also leave the next one starting with "Furthermore," after nothing.
5. **Title says "Outline".** Draft 17's title is "Literature Review Outline: Creatine Supplementation in Older
   Adults". The outline call's `title` (`draft_pipeline.py:370`) is used as the draft's title (`:266`, `:425`),
   and the prompt doesn't say it is the document's title.
6. **An outline reply failed validation once** (deep caffeine: 2 outline calls, +3.3k tokens). The reason is only
   in the log (`invalid structured output for draft: ...`). Look there if it repeats.
7. **Evidence is gathered one search at a time** (`draft_pipeline.py:390`). That is 0.4-2.3 s per draft when the
   embedding model is warm (5-7 searches of 0.1-0.3 s each). It could run side by side, or embed all section
   queries in one batch.
8. **The first search in a process loads the local embedding model (3-4 s, measured: 3.1-6.0 s for the first
   query, then 0.06-0.3 s).** The worker pays this once and the eval would pay it on its first draft. The eval
   now warms up with an uncached query (the first version searched "warm up", which came from the embedding
   cache in 0.1 s and loaded nothing). Runs 090153, 090533 and 090622 still include it in their first draft.

## Scorecards to compare against (phase 3)

Results in `evals/results/`:
- quick short: `20261203-090153-draft.json`, `20261203-090622-draft.json` (two runs, use both to see the noise)
- deep short: `20261203-090341-draft.json`
- quick medium (caffeine only): `20261203-090533-draft.json`
- trial run (older eval version, no judge point coverage): `20261203-085848-draft.json`

Phase 3 commands (the same topics):
```
python -m app.evals run draft --depth quick --length short
python -m app.evals run draft --depth deep --length short
python -m app.evals run draft --cases caffeine_endurance --depth quick --length medium
python -m app.evals compare evals/results/20261203-090622-draft.json evals/results/<new>-draft.json
```
Phase 2 note: per-stage counting keys on the schema's name (`stage_of` in `app/evals/draft_eval.py`). A batched
writer schema whose name contains "Section" still counts as "sections". New light-route calls (`draft_light`)
are counted by the same meter, and the `llm_calls` check matches `draft%`. If the rewrite request stops
numbering failed sentences `F1:`, `F2:` ..., update `failed_first`.

## After v2 (3 Dec 2026, same 2 topics, short literature reviews)

Means per draft. Scorecards: quick `20261203-095410-draft` (refills 2), deep `20261203-095606-draft` (refills 2),
quick without refills `20261203-095812-draft` (`DRAFT_MAX_REFILLS=0`, now the default).

| | Baseline quick (2 runs) | v2 quick, refills 2 | **v2 quick, refills 0 (default)** | Baseline deep | v2 deep |
|---|---|---|---|---|---|
| LLM calls | 7 | 8 | **5.5** | 10 | 10.5 |
| Tokens (draft) | 17.5-17.8k | 28.2k | **18.0k** | 27.3k | 32.8k |
| Seconds | 10.2-11.4 | 20.6 | 21.2 | 18.7 | 26.1 |
| Outline points covered (code / judge) | 0.48-0.50 / 0.64-0.68 | 0.63 / 0.60 | **0.88 / 0.80** | 0.56 / 0.74 | 0.96 / 0.96 |
| Judge: claims supported | 0.92-1.00 | 0.83 | **0.96** | 0.96 | 0.92 |
| Flow (1-5) | 3.5-4.0 | 4.0 | 4.0 | 4.0 | 4.0 |
| Empty sections | 0.5 | 0.5 (dropped) | **0** | 0 | 0 |
| Papers cited | 0.60-0.70 | 0.70 | 0.70 | 0.65 | 0.65 |

What it means:
- Batching 2 sections per writer call cut quick drafts from 7 to 5.5 calls (the free-tier limit is requests per
  minute). The outline/gaps fixes raised coverage far more than the refills did.
- Refills cost +2.5 calls and +10k tokens and the judge liked their sentences less (0.96 without vs 0.83 with), so
  `draft_max_refills` is 0 by default. One refills-on draft still dropped an empty Introduction.
- Time went UP (~10 s -> ~21 s). Every v2 run had 5 failed provider attempts (baseline: 0-2), i.e. Gemini
  429/503 retries, and a 2-section writer call is slower than 2 parallel 1-section calls. Not separated yet:
  re-measure on a quiet quota before blaming batching.
- Deep now covers almost every outline point (0.96) for +5 calls over quick; quick without refills reaches 0.88.
- The local support check found no contradictions in these drafts; 1-2 sentences per draft were rewritten or
  removed by the code checks (the short-quote rule fires now: grounding 1.00 -> ~0.95 is stricter, not worse).
