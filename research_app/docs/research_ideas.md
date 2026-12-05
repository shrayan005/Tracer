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

## Open questions
- The sample size is rarely computable: claims seldom state a d or g (topic 9594: "No study reports effect
  sizes"). Computing d from reported means and SDs would need those numbers extracted per claim.
- Future-work sentences are found by a pattern: some are vague ("further studies are needed to elucidate these
  relations"). A filter on length / specificity, or letting the reading call extract them, could help.
- The "close published work" line (7.0) is set on ~40 labelled pairs from two topics.
