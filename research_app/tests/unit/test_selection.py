from datetime import date

from app.domain.schemas import PaperRecord, PaperScreening
from app.services.selection import (WEIGHTS, prefer_full_text, select_best, select_diverse, score_paper,
                                     selection_stats)
from app.services.trust import assess_trust

TODAY = date(2026, 11, 20)


def paper(title: str, abstract: str = "", **kwargs) -> PaperRecord:
    defaults = {"year": 2022, "citation_count": 20}
    return PaperRecord(source="x", title=title, abstract=abstract or title, **{**defaults, **kwargs})


def screening(i: int, relevance: int, study_type: str = "cohort") -> PaperScreening:
    return PaperScreening(id=i, relevance=relevance, reason="r", study_type=study_type)


def test_weights_add_up_to_one():
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9


def test_parts_add_up_to_score():
    p = paper("Muscle fatigue", year=2020, citation_count=60, is_open_access=True)
    s = screening(0, 8, "randomized_trial")
    score, parts = score_paper(p, s, assess_trust(p, s.study_type, "biomedical", TODAY), TODAY)
    assert set(parts) == set(WEIGHTS)
    assert abs(sum(parts.values()) - score) < 1e-3
    assert 0 <= score <= 1


def test_retracted_and_irrelevant_are_excluded():
    papers = [paper(f"Relevant paper number {i} about topic{i}") for i in range(5)]
    papers.append(paper("Retracted but relevant", is_retracted=True, citation_count=999))
    papers.append(paper("Off topic paper"))
    screens = {i: screening(i, 8) for i in range(5)}
    screens[5] = screening(5, 10, "meta_analysis")
    screens[6] = screening(6, 3)

    sel = select_best(papers, screens, "biomedical", today=TODAY)

    titles = {sp.paper.title for sp in sel.picked}
    assert len(sel.picked) == 5
    assert "Retracted but relevant" not in titles
    assert "Off topic paper" not in titles
    assert sel.warnings == []


def test_higher_relevance_ranks_first_when_all_else_equal():
    papers = [paper("alpha beta gamma"), paper("delta epsilon zeta")]
    screens = {0: screening(0, 7), 1: screening(1, 10)}
    sel = select_best(papers, screens, k_min=1, today=TODAY)
    assert sel.picked[0].index == 1


def test_mmr_prefers_a_different_paper_over_a_near_duplicate():
    papers = [
        paper("Triceps activation bench press", "emg triceps brachii bench press activation load"),
        paper("Triceps activation bench press exercise", "emg triceps brachii bench press activation grip"),
        paper("Triceps activation bench press variation", "emg triceps brachii bench press activation incline"),
        paper("Elbow torque and muscle architecture", "ultrasound fascicle length pennation elbow torque"),
    ]
    screens = {0: screening(0, 9), 1: screening(1, 9), 2: screening(2, 9), 3: screening(3, 8)}
    sel = select_best(papers, screens, k_max=2, k_min=1, today=TODAY)
    assert sel.picked[0].index == 0
    assert sel.picked[1].index == 3          # lower score, but different -> picked before duplicates


def test_too_few_relevant_papers_relaxes_gate_and_warns():
    papers = [paper(f"paper {i} word{i}") for i in range(4)]
    screens = {0: screening(0, 8), 1: screening(1, 5), 2: screening(2, 5), 3: screening(3, 2)}
    sel = select_best(papers, screens, k_min=5, today=TODAY)
    assert {sp.index for sp in sel.picked} == {0, 1, 2}
    assert len(sel.warnings) == 2            # "relaxed" + "only 3 relevant papers"


def test_select_diverse_handles_empty_input():
    assert select_diverse([], k=10) == []


# ---------- final pick: readable full text first ----------

