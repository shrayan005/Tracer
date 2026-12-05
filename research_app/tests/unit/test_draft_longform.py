"""Full paper drafts (brief.length "full", app/services/draft_longform.py): parsing the writer's plain text
(subheadings, paragraphs, [E3] markers), the checks (claims vs ideas, numbers, shared words, repeats), the
paragraph bookkeeping, a whole write and a revision with a scripted LLM (the fakes of test_draft_pipeline.py),
the template and the export. No LLM, no database."""

from types import SimpleNamespace

from app.domain.schemas import DraftBrief, DraftInfo, DraftOutline, DraftPart, DraftSection, OutlineSection
from app.presentation.draft_export import to_markdown
from app.services import draft_longform as lf
from app.services import draft_pipeline as dp
from app.services.draft_pipeline import Fixes
from app.services.draft_templates import template_outline
from tests.unit.test_draft_pipeline import (  # noqa: F401 (fakes: the autouse fixture)
    HITS, LEAN, PAPERS, ROWS, STRENGTH, WOMEN, FakeGateway, Said, fakes, hit, pipeline, row)

PACK = {"E1": hit(1, 10, LEAN), "E2": hit(2, 10, STRENGTH), "E3": hit(3, 20, WOMEN)}


class FullGateway(FakeGateway):
    """Also answers plain-text calls (the full writer), by the section named in the prompt."""

    def __init__(self, texts, scripts=None):
        super().__init__(scripts or {})
        self.texts, self.plain = texts, []

    async def complete(self, messages, *, purpose, max_tokens, **kwargs):
        self.plain.append((purpose, messages, max_tokens))
        user = messages[1]["content"]
        heading = user.split("This section: ", 1)[1].split("\n", 1)[0]
        return SimpleNamespace(text=self.texts[heading], finish_reason="stop")


# ---------- parsing ----------

def test_parse_reads_subheadings_paragraphs_and_markers():
    text = """### Lean mass

Creatine increased lean mass by 1.4 kg in older men [E1]. This suggests the effect is real. Strength rose too. [E2]

The two findings fit together [E1, E2].

**Who benefits**
- Older women gained more leg press strength [s3.E3].
"""
    pieces = lf.parse(text)
    assert [(p.kind, p.text, p.eids, p.paragraph) for p in pieces] == [
        ("heading", "Lean mass", [], 0),
        ("sentence", "Creatine increased lean mass by 1.4 kg in older men.", ["E1"], 0),
        ("sentence", "This suggests the effect is real.", [], 0),
        ("sentence", "Strength rose too.", ["E2"], 0),                       # a marker after the stop moves back
        ("sentence", "The two findings fit together.", ["E1", "E2"], 1),
        ("heading", "Who benefits", [], 2),                                  # a bold line is a subheading too
        ("sentence", "Older women gained more leg press strength.", ["E3"], 2)]   # list mark and prefix removed


def test_sentences_do_not_end_at_et_al_or_eg():
    assert lf.split_sentences("Brose et al. found gains. Others, e.g. Yao, did not. 3 trials agree.") == [
        "Brose et al. found gains.", "Others, e.g. Yao, did not.", "3 trials agree."]


def test_closest_sentence_picks_the_passage_sentence_sharing_most_words():
    passage = "Participants were older men. Creatine increased lean mass by 1.4 kg after training. No side effects."
    quote, shared = lf.closest_sentence("Lean mass increased with creatine by 1.4 kg", passage)
    assert quote == "Creatine increased lean mass by 1.4 kg after training." and shared >= 3


# ---------- checks ----------

def test_check_pieces_claims_ideas_numbers_and_repeats():
    pieces = lf.parse("### Findings\n\nCreatine increased lean mass by 1.4 kg in older men [E1]. "
                      "Lean mass rose by 3.2 kg with creatine in older men [E1]. "
                      "A longer trial could test whether the gain lasts. "
                      "Creatine increased lean mass by 1.4 kg in older men [E1]. "
                      "Sleep quality improved markedly [E2]. Something about [E9] here.")
    rows, repeats = lf.check_pieces(pieces, PACK, PAPERS, {}, earlier=["An earlier sentence."])
    parts = [p for _, p in rows]
    assert repeats == 1                                                      # the same sentence twice
    assert [p.kind for p in parts] == ["heading", "claim", "claim", "idea", "claim", "claim"]
    good, number, idea, weak, unknown = parts[1:]
    assert not good.flags and good.citation.chunk_id == 1 and good.citation.quote == LEAN
    assert number.flags == ["number not in the passage: 3.2"]
    assert idea.citation is None and not idea.flags
    assert lf.WEAK in weak.flags                                             # shares no words with its passage
    assert unknown.flags == ["points at an unknown excerpt (E9)"]


