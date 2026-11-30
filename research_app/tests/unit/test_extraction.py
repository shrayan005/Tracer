"""Text extraction: heading rules, JATS XML and PDF (PDFs are generated inside the tests)."""

import pymupdf
import pytest

from app.domain.errors import ExtractionError
from app.integrations.extraction.jats import extract_jats
from app.integrations.extraction.pdf import extract_pdf
from app.integrations.extraction.sections import classify, clean_heading, clean_text, split_markdown


# ---------- headings ----------

@pytest.mark.parametrize("raw, clean", [
    ("## **2.1. Participants** ", "Participants"),
    ("2.5.Determination of Anthropometry", "Determination of Anthropometry"),
    ("II. RESULTS", "RESULTS"),
    ("iv) Discussion", "Discussion"),
    ("INTRODUCTION", "INTRODUCTION"),                      # the "I" is NOT a Roman numeral here
    ("<mark>METHODS</mark>", "METHODS"),
])
def test_clean_heading(raw, clean):
    assert clean_heading(raw) == clean


@pytest.mark.parametrize("title, kind", [
    ("Materials and Methods", "methods"), ("Participants", "methods"), ("Statistical analyses", "methods"),
    ("RESULTS", "results"), ("Results and Discussion", "results"), ("Discussion", "discussion"),
    ("Discussion and Conclusions", "discussion"), ("Summary", "abstract"), ("Summary and conclusions", "conclusion"),
    ("Conclusions", "conclusion"), ("Strengths and limitations", "limitations"), ("Background", "introduction"),
    ("Conflicts of Interest", "backmatter"), ("References", "references"), ("EMG analysis", None),
])
def test_classify(title, kind):
    assert classify(title) == kind


def test_split_markdown_keeps_subsections_inside_their_parent():
    md = ("# A Study of Triceps\nSmith J, Lee K\n\n## INTRODUCTION\nWhy.\n\n## 2. Methods\nWe measured.\n"
          "## EMG analysis\nSignals were filtered.\n\n## RESULTS\nForce rose <mark>23%</mark>.\n## References\n1. X")
    sections = split_markdown(md)
    assert [(s.kind, s.title) for s in sections] == [
        ("front", "A Study of Triceps"), ("introduction", "INTRODUCTION"), ("methods", "Methods"),
        ("results", "RESULTS"), ("references", "References")]
    assert "### EMG analysis\nSignals were filtered." in sections[2].text
    assert sections[3].text == "Force rose 23%."                     # HTML tags removed


def test_cs_result_headings_are_used_only_when_a_paper_has_no_results_section():
    cs = ("# Paper\nSmith J\n## Introduction\nWhy.\n## Method\nOur model.\n## Experimental Setup\nGPUs.\n"
          "## Experiments\nAccuracy 91.3%.\n## Evaluation & Discussion\nBetter.\n## Conclusion\nDone.")
    assert [s.kind for s in split_markdown(cs)] == ["front", "introduction", "methods", "methods", "results",
                                                    "results", "conclusion"]     # "Experimental Setup": methods
    medical = ("# Paper\nLee K\n## Methods\nTrial.\n## Outcome evaluation\nHOMA-IR.\n## Results\nIt fell.\n"
               "## Discussion\nGood.")
    sections = split_markdown(medical)                   # has a Results section: "evaluation" stays inside methods
    assert [s.kind for s in sections] == ["front", "methods", "results", "discussion"]
    assert "### Outcome evaluation" in sections[1].text


def test_a_numbered_main_heading_set_as_plain_text_is_a_heading():
    md = ("# Paper\nSmith J\n## Introduction\nWhy.\n1. Participants were adults.\n3. Methods\nWe did it.\n"
          "**4. Results and Discussion**\nIt worked.\n5. Conclusions\nDone.")
    sections = split_markdown(md)
    assert [(s.kind, s.title) for s in sections] == [
        ("front", "Paper"), ("introduction", "Introduction"), ("methods", "Methods"),
        ("results", "Results and Discussion"), ("conclusion", "Conclusions")]
    assert "1. Participants were adults." in sections[1].text          # a list item is not a heading


def test_a_bold_line_starting_in_lower_case_is_not_a_new_section():
    md = "# Paper\nSmith J\n## Results\nAccuracy 91%.\n## **the proposed method for a normal MRI.**\nFig 3.\n"
    sections = split_markdown(md)
    assert [s.kind for s in sections] == ["front", "results"]
    assert "the proposed method for a normal MRI" in sections[1].text


def test_clean_text():
    assert clean_text("a<sup>1</sup>  \n\n\n\nb") == "a1\n\nb"


# ---------- JATS XML ----------

