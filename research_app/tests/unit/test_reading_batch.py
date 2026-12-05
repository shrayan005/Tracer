"""Read v2: abstract-only papers share one call; each answer is checked against its OWN paper; full texts stay alone."""

import json

from app.domain.schemas import PaperRecord
from app.integrations.llm.gateway import LlmGateway
from app.services.fulltext_context import paper_text
from app.services.reading_service import BATCH_NOTE, ReadingService
from tests.fakes import FakeProvider
from tests.unit.test_reading import SOURCE, claim, reading_json

OTHER = ("Twelve cyclists took caffeine before a time trial. Time-trial performance improved with caffeine. "
         "The order of the conditions was randomized.")


def batch_json(*items) -> str:
    """items: (id, quote) -> a batch answer with one reading per id."""
    return json.dumps({"results": [{**json.loads(reading_json(claims=[claim(quote=q)])), "id": i} for i, q in items]})


def service(script, batch=4):
    provider = FakeProvider("a", script)

    async def no_sleep(_s):
        pass

    return ReadingService(LlmGateway([provider], max_retries=0, sleep=no_sleep), abstract_batch=batch), provider


def quote_flags(reading):
    return [f for f in reading.summary.flags if f.startswith("quote not found")]


def paper(abstract, title="A study"):
    return PaperRecord(source="x", title=title, abstract=abstract)


async def test_abstracts_share_one_call_and_each_quote_is_checked_against_its_own_paper():
    quote_a = "Peak torque increased after training (p = 0.040)"
    svc, provider = service([batch_json((0, quote_a), (1, quote_a))])     # paper 2's quote is copied from paper 1
    readings, warnings = await svc.read({10: paper(SOURCE), 20: paper(OTHER)})
    assert provider.calls == 1 and not warnings
    assert readings[10].analysis.analysis.claims[0].quote == quote_a and not readings[10].summary.flags
    assert quote_flags(readings[20])                          # not found in ITS abstract: flagged


async def test_a_paper_the_batch_leaves_out_is_read_alone():
    svc, provider = service([batch_json((0, "Peak torque increased after training (p = 0.040)")),
                             reading_json(claims=[claim(quote="Time-trial performance improved with caffeine")])])
    readings, _ = await svc.read({10: paper(SOURCE), 20: paper(OTHER)})
    assert provider.calls == 2 and set(readings) == {10, 20}
    assert not quote_flags(readings[20])


async def test_a_failed_batch_falls_back_to_one_call_per_paper():
    svc, provider = service(["not json"] * 3 + [reading_json(), reading_json()])
    readings, warnings = await svc.read({10: paper(SOURCE), 20: paper(SOURCE)})
    assert set(readings) == {10, 20} and not warnings and provider.calls == 5


async def test_full_texts_and_title_only_papers_are_never_batched():
    text = paper_text([("Results", None, SOURCE)])
    svc, provider = service([reading_json()])
    readings, _ = await svc.read({1: paper(SOURCE), 2: paper("")}, {1: text})
    assert provider.calls == 1                                # the full text alone; the title-only paper: no call
    assert readings[1].summary.based_on == "full text" and readings[2].summary.based_on == "title only"
    assert BATCH_NOTE not in provider.last_kwargs["messages"][0]["content"]


async def test_batch_size_one_is_the_old_way():
    svc, provider = service([reading_json(), reading_json()], batch=1)
    await svc.read({10: paper(SOURCE), 20: paper(SOURCE)})
    assert provider.calls == 2
