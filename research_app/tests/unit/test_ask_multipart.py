"""Scoring of multi-part eval questions: an answer is only correct if it covers EVERY part."""

from app.domain.schemas import Answer, AnswerPart, Citation
from app.evals.ask_eval import mentioned, score_parts

IDS = {16: 116, 1924: 1924, 1852: 1852}            # frozen key -> today's database id (16 was restored as 116)


def answer(*sentences, missing=None, answered=True):
    parts = [AnswerPart(text=t, citation=Citation(paper_id=pid, label="(x)", section="results", quote="q", chunk_id=1))
             for t, pid in sentences]
    return Answer(parts=parts, answered=answered, missing=missing)


Q4 = {"parts": [[16], [16]], "mentions": [["long head"], ["medial head"]]}
Q5 = {"parts": [[1924], [1852]], "mentions": [["no change"], ["increase"]]}


def test_every_part_must_be_cited_and_answered():
    both = answer(("At 0 degrees the long head is strongest.", 116), ("At 90 degrees the medial head is.", 116))
    assert score_parts(Q4, both, IDS) == (True, 2, [])
    half = answer(("At 0 degrees the long head is strongest.", 116))          # right paper, one angle only
    ok, got, missed = score_parts(Q4, half, IDS)
    assert (ok, got) == (False, 1) and "part 2: cited, but none of ['medial head']" in missed[0]


def test_a_part_without_its_paper_is_not_covered():
    one = answer(("Four days caused no change in thickness.", 1924))
    ok, got, missed = score_parts(Q5, one, IDS)
    assert (ok, got, missed) == (False, 1, ["part 2: paper not cited"])


def test_partly_answerable_questions_must_say_what_is_missing():
    q = {"parts": [[1924]], "mentions": [["no change"]], "partly": True}
    guessed = answer(("There was no change.", 1924))
    assert score_parts(q, guessed, IDS)[0] is False                          # silent about the uncovered part
    honest = answer(("There was no change.", 1924), missing="the papers don't give the cost", answered=False)
    assert score_parts(q, honest, IDS)[0] is True                           # answered=False is right here


def test_mentions_ignore_case_and_spaces():
    assert mentioned("Brose gave 5g/d of creatine", ["5 g"]) and mentioned("The LONG HEAD", ["long head"])
    assert not mentioned("3 g per day", ["5 g"])


def test_regex_mentions_accept_other_wordings():
    assert mentioned("caused no mean changes in thickness", [r"re:\bno\b[^.]{0,40}chang"])
    assert not mentioned("thickness changed after four days", [r"re:\bno\b[^.]{0,40}chang"])
    assert mentioned("a dose of 5 g/d", [r"re:\b5 ?g"]) and not mentioned("15 g daily", [r"re:\b5 ?g"])


def test_the_gold_patterns_agree_with_the_hand_checked_answers_of_26_nov():
    """Real answers from the two multi-part runs, judged by hand: the scoring must give the same verdict."""
    from app.evals.ask_eval import multipart_gold
    gold = multipart_gold()
    q1, q5 = gold[0]["mentions"], gold[4]["mentions"]
    normal_q5 = ("Roberts et al. reported that four days of training caused no mean changes in triceps brachii muscle "
                 "thickness. In contrast, Stasinaki et al. observed significant increases in triceps muscle thickness "
                 "after six weeks of training at both short and long fascicle lengths.")
    agent_q5 = ("Roberts et al. observed that muscle thickness changed following four days of training with a mean "
                "difference of 0.05 cm. Only one subject exceeded the triceps brachii muscle thickness minimal "
                "difference value.")
    assert mentioned(normal_q5, q5[0]) and mentioned(normal_q5, q5[1])     # hand: right on both parts
    assert not mentioned(agent_q5, q5[0])                                  # hand: "changed" is misleading
    assert mentioned("the 2026 meta-analysis observed no clear additional benefits for muscle mass", q1[1])
    assert all(p.startswith("re:") or p for part in q5 for p in part)
