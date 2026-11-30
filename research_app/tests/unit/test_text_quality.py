"""The garbled-text check: a PDF whose text layer is an old, broken OCR must be OCR'd again (26 Nov 2026)."""

from app.integrations.extraction.sections import Section
from app.integrations.extraction.text_quality import garbled_share, is_garbled

# real lines from the stored 1995 PDF (Pasman et al.): the publisher's OCR
BROKEN = ("Subjects perlornred the for-rr endurance tests ove¡'four successíve weeks, Day of the weelcancl tinre "
          "of daywere keptconstant in e.lch incliviclual. The sub.jects were instructecl to nrairrtain their "
          "normal training progranì during lhe stucly .rnd wer.e asl<ed to incorporate thã experlmenhrl test. ")
CLEAN = ("Forty-eight Sprague-Dawley male rats were obtained and kept at 22 ± 1 °C. Caffeine (6 mg/kg) was given "
         "1 h before exercise; VO2max was measured with a cycle ergometer, and FusionNeXt and MedPrompt were "
         "compared (p < 0.05, η² = 0.21). Results did not differ between the groups. ")


def test_broken_ocr_is_garbled_and_clean_science_text_is_not():
    assert garbled_share([BROKEN * 20]) >= 0.05
    assert garbled_share([CLEAN * 20]) < 0.02
    assert garbled_share([BROKEN]) == 0.0                    # too few words to judge


def test_references_and_tables_are_not_judged():
    junk = Section(kind="references", title="References", text="Aragón J. J., Tornheim K. ¡¡ ì Ë " * 400)
    assert not is_garbled([Section(kind="results", title="Results", text=CLEAN * 20), junk])
    assert is_garbled([Section(kind="results", title="Results", text=BROKEN * 20)])


# accented letters and PDF ligatures are normal text, not broken OCR (a French/German/Spanish paper was rejected)
SPANISH = ("Los participantes realizaron una sesión de entrenamiento físico; la evaluación mostró una mejoría "
           "significativa en la condición aeróbica después de doce semanas (p < 0,05) según el análisis. ")
GERMAN = ("Die Teilnehmer führten über zwölf Wochen ein Krafttraining durch; die Größe der Veränderung war "
          "bei älteren Männern größer als bei jüngeren Frauen, gemäß der Auswertung der Messungen. ")
FRENCH = ("Les résultats montrent une amélioration significative de la capacité aérobie chez les élèves; "
          "l'étude a été réalisée à Montréal pendant douze semaines, avec un groupe témoin français. ")
LIGATURES = ("The ﬁnal analysis was signiﬁcant and the ﬂow rate was ﬁxed; efﬁciency improved in the ﬁrst "
             "trial, with ﬁve ﬁelds and a ﬂexible protocol deﬁned before the study began. ")


def test_accented_languages_and_ligatures_are_not_garbled():
    for text in (SPANISH, GERMAN, FRENCH, LIGATURES):
        assert len((text * 20).split()) >= 300
        assert garbled_share([text * 20]) < 0.02, text[:30]
        assert not is_garbled([Section(kind="results", title="Results", text=text * 20)])


def test_replacement_control_and_private_use_characters_are_still_garbled():
    junk = "The sub�jects were tested over four weeks and the results were rec\x07orded each day. "
    assert garbled_share([junk * 30]) >= 0.05
    assert garbled_share([BROKEN * 20 + CLEAN * 5]) >= 0.05      # the 1995 OCR still caught among clean text