def test_numbers_may_come_from_any_passage_the_sentence_names():
    pieces = lf.parse("The trial had 1.4 kg gains and strength gains in the creatine group were larger [E1, E2].")
    [(_, part)] = lf.check_pieces(pieces, PACK, PAPERS, {}, [])[0]
    assert not part.flags


def test_headings_left_empty_are_dropped_and_paragraphs_renumbered():
    parts = [DraftPart(text="A", kind="heading", paragraph=0), DraftPart(text="x.", kind="idea", paragraph=0),
             DraftPart(text="B", kind="heading", paragraph=2), DraftPart(text="C", kind="heading", paragraph=4),
             DraftPart(text="y.", kind="idea", paragraph=4), DraftPart(text="z.", kind="idea", paragraph=5)]
    out = lf.renumber(lf.drop_flagged_headings(parts))
    assert [(p.text, p.paragraph) for p in out] == [("A", 0), ("x.", 0), ("C", 1), ("y.", 1), ("z.", 2)]


async def test_repeated_paragraphs_of_another_section_are_dropped():
    class Embedder:
        async def embed(self, texts, task):
            return [[1.0, 0.0] if "same" in t else [0.0, 1.0] for t in texts]
    first = DraftSection(key="s1", heading="A", parts=[DraftPart(text="the same point.", kind="idea")])
    second = DraftSection(key="s2", heading="B", parts=[
        DraftPart(text="H", kind="heading"), DraftPart(text="the same point again.", kind="idea", paragraph=0),
        DraftPart(text="Something new.", kind="idea", paragraph=1)])
    third = DraftSection(key="s3", heading="C", parts=[DraftPart(text="same, but alone.", kind="idea")])
    assert await lf.drop_repeated_paragraphs([first, second, third], Embedder(), 0.9) == 1
    assert [p.text for p in second.parts] == ["H", "Something new."]       # its heading still has a paragraph
    assert second.parts[1].paragraph == 0                                  # renumbered
    assert [p.text for p in third.parts] == ["same, but alone."]           # a section's only paragraph is kept


def test_as_text_and_covered_lines():
    parts = [DraftPart(text="Lean mass", kind="heading"),
             DraftPart(text="Lean mass rose.", citation=None, kind="idea"),
             DraftPart(text="Second paragraph.", kind="idea", paragraph=1)]
    assert lf.as_text(parts, {}) == "### Lean mass\n\nLean mass rose.\n\nSecond paragraph."
    lines = lf.covered_lines([DraftSection(key="s1", heading="Intro", parts=parts)])
    assert lines == ["[Intro]", "  ### Lean mass", "  - Lean mass rose.", "  - Second paragraph."]


def test_section_words_share_the_total():
    assert lf.section_words(9, 8000) == 890
    assert lf.section_words(30, 8000) == lf.FULL_MIN_SECTION_WORDS and lf.section_words(2, 8000) == 1500


# ---------- template ----------

def test_a_full_template_adds_discussion_and_ideas_before_the_conclusion():
    outline = template_outline(DraftBrief(length="full"), "creatine")
    headings = [s.heading for s in outline.sections]
    assert headings[-3:] == ["Discussion", "Open problems and new ideas", "Conclusion"]
    assert len(headings) == 9                                    # intro, 3 themes, agree, gaps + 2 + conclusion


# ---------- a whole write ----------

OUTLINE = DraftOutline(title="Creatine and ageing", sections=[
    OutlineSection(key="s1", heading="Main findings", goal="results", points=["lean mass", "strength"]),
    OutlineSection(key="s2", heading="Women", goal="women", points=["women"])])

