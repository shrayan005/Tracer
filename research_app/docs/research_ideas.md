# Research ideas: what could be studied next, and how

Built 4 Dec 2026. The **Ideas** tab of a topic suggests new studies the topic's papers point to, each with a guide
on how to do it. It runs only when you ask (a button), costs **one LLM call**, and needs an analysed topic.

## Design: code finds, the LLM proposes, code checks, code builds the guide

```
analysed topic (claims, connections, gaps)
   │
   ▼
1 evidence list        CODE  idea_evidence.py         0 LLM calls
   G gaps (gap_service counts)          L limitations 2+ authors admit
   C disagreements (connections that don't agree, with why_differ)
   R results only ONE paper reports (claims in no connection group, most trusted papers first)
   F the authors' own "future research should ..." sentences (a pattern over discussion/conclusion passages)
   │
   ▼
2 propose              LLM   idea_service.PROMPT      1 call (purpose "ideas", route groq -> fallbacks)
   up to IDEAS_MAX studies; each MUST cite evidence ids in based_on; no method steps or sample sizes
   │
   ▼
3 check                CODE  idea_service.check_ideas
   unknown ids removed; no real id left -> dropped; numbers in "why" must appear in the evidence
   near-duplicates merged (local bge-small embeddings, cosine >= 0.92)
   │
   ▼
4 similar work         CODE  idea_service.similar_work  0 LLM calls
   one OpenAlex search per idea (the LLM's search_query); the LOCAL CROSS-ENCODER scores each result
   against the idea's question; >= 2 shown, >= 7 flagged "close published work"
   │
   ▼
5 guide                CODE  idea_guide.py           0 LLM calls
   design steps (templates per design: RCT, crossover, cohort, review, meta-analysis, benchmark ...)
   + reporting guideline (CONSORT, PRISMA, STROBE ...)
   + what the linked papers did (designs, median n, durations, sexes: counted)
   + the measures they used · a "report what most studies here did not" checklist (gap_service's 1/3 rule)
   + sample size: a power calculation ONLY from a Cohen's d / Hedges' g a linked paper reports, else a note
   + papers to read first (most trusted)
   │
   ▼
6 save  topic_syntheses.ideas (JSONB) + the raw LLM answer keyed by its exact prompt (same evidence -> reused)
```

Where it lives: `POST /api/topics/{id}/ideas` -> job kind `ideas` (main worker) -> `IdeaService.generate`.
The ideas come with the report (`ResearchReport.ideas`); `GET /api/topics/{id}/ideas.md` downloads them;
MCP tool `get_research_ideas`. "Write as a proposal" opens the Write tab as a `research_proposal` with the
idea's question as its focus.

## What was measured (4 Dec 2026, the draft-eval topics 9594 caffeine/endurance and 10294 creatine/older adults)

**Similar published work: bi-encoder vs cross-encoder.** 3 ideas x 10 OpenAlex results, labelled by eye.
bge-small cosine (idea vs title + abstract) gave every on-topic paper 0.84-0.91: it can't tell "same topic"
from "same study", so every idea looked "already done". The cross-encoder (ms-marco-MiniLM, the Ask reranker)
gave the papers that really did idea 1 3.9-6.7, the one idea nobody did at most 1.5. A second topic moved the
flag line to 7: close work scored 7.0-8.6, reviews that only *discuss* the question 6.2-6.8.
Limit: a real later meta-analysis scored only 4.5 for a "pool the studies" idea, so the flag is a hint
("read this first"), never a verdict. Lesson: a bi-encoder finds candidates; a cross-encoder ranks them;
neither decides "is this the same study".

**Prompt.** The first version produced 3 ideas, all randomised trials built only on gaps. Asking for the
studies to be spread over the evidence (at least one on an [R] or [F] item when there are any) gave 5 ideas
on topic 10294, one built directly on an author's future-work sentence.

**Time travel (`python -m app.evals run ideas-retro`).** Each topic is cut to its papers up to the median year
(2000 and 2007: 5 of 10 papers each); connections and gaps are recounted by code from those papers only.
Ideas are made from that, then papers published AFTER the cutoff are searched; a judge LLM decides whether a
later paper carried out essentially the study. Baseline: ideas from the research brief alone (no evidence).

| | ideas | done later (judge) |
|---|---|---|
| grounded (evidence list) | 9 | 1 (creatine meta-analysis in older adults -> a 2026 meta-analysis) |
| baseline (brief only) | 10 | 0 |

