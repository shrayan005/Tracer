"""Reference lists for drafts in APA, MLA 9 and Harvard, built by code from metadata (missing fields too)."""

from app.domain.schemas import PaperRecord
from app.services.citations import apa
from app.services.reference_styles import format_reference

FULL = PaperRecord(source="openalex", title="Creatine supplementation in older adults.", year=2003,
                   authors=["Adam Brose", "Gianni Parise", "Mark A. Tarnopolsky"], venue="The Journals of Gerontology",
                   doi="10.1093/gerona/58.1.b11")
TWO = PaperRecord(source="europepmc", title="Does HMB help?", year=2014, authors=["Gualano B", "Jane Roschel"])
BARE = PaperRecord(source="arxiv", title="An untitled preprint", arxiv_id="2101.00001")


def test_apa_is_the_report_reference():
    assert format_reference(FULL, "apa") == apa(FULL)


def test_mla_9():
    assert format_reference(FULL, "mla") == ('Brose, Adam, et al. "Creatine supplementation in older adults." '
                                             '*The Journals of Gerontology*, 2003, https://doi.org/10.1093/gerona/58.1.b11.')
    # two authors: the second as "Given Family"; initials get dots; a '?' title takes no extra full stop
    assert format_reference(TWO, "mla") == 'Gualano, B., and Jane Roschel. "Does HMB help?" 2014.'
    # nothing but a title and a link
    assert format_reference(BARE, "mla") == '"An untitled preprint." https://arxiv.org/abs/2101.00001.'


def test_harvard():
    assert format_reference(FULL, "harvard") == (
        "Brose, A., Parise, G. and Tarnopolsky, M.A. (2003) 'Creatine supplementation in older adults', "
        "*The Journals of Gerontology*. Available at: https://doi.org/10.1093/gerona/58.1.b11.")
    assert format_reference(TWO, "harvard") == "Gualano, B. and Roschel, J. (2014) 'Does HMB help?'."
    assert format_reference(BARE, "harvard") == ("An untitled preprint (no date). "
                                                 "Available at: https://arxiv.org/abs/2101.00001.")
    many = FULL.model_copy(update={"authors": ["A One", "B Two", "C Three", "D Four"], "venue": None, "doi": None})
    assert format_reference(many, "harvard") == "One, A. et al. (2003) 'Creatine supplementation in older adults'."