TEXTS = {
    "Main findings": "### Lean mass\n\nCreatine increased lean mass by 1.4 kg in older men [E1]. "
                     "Lean mass rose by 9.9 kg in older men taking creatine [E1]. "
                     "This hints at a dose effect worth testing.\n\n"
                     "### Strength\n\nStrength gains in the creatine group were larger than placebo [E2].",
    "Women": "### Women\n\nOlder women who took creatine gained more leg press strength [E1]. "
             "Future trials should recruit more women.",
}


def full_settings(p):
    p.settings.draft_full_words = 1000
    p.settings.draft_full_repeat_similarity = 1.0
    return p


async def test_a_full_draft_is_written_with_subsections_ideas_and_one_rewrite(monkeypatch):
    # one writer at a time, so the second section is told what the first said (two at a time: the same wave)
    monkeypatch.setattr(dp, "WRITERS", 1)
    row(status="writing", outline=OUTLINE, length="full")
    gateway = FullGateway(TEXTS, {"Fixes": [Fixes()]})                         # the fix is missing: removed
    said = Said()
    await full_settings(pipeline(gateway)).write(1, said)
    draft = ROWS[1]
    assert draft.status == "done" and draft.lead == []                          # no polish call
    assert [c[0] for c in gateway.calls] == ["Fixes"] and len(gateway.plain) == 2
    system = gateway.plain[0][1][0]["content"]
    assert f"about {int(round(500 * lf.ASK_MORE, -1))} words" in system and "YOUR OWN reasoning" in system
    first, second = (DraftSection.model_validate(s) for s in draft.sections)
    assert [(p.kind, p.text, p.paragraph) for p in first.parts] == [
        ("heading", "Lean mass", 0),
        ("claim", "Creatine increased lean mass by 1.4 kg in older men.", 0),
        ("idea", "This hints at a dose effect worth testing.", 0),
        ("heading", "Strength", 1),
        ("claim", "Strength gains in the creatine group were larger than placebo.", 1)]
    assert first.removed == 1                                                    # 9.9 kg: not in the passage
    assert [p.kind for p in second.parts] == ["heading", "claim", "idea"]
    stats = draft.stats
    assert stats["ideas"] == 2 and stats["sentences"] == 3 and stats["words"] > 30
    assert any("ideas" in m for m in said[-1:])
    second_prompt = gateway.plain[1][1][1]["content"]
    assert "Already said in earlier sections" in second_prompt and "### Lean mass" in second_prompt


async def test_revising_a_full_section_uses_the_full_writer():
    row(status="writing", outline=OUTLINE, length="full")
    gateway = FullGateway(TEXTS, {"Fixes": [Fixes(), Fixes()]})
    pipe = full_settings(pipeline(gateway))

    async def chunks(ids):
        return [h for h in (hit(3, 20, WOMEN),) if h.chunk_id in ids]
    pipe._chunks = chunks
    await pipe.write(1, Said())
    ROWS[1].status = "revising"
    gateway.texts["Women"] = ("### Women\n\nOlder women who took creatine gained more leg press strength [E1].\n\n"
                              "### Next steps\n\nA trial in women over 80 would close the gap.")
    await pipe.revise(1, "s2", "expand", None, Said())
    revised = DraftSection.model_validate(ROWS[1].sections[1])
    assert [p.kind for p in revised.parts] == ["heading", "claim", "heading", "idea"]
    prompt = gateway.plain[-1][1]
    assert "You are REVISING" in prompt[0]["content"] and "### Women" in prompt[1]["content"]
    assert ROWS[1].status == "done"


# ---------- export ----------

def test_markdown_export_has_subheadings_paragraphs_and_the_ideas_note():
    info = DraftInfo(id=1, topic_id=3, status="done", brief=DraftBrief(length="full"), title="T",
                     sections=[DraftSection(key="s1", heading="Intro", parts=[
                         DraftPart(text="Sub", kind="heading"), DraftPart(text="One.", kind="idea"),
                         DraftPart(text="Two.", kind="idea", paragraph=1)])],
                     created_at="2026-12-04T00:00:00Z", updated_at="2026-12-04T00:00:00Z")
    md = to_markdown(info)
    assert "## Intro\n\n### Sub\n\nOne.\n\nTwo.\n" in md and "writer's own ideas" in md
