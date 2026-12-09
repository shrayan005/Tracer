"""The synthesis-one-call eval's scoring (the same measures as the connections suite) and its gap facts."""

from app.domain.schemas import Connection, ConnectionMember
from app.evals.synthesis_call_eval import facts_of, score


def connection(*members):           # (paper key, claim index, stance)
    return Connection(question="q", relation="agree", finding="f",
                      members=[ConnectionMember(paper=p, claim=c, stance=s) for p, c, s in members])


def test_score_counts_pairs_groups_and_stances():
    gold = [{"P1.C1": "supports", "P2.C1": "supports", "P3.C1": "opposes"}]
    found = [connection((11, 0, "supports"), (22, 0, "supports"))]          # 1 of the 3 gold pairs, no false one
    s = score(gold, found, keys=[11, 22, 33])
    assert s["pair_precision"] == 1.0 and round(s["pair_recall"], 3) == 0.333
    assert s["groups_found"] == 1.0 and s["stance_accuracy"] == 1.0         # Jaccard 2/3 >= 0.5


def test_score_with_nothing_found():
    s = score([{"P1.C1": "supports", "P2.C1": "supports"}], [], keys=[11, 22])
    assert s["pair_recall"] == 0.0 and s["groups_found"] == 0.0 and "stance_accuracy" not in s


def test_gap_facts_from_a_frozen_paper():
    f = facts_of({"label": "(A, 2020)", "study_type": "lab_experiment", "n": 9, "sex": "male",
                  "duration": "single session"})
    assert f.sample_size == 9 and f.based_on == "abstract" and set(f.facts.values()) == {"not reported"}
