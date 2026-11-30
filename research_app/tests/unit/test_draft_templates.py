"""Draft writer outline pass 1: each draft type's skeleton, sized by the brief's length. Code only."""

import pytest

from app.domain.schemas import DraftBrief
from app.services.draft_templates import AUDIENCE_STYLE, LENGTHS, TEMPLATES, TYPE_STYLE, template_outline


def headings(outline):
    return [s.heading for s in outline.sections]


def test_literature_review_gets_more_theme_sections_when_longer():
    short = template_outline(DraftBrief(length="short"), "creatine in older adults")
    medium = template_outline(DraftBrief(length="medium"), "creatine in older adults")
    long = template_outline(DraftBrief(length="long"), "creatine in older adults")
    assert headings(short) == ["Introduction", "Main findings", "Agreements and disagreements",
                               "Gaps and limitations", "Conclusion"]
    assert len(medium.sections) == 6 and len(long.sections) == 7
    assert [s.key for s in long.sections] == [f"s{i}" for i in range(1, 8)]
    assert medium.title == "A literature review: creatine in older adults"
    assert all(len(o.sections) <= LENGTHS[b].max_sections for o, b in
               ((short, "short"), (medium, "medium"), (long, "long")))


@pytest.mark.parametrize("kind", list(TEMPLATES))
def test_every_type_has_an_outline_and_styles(kind):
    outline = template_outline(DraftBrief(type=kind), "sleep")
    assert 4 <= len(outline.sections) <= 7 and all(s.goal for s in outline.sections)
    assert kind in TYPE_STYLE and set(AUDIENCE_STYLE) == {"general", "students", "experts"}


def test_focus_goes_into_the_first_goal_and_long_topics_are_cut():
    outline = template_outline(DraftBrief(type="policy_brief", focus="effects in women"), "x" * 400)
    assert outline.sections[0].heading == "Key findings" and outline.sections[0].goal.endswith("Focus: effects in women")
    assert len(outline.title) == 300


def test_sentence_targets_grow_with_length():
    assert LENGTHS["short"].sentences == (3, 4) and LENGTHS["medium"].sentences == (5, 7)
    assert LENGTHS["long"].sentences == (8, 10)
