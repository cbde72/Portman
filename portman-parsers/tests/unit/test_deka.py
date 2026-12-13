from decimal import Decimal

import pytest

from portman_parsers.api import CashStatus, MissingValue, PdfDocument, PdfPage
from portman_parsers.plugins import DekaQuartalsberichtPlugin
from portman_parsers.registry.registry import default_registry
from portman_parsers.validation import validate_parsed_document


ISIN = "DE000A0AAAA0"


def document(total="100,00", amount="10,00", include_turnover=True):
    overview = (
        "Deka\nQuartalsbericht per 31.03.2026\nDepot: 12345678\n"
        "Depotübersicht\n"
        f"{ISIN} 01 Musterfonds {total} +0,00\n"
        f"Gesamt in EUR {total} +0,00\n"
    )
    turnover = (
        "Umsatzübersicht\n"
        f"ISIN: {ISIN} Unterdepot: 01\n"
        "Bestand am 31.03.2026 100,00 10,000 10,000\n"
        "Bewertung mit dem Rücknahmepreis vom 31.03.2026\n"
        f"Ausschüttung / Kauf aus Ertrag {amount} 10,000 +1,000 20.03.2026 21.03.2026\n"
    )
    pages = (PdfPage(1, overview), PdfPage(2, turnover)) if include_turnover else (PdfPage(1, overview),)
    return PdfDocument("deka-test", "a" * 64, pages, "Deka.pdf")


def test_registry_detect_and_reconcile_snapshot():
    source = document()
    registry = default_registry()
    detection = registry.select(source)
    assert detection.plugin_id == "user.deka-quartalsbericht"
    result = registry.parse(source, detection)
    assert len(result.depots) == 1
    assert result.depot_snapshots[0].total_value.value == Decimal("100.00")
    assert result.depot_snapshots[0].positions[0].quantity.value == Decimal("10.000")
    # 4.25: Gesamtwertzeile der Depotübersicht belegt die vollständige Liste (Positionssumme exakt abgestimmt).
    completeness = result.depot_snapshots[0].completeness
    assert completeness.value == "COMPLETE"
    assert completeness.evidence_ids == result.depot_snapshots[0].total_value.evidence_ids
    assert not validate_parsed_document(result)
    # 4.75: ohne Spaltenkopf mit Währung bleibt die Kurswährung unbekannt (nicht aus dem Depotwert abgeleitet).
    assert result.depot_snapshots[0].positions[0].price_currency.value is MissingValue.UNKNOWN


def test_price_header_evidences_price_currency_4_75():
    """4.75: Der Spaltenkopf „Preis je Anteil EUR“ (auch umbrochen) belegt die Währung des Anteilpreises."""
    for header in ("Preis je Anteil EUR Abgerechnete Anteile\n", "Preis je\nAnteil\nEUR\nAbgerechnete\n"):
        original = document()
        pages = (original.pages[0], PdfPage(2, original.pages[1].text.replace("Umsatzübersicht\n", "Umsatzübersicht\n" + header)))
        source = PdfDocument("deka-header", "b" * 64, pages, "Deka.pdf")
        registry = default_registry()
        result = registry.parse(source, registry.select(source))
        position = result.depot_snapshots[0].positions[0]
        assert (position.price.value, position.price_currency.value) == (Decimal("10.000"), "EUR")
        excerpts = {item.evidence_id: item.excerpt for item in result.evidence}
        assert excerpts[position.price_currency.evidence_ids[0]].startswith("Preis je")
        assert not validate_parsed_document(result)


def test_distribution_and_reinvestment_do_not_book_actual_cash():
    plugin = DekaQuartalsberichtPlugin()
    source = document()
    result = plugin.parse(source, plugin.detect(source)[0])
    assert [event.kind for event in result.events] == ["DIVIDEND", "REINVESTMENT"]
    cash = [event.cash_movements[0] for event in result.events]
    assert [movement.status for movement in cash] == [CashStatus.EXPECTED] * 2
    assert all(movement.account_id is None for movement in cash)
    assert sum((movement.amount for movement in cash), Decimal(0)) == 0
    assert result.events[1].security_movements[0].quantity == Decimal("1.000")
    assert not validate_parsed_document(result)


