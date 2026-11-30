# Search-recall eval cases

Search quality was measured on 2 cases (creatine: a review's reference list; triceps: your screening labels).
Tuning on 2 cases overfits, so 7 recall cases were added on 30 Nov 2026, each built from ONE recent
systematic review / meta-analysis in OpenAlex, the same "borrowed gold" idea as creatine.

## Cases

| Case | User query | Field | Gold | Split |
|---|---|---|---|---|
| creatine | creatine supplementation and muscle strength in older adults | sports science | 29 (4 reviews, hand-checked) | dev |
| triceps | biomechanics of triceps | sports science | your screening labels | dev |
| bfr_older | does blood flow restriction training with light weights improve leg strength in older adults | sports science | 22 | dev |
| plyo_soccer | plyometric training for jumping and sprinting in youth soccer players | sports science | 27 | dev |
| fasting_weight | alternate day fasting vs 5:2 diet vs time restricted eating for weight loss | nutrition / clinical | 26 | dev |
| mindful_students | mindfulness programs for university students' stress and anxiety | psychology | 27 | dev |
| caffeine_cycling | does caffeine improve cycling time trial performance | sports nutrition | 20 | **HOLDOUT** |
| vitd_depression | does vitamin D supplementation help people with depression | clinical (psychiatry) | 18 | **HOLDOUT** |
| flipped_math | does the flipped classroom improve students' math achievement | education | 26 | **HOLDOUT** |

## How they are built

- Specs live in `evals/gold/review_cases.yaml` (in git): case name, the review's OpenAlex id, the query,
  the field, `holdout`, and manual `drops`.
- `python -m app.evals review-cases` (OpenAlex only, no LLM) fetches the review, its `referenced_works`, and
  every work citing it, and caches the raw responses in `evals/cases/<name>.json` (git-ignored). Rebuilding
  reuses the cache, so the gold is reproducible offline; `--refresh` fetches again.
- Gold = the references that are primary studies (`cases.why_not_primary`): OpenAlex type article,
  preprint or dissertation; not a review, guideline, editorial or methods paper by title; not newer than
  the review. Then the manual `drops` remove background studies the review cited but did not include
  (mechanisms, epidemiology, other interventions or populations). The drops were judged from titles.
- The result is written to `evals/gold/recall_<name>.yaml`, which `search-recall` reads like creatine's.

## Rules for using them

- **Holdout.** caffeine_cycling, vitd_depression and flipped_math are a test set. Do not tune search,
  ranking, screening or prompts on their numbers, and do not read their gold lists for ideas. The CLI runs
  dev cases by default:

      python -m app.evals run search-recall                    # dev: creatine, triceps + 4 review cases
      python -m app.evals run search-recall --split holdout    # the 3 test cases, on purpose
      python -m app.evals run search-recall --split all

  Naming a held-out case with `--cases` still needs `--split holdout` or `--split all`. A scorecard that
  includes a held-out case says so in its first detail line and in each `CASE ... HOLDOUT` line, and a run
  that has both splits reports `dev_recall_*` and `holdout_recall_*` separately.
- **Leakage.** Each case's source review(s), plus for review cases every work citing the review, are kept
  out of the search: citation chasing is told not to start from them (`exclude_seeds`), and they are removed
  from the results whatever found them. Gold papers are never excluded. The `CASE` line shows how many
  leaked papers were found and removed.
- **Gold is incomplete.** OpenAlex misses some references, a review covers only what was published before
  it, and a relevant study the review left out is not "wrong". Recall is the main metric; precision against
  gold is only a lower bound.
- **Stable queries.** A review case starts without a search plan. Its first run pins the planner's plan
  into the case file, and later runs reuse those queries (`--replan` tests the planner instead).
- Recall-only cases have no papers, so suites other than `search-recall` skip them.

## Baseline (30 Nov 2026)

Code as of 30 Nov 2026 (working tree, with the other agents' search changes in progress at the time; CodeSearchAgent,
prefilter keeps 60). Scorecards: `evals/results/20261130-084423-search-recall.*` (dev) and
`20261130-085111-search-recall.*` (holdout). Recall of the gold at each stage:

| Case | Split | found | prefiltered | screened | relevant | shortlisted | selected |
|---|---|---|---|---|---|---|---|
| creatine | dev | .48 | .45 | .41 | .41 | .24 | .17 |
| triceps | dev | .80 | .80 | .80 | .73 | .60 | .60 |
| bfr_older | dev | .32 | .18 | .18 | .18 | .14 | .09 |
| plyo_soccer | dev | .41 | .41 | .26 | .26 | .15 | .15 |
| fasting_weight | dev | .12 | .12 | .12 | .12 | .12 | .12 |
| mindful_students | dev | .26 | .15 | .15 | .15 | .11 | .11 |
| **dev total (146 gold)** | | **.37** | **.32** | **.29** | **.28** | **.20** | **.18** |
| caffeine_cycling | HOLDOUT | .65 | .65 | .55 | .55 | .25 | .20 |
| vitd_depression | HOLDOUT | .56 | .56 | .56 | .56 | .33 | .22 |
| flipped_math | HOLDOUT | .04 | .04 | .04 | .04 | .04 | .04 |
| **holdout total (64 gold)** | | **.38** | **.38** | **.34** | **.34** | **.19** | **.14** |

Most gold is lost at SEARCH (never found). flipped_math is the hardest case: most of its included studies are
Indonesian-language papers. One run each: screening and the planner vary between runs, so treat a change
of a few points as noise.