JATS = b"""<?xml version="1.0"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS (Z39.96) Journal Archiving and Interchange DTD v1.2//EN" "JATS.dtd">
<article><front><article-meta><abstract><p>Short abstract.</p></abstract></article-meta></front>
<body>
  <sec sec-type="intro"><title>Introduction</title><p>Why we did it.</p></sec>
  <sec sec-type="materials|methods"><title>Materials and methods</title>
    <sec><title>Subjects</title><p>Seven men and 10 women.</p></sec></sec>
  <sec><title>Results</title><p>Force was higher at 60 degrees.</p>
    <table-wrap><label>Table 1</label><caption><p>Force by angle.</p></caption>
      <table><tr><th>Angle</th><th>Force</th></tr><tr><td>60</td><td>12.5</td></tr></table></table-wrap>
    <fig><label>Fig 1</label><caption><p>EMG traces.</p></caption></fig></sec>
</body><back><ref-list><ref>Ignored reference</ref></ref-list></back></article>"""


def test_jats_sections_tables_and_captions():
    sections = extract_jats(JATS).sections
    kinds = [(s.kind, s.title) for s in sections]
    assert kinds == [("abstract", "Abstract"), ("introduction", "Introduction"), ("methods", "Materials and methods"),
                     ("results", "Results"), ("table", "Table 1 Force by angle."), ("caption", "Fig 1")]
    assert "### Subjects\n\nSeven men and 10 women." in sections[2].text
    assert sections[4].text == "| Angle | Force |\n|---|---|\n| 60 | 12.5 |"
    assert "Ignored reference" not in " ".join(s.text for s in sections)


def test_jats_refuses_entity_expansion_attack():
    bomb = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "xxxxxxxxxx"><!ENTITY y "&x;&x;&x;&x;&x;">]><a>&y;</a>'
    with pytest.raises(ExtractionError, match="invalid XML"):
        extract_jats(bomb)


def test_jats_without_body_is_an_error():
    with pytest.raises(ExtractionError, match="no article body"):
        extract_jats(b"<article><front><abstract><p>Only this.</p></abstract></front></article>")


# ---------- PDF ----------

def make_pdf(pages: list[list[tuple[str, int]]]) -> bytes:
    """A real PDF built in memory: each page is a list of (text, font size); big text = heading."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        y = 72
        for text, size in lines:
            page.insert_textbox(pymupdf.Rect(72, y, 540, y + 400), text, fontsize=size,
                                fontname="hebo" if size >= 14 else "helv")
            y += size * (2 + text.count("\n")) + (len(text) // 80) * size * 1.3 + 10
    return doc.tobytes()


BODY = ("The triceps brachii was measured with surface electromyography in twenty participants "
        "while they performed elbow extension at three angles. ") * 4


def test_pdf_sections_from_a_text_pdf():
    data = make_pdf([[("Triceps Function", 20), ("Introduction", 16), (BODY, 10)],
                     [("Methods", 16), (BODY, 10), ("Results", 16), (BODY, 10)]])
    result = extract_pdf(data)
    assert result.page_count == 2
    kinds = [s.kind for s in result.sections]
    assert "introduction" in kinds and "methods" in kinds and "results" in kinds


def test_pdf_with_no_text_is_treated_as_scanned():
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(50, 50, 500, 700), fill=(0.9, 0.9, 0.9))   # a "picture" of a page
    with pytest.raises(ExtractionError, match="scanned PDF"):
        extract_pdf(doc.tobytes())


def test_pdf_limits():
    with pytest.raises(ExtractionError, match="cannot open PDF"):
        extract_pdf(b"%PDF-1.7 this is not really a pdf")
    with pytest.raises(ExtractionError, match="unsupported page count: 2"):
        extract_pdf(make_pdf([[("Intro", 16), (BODY, 10)], [(BODY, 10)]]), max_pages=1)



def test_decimal_points_in_italic_or_bold_and_emphasis_marks_are_repaired():
    """Measured 24 Nov 2026: a LaTeX paper's '91.3%' came out as '91 _._ 3%' and every answer citing it failed."""
    from app.integrations.extraction.sections import clean_text
    raw = ("with 91 _._ 3% accuracy, 82 __.__ 4% and 7 **,** 5 · |HIVE|**1298**|**58.05**| "
           "as _et al._ said; max_len and snake_case_name; groups 1, 3 and 2 . 5 stay")
    assert clean_text(raw) == ("with 91.3% accuracy, 82.4% and 7,5 · |HIVE|1298|58.05| as et al. said; "
                               "max_len and snake_case_name; groups 1, 3 and 2 . 5 stay")


def test_the_checks_accept_passages_stored_before_the_repair():
    from app.services.grounding import numbers_missing, quote_found
    stored = "FusionNeXt-XtremeNet achieved the highest performance across all metrics, with 91 _._ 3% accuracy"
    assert numbers_missing(["It reached 91.3% accuracy."], stored) == []
    assert quote_found("FusionNeXt-XtremeNet achieved the highest performance across all metrics, with 91.3% "
                       "accuracy", stored)


