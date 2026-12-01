"""Finding a citation's quote on a PDF's pages (pdf.locate_quote): the boxes the viewer highlights.
Small PDFs are built here with PyMuPDF, each showing one way a quote's words can be laid out."""

import pymupdf
import pytest

from app.domain.errors import ExtractionError
from app.integrations.extraction.pdf import locate_quote, locate_quote_isolated, text_key

W, H = 400, 600
LINE = 14


def pdf(*pages: list[tuple[float, float, str]], rotate: int = 0) -> bytes:
    """One page per argument: (x, y, text) lines. The "cjk" font has real ligature glyphs (U+FB01 'ﬁ'), so the text
    layer keeps them as one character, as many journals' PDFs do."""
    doc = pymupdf.open()
    font = pymupdf.Font("cjk")
    for lines in pages:
        page = doc.new_page(width=W, height=H)
        writer = pymupdf.TextWriter(page.rect)
        for x, y, text in lines:
            writer.append((x, y), text, font=font, fontsize=10)
        writer.write_text(page)
        if rotate:
            page.set_rotation(rotate)
    return doc.tobytes()


def column(x: float, y: float, *lines: str) -> list[tuple[float, float, str]]:
    return [(x, y + i * LINE, text) for i, text in enumerate(lines)]


FILLER = column(40, 60, "Background text that is not the quote at all and", "keeps going for a while here.")


def rect_lines(match: dict) -> int:
    return len(match["rects"])


def test_text_key_folds_ligatures_quotes_dashes_and_spaces():
    assert text_key("The signiﬁcant “eﬀect” – p < 0.05") == "thesignificanteffectp005"


def test_a_quote_on_one_line_is_exact_with_one_rect():
    data = pdf(FILLER + column(40, 120, "Caffeine improved time trial performance by 3%."))
    found = locate_quote(data, "improved time trial performance by 3%")
    assert found["page_count"] == 1 and found["method"] == "exact"
    [match] = found["matches"]
    assert match["page"] == 1 and match["score"] == 1.0 and rect_lines(match) == 1
    x0, y0, x1, y1 = match["rects"][0]
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert 0.18 < y0 < 0.21                       # the line at y=120 of 600 (top-left origin)


def test_a_quote_broken_over_lines_gives_one_rect_per_line():
    data = pdf(FILLER + column(40, 120, "Participants who ingested caffeine", "completed the test faster than",
                               "those given the placebo drink."))
    found = locate_quote(data, "ingested caffeine completed the test faster than those given the placebo")
    assert found["method"] == "exact"
    [match] = found["matches"]
    assert rect_lines(match) == 3
    assert [round(r[1], 2) for r in match["rects"]] == sorted(round(r[1], 2) for r in match["rects"])


def test_a_word_hyphenated_at_the_line_end_is_found_whole():
    data = pdf(FILLER + column(40, 120, "Thirty cyclists were rando-", "mized to caffeine or placebo groups."))
    found = locate_quote(data, "cyclists were randomized to caffeine or placebo")
    assert found["method"] == "exact"
    assert rect_lines(found["matches"][0]) == 2
    # a quote of 3 words skips page.search_for: the word level joins "rando-" + "mized" itself
    short = locate_quote(data, "were randomized to")
    assert short["method"] == "exact" and rect_lines(short["matches"][0]) == 2
    # a real compound split at the line end ("dose-\nresponse") is the same word to the quote
    compound = pdf(FILLER + column(40, 120, "We saw a clear dose-", "response relation."))
    assert locate_quote(compound, "clear dose-response relation")["method"] == "exact"


def test_a_ligature_in_the_pdf_matches_plain_letters_in_the_quote():
    data = pdf(FILLER + column(40, 120, "There was a signiﬁcant eﬀect on ﬁnishing time."))
    found = locate_quote(data, "There was a significant effect on finishing time")
    assert found["method"] == "exact" and rect_lines(found["matches"][0]) == 1
    # curly quotes and Markdown marks left in a chunk's text don't matter either
    assert locate_quote(data, "a **significant** “effect” on finishing")["method"] == "exact"


def test_a_quote_running_from_the_left_column_into_the_right_column():
    left = column(30, 80, "Methods were standard.", "The trial enrolled forty", "trained male cyclists who")
    right = column(220, 80, "completed three time trials", "in random order.", "Other right column text.")
    found = locate_quote(pdf(left + right), "enrolled forty trained male cyclists who completed three time trials")
    assert found["method"] == "exact"
    [match] = found["matches"]
    assert rect_lines(match) == 3
    xs = sorted(r[0] for r in match["rects"])
    assert xs[0] < 0.2 and xs[-1] > 0.5           # boxes in both columns


def test_a_quote_over_a_page_break_gives_one_entry_per_page():
    data = pdf(FILLER + column(40, 560, "The largest gains were seen in the"),
               column(40, 60, "older participants after twelve weeks.", "Then something else."))
    found = locate_quote(data, "largest gains were seen in the older participants after twelve weeks")
    assert found["method"] == "exact" and found["page_count"] == 2
    assert [m["page"] for m in found["matches"]] == [1, 2]
    assert found["matches"][0]["rects"][0][1] > 0.9 and found["matches"][1]["rects"][0][1] < 0.12