Far too few ideas to call a difference. What the run DID show: the ungrounded baseline drifted to the field
label (every baseline idea was about biomechanics: running mechanics, rowing technique, gait), while the
grounded ideas stayed on what the papers left open (dose, women, fat oxidation, replications). The judge was
Gemini that day (Groq's daily tokens were used up); the judge only decides "did paper X do study Y", it does
not grade its own ideas.

**Grounding baseline (`python -m app.evals run ideas`, both topics, 10 ideas, ~3.4k tokens per topic):**

| metric | value | meaning |
|---|---|---|
| dropped | 0 of 10 | every idea cited real evidence ids, no invented numbers |
| kinds_per_idea | 1.6 | different evidence kinds an idea builds on |
| multi_kind | 0.6 | ideas citing 2+ kinds |
| uses_single_or_future | 0.7 | ideas built on a single-study result [R] or an authors' future-work sentence [F] |
| close_work | 0.2 | ideas flagged "close published work" |
| sample_size | 0 | non-review ideas whose guide could compute a sample size (no d or g in the claims) |

Groq's free daily tokens ran out during the session; the gateway fell back to Gemini for every ideas call.

## Backtest (`python -m app.evals run ideas-backtest`, 8 Dec 2026)

Unlike ideas-retro it needs no researched topic: each case in `evals/gold/ideas_backtest.yaml` is a question, a few
OpenAlex queries and a cutoff year. Papers up to the cutoff come from OpenAlex (`to_publication_date`, checked again
in code); the evidence list is built by code from their abstracts (future-work sentences, one result sentence per
paper, counted gaps); the real Ideas prompt and checks make the ideas (1 call). Two arms to compare against:
- **ungrounded** (1 call): the same model asked for studies from the question alone, no evidence. Same leakage as
  the ideas, so grounded vs ungrounded (`lift_vs_ungrounded`) shows what the evidence adds.
- **baseline** (code): what an expert would predict: pool the trials in a meta-analysis (3+ trials, not cs), then
  one step up the design ladder for the top past papers (survey -> cohort -> randomised trial, a trial -> a longer,
  larger trial), then the authors' own future-work sentences. `lift` = grounded - baseline hit rate.

Every idea's search_query is searched in (cutoff, cutoff + horizon]; the cross-encoder keeps 3 later papers; the
judge (all arms shuffled, at most 6 studies a call) is **strict** (9 Dec 2026): a match needs carries_out AND
same question, population and design, a quote of 6+ words from the ABSTRACT that is not just the title, AND code
must find the idea's design in the abstract (`DESIGN_MARKERS`, e.g. "randomi[sz]" for a randomised trial).
Rejected carries_out verdicts keep their reason (`rejected_judge_dims`, `rejected_quote`, `rejected_design`).
The first, lenient judge counted a paper as a match when it quoted its title, and about 1 in 3 of its hits was wrong.
Metrics per arm: hit_rate, precision_at_k (k=3), years_to_first, leak_flagged, hit_rate_clean.
Measured 8 Dec 2026 (5 dev cases, 3 ideas each, ideas on Groq, judge on Gemini, 20 calls): hit rate grounded 3/15
(0.20), ungrounded 2/14 (0.14), baseline 1/15 (0.07); the judge said carries_out 16 times, code rejected 7 (6 design
not in the abstract, 1 quote). The counted hits looked right on reading. One known false rejection: a 2019 national
growth-mindset experiment whose abstract never says "randomised". Too few ideas to call the gaps real.
Leakage: later papers that are a past paper or cited by one are removed; ideas naming a later year or a later
paper's author are flagged; the model's training data still covers the "future", so hits are an upper bound.
Code: `app/services/idea_backtest.py`, `app/evals/ideas_backtest.py`.

## Fixes from a trade-policy topic (9 Dec 2026)

Docker topic 7 ("india nepal trade relationship", 10 papers, ideas job 19) showed what breaks outside the
experimental sciences: 7 of 10 papers got no claim ("no result of its own reported"), so there were no
connections and no shared limitations; the gaps were "no effect sizes / no data / no review"; and the ideas
included a "resolve the disagreement" between two results that agree, a review "pooling" three unrelated
single-study results, and a prospective cohort ("record who drops out") for the 2015 border blockade.

| change | where | on by default |
|---|---|---|
| kind must fit the evidence: resolve_disagreement needs a [C] (else: new question); pooling 2+ [R] items is flagged; a meta-analysis without a [C] becomes a systematic review | `idea_service.kind_check` | yes (a check) |
| prompt: [R] items can't be pooled with each other; resolve_disagreement only for a [C] | `idea_service.PROMPT` | yes |
| designs `time_series` and `policy_analysis` with their own guide steps | `domain/ideas.py`, `idea_guide.DESIGNS` | yes |
| guide steps put the LLM's phrases after a colon or in brackets ("Measure Measurement of ..." is gone); "Duration: 3 months or more in 2 studies"; confounders not sports-only; RoB 2 / ROBINS-I / checklists | `idea_guide.py` | yes |
| effect sizes, blinding and control group are gaps / checklist items only when most papers have participants (field family "general") | `gap_service.GENERAL_RULES`, `idea_guide.PEOPLE_ONLY` | yes |
| single-study results of any direction (descriptive "other", null results), directional first | `idea_evidence.build_evidence` | yes |
| future work also catches recommendations ("we recommend that", "should be amended") | `idea_evidence.FUTURE` | yes |
| reading asks non-experimental papers for their findings | `READING_DESCRIPTIVE_FINDINGS` | **no** |
| agree groups become evidence [A] ("N papers agree on: ..."); pooling may cite an [A] or a [C] (Docker topic 8: three agreeing remittance -> consumption estimates, a sound meta-analysis the first kind_check would have downgraded) | `idea_evidence`, `kind_check` | yes |

An 8-topic sweep the same day (HIIT, vitamin D, remittances, AI copyright law, Indus Valley decline, green roofs,
social media polarisation, GNNs for molecules; Gemini first, both experiment settings on) found more of the same
kind, fixed in code and re-checked on the stored topics without LLM calls:

| mistake seen | change | where |
|---|---|---|
| law topic (9 of 10 doctrinal papers): only gap "No study shares its data or code", then an open-data idea | shared data, tests and effect sizes are not asked of theoretical papers or narrative reviews | `gap_service.NO_DATA_DESIGNS` |
| green roofs (no participants): "Mostly short studies: 1 single-session ..." counted simulation periods | the short-study gap needs participants in field family "general" | `gap_service.GENERAL_RULES` |
| a climate model's "urban population" could match "one sex / narrow population" | a "general" topic without participants gets the data themes | `gap_service.themes_for` |
| green roofs got a randomised and a crossover trial, the Indus Valley a cohort study | a design that recruits people becomes a time series (longer study) or a plain study when most papers have no participants; a note says so | `idea_service.topic_check` |
| vitamin D and HIIT got "a meta-analysis of ..." while their own papers include meta-analyses | pooling ideas get a note naming the reviews already in the topic | `idea_service.topic_check` |
| "Meta-Analysis of ..." titled an idea downgraded to a systematic review | the title changes with the design | `idea_service.kind_check` |
| "Only (Beaudart et al., 2014) tested this ... in 5615 individuals" was a meta-analysis; its n entered the guide's "median n = 2687 (range 302–5072)" | review results are worded as reviews; pooled n left out of the sample-size line | `idea_evidence._claim_text`, `idea_guide.from_papers` |

Per-idea notes (`ResearchIdea.flags`) are now shown on the idea card and in the ideas markdown.

IDEAS_VERSION is now `ideas-2`. Replaying topic 7's stored answer through the new checks flags both bad ideas.
`python -m app.evals run ideas` (one run, 10 ideas): dropped 0, kinds_per_idea 1.6 -> 2.1, multi_kind 0.6 -> 1.0,
uses_single_or_future 0.7 -> 0.8 (the evidence list also changed, so not a clean pair).
`python -m app.evals.findings_eval` (abstracts, 8 non-experimental + 4 experimental papers, 2 runs): papers with
claims 3 -> 5 and 3 -> 4, every quote found, experiments within noise. Too small to switch on: next, a full-text
run on topic 7's papers.

## Open questions
- The sample size is rarely computable: claims seldom state a d or g (topic 9594: "No study reports effect
  sizes"). Computing d from reported means and SDs would need those numbers extracted per claim.
- Future-work sentences are found by a pattern: some are vague ("further studies are needed to elucidate these
  relations"). A filter on length / specificity, or letting the reading call extract them, could help.
- The "close published work" line (7.0) is set on ~40 labelled pairs from two topics.
