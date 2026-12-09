# Eval: synthesis-one-call

Run 1796697886 · 2026-12-08 02:44 · 340s · cases: creatine, triceps · 52,367 tokens

## Metrics

| Metric | Value |
|---|---|
| calls_combined | 1 |
| calls_separate | 2 |
| groups_combined | 2.500 |
| groups_found_combined | 0.833 |
| groups_found_separate | 1 |
| groups_separate | 2.500 |
| pair_precision_combined | 0.614 |
| pair_precision_separate | 0.427 |
| pair_recall_combined | 0.776 |
| pair_recall_separate | 0.953 |
| stance_accuracy_combined | 1 |
| stance_accuracy_separate | 1 |
| studies_combined | 3.500 |
| studies_separate | 3.667 |
| write_up_kept_combined | 1 |
| write_up_kept_separate | 1 |
| runs | 3 |

## Cost

| LLM purpose · provider | Calls | Tokens | Seconds |
|---|---|---|---|
| connect · groq | 6 | 21,948 | 17 |
| gaps · gemini | 6 | 3,870 | 34 |
| synthesis · gemini | 1 | 3,475 | 6 |
| synthesis · groq | 5 | 23,074 | 19 |

## Settings

- analysis_version: `r1-fa3beafcb6`
- judge: `groq`
- provider_order: `groq,gemini,openrouter`
- routes: `analyze->gemini,chat->gemini,connect->groq,draft->gemini,draft_light->groq,gaps->gemini,ideas->groq,read->gemini,summarize->gemini,synthesis->groq`
- groq_model: `openai/gpt-oss-120b`
- gemini_model: `gemini-3.5-flash-lite`
- results_per_query: `15`
- prefilter_keep: `60`
- retrieval: `rerank=True/reorder=True refill=True dynamic_k=3-12@0.1 neighbors=1x3`

## Details

- creatine · run 1 · separate · P5.C1 dropped from 'Does creatine supplementation improve physical function in o': a different kind of question than the rest (a comparison), so not a contradiction
- creatine · separate · write-up: The current evidence base on creatine supplementation in older adults exhibits critical methodological shortcomings that limit the reliability of its findings. 
- creatine · run 1 · combined · P5.C1 already used in another group: dropped here
- creatine · run 1 · combined · P7.C1 already used in another group: dropped here
- creatine · run 1 · combined · P5.C1 already used in another group: dropped here
- creatine · run 1 · combined · P7.C1 already used in another group: dropped here
- creatine · combined · write-up: The current evidence base lacks basic methodological reporting: participant sex is often omitted, blinding procedures are never described, effect sizes are not 
- creatine · run 2 · separate · P5.C1 already used in another group: dropped here
- creatine · run 2 · separate · P5.C1 already used in another group: dropped here
- creatine · run 2 · separate · P7.C1 already used in another group: dropped here
- creatine · run 3 · separate · P5.C1 already used in another group: dropped here
- creatine · run 3 · separate · P5.C1 already used in another group: dropped here
- creatine · run 3 · separate · P7.C1 already used in another group: dropped here
- creatine · run 3 · combined · P5.C1 already used in another group: dropped here
- creatine · run 3 · combined · P7.C1 already used in another group: dropped here
- creatine · run 3 · combined · P5.C1 already used in another group: dropped here
- creatine · run 3 · combined · P7.C1 already used in another group: dropped here
- triceps · run 1 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 1 · separate · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate during el': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 1 · separate · group 'Does higher exercise intensity affect fatigue rate during el' dropped: fewer than 2 papers left
- triceps · run 1 · separate · P4.C1 already used in another group: dropped here
- triceps · run 1 · separate · P4.C2 already used in another group: dropped here
- triceps · run 1 · separate · group 'Do different triceps heads produce greater muscle force duri' dropped: fewer than 2 papers left
- triceps · separate · write-up: This body of evidence lacks a systematic review or meta-analysis to pool the results on triceps brachii mechanical behavior and force generation. The existing l
- triceps · run 1 · combined · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate?': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 1 · combined · group 'Does higher exercise intensity affect fatigue rate?' dropped: fewer than 2 papers left
- triceps · run 1 · combined · group 'Do different triceps heads produce more force and activation' dropped: fewer than 2 papers left
- triceps · combined · write-up: The current evidence on triceps brachii mechanics is limited by small, often single‑sex samples and a lack of systematic synthesis. No meta‑analysis exists, and
- triceps · run 2 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 2 · separate · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate?': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 2 · separate · group 'Does higher exercise intensity affect fatigue rate?' dropped: fewer than 2 papers left
- triceps · run 2 · separate · P4.C1 already used in another group: dropped here
- triceps · run 2 · separate · P4.C2 already used in another group: dropped here
- triceps · run 2 · separate · group 'Do different triceps heads produce different muscle force du' dropped: fewer than 2 papers left
- triceps · run 2 · combined · connections were made by gemini because groq was unavailable: some connections may be missing
- triceps · run 3 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 3 · separate · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate during el': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 3 · separate · group 'Does higher exercise intensity affect fatigue rate during el' dropped: fewer than 2 papers left
- triceps · run 3 · separate · P4.C1 already used in another group: dropped here
- triceps · run 3 · separate · P4.C2 already used in another group: dropped here
- triceps · run 3 · separate · group 'Does the choice of triceps head (long vs lateral vs medial) ' dropped: fewer than 2 papers left
- triceps · run 3 · combined · P4.C1 already used in another group: dropped here
- triceps · run 3 · combined · P3.C1 already used in another group: dropped here
- triceps · run 3 · combined · group 'Does elbow joint angle affect RMS muscle activity during sub' dropped: fewer than 2 papers left
- triceps · run 3 · combined · P4.C1 already used in another group: dropped here
- triceps · run 3 · combined · group 'Do different triceps heads produce greater force when compar' dropped: fewer than 2 papers left