def shortlist(n: int):
    """n relevant papers (relevance 10, 10, 9, 9, ... all above the gate), best first, clearly different."""
    papers = [paper(f"topic{i} word{i} thing{i}") for i in range(n)]
    screens = {i: screening(i, 10 - i // 2) for i in range(n)}
    return select_best(papers, screens, k_max=n, k_min=1, today=TODAY).picked


def test_full_text_papers_replace_better_abstract_only_ones():
    short = shortlist(8)
    order = [s.index for s in short]
    with_text = set(order[2:7])                          # the 2 best have no full text; 5 lower ones do
    sel = prefer_full_text(short, with_text, k=5)
    assert [s.index for s in sel.picked] == order[2:7]   # all 5 with full text, still in "best first" order
    assert sel.warnings == []


def test_abstract_only_papers_fill_the_gaps_with_a_warning():
    short = shortlist(8)
    order = [s.index for s in short]
    with_text = {order[1], order[6]}                     # only 2 of 8 have a readable full text
    sel = prefer_full_text(short, with_text, k=5)
    picked = [s.index for s in sel.picked]
    assert picked == [order[0], order[1], order[2], order[3], order[6]]   # 2 with text + 3 best without
    assert sel.warnings == ["only 2 of 5 selected papers have a readable free full text; 3 are abstract only"]


def test_no_full_text_at_all_still_gives_the_best_papers():
    short = shortlist(8)                                 # e.g. Europe PMC down (topic 912)
    sel = prefer_full_text(short, set(), k=5)
    assert [s.index for s in sel.picked] == [s.index for s in short[:5]]
    assert "only 0 of 5" in sel.warnings[0]


def test_short_shortlist_gives_what_there_is():
    short = shortlist(3)
    sel = prefer_full_text(short, {s.index for s in short}, k=5)
    assert len(sel.picked) == 3 and sel.warnings == []


# ---------- balanced shortlist (30 Nov 2026): review limit, near-duplicates only, reasons ----------

def distinct(i: int, word: str = "study") -> PaperRecord:
    return paper(f"{word} alpha{i} beta{i} gamma{i}", f"delta{i} epsilon{i} {word} zeta{i}")


def test_reviews_are_limited_while_primary_studies_are_left():
    papers = [distinct(i, "review") for i in range(6)] + [distinct(10 + i, "trial") for i in range(8)]
    screens = {i: screening(i, 9, "meta_analysis") for i in range(6)}                 # reviews score higher...
    screens.update({6 + i: screening(6 + i, 8, "randomized_trial") for i in range(8)})
    sel = select_best(papers, screens, "biomedical", k_max=10, k_min=1, today=TODAY)
    kinds = [sp.screening.study_type for sp in sel.picked]
    assert kinds.count("meta_analysis") == sel.review_limit == 2                     # 10 places x 0.2
    assert kinds[:2] == ["meta_analysis", "meta_analysis"]                            # the best still come first
    waiting = [why for i, why in sel.passed_over.items() if i < 6]
    assert len(waiting) == 4 and all(why.startswith("review limit") for why in waiting)


def test_reviews_fill_the_places_when_no_primary_study_is_left():
    papers = [distinct(i, "review") for i in range(5)] + [distinct(10, "trial")]
    screens = {i: screening(i, 9, "systematic_review") for i in range(5)}
    screens[5] = screening(5, 7, "cohort")
    sel = select_best(papers, screens, "biomedical", k_max=6, k_min=1, today=TODAY)
    assert len(sel.picked) == 6 and sel.passed_over == {}


def test_review_limit_counts_narrative_reviews_too():
    papers = [distinct(i, "review") for i in range(4)] + [distinct(10 + i, "trial") for i in range(4)]
    screens = {i: screening(i, 9, "narrative_review") for i in range(4)}
    screens.update({4 + i: screening(4 + i, 6, "cross_sectional") for i in range(4)})
    sel = select_best(papers, screens, "general", k_max=4, k_min=1, today=TODAY)
    assert sum(sp.screening.study_type == "narrative_review" for sp in sel.picked) == 1


def test_on_topic_overlap_is_not_a_duplicate():
    """Two different trials on the same question share topic words: the better one must not be pushed out."""
    papers = [
        paper("Creatine and strength in older men", "creatine supplementation twelve weeks leg press bench press"),
        paper("Creatine and strength in older women", "creatine loading placebo handgrip chair stand sarcopenia"),
        paper("Unrelated wording entirely", "zinc sleep cognition infants"),
    ]
    screens = {0: screening(0, 9, "randomized_trial"), 1: screening(1, 9, "randomized_trial"),
               2: screening(2, 6, "cohort")}
    sel = select_best(papers, screens, k_max=2, k_min=1, today=TODAY)
    assert {sp.index for sp in sel.picked} == {0, 1}
    assert sel.passed_over[2].startswith("score")


def test_passed_over_names_the_near_duplicate():
    papers = [
        paper("Triceps activation bench press", "emg triceps brachii bench press activation load"),
        paper("Triceps activation bench press exercise", "emg triceps brachii bench press activation grip"),
        paper("Elbow torque and muscle architecture", "ultrasound fascicle length pennation elbow torque"),
    ]
    screens = {0: screening(0, 9), 1: screening(1, 9), 2: screening(2, 6)}
    sel = select_best(papers, screens, k_max=2, k_min=1, today=TODAY)
    assert [sp.index for sp in sel.picked] == [0, 2]
    assert sel.passed_over[1].startswith('near-duplicate of "Triceps activation bench press"')


def test_a_direct_trial_beats_a_tangential_review():
    """Relevance dominates the score: a 9/10 trial outranks a 6/10 meta-analysis with more citations."""
    trial = paper("Direct trial", year=2005, citation_count=100)
    review = paper("Tangential meta-analysis", year=2024, citation_count=100)
    t = screening(0, 9, "randomized_trial")
    r = screening(1, 6, "meta_analysis")
    st, _ = score_paper(trial, t, assess_trust(trial, t.study_type, "biomedical", TODAY), TODAY)
    sr, _ = score_paper(review, r, assess_trust(review, r.study_type, "biomedical", TODAY), TODAY)
    assert st > sr


def test_selection_stats_explain_the_shortlist():
    papers = [distinct(i, "review") for i in range(4)] + [distinct(10 + i, "trial") for i in range(4)]
    screens = {i: screening(i, 9, "meta_analysis") for i in range(4)}
    screens.update({4 + i: screening(4 + i, 7, "randomized_trial") for i in range(4)})
    sel = select_best(papers, screens, "biomedical", k_max=4, k_min=1, today=TODAY)
    stats = selection_stats(sel, sel.picked[:3])
    assert stats["review_limit"] == 1 and stats["weights"] == WEIGHTS
    assert [r["place"] for r in stats["shortlist"]] == [1, 2, 3, 4]
    assert [r["selected"] for r in stats["shortlist"]] == [True, True, True, False]
    assert len(stats["passed_over"]) == 4 and all("why" in r for r in stats["passed_over"])


# ---------- search signals and the review floor (1 Dec 2026) ----------

def test_search_signals_from_order_similarity_and_seed_links():
    from app.domain.schemas import Candidate, FoundBy
    from app.services.selection import search_signals
    kept = [Candidate(paper=paper(f"p{i}"), found_by=[FoundBy(source="citations", query="seed")] * i
                      + [FoundBy(source="openalex", query="q")]) for i in range(4)]
    sig = search_signals(kept, [0, 1, 3], {0: 0.70, 1: 0.80, 3: 0.75})
    assert set(sig) == {0, 1, 3}
    assert sig[0].rank == 1.0 and sig[3].rank == 0.25          # first in the screening order = 1
    assert sig[1].similarity == 1.0 and round(sig[0].similarity, 3) == 0.333   # percentile among the screened
    assert (sig[0].seed_links, sig[3].seed_links) == (0, 3)
    assert search_signals(kept, [2])[2].similarity == 0.0      # no similarities: 0, never an error


def test_search_signals_break_relevance_ties():
    from app.services.selection import SearchSignals
    papers = [distinct(i, "trial") for i in range(2)]
    screens = {i: screening(i, 10, "randomized_trial") for i in range(2)}
    signals = {0: SearchSignals(similarity=0.2, rank=0.5), 1: SearchSignals(similarity=0.9, rank=1.0, seed_links=4)}
    sel = select_best(papers, screens, "biomedical", k_max=2, k_min=1, today=TODAY, signals=signals)
    assert [sp.index for sp in sel.picked] == [1, 0]
    assert sel.picked[0].parts["seed_links"] > 0 and abs(sum(sel.picked[0].parts.values()) - sel.picked[0].score) < 1e-3


def test_review_floor_keeps_one_systematic_review_among_the_final_places():
    papers = [distinct(i, "trial") for i in range(12)] + [distinct(20, "review"), distinct(21, "narrative")]
    screens = {i: screening(i, 10, "randomized_trial") for i in range(12)}
    screens[12] = screening(12, 7, "meta_analysis")                   # scores below every trial
    screens[13] = screening(13, 9, "narrative_review")                # a narrative review never takes the floor
    sel = select_best(papers, screens, "biomedical", k_max=12, k_min=1, today=TODAY, k_final=10)
    kinds = [sp.screening.study_type for sp in sel.picked]
    assert kinds.index("meta_analysis") == 9                          # place 10 of the final 10
    screens[12] = screening(12, 6, "meta_analysis")                   # not relevant enough for the floor
    sel = select_best(papers, screens, "biomedical", k_max=12, k_min=1, today=TODAY, k_final=10)
    assert "meta_analysis" not in [sp.screening.study_type for sp in sel.picked[:10]]