def test_figure_text_html_breaks_math_italics_and_split_hyphens_are_cleaned():
    """Measured 24 Nov 2026 on every stored section: 52 figure-text blocks, 1147 <br>, '10_−_4', 'meta- analysis'."""
    from app.integrations.extraction.sections import clean_text
    raw = ("Before <!-- Start of picture text -->\nSum of difference ¼ SjAi� Bij<br><!-- End of picture text --> after. "
           "|Aguiar et al.<br>2013 [18]| λ = 1 × 10_−_4 and P _<_ 0.05; counter- measure, meta- analysis, "
           "upper- and lower-body")
    assert clean_text(raw) == ("Before  after. |Aguiar et al. 2013 [18]| λ = 1 × 10^-4 and P < 0.05; counter-measure, "
                               "meta-analysis, upper- and lower-body")


def test_a_damaged_symbol_font_is_repaired_only_where_the_damage_shows():
    from app.integrations.extraction.sections import repair_symbol_font
    damaged = ("Mean6SD: Age 4167y, Height 1.8060.04 m, Weight 78.964.1 kg, 38.2761.80 and 479.5644.6; "
               "lasting ,45 min (,3 mM), items 1, 3")
    assert repair_symbol_font(damaged) == ("Mean ± SD: Age 4167y, Height 1.80 ± 0.04 m, Weight 78.9 ± 4.1 kg, "
                                           "38.27 ± 1.80 and 479.5 ± 44.6; lasting <45 min (<3 mM), items 1, 3")
    normal = "version 1.10.2 and 3.4.5 of the tool; groups 1, 3 and (,"
    assert repair_symbol_font(normal) == normal               # no damage signs: nothing is touched


def test_a_lost_plus_minus_prefers_mean_and_sd_with_the_same_decimals():
    from app.integrations.extraction.sections import _split_plus_minus
    assert _split_plus_minus("12", "6665.10") == "12.66 ± 5.10"   # not 12.6 ± 65.10 or 12.666 ± 5.10 (no match)
    assert _split_plus_minus("25", "265.12") == "25.2 ± 5.12"     # no same-decimals split: the first one


def test_manuscript_line_numbers_are_removed_and_their_headings_found():
    body = "\n\n".join(f"- {n} line {n} of the methods text" for n in range(50, 75))
    md = ("# Paper\nSmith J\n\n- 29 **Introduction**\n\n- 30 Fasting is popular in adults with\n\n"
          "- 31 obesity.\n\n# 49 **Methods**\n\n" + body + "\n\n- 104 **Results**\n\n- 105 Resting metabolic\n\n"
          "- 106 rate did not change over time.")
    sections = split_markdown(md)
    assert [s.kind for s in sections] == ["front", "introduction", "methods", "results"]
    assert sections[1].text == "Fasting is popular in adults with obesity."           # the broken line joined
    assert sections[3].text == "Resting metabolic rate did not change over time."
    assert "- 50" not in sections[2].text


def test_a_short_numbered_list_is_not_taken_for_line_numbers():
    md = "# Paper\nSmith J\n## Methods\n- 1 Warm-up\n- 2 Sprint\n- 3 Rest"
    assert "- 2 Sprint" in split_markdown(md)[1].text


def test_a_numbered_reference_list_is_not_taken_for_line_numbers():
    from app.integrations.extraction.sections import strip_line_numbers
    body = "\n\n".join(f"Paragraph {n} of the discussion, with 12 groups and a long sentence." for n in range(60))
    refs = "\n".join(f"- {n} Smith J, Doe K. A study of things. J Sci. 2020;{n}:1-9." for n in range(1, 41))
    md = f"# Paper\n\n## Discussion\n\n{body}\n\n## References\n\n{refs}"
    assert strip_line_numbers(md) == md


def test_page_number_footers_are_not_taken_for_line_numbers():
    from app.integrations.extraction.sections import strip_line_numbers
    pages = [f"24 participants completed the protocol on page {p}.\n\nThe results were clear.\n\n"
             f"Another paragraph of text here.\n\n{p}" for p in range(1, 31)]          # footer = the page number
    md = "# Paper\n\n" + "\n\n".join(pages)
    assert strip_line_numbers(md) == md


def test_body_numbers_that_do_not_fit_the_running_count_are_kept():
    from app.integrations.extraction.sections import strip_line_numbers
    lines = [f"- {n} line {n} of the methods text" for n in range(100, 140)]
    lines.insert(20, "24 participants completed the study.")          # a body line, not a line number
    lines.insert(30, "- 2 groups were compared.")
    out = strip_line_numbers("\n\n".join(lines))
    assert "24 participants completed the study." in out
    assert "2 groups were compared." in out and "- 2 groups" in out
    assert "line 100 of the methods text" in out and "- 100" not in out


def test_line_numbers_that_restart_on_each_page_are_still_removed():
    from app.integrations.extraction.sections import strip_line_numbers
    page = "\n\n".join(f"- {n} line {n} of this page" for n in range(1, 26))
    out = strip_line_numbers(page + "\n\n" + page)
    assert out.count("line 1 of this page") == 2 and "- 1" not in out and "- 25" not in out