def test_mismatched_overview_is_rejected():
    plugin = DekaQuartalsberichtPlugin()
    source = document(total="110,00")
    with pytest.raises(ValueError, match="Unterdepotwert stimmt nicht"):
        plugin.parse(source, plugin.detect(source)[0])


def test_unknown_quantity_is_not_invented():
    plugin = DekaQuartalsberichtPlugin()
    source = document(include_turnover=False)
    result = plugin.parse(source, plugin.detect(source)[0])
    assert result.depot_snapshots[0].positions[0].quantity.value == "UNKNOWN"
    assert any(issue.code == "DEKA_QUANTITY_UNVERIFIED" for issue in result.issues)
    assert not result.events


def test_turnover_block_continues_on_following_page_without_repeated_subdepot_header():
    source = document()
    pages = (
        source.pages[0],
        PdfPage(2, (
            "Umsatzübersicht Seite 1\n"
            f"ISIN: {ISIN} Unterdepot: 01\n"
            "Bestand am 31.12.2025 90,00 10,000 9,000\n"
        )),
        PdfPage(3, (
            "Umsatzübersicht Seite 2\n"
            "Ausschüttung / Kauf aus Ertrag 10,00 10,000 +1,000 20.03.2026 21.03.2026\n"
            "Bestand am 31.03.2026 100,00 10,000 10,000\n"
            "Bewertung mit dem Rücknahmepreis vom 31.03.2026\n"
        )),
    )
    source = PdfDocument(source.document_id, source.source_hash, pages, source.filename)
    plugin = DekaQuartalsberichtPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    assert result.depot_snapshots[0].positions[0].quantity.value == Decimal("10.000")
    assert [event.kind for event in result.events] == ["DIVIDEND", "REINVESTMENT"]
    distribution = next(item for item in result.evidence if item.field == "distribution")
    assert distribution.page_number == 3


def test_identical_distribution_text_keeps_actual_source_page():
    second_isin = "DE000A0BBBB1"
    overview = (
        "Deka\nQuartalsbericht per 31.03.2026\nDepot: 12345678\nDepotübersicht\n"
        f"{ISIN} 01 Musterfonds 100,00 +0,00\n"
        f"{second_isin} 02 Zweitfonds 100,00 +0,00\nGesamt in EUR 200,00 +0,00\n"
    )
    line = "Ausschüttung / Kauf aus Ertrag 10,00 10,000 +1,000 20.03.2026 21.03.2026"
    pages = (PdfPage(1, overview),
             PdfPage(2, f"Umsatzübersicht\nISIN: {ISIN} Unterdepot: 01\nBestand am 31.03.2026 100,00 10,000 10,000\n{line}\n"),
             PdfPage(3, f"Umsatzübersicht\nISIN: {second_isin} Unterdepot: 02\nBestand am 31.03.2026 100,00 10,000 10,000\n{line}\n"))
    source = PdfDocument("deka-pages", "b" * 64, pages, "Deka.pdf")
    plugin = DekaQuartalsberichtPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    assert [item.page_number for item in result.evidence if item.field == "distribution"] == [2, 3]


def test_cost_information_remains_visible_as_warning():
    source = document()
    pages = (*source.pages, PdfPage(3, "Informationen über Kosten und Nebenkosten"))
    source = PdfDocument(source.document_id, source.source_hash, pages, source.filename)
    plugin = DekaQuartalsberichtPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    issue = next(item for item in result.issues if item.code == "DEKA_COST_INFORMATION_NOT_IMPORTED")
    assert issue.evidence_id


