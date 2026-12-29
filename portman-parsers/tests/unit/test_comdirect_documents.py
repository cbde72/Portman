from datetime import date

import pytest

from portman_parsers.api import PdfDocument, PdfPage, to_json_compatible
from portman_parsers.registry import default_registry
from portman_parsers.validation import validate_parsed_document


def document(text, filename="unpassender_name_1999.pdf"):
    return PdfDocument("synthetic-info", "a" * 64, (PdfPage(1, text),), filename)


def parse(text):
    registry = default_registry()
    source = document(text)
    detection = registry.select(source)
    assert detection is not None
    result = registry.parse(source, detection)
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value in {"ERROR", "CRITICAL"}]
    assert to_json_compatible(result)
    assert not result.accounts and not result.depots and not result.annual_tax_statements
    assert all(not event.cash_movements and not event.security_movements and not event.tax_events for event in result.events)
    return result


def test_meeting_invitation_has_meeting_date_and_no_cash_effect():
    result = parse("comdirect\nHauptversammlung der Muster AG\nDatum: 28.08.2020 Ort: virtuell\nTeilnahme und Stimmrecht")
    assert result.handler_id == "hauptversammlung"
    assert result.attributes == {"meeting_date": "2020-08-28"}
    assert "document_date" not in result.attributes
    event, = result.events
    assert event.kind == "MEETING_INFORMATION" and event.event_date == date(2020, 8, 28)
    assert {item.field for item in result.evidence} == {"document_type", "event_date"}


def test_ordinary_meeting_does_not_use_record_date_or_registration_deadline():
    result = parse("comdirect\nOrdentliche Hauptversammlung der Muster AG\n"
                   "Datum: 22.05.2026, 10:00 MESZ Record Date: 30.04.2025\nEINGANG BIS 13.05.2025")
    assert result.attributes["meeting_date"] == "2026-05-22"
    assert result.events[0].event_date == date(2026,5,22)


def test_certificate_preserves_issue_date_and_prior_tax_year_without_inventing_totals():
    result = parse("comdirect\nDatum: 15.03.2022 Steuerbescheinigung\nBescheinigung für alle Privatkonten und / oder -depots\n"
                   "werden für das Kalenderjahr 2021 folgende Angaben bescheinigt:\nKapitalertragsteuer 12,34 EUR")
    assert result.handler_id == "jahressteuerbescheinigung"
    assert result.attributes == {"document_date": "2022-03-15", "tax_year": "2021"}
    assert result.events == ()
    assert {issue.code for issue in result.issues} == {"COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED"}
    # P6 (0.66.0): ausführbar; ohne lesbare Werte (hier nur Fließtext ohne Formularzeile) bleibt die Warnung, kein Wert erfunden.
    assert default_registry().handler_status(result.plugin_id, result.handler_id) == "IMPLEMENTED"
    assert {item.field for item in result.evidence} == {"document_type", "document_date", "tax_year"}


def test_ambiguous_dates_and_tax_years_remain_unknown():
    result = parse("comdirect\nJahressteuerbescheinigung (Kopie)\nDatum: 15.03.2022\nDatum: 16.03.2022\n"
                   "für das Kalenderjahr 2021\nfür das Kalenderjahr 2020")
    assert result.attributes == {}
    assert {issue.code for issue in result.issues} == {
        "COMDIRECT_DOCUMENT_DATE_AMBIGUOUS", "COMDIRECT_TAX_YEAR_AMBIGUOUS", "COMDIRECT_ANNUAL_TAX_VALUES_NOT_PARSED"}


@pytest.mark.parametrize("text", [
    "Andere Bank\nHauptversammlung der Muster AG\nDatum: 28.08.2020",
    "comdirect\nAllgemeiner Hinweis: Bewahren Sie Ihre Steuerbescheinigung auf.",
    "comdirect\nAllgemeiner Hinweis zur Hauptversammlung und zum Steuerjahr.",
])
def test_information_words_in_unrelated_letters_do_not_trigger_detection(text):
    assert default_registry().select(document(text)) is None


