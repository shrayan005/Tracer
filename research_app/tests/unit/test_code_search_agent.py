"""The search agent's decision made by code (no LLM): topic variants, yield steering, the stop rule."""

from app.domain.schemas import Candidate, FoundBy, PaperRecord, ResearchPlan
from app.services.discovery_service import DiscoveryService
from app.services.search_agent import (CodeSearchAgent, anchor_yield, core_term, mine_queries, phrases, searched,
                                       topic_variants)

TOPIC = "creatine supplementation and muscle strength in older adults"
PLAN = [TOPIC, "creatine muscle strength older adults", "dose response creatine elderly resistance training"]


def cand(title, *queries):
    return Candidate(paper=PaperRecord(source="openalex", title=title),
                     found_by=[FoundBy(source="openalex", query=q) for q in queries or (PLAN[0],)])


def test_core_term_is_the_word_most_queries_share():
    assert core_term(PLAN) == "creatine"
    assert core_term(["the of and"]) is None


def test_phrases_skip_generic_words_the_core_and_punctuation():
    assert phrases(TOPIC, "creatine") == [("muscle", "strength"), ("older", "adults")]
    # 'weight, body' is not a phrase: titles are split at punctuation
    assert ("weight", "body") not in phrases("Fasting and weight, body composition in mice", "fasting")
    assert phrases("Randomized controlled trial of creatine", "creatine") == []


def test_topic_variants_swap_one_phrase_for_a_sibling_and_keep_the_other():
    titles = ["Creatine supplementation improves muscular performance in older men",
              "Creatine and muscle mass in older adults", "Creatine in older women: a trial",
              "Creatine use in older adult runners"]                          # 'older adult' = same phrase
    by_strength, by_age = topic_variants(TOPIC, "creatine", titles)
    assert by_strength == ["creatine muscle mass older adults"]
    assert by_age == ["creatine older men muscle strength", "creatine older women muscle strength"]


def test_topic_variants_never_repeat_a_word_when_the_topic_phrases_share_one():
    # 'flow restriction' + 'restriction training' share 'restriction' (eval of 1 Dec 2026 searched
    # 'blood flow restricted restriction training' and 'mindfulness nursing students students stress')
    titles = ["Blood flow restricted training in older adults", "Blood flow restriction exercise and strength"]
    by_flow, by_training = topic_variants("blood flow restriction training", "blood", titles)
    assert by_flow == ["blood flow restricted training"]
    assert by_training == ["blood restricted training flow", "blood restriction exercise flow"]
    by_place, by_stress = topic_variants("mindfulness university students stress", "mindfulness",
                                         ["Mindfulness for nursing students", "Mindfulness and students anxiety"])
    assert by_place == ["mindfulness nursing students stress"]
    assert by_stress == ["mindfulness students anxiety university"]
    for query in by_flow + by_training + by_place + by_stress:
        assert len(query.split()) == len(set(query.split()))


def test_searched_ignores_plural_and_word_order():
    assert searched("creatine older adult muscle strength", PLAN)
    assert not searched("creatine older women muscle strength", PLAN)


def test_mine_queries_takes_the_topic_phrases_in_turn():
    cands = [cand("Creatine and muscle mass in older adults"), cand("Creatine and older men: muscle strength"),
             cand("Creatine and bone strength in older adults"), cand("Creatine in older women")]
    assert mine_queries(cands, PLAN) == ["creatine muscle mass older adults", "creatine older men muscle strength",
                                         "creatine bone strength older adults"]


def test_a_phrase_whose_variants_found_little_is_dropped():
    tried = PLAN + ["creatine muscle mass older adults", "creatine older men muscle strength"]
    cands = ([cand("Creatine and muscle mass in older adults", tried[3])]                   # 1 paper only it found
             + [cand(f"Creatine in older men {i}", tried[4]) for i in range(4)]             # 4 papers
             + [cand("Creatine and bone strength in older adults"), cand("Creatine in older women"),
                cand("Creatine in elderly women")])
    assert anchor_yield(TOPIC, "creatine", cands, tried) == [1.0, 4.0]
    new = mine_queries(cands, tried)
    assert new and all(q.endswith("muscle strength") for q in new)       # only 'older adults' siblings left


async def test_review_stops_when_the_last_round_found_too_little():
    agent = CodeSearchAgent(min_new=3)
    tried = PLAN + ["creatine older men muscle strength"]
    cands = [cand("Creatine and muscle mass in older adults"), cand("Creatine in older men", tried[3]),
             cand("Swimming in older men", tried[3])]                  # off-topic: no 'creatine' in the title
    summary = {q: (1, 1) for q in tried}
    review = await agent.review("b", summary, [], limit=15, finds={tried[3]: []}, candidates=cands)
    assert review.done and review.new_queries == [] and "found 1 new papers" in review.gaps


async def test_review_without_topic_phrases_is_done_rather_than_drifting():
    tried = ["biomechanics of triceps", "triceps brachii force production"]
    cands = [cand("Triceps surae muscle stiffness", tried[0]), cand("Triceps surae muscle tendon", tried[0])]
    review = await CodeSearchAgent().review("b", {q: (1, 1) for q in tried}, [], limit=15,
                                            finds={q: [] for q in tried}, candidates=cands)
    assert review.done and review.new_queries == []


class OneHitSource:
    """Returns one creatine paper per query (its title names the query), so every query adds a paper."""

    def __init__(self):
        self.queries = []

    async def search(self, query, limit):
        self.queries.append(query)
        titles = {PLAN[0]: ["Creatine and muscle mass in older adults", "Creatine and older men: muscle strength",
                            "Creatine in older women"]}
        return [PaperRecord(source="openalex", title=t, found_by_query=query)
                for t in titles.get(query, [f"Creatine study of {query} number {i}" for i in range(3)])]


async def test_the_loop_runs_code_rounds_without_any_llm():
    source = OneHitSource()
    service = DiscoveryService({"openalex": source}, None, None, agent=CodeSearchAgent(), agent_rounds=2)
    plan = ResearchPlan(field="x", is_biomedical=False, is_cs_math_physics=False, research_brief="b", queries=[TOPIC])
    outcome = await service.search_only(TOPIC, plan=plan)
    assert outcome.agent_rounds[0]["new_queries"] == ["creatine muscle mass older adults",
                                                      "creatine older men muscle strength",
                                                      "creatine older women muscle strength"]
    assert source.queries[:4] == [TOPIC, *outcome.agent_rounds[0]["new_queries"]]
    assert len(outcome.agent_rounds) <= 2                                  # code still owns the round limit