CERTIFICATE = """Steuerbescheinigung
werden für das Kalenderjahr 2021 folgende Angaben bescheinigt:
Betrag in EUR Anlage KAP zur
Höhe der Kapitalerträge 312,45 KAP: Zeile 7
Höhe des in Anspruch genommenen Sparer-Pauschbetrages 280,00 KAP: Zeile 16 oder 17
Kapitalertragsteuer 8,11 KAP: Zeile 37
Solidaritätszuschlag 0,44 KAP: Zeile 38
Kirchensteuer zur Kapitalertragsteuer
0,00
KAP: Zeile 39
Summe der angerechneten ausländischen Steuer 0,00 KAP: Zeile 41
Vermerke des bescheinigenden Institutes:
"""


def with_certificate(text):
    source = document()
    return PdfDocument(source.document_id, source.source_hash, (*source.pages, PdfPage(3, text)), source.filename)


def test_embedded_tax_certificate_is_an_annual_statement_deka_d1():
    """Deka D1: Zeilen „Bezeichnung Betrag KAP: Zeile n“ der eingebetteten Steuerbescheinigung als Jahressummen laut Bank;
    die über mehrere Zeilen verteilte Kirchensteuer bleibt unbekannt."""
    source = with_certificate(CERTIFICATE)
    plugin = DekaQuartalsberichtPlugin()
    result = plugin.parse(source, plugin.detect(source)[0])
    assert not validate_parsed_document(result)
    statement, = result.annual_tax_statements
    assert (statement.tax_year, statement.period_start.isoformat(), statement.period_end.isoformat(), statement.depot_number) == (
        2021, "2021-01-01", "2021-12-31", "12345678")
    values = {value.key: (value.amount, value.form_line) for value in statement.values}
    assert values == {"income_after_loss_offset": (Decimal("312.45"), 7), "exemption_used": (Decimal("280.00"), 16),
                      "capital_gains_tax": (Decimal("8.11"), 37), "solidarity_surcharge": (Decimal("0.44"), 38),
                      "credited_foreign_tax": (Decimal("0.00"), 41)}
    evidence = {item.evidence_id: item for item in result.evidence}
    assert all(evidence[eid].page_number == 3 for value in statement.values for eid in value.evidence_ids)


def test_column_layout_certificate_yields_no_values_deka_d1():
    """Deka D1: Spalten-Textlage (Beträge getrennt von den Bezeichnungen) → keine Jahressummen, nichts geraten."""
    column = """werden für das Kalenderjahr 2023 folgende Angaben bescheinigt:
Höhe der Kapitalerträge
Kapitalertragsteuer
Höhe des in Anspruch genommenen Sparer-Pauschbetrages
KAP: Zeile 37
KAP: Zeile 16 oder 17
9,99
280,00
"""
    source = with_certificate(column)
    plugin = DekaQuartalsberichtPlugin()
    assert plugin.parse(source, plugin.detect(source)[0]).annual_tax_statements == ()
    plain = document()
    assert plugin.parse(plain, plugin.detect(plain)[0]).annual_tax_statements == ()


def standalone_certificate(body=CERTIFICATE):
    letter = "DekaBank\nDeutsche Girozentrale\nDepotservice\nDekaBank Depot Nr. 1234567890\nIhr Jahresdepotauszug 2021\n"
    return PdfDocument("deka-stb", "b" * 64, (PdfPage(1, letter), PdfPage(2, "DekaBank\n" + body)), "Deka-Steuer.pdf")