def test_invalid_date_is_not_replaced_by_filename_year():
    result = parse("comdirect\nHauptversammlung der Muster AG\nDatum: 31.02.2020")
    assert not result.events and not result.attributes


@pytest.mark.parametrize("stamp", ["20.11.2019 - 06:32 Uhr", "16.07.2026 - 11:20 Uhr"])
def test_cost_information_issue_date_has_its_own_original_evidence(stamp):
    from portman_parsers.plugins.comdirect import ComdirectPlugin
    text = "comdirect\nKosteninformation zum Wertpapiergeschäft\n" + stamp + "\nProduktkosten 1,00 EUR"
    source = document(text)
    plugin = ComdirectPlugin()
    result = plugin.parse(source,plugin.detect(source)[0])
    expected = date.fromisoformat("2019-11-20" if stamp.startswith("20.") else "2026-07-16")
    assert result.attributes["document_date"] == expected.isoformat()
    proof, = [item for item in result.evidence if item.field == "document_date"]
    assert proof.excerpt == stamp and proof.page_number == 1
    assert not result.events[0].cash_movements


@pytest.mark.parametrize("stamp,footer", [
    ("20.11.2019 - 06:32 Uhr","21.11.2019 – Seite 2"),
    ("31.02.2019 - 06:32 Uhr",""),
    ("20.11.2019 - 26:32 Uhr",""),
    ("Geplanter Kauf am 20.11.2019",""),
])
def test_cost_information_does_not_guess_from_conflicting_or_unlabelled_dates(stamp,footer):
    from portman_parsers.plugins.comdirect import ComdirectPlugin
    source = document("comdirect\nKosteninformation zum Wertpapiergeschäft\n" + stamp + "\nProduktkosten 1,00 EUR\n" + footer)
    plugin = ComdirectPlugin()
    result = plugin.parse(source,plugin.detect(source)[0])
    assert "document_date" not in result.attributes
    if footer:
        assert {issue.code for issue in result.issues} == {"COMDIRECT_COST_DATE_AMBIGUOUS"}


@pytest.mark.parametrize("footer,expected",[("23.02.2018 – Seite 2","2018-02-23"),("24.02.2018 – Seite 2",None),("",None)])
def test_older_cost_date_without_clock_needs_matching_dated_footer(footer,expected):
    from portman_parsers.plugins.comdirect import ComdirectPlugin
    source = PdfDocument("synthetic-cost","a"*64,(PdfPage(1,"comdirect\n23.02.2018\nKosteninformation zum Wertpapiergeschäft\nProduktkosten 1,00 EUR"),
                                                   PdfPage(2,footer)))
    plugin = ComdirectPlugin()
    result = plugin.parse(source,plugin.detect(source)[0])
    assert result.attributes.get("document_date") == expected
    assert not result.events[0].cash_movements


def test_pp_booking_notice_preserves_document_date_without_inventing_trade_date():
    registry = default_registry()
    source = document("comdirect\nBuchungsanzeige\nVerkauf\nDatum: 10.07.2020\nGeschtag: 09.07.2020\nValuta: 13.07.2020")
    detection = registry.select(source)
    assert detection.plugin_id == "portfolio-performance.comdirect"
    result = registry.parse(source,detection)
    proof, = [e for e in result.evidence if e.field == "document_date"]
    assert proof.excerpt == "Datum: 10.07.2020"
    assert result.events[0].event_date is None


@pytest.mark.parametrize("stamp",["Datum: 31.02.2020","Datum: 10.07.2020\nDatum: 11.07.2020"])
def test_trade_document_date_must_be_calendar_valid_and_unambiguous(stamp):
    from portman_parsers.plugins.comdirect import ComdirectPlugin
    source = document("comdirect\nWertpapierverkauf\n"+stamp)
    plugin = ComdirectPlugin()
    result = plugin.parse(source,plugin.detect(source)[0])
    assert not [e for e in result.evidence if e.field == "document_date"]
