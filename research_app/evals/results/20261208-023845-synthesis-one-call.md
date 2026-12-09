# Eval: synthesis-one-call

Run 1796697525 · 2026-12-08 02:38 · 330s · cases: creatine, triceps · 50,029 tokens

## Metrics

| Metric | Value |
|---|---|
| calls_combined | 1 |
| calls_separate | 2 |
| groups_combined | 1.833 |
| groups_found_combined | 0.611 |
| groups_found_separate | 0.861 |
| groups_separate | 2.333 |
| pair_precision_combined | 0.694 |
| pair_precision_separate | 0.448 |
| pair_recall_combined | 0.490 |
| pair_recall_separate | 0.943 |
| stance_accuracy_combined | 1 |
| stance_accuracy_separate | 1 |
| studies_combined | 3.667 |
| studies_separate | 3.833 |
| write_up_kept_combined | 1 |
| write_up_kept_separate | 1 |
| runs | 3 |

## Cost

| LLM purpose · provider | Calls | Tokens | Seconds |
|---|---|---|---|
| connect · groq | 6 | 21,782 | 15 |
| gaps · gemini | 6 | 3,945 | 19 |
| synthesis · groq | 6 | 24,302 | 20 |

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

- creatine · run 1 · separate · P5.C1 already used in another group: dropped here
- creatine · run 1 · separate · P5.C1 already used in another group: dropped here
- creatine · run 1 · separate · P7.C1 already used in another group: dropped here
- creatine · separate · write-up: The current evidence base on creatine supplementation in older adults exhibits critical methodological shortcomings that limit the reliability of its findings. 
- creatine · run 1 · combined · P5.C1 dropped from 'Does creatine supplementation improve physical function in o': a different kind of question than the rest (a comparison), so not a contradiction
- creatine · combined · write-up: The current evidence base lacks essential methodological details: many studies do not report participants' sex, blinding procedures, effect sizes, or data shari
- creatine · run 2 · separate · P5.C1 already used in another group: dropped here
- creatine · run 2 · separate · P7.C1 already used in another group: dropped here
- creatine · run 2 · separate · P8.C2 in 'Does creatine supplementation combined with resistance train': same outcome as the rest but the opposite direction, so stance set to 'opposes' (was 'supports'): check it
- creatine · run 2 · separate · P8.C2 dropped from 'Does creatine supplementation combined with resistance train': a different kind of question than the rest (a comparison), so not a contradiction
- creatine · run 2 · combined · P2.C2: found no difference, so stance set to 'no effect' (was supports)
- creatine · run 2 · combined · P5.C1 dropped from 'Does creatine supplementation combined with resistance train': a different kind of question than the rest (a comparison), so not a contradiction
- creatine · run 2 · combined · group 'Does creatine supplementation combined with resistance train': papers disagree but no reason was given
- creatine · run 3 · separate · P5.C1 already used in another group: dropped here
- creatine · run 3 · separate · P5.C1 already used in another group: dropped here
- creatine · run 3 · combined · P5.C1 dropped from 'Does creatine supplementation improve physical function in o': a different kind of question than the rest (a comparison), so not a contradiction
- triceps · run 1 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 1 · separate · 'Does increasing exercise intensity affect fatigue rate durin': claims on the same outcome moved in opposite directions but all 'supports': check the stances
- triceps · separate · write-up: This body of evidence lacks a systematic review or meta-analysis to pool the results on triceps brachii mechanical behavior and force generation. The existing l
- triceps · combined · write-up: The current evidence on triceps brachii mechanics is fragmented, with no systematic review or meta‑analysis to synthesize findings. Sample sizes are very small,
- triceps · run 2 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 2 · separate · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate during el': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 2 · separate · group 'Does higher exercise intensity affect fatigue rate during el' dropped: fewer than 2 papers left
- triceps · run 2 · separate · P4.C1 already used in another group: dropped here
- triceps · run 2 · separate · P4.C2 already used in another group: dropped here
- triceps · run 2 · separate · group 'Does the choice of triceps head (long vs lateral vs medial) ' dropped: fewer than 2 papers left
- triceps · run 2 · combined · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 3 · separate · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
- triceps · run 3 · separate · P1.C1 dropped from 'Does higher exercise intensity affect fatigue rate during el': a different kind of question than the rest (a change over time), so not a contradiction
- triceps · run 3 · separate · group 'Does higher exercise intensity affect fatigue rate during el' dropped: fewer than 2 papers left
- triceps · run 3 · separate · P4.C1 already used in another group: dropped here
- triceps · run 3 · separate · P4.C2 already used in another group: dropped here
- triceps · run 3 · separate · group 'Does the choice of triceps head (long vs lateral vs medial) ' dropped: fewer than 2 papers left
- triceps · run 3 · combined · P9.C3 dropped: its paper is on both sides of this question (probably a badly worded claim)