def test_standalone_tax_certificate_is_annual_statement_deka_d2():
    """Deka D2: eigenständige Steuerbescheinigung (ohne Depotübersicht) → eigener Belegtyp, nur Jahressummen laut Bank
    mit der Depotnummer des Anschreibens; kein Depotstand, keine Buchung."""
    source = standalone_certificate()
    detection = default_registry().select(source)
    assert (detection.plugin_id, detection.handler_id) == ("user.deka-quartalsbericht", "steuerbescheinigung")
    result = DekaQuartalsberichtPlugin().parse(source, detection)
    assert not validate_parsed_document(result)
    assert (result.events, result.depots, result.depot_snapshots, result.issues) == ((), (), (), ())
    statement, = result.annual_tax_statements
    assert (statement.tax_year, statement.depot_number) == (2021, "1234567890")
    assert {value.key for value in statement.values} == {"income_after_loss_offset", "exemption_used", "capital_gains_tax",
                                                         "solidarity_surcharge", "credited_foreign_tax"}


def test_certificate_in_annual_statement_letter_with_terms_deka_d4():
    """Deka D4: Anschreiben „Jahresdepotauszug <Jahr> und AGB“ mit eingebetteter Bescheinigung; Depotnummer nur im Betreff.
    Steuerjahr aus der Bescheinigung, nicht aus dem Anschreiben; AGB-Seiten liefern nichts."""
    letter = ("DekaBank\nDeutsche\nGirozentrale\nDepotservice\nJanuar 2022\nMitteilung zu Ihrem DekaBank Depot 1234567890\n"
              "Jahresdepotauszug 2021 und Allgemeine Geschäftsbedingungen\n"
              "Sie erhalten mit diesem Schreiben weitere Informationen zu Ihrem Jahresdepotauszug\n2021. In der Anlage erhalten Sie:\n"
              "Jahressteuerbescheinigung 2021\n")
    terms = "Allgemeine Geschäftsbedingungen für DekaBank Depots (AGB)\nKapitalertragsteuer auf eine Vorabpauschale 1,00 KAP: Zeile 37\n"
    source = PdfDocument("deka-jda", "c" * 64, (PdfPage(1, letter), PdfPage(2, "DekaBank\n" + CERTIFICATE), PdfPage(3, terms)),
                         "Deka-Jahresdepotauszug.pdf")
    registry = default_registry()
    detection = registry.select(source)
    assert (detection.plugin_id, detection.handler_id) == ("user.deka-quartalsbericht", "steuerbescheinigung")
    result = registry.parse(source, detection)
    assert not validate_parsed_document(result)
    assert (result.events, result.depots, result.depot_snapshots, result.issues) == ((), (), (), ())
    statement, = result.annual_tax_statements
    assert (statement.tax_year, statement.depot_number) == (2021, "1234567890")
    assert next(value.amount for value in statement.values if value.key == "capital_gains_tax") == Decimal("8.11")


def test_certificate_has_priority_over_customer_information_on_cover_letter():
    source = standalone_certificate()
    first = PdfPage(1, source.pages[0].text + '\nWeitere Informationen zu Ihrem Jahresdepotauszug\n')
    source = PdfDocument(source.document_id,source.source_hash,(first,*source.pages[1:]),source.filename)
    registry = default_registry()
    detection = registry.select(source)
    assert detection.handler_id == 'steuerbescheinigung'
    result = registry.parse(source,detection)
    statement, = result.annual_tax_statements
    assert statement.tax_year == 2021
    assert next(value.amount for value in statement.values if value.key=='capital_gains_tax') == Decimal('8.11')
    assert not result.events and not validate_parsed_document(result)


def test_standalone_certificate_in_column_layout_only_reports_deka_d2():
    column = ("werden für das Kalenderjahr 2023 folgende Angaben bescheinigt:\nHöhe der Kapitalerträge\nKapitalertragsteuer\n"
              "KAP: Zeile 7\nKAP: Zeile 37\n9,99\n280,00\n")
    plugin = DekaQuartalsberichtPlugin(); source = standalone_certificate(column)
    result = plugin.parse(source, plugin.detect(source)[0])
    assert result.annual_tax_statements == ()
    assert [issue.code for issue in result.issues] == ["DEKA_STEUERBESCHEINIGUNG_TEXTLAGE"]