def test_a_quote_over_a_page_break_skips_footers_headers_and_a_sideways_margin_note():
    """Journal PDFs put a footer, the next page's running head and often a sideways "Downloaded from ..." between
    the two halves of a quote: still exact, and the furniture is not highlighted."""
    doc = pymupdf.open()
    font = pymupdf.Font("cjk")
    for lines in (FILLER + column(40, 520, "The largest gains were seen in the"),
                  column(40, 70, "older participants after twelve weeks.", "Then something else.")):
        page = doc.new_page(width=W, height=H)
        writer = pymupdf.TextWriter(page.rect)
        for x, y, text in lines:
            writer.append((x, y), text, font=font, fontsize=10)
        writer.append((40, 585), "2 | Journal of Things, 2020, Vol. 4", font=font, fontsize=8)    # footer
        writer.append((300, 20), "Smith et al. | 3", font=font, fontsize=8)                     # running head
        writer.write_text(page)
        page.insert_text((385, 100), "Downloaded from https://example.org by a library on 1 May 2020",
                         fontsize=7, rotate=90)                                                # sideways note
    data = doc.tobytes()
    found = locate_quote(data, "largest gains were seen in the older participants after twelve weeks")
    assert found["method"] == "exact"
    assert [m["page"] for m in found["matches"]] == [1, 2]
    for match in found["matches"]:
        assert all(r[0] < 0.9 and 0.06 < r[1] < 0.94 for r in match["rects"])     # nothing in the margins


def test_line_numbers_in_the_margin_do_not_break_a_quote():
    lines = [(40, 200, "Maximal oxygen uptake seems to be limited by"), (12, 200, "24"),
             (40, 214, "the capacity to transport oxygen to the muscles."), (12, 214, "25")]
    found = locate_quote(pdf(FILLER + lines), "limited by the capacity to transport oxygen to the muscles")
    assert found["method"] == "exact"
    assert all(r[0] > 0.05 for r in found["matches"][0]["rects"])                    # the "25" is not marked


def test_an_ellipsis_quote_is_placed_piece_by_piece():
    data = pdf(FILLER + column(40, 120, "Caffeine reduced perceived exertion during", "the second half of the trial, although",
                               "heart rate did not differ between groups."))
    found = locate_quote(data, "Caffeine reduced perceived exertion ... heart rate did not differ")
    assert found["method"] == "exact"
    [match] = found["matches"]
    assert rect_lines(match) == 2                 # the skipped middle line is not highlighted
    # pieces must keep their order: reversed pieces can't be placed
    assert locate_quote(data, "heart rate did not differ ... Caffeine reduced perceived exertion")["method"] == "none"


def test_one_garbled_word_is_found_fuzzy():
    data = pdf(FILLER + column(40, 120, "Mean power output rose by 4.2 percent after", "caffeine compared with the placebo trial."))
    found = locate_quote(data, "Mean power output rose by 4.2 percent after cafeine compared with the placebo trial")
    assert found["method"] == "fuzzy"
    assert 0.85 <= found["matches"][0]["score"] < 1.0


def test_a_quote_that_is_not_there_falls_back_to_the_passage_or_none():
    data = pdf(FILLER + column(40, 120, "Sleep duration was recorded with wrist", "actigraphy for seven nights."))
    assert locate_quote(data, "caffeine abolished the effect entirely") == {"page_count": 1, "method": "none",
                                                                           "matches": []}
    passage = "## Methods\nSleep duration was recorded with wrist actigraphy for seven nights."
    found = locate_quote(data, "caffeine abolished the effect entirely", passage)
    assert found["method"] == "passage" and rect_lines(found["matches"][0]) == 2


def test_a_short_quote_never_matches_inside_another_word():
    data = pdf(FILLER + column(40, 120, "Participants took 15 mg per kg daily."))
    assert locate_quote(data, "5 mg")["method"] == "none"
    assert locate_quote(data, "15 mg")["method"] == "exact"


def test_rects_follow_a_rotated_page():
    data = pdf(column(40, 60, "Rotated pages show their text sideways."), rotate=90)
    found = locate_quote(data, "Rotated pages show their text sideways")
    assert found["method"] == "exact"
    x0, y0, x1, y1 = found["matches"][0]["rects"][0]
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert (y1 - y0) > (x1 - x0)                  # a horizontal line, turned 90 degrees: tall and thin


def test_not_a_pdf_raises_a_clear_error():
    with pytest.raises(ExtractionError):
        locate_quote(b"%PDF-1.7 this is not really a pdf", "anything at all here")


async def test_the_isolated_version_runs_in_a_child_process():
    data = pdf(FILLER + column(40, 120, "Caffeine improved time trial performance by 3%."))
    found = await locate_quote_isolated(data, "improved time trial performance", timeout_s=30)
    assert found["method"] == "exact" and found["matches"][0]["page"] == 1
