"""A failed connection / write-up call keeps the previous result instead of wiping it."""

from types import SimpleNamespace

from app.domain.schemas import Connection, EvidenceGaps, GapWriteUp
from app.services.connection_service import CONNECT_FAILED
from app.services.gap_service import WRITE_UP_FAILED
from app.services.synthesis_service import keep_previous_on_failure

OLD_GROUP = {"question": "Does sleep loss lower memory?", "relation": "agree", "finding": "yes", "members": []}
OLD_WRITE_UP = GapWriteUp(summary="No blinding.", next_studies=["A blinded study."])


def previous(gaps=("No study reports blinding.",)):
    return SimpleNamespace(connections=[OLD_GROUP], gaps=EvidenceGaps(
        n_papers=5, gaps=list(gaps), write_up=OLD_WRITE_UP).model_dump(mode="json"))


def failed_gaps(gaps=("No study reports blinding.",)):
    return EvidenceGaps(n_papers=5, gaps=list(gaps), flags=[WRITE_UP_FAILED])


def test_failed_calls_keep_the_previous_groups_and_the_write_up_for_the_same_gaps():
    connections, flags, gaps = keep_previous_on_failure(previous(), [], [CONNECT_FAILED], failed_gaps())
    assert [c.question for c in connections] == ["Does sleep loss lower memory?"]
    assert flags == ["connections kept from the previous run: the LLM call failed this time"]
    assert gaps.write_up == OLD_WRITE_UP and WRITE_UP_FAILED not in gaps.flags


def test_an_old_write_up_for_different_gaps_is_not_reused():
    _, _, gaps = keep_previous_on_failure(previous(gaps=("No RCT.", "No study reports blinding.")), [], [],
                                          failed_gaps())
    assert gaps.write_up is None and gaps.flags == [WRITE_UP_FAILED]


def test_successful_calls_and_first_runs_are_left_alone():
    new = [Connection(question="Q?", relation="agree", finding="f", members=[])]
    ok_gaps = EvidenceGaps(n_papers=5, gaps=[], write_up=GapWriteUp(summary="s", next_studies=[]))
    assert keep_previous_on_failure(previous(), new, [], ok_gaps) == (new, [], ok_gaps)     # an empty result is real
    assert keep_previous_on_failure(None, [], [CONNECT_FAILED], failed_gaps())[1] == [CONNECT_FAILED]
