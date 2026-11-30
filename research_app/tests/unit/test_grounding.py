"""quote_found with an ellipsis: a trim may only leave out a few words of ONE passage, never a negation."""

from app.services.grounding import MAX_GAP_WORDS, quote_found


def test_an_ellipsis_never_hides_a_negation():
    source = "Participants were not randomly assigned to the two training groups."
    assert not quote_found("Participants were ... randomly assigned to the two training groups", source)
    assert not quote_found("Participants were … randomly assigned to the two training groups", source)
    assert not quote_found("Participants were [...] randomly assigned to the two training groups", source)
    assert not quote_found("the groups did ... differ in strength gains",
                           "In the end the groups did n't really differ in strength gains.")


def test_ellipsis_pieces_far_apart_do_not_pass():
    filler = " ".join(f"word{i}" for i in range(MAX_GAP_WORDS + 5))
    source = f"The participants were randomly assigned to groups. {filler} The trial lasted twelve weeks overall."
    assert not quote_found("The participants were randomly ... The trial lasted twelve weeks", source)
    near = f"The participants were randomly assigned, and the trial lasted twelve weeks overall. {filler}"
    assert quote_found("The participants were randomly ... the trial lasted twelve weeks", near)


def test_a_trimmed_quote_from_one_passage_still_passes():
    source = ("Post hoc analyses showed this was driven by a larger drop in performance by the younger adults "
              "on the visuospatial task in the TSD condition compared with the older adults.")
    assert quote_found("Post hoc analyses showed this was driven by a larger drop ... "
                       "in the TSD condition compared with the older adults", source)
    assert quote_found("a larger drop in performance [...] on the visuospatial task", source)


def test_a_repeated_first_piece_is_matched_where_the_rest_follows():
    source = ("The participants were tested in the morning. " + "Filler words go here today. " * 10 +
              "The participants were tested again after the twelve week training block.")
    assert quote_found("The participants were tested ... after the twelve week training block", source)
