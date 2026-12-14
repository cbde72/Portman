"""Synthetische Informationsbelege; keine echten Namen oder Kontokennungen."""

import pytest

from portman_parsers.api import PdfDocument, PdfPage, to_json_compatible
from portman_parsers.registry import default_registry
from portman_parsers.utilities import stable_id
from portman_parsers.validation import validate_parsed_document

CASES = [
    ("FNZ Bank SE", "Depotbestand 08.12.2026 10:30 Uhr\nfinvesto Depot VL\nKursdatum 05.12.2026",
     "depotbestand_information", "report_date", "2026-12-08", "PARTIAL"),
    ("ING-DiBa", "Ihr Service ING Bargeld für Ihr Girokonto\n29.04.2023",
     "bargeld_aktivierung", "document_date", "2023-04-29", "IMPLEMENTED"),
    ("ing.de", "Entgeltaufstellung\nZeitraum Von 01.01.2022 bis 31.12.2022\nDatum 31.12.2022",
     "entgeltaufstellung_information", "document_date", "2022-12-31", "PARTIAL"),
    ("ing.de", "Datum 29.03.2025\nIhre Order vom 28.03.2025 wurde im Ordersystem gelöscht.\nGültig bis 20.03.2026",
     "order_loeschung_information", "document_date", "2025-03-29", "IMPLEMENTED"),
    ("Baader Bank", "Person A     16.12.2024\nTerminsache: 27.12.2024, 10:00 Uhr\nÜbernahme-/Abfindungsangebot\nAusübungszeitraum 16.12.2024 bis 06.01.2025",
     "wertpapier_avis", "document_date", "2024-12-16", "PARTIAL"),
    ("comdirect", "Abrechnung Verwahrentgelt Xetra Gold\nFür die Verwahrung berechnen wir Entgelt.\n02.12.2026",
     "verwahrentgelt_information", "document_date", "2026-12-02", "PARTIAL"),
    ("DekaBank", "Änderung der Allgemeinen Geschäftsbedingungen zum 1. April 2015.",
     "agb_information", "effective_date", "2015-04-01", "IMPLEMENTED"),
    ("FNZ Bank", "Individuelle Kosteninformation (Ex-post) für den Berichtszeitraum 01.01.2024 bis 31.12.2024",
     "kosteninformation_aggregiert", "report_date", "2024-12-31", "PARTIAL"),
    ("European Bank for Financial Services", "Erträgnisaufstellung\nfür den Zeitraum 01.01.2021 - 31.12.2021",
     "ertraegnisaufstellung_information", "tax_year", "2021", "PARTIAL"),
    ("ING-DiBa", "Verlustverrechnung / nachträgliche Verlustverrechnung\nZusatzbeleg\nVerlustverrechnung vom: 30.12.2022 / 1",
     "verlustverrechnung_zusatzbeleg", "report_date", "2022-12-30", "PARTIAL"),
    ("ING-DiBa", "Verlustverrechnung / Steuerverprobung\nZusatzbeleg\nVerlustverrechnung vom: 30.12.2020 / 1",
     "verlustverrechnung_zusatzbeleg", "report_date", "2020-12-30", "PARTIAL"),
    ("Baader Bank", "Person A     23.07.2025\nTerminsache: 03.03.2026, 17:00 Uhr\nVerlängerung der Angebotsfrist zum Übernahmeangebot\nFrist: bis 09.03.2026",
     "wertpapier_avis", "document_date", "2025-07-23", "PARTIAL"),
    ("ing.de", "-Besondere Umstände zur Hauptversammlung-\nTag der Hauptversammlung: 16.12.2022, 10.00 Uhr",
     "hauptversammlungsmitteilung", "meeting_date", "2022-12-16", "IMPLEMENTED"),
    ("Baader Bank", "Rechnungsabschluss: EUR\nfür den Zeitraum 01.04.2026 bis 30.06.2026 ergeben sich keine Zinsen",
     "rechnungsabschluss_information", "report_date", "2026-06-30", "PARTIAL"),
    ("comdirect", "FUSION\nDatum: 23.09.2020\nGeschäftstag 21.09.2020",
     "fondsfusion_information", "document_date", "2020-09-23", "PARTIAL"),
    ("comdirect", "Quickborn, den 02.Oktober2017\nEntsprechend Ihrem Auftrag haben wir für Sie folgendes Geschäft ausgeführt\nValuta 04.10.2017",
     "ausfuehrungsbestaetigung_information", "document_date", "2017-10-02", "PARTIAL"),
    ("Baader Bank", "Zinsänderungsmitteilung\nKarlsruhe, 02.01.2026\nGültig ab 01.02.2026",
     "zinsinformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Baader Bank", "die Gesellschaft hat eine Hauptversammlung einberufen\nDatum/Uhrzeit der HV: 01.06.2026, 10:00",
     "hauptversammlung", "meeting_date", "2026-06-01", "IMPLEMENTED"),
    ("Baader Bank", "Änderung der Sonderkonditionen zum Preis- und Leistungsverzeichnis\nUnterschleißheim, 02.01.2026",
     "agb_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Baader Bank", "Informationen zum Umtausch\nKarlsruhe, 02.01.2026",
     "kapitalmassnahme_information", "document_date", "2026-01-02", "PARTIAL"),
    ("Baader Bank", "Die Hinterlegung Ihres W8-BEN Formulars wurde bestätigt\nKarlsruhe, 02.01.2026",
     "servicebestaetigung", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("ING-DiBa", "Order Anlage - Kauf\nDatum 02.01.2026\nGültigkeit bis 31.12.2026",
     "orderbestaetigung_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("ING-DiBa", "Sie können Ihre Wertpapiere bar abfinden lassen\n02.01.2026\nFrist: 31.12.2026",
     "kapitalmassnahme_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("ING-DiBa", "Ihre aktuellen Daten sind wichtig!\n02.01.2026\nAntwort bis 31.12.2026",
     "kundeninformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("DekaBank", "Wertpapierabrechnung\nDepot-Tagesauszug\nErtragstermin: 02.01.2026",
     "depottagesauszug_information", "report_date", "2026-01-02", "PARTIAL"),
    ("DekaBank", "WAS IST FÜR DIE GELDANLEGER VON DER CORONA-KRISE ZU HALTEN?\n02.01.2026",
     "marktinformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("DekaBank", "Der Wechsel beim Design von deka.de geht in die nächste Phase\nDezember 2026",
     "kundeninformation", "document_year", "2026", "IMPLEMENTED"),
    ("FNZ Bank", "Ausführliche Depotinformationen für\nStand: 02.01.2026\nKursdatum 01.01.2026",
     "depotinformationen", "report_date", "2026-01-02", "PARTIAL"),
    ("FNZ Bank", "Information über eine Fondsliquidation\n02.01.2026\nSehr geehrte Kundin\nFrist: 31.12.2026",
     "fondsmitteilung", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("FNZ Bank", "Kundeninformation\n13. Dezember 2026\nSehr geehrte Kundin\nBezug: 01.01.2025",
     "kundeninformation", "document_date", "2026-12-13", "IMPLEMENTED"),
    ("FNZ Bank", "Ihre Zustimmung zu den neuen Bedingungen, Preisen und Leistungen\n02.01.2026\nSehr geehrte Kundin\nGültig ab 01.01.2027",
     "agb_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Bank of Scotland", "Extra Zinsen für extra Geld\nBerlin\n02.01.2026",
     "zinsinformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Bank of Scotland", "Bereitstellung Jahreskontoauszug und Jahressteuerbescheinigung 2025\nBerlin\n02.01.2026",
     "bereitstellungsmitteilung", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Bank of Scotland", "Informationen zur Einlagensicherung\nBerlin\n02.01.2026",
     "einlagensicherung_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("Bank of Scotland", "Information zur Kirchensteuerregelung\nBerlin\n02.01.2026",
     "kundeninformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("pbb direkt", "Bestätigung über die Anlage eines Festgeldes\nGarching, 02.01.2026\nFälligkeit 02.01.2036",
     "festgeldbestaetigung_information", "document_date", "2026-01-02", "PARTIAL"),
    ("Bank of Scotland", "Eröffnung Ihres Festgeldkontos\nBerlin\n02.01.2026\nLaufzeit 01.01.2026 - 01.01.2027",
     "festgeldanlage_information", "document_date", "2026-01-02", "PARTIAL"),
    ("Bank of Scotland", "Schließung Ihres Festgeldkontos\nBerlin\n02.01.2026\nLaufzeit 01.01.2025 - 01.01.2026",
     "festgeldschliessung_information", "document_date", "2026-01-02", "PARTIAL"),
    ("Bank of Scotland", "2,5 % p. a. auf Ihr gesamtes Tagesgeldguthaben\nBerlin\n02.01.2026\nGültig ab 01.02.2026",
     "zinsinformation", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("ING-DiBa", "Order Streichung - Kauf\nDatum 02.01.2026\nIhre Order vom 01.01.2026 wurde auftragsgemäß gelöscht.",
     "order_loeschung_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("ING-DiBa", "Information zur Barabfindung\n02.01.2026\nBezug 01.01.2025",
     "kapitalmassnahme_information", "document_date", "2026-01-02", "IMPLEMENTED"),
    ("deka.de", "Haben Sie Veränderungen beim Login auf deka.de bemerkt?\nDezember 2026",
     "kundeninformation", "document_year", "2026", "IMPLEMENTED"),
]


def document(text):
    return PdfDocument("synthetic-information", "a"*64, (PdfPage(1,text),), "unpassend_1999.pdf")


@pytest.mark.parametrize("bank,text,handler,role,value,readiness",CASES)
def test_information_document_keeps_semantic_date_and_no_financial_effect(bank,text,handler,role,value,readiness):
    registry = default_registry()
    source = document(bank + "\n" + text)
    detection = registry.select(source)
    assert detection is not None and detection.handler_id == handler
    result = registry.parse(source,detection)
    found = result.attributes[role]
    assert (found.value.isoformat() if hasattr(found,"value") else found) == value
    assert registry.handler_status(detection.plugin_id,handler) == readiness
    assert not result.accounts and not result.depots and not result.annual_tax_statements and not result.cost_reports
    assert all(not e.cash_movements and not e.security_movements and not e.tax_events and not e.cost_events for e in result.events)
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value in {"ERROR","CRITICAL"}]
    assert to_json_compatible(result)
    for evidence in result.evidence:
        assert evidence.page_number == 1 and evidence.excerpt in text
    if readiness == "PARTIAL":
        assert {issue.code for issue in result.issues} == {"INFORMATION_VALUES_NOT_PARSED"}
    elif role == "meeting_date":
        event, = result.events
        assert event.kind == "MEETING_INFORMATION" and event.event_date_evidence_ids
    else:
        assert not result.events and not result.issues


@pytest.mark.parametrize("bank,text,handler,role,value,readiness",CASES)
def test_information_title_requires_its_bank(bank,text,handler,role,value,readiness):
    assert default_registry().select(document("Andere Bank\n" + text.replace("deka.de","andere.invalid"))) is None


@pytest.mark.parametrize("text",[
    "Individuelle Kosteninformation (Ex-post) für den Berichtszeitraum 31.12.2024 bis 01.01.2024",
    "Individuelle Kosteninformation (Ex-post) für den Berichtszeitraum 01.01.2024 bis 31.02.2024",
    "Individuelle Kosteninformation (Ex-post) für den Berichtszeitraum 01.01.2024 bis 30.12.2024\n"
    "Berichtszeitraum 01.01.2024 bis 31.12.2024",
    "Erträgnisaufstellung\nfür den Zeitraum 01.12.2020 - 31.01.2021",
    "Erträgnisaufstellung\nOhne Zeitraum, aber geplanter Vorgang 31.12.2021",
])
def test_invalid_missing_or_conflicting_period_is_not_inferred_from_filename(text):
    registry = default_registry()
    source = document("FNZ Bank\n" + text)
    detection = registry.select(source)
    assert detection is not None
    result = registry.parse(source,detection)
    assert result.attributes == {} and not result.events
    assert "INFORMATION_DATE_UNCLEAR" in {issue.code for issue in result.issues}


def test_ing_regular_loss_offset_is_not_reclassified_as_supplement():
    from portman_parsers.plugins.document_information import detect_information
    from portman_parsers.plugins.ing import IngPlugin
    source = document("ING-DiBa\nVerlustverrechnung\nVerlustverrechnung vom: 30.12.2022")
    assert detect_information(source,IngPlugin().metadata) == ()


def test_fnz_depotbestand_requires_timestamp_header_and_does_not_use_security_price_date():
    registry = default_registry()
    source = document("FNZ Bank SE\nDepotbestand\nKursdatum 08.12.2026\nfinvesto Depot VL")
    assert registry.select(source) is None
    source = document("FNZ Bank SE\nDepotbestand 08.12.2026 28:90 Uhr\nfinvesto Depot VL")
    assert registry.select(source) is None


def test_renault_certificate_keeps_tax_year_separate_from_issue_date():
    registry = default_registry()
    source = document("Renault Bank direkt\nSteuerbescheinigung\nwerden für das Kalenderjahr 2023 folgende Angaben bescheinigt:\nErstellt am: 12.01.2024")
    result = registry.parse(source,registry.select(source))
    assert result.attributes == {"document_date":"2024-01-12","tax_year":"2023"}
    assert not result.events and not result.annual_tax_statements


def test_undated_deka_contract_cover_is_recognized_without_filename_year():
    registry = default_registry()
    source = document("Vertragsbedingungen\nfür Ihr DekaBank Depot.\nWichtige Regeln für Ihr Depot.")
    detection = registry.select(source)
    assert detection.handler_id == "vertragsbedingungen"
    result = registry.parse(source,detection)
    assert result.attributes == {} and not result.events
    assert {issue.code for issue in result.issues} == {"INFORMATION_DATE_UNCLEAR"}


@pytest.mark.parametrize("stamp,expected",[("25.07.2026","2026-07-25"),("25.07 .2026","2026-07-25"),("31.02.2026",None),("25.07.2026\nGarching, 26.07.2026",None)])
def test_pbb_deposit_protection_uses_only_valid_unambiguous_letter_date(stamp,expected):
    registry = default_registry()
    source = document("pbb direkt\nInformationsbogen für den Einleger\nGarching, " + stamp)
    detection = registry.select(source)
    assert detection.handler_id == "archiv"
    result = registry.parse(source,detection)
    assert result.attributes.get("document_date") == expected
    assert result.attributes["information_type"] == "deposit_protection"
    assert not result.events


def test_cross_year_statement_period_is_separate_from_report_end_date():
    registry = default_registry()
    source = document("Baader Bank\nRechnungsabschluss: EUR\nfür den Zeitraum 31.12.2025 bis 31.03.2026 ergeben sich keine Zinsen")
    result = registry.parse(source,registry.select(source))
    assert result.attributes["report_date"] == "2026-03-31"
    report_proof, = [e for e in result.evidence if e.field == "report_date"]
    assert report_proof.excerpt == "31.03.2026"
    period_proof, = [e for e in result.evidence if e.field == "period"]
    assert "31.12.2025 bis 31.03.2026" in period_proof.excerpt


@pytest.mark.parametrize("text",[
    "Kundeninformation\n13. Dezember 2026\n14. Dezember 2027\nSehr geehrte Kundin",
    "Kundeninformation\nSehr geehrte Kundin\n13. Dezember 2026",
    "Kundeninformation\nSehr geehrte Kundin\nDezember 2026",
    "Kundeninformation\n31. Februar 2026\nSehr geehrte Kundin",
    "Kundeninformation\nDezember 2025\nDezember 2026",
])
def test_information_does_not_guess_ambiguous_invalid_or_body_dates(text):
    registry = default_registry()
    source = document("FNZ Bank\n"+text)
    result = registry.parse(source,registry.select(source))
    assert not result.attributes
    assert "INFORMATION_DATE_UNCLEAR" in {issue.code for issue in result.issues}


def test_undated_renault_turnover_export_does_not_take_first_transaction_as_report_date():
    registry = default_registry()
    source = document("Renault Bank direkt\nFilterparameter 90 Tage Buchungsdatum, absteigend\n01.12.2026 Zinsen")
    detection = registry.select(source)
    assert detection.handler_id == "umsatzuebersicht"
    result = registry.parse(source,detection)
    assert not result.attributes and not result.events


# Steuerbescheinigungen in Zeilenlage (Renault ab 2020, Bank of Scotland): synthetische Werte, keine echten Kennungen.
RENAULT_LINES = """Renault Bank direkt
Steuerbescheinigung
X Bescheinigung für alle Privatkonten und / oder -depots
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
EUR / CT
1.234,56
Höhe der Kapitalerträge
nach Berücksichtigung der teilweisen Steuerfreistellung
(ohne Kapitalerträge aus Lebensversicherungen)
Zeile 7 Anlage KAP
100,00 Höhe des in Anspruch genommenen Sparer-Pauschbetrages
Zeile 16 oder 17 Anlage KAP
283,64 Kapitalertragsteuer
Zeile 37 Anlage KAP
15,60 Solidaritätszuschlag
Zeile 38 Anlage KAP
0,00
Kirchensteuer zur Kapitalertragsteuer
Zeile 39 Anlage KAP
Erstellt am: 15.01.2025
Kundennummer: 1234567"""

SCOTLAND_LINES = """Bank of Scotland
Kundenummer 0000123456
Erstellt am 01.01.2026
Steuerbescheinigung
werden für das Kalenderjahr 2025 folgende Angaben bescheinigt:
Höhe der Kapitalerträge
Zeile 7 Anlage KAP
(ohne Kapitalerträge aus Lebensversicherungen im Sinne des § 20 Abs. 1 Nr. 6
Satz 2 EStG)
200,00 Euro
Höhe des in Anspruch genommenen Sparer-Pauschbetrages
Zeile 16 oder 17 Anlage KAP
0,00 Euro
Kapitalertragsteuer
Zeile 37 Anlage KAP
50,00 Euro
Solidaritätszuschlag
Zeile 38 Anlage KAP
2,75 Euro
Diese Bescheinigung wurde mittels EDV erstellt."""


def _annual(text):
    registry = default_registry()
    source = document(text)
    result = registry.parse(source, registry.select(source))
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value in {"ERROR", "CRITICAL"}]
    assert to_json_compatible(result)
    return result


def test_renault_certificate_line_layout_yields_annual_sums_with_form_lines():
    result = _annual(RENAULT_LINES)
    statement, = result.annual_tax_statements
    assert (statement.bank_id, statement.tax_year, statement.customer_number) == ("renault", 2024, "1234567")
    assert {v.key: (str(v.amount), v.form_line) for v in statement.values} == {
        "income_after_loss_offset": ("1234.56", 7), "exemption_used": ("100.00", 16), "capital_gains_tax": ("283.64", 37),
        "solidarity_surcharge": ("15.60", 38), "church_tax": ("0.00", 39)}
    assert "INFORMATION_VALUES_NOT_PARSED" not in {issue.code for issue in result.issues}
    assert not result.events and not result.accounts and result.attributes["tax_year"] == "2024"
    excerpts = {e.evidence_id: e.excerpt for e in result.evidence}
    for value in statement.values:
        assert all(excerpts[i] in RENAULT_LINES for i in value.evidence_ids)


def test_bank_of_scotland_certificate_line_layout_yields_annual_sums():
    result = _annual(SCOTLAND_LINES)
    statement, = result.annual_tax_statements
    assert (statement.bank_id, statement.tax_year, statement.customer_number) == ("bank_of_scotland", 2025, "0000123456")
    assert {v.key: (str(v.amount), v.form_line) for v in statement.values} == {
        "income_after_loss_offset": ("200.00", 7), "exemption_used": ("0.00", 16), "capital_gains_tax": ("50.00", 37),
        "solidarity_surcharge": ("2.75", 38)}
    assert not result.issues


def test_same_certificate_reissued_keeps_statement_identity():
    first = _annual(RENAULT_LINES).annual_tax_statements[0]
    second = _annual(RENAULT_LINES.replace("Erstellt am: 15.01.2025", "Erstellt am: 20.02.2025")).annual_tax_statements[0]
    assert first.statement_id == second.statement_id
    other = _annual(RENAULT_LINES.replace("1234567", "7654321")).annual_tax_statements[0]
    assert other.statement_id != first.statement_id


def test_certificate_value_stays_unknown_when_ambiguous_or_separated():
    doubled = RENAULT_LINES.replace("15,60 Solidaritätszuschlag\nZeile 38 Anlage KAP",
                                    "15,60 Solidaritätszuschlag\nZeile 38 Anlage KAP\n9,99 Solidaritätszuschlag\nZeile 38 Anlage KAP")
    keys = {v.key for v in _annual(doubled).annual_tax_statements[0].values}
    assert "solidarity_surcharge" not in keys and "capital_gains_tax" in keys
    # Betrag durch einen fremden Betrag von der Formularzeile getrennt → keine Zuordnung.
    split = RENAULT_LINES.replace("283,64 Kapitalertragsteuer\nZeile 37", "283,64 Kapitalertragsteuer\n12,00\nZeile 37")
    assert "capital_gains_tax" not in {v.key for v in _annual(split).annual_tax_statements[0].values}


def test_column_layout_certificate_keeps_information_only():
    column = """Renault Bank direkt
Steuerbescheinigung
werden für das Kalenderjahr 2018 folgende Angaben bescheinigt:
0,00 0,00
123,45 123,45
Zeile 7 Anlage KAP
Zeile 8 Anlage KAP
Erstellt am: 01.03.2019
Kundennummer: 1234567"""
    result = _annual(column)
    assert not result.annual_tax_statements
    assert {issue.code for issue in result.issues} == {"TAX_CERTIFICATE_LAYOUT_UNSUPPORTED"}
    assert default_registry().handler_status("renault.kontoauszug", "steuerbescheinigung") == "IMPLEMENTED"


def test_stacked_amounts_before_labels_are_not_assigned_m4():
    """Prüfbefund M4 (0.65.1): Mehrere untereinander stehende Beträge vor den Bezeichnungen sind Spaltenlage; der
    letzte Betrag darf nicht als Wert der ersten Bezeichnung gelesen werden."""
    stacked = """Renault Bank direkt
Steuerbescheinigung
werden für das Kalenderjahr 2024 folgende Angaben bescheinigt:
0,00
12,34
56,78
90,12
Höhe der Kapitalerträge
Zeile 7 Anlage KAP
Kapitalertragsteuer
Zeile 37 Anlage KAP
Erstellt am: 15.01.2025
Kundennummer: 1234567"""
    result = _annual(stacked)
    assert not result.annual_tax_statements
    assert {issue.code for issue in result.issues} == {"TAX_CERTIFICATE_LAYOUT_UNSUPPORTED"}


@pytest.mark.parametrize("text,handler,issued", [
    ("Renault Bank direkt\nSteuerbescheinigung\nwerden für das Kalenderjahr 2023 folgende Angaben bescheinigt:\nErstellt am: 12.01.2024",
     "steuerbescheinigung", "2024-01-12"),
    ("Bank of Scotland\nSteuerbescheinigung\nfür das Kalenderjahr 2025\nErstellt am 02.01.2026", "steuerbescheinigung_information", "2026-01-02"),
])
def test_certificate_without_values_keeps_dates_and_warns(text, handler, issued):
    registry = default_registry()
    source = document(text)
    detection = registry.select(source)
    assert detection.handler_id == handler and registry.handler_status(detection.plugin_id, handler) == "IMPLEMENTED"
    result = registry.parse(source, detection)
    assert result.attributes == {"document_date": issued, "tax_year": text.split("Kalenderjahr ")[1][:4]}
    assert not result.events and not result.annual_tax_statements
    assert {issue.code for issue in result.issues} == {"TAX_CERTIFICATE_LAYOUT_UNSUPPORTED"}


def test_certificate_without_unique_tax_year_yields_no_annual_sums():
    result = _annual(RENAULT_LINES.replace("Angaben bescheinigt:", "Angaben bescheinigt:\nfür das Kalenderjahr 2023"))
    assert not result.annual_tax_statements


def test_certificates_without_customer_number_keep_separate_identities():
    # Ohne Kundennummer bildet die Belegkennung die Jahressummenkennung (keine gemeinsame Kennung aller Belege).
    result = _annual(SCOTLAND_LINES.replace("Kundenummer 0000123456\n", ""))
    statement, = result.annual_tax_statements
    assert str(statement.customer_number) == "UNKNOWN"
    assert statement.statement_id == stable_id("annual-tax", "bank_of_scotland", result.document_id, 2025)
    assert statement.statement_id != stable_id("annual-tax", "bank_of_scotland", "UNKNOWN", 2025)


@pytest.mark.parametrize("indent", [" ", "\t", "   "])
def test_indented_foreign_amount_is_not_skipped_as_note(indent):
    scotland = SCOTLAND_LINES.replace("50,00 Euro", indent + "50,00 Euro\n99,00 Euro")
    keys = {v.key: str(v.amount) for v in _annual(scotland).annual_tax_statements[0].values}
    assert keys.get("capital_gains_tax") == "50.00"
    renault = RENAULT_LINES.replace("283,64 Kapitalertragsteuer\nZeile 37", "283,64 Kapitalertragsteuer\n" + indent + "12,00\nZeile 37")
    assert "capital_gains_tax" not in {v.key for v in _annual(renault).annual_tax_statements[0].values}
