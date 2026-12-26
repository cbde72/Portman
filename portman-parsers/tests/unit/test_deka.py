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
    Deka D7: die Kirchensteuer in ihrer Dreizeilenlage (Bezeichnung, Betrag, „KAP: Zeile n“) zählt mit."""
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
                      "credited_foreign_tax": (Decimal("0.00"), 41), "church_tax": (Decimal("0.00"), 39)}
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
                                                         "solidarity_surcharge", "credited_foreign_tax", "church_tax"}


def test_church_tax_only_in_exact_three_line_layout_deka_d7():
    """Deka D7: nur Bezeichnung, Betrag und „KAP: Zeile n“ unmittelbar untereinander (oder in einer Zeile); ein weiterer
    Zeilenumbruch oder fremder Text dazwischen → unbekannt, nicht 0. Andere Bezeichnungen bleiben einzeilig."""
    plugin = DekaQuartalsberichtPlugin()

    def values(body):
        source = with_certificate(body)
        statement, = plugin.parse(source, plugin.detect(source)[0]).annual_tax_statements
        return {value.key: value.amount for value in statement.values}

    taxed = CERTIFICATE.replace("Kirchensteuer zur Kapitalertragsteuer\n0,00\n", "Kirchensteuer zur Kapitalertragsteuer\n1,23\n")
    assert values(taxed)["church_tax"] == Decimal("1.23")
    one_line = CERTIFICATE.replace("Kirchensteuer zur Kapitalertragsteuer\n0,00\nKAP", "Kirchensteuer zur Kapitalertragsteuer 0,00 KAP")
    assert values(one_line)["church_tax"] == Decimal("0.00")
    gap = CERTIFICATE.replace("Kirchensteuer zur Kapitalertragsteuer\n0,00\n", "Kirchensteuer zur Kapitalertragsteuer\n\n0,00\n")
    assert "church_tax" not in values(gap)
    foreign = CERTIFICATE.replace("Kirchensteuer zur Kapitalertragsteuer\n0,00\n", "Kirchensteuer zur Kapitalertragsteuer\nsiehe Anlage\n0,00\n")
    assert "church_tax" not in values(foreign)
    split_other = CERTIFICATE.replace("Solidaritätszuschlag 0,44 KAP", "Solidaritätszuschlag\n0,44\nKAP")
    assert "solidarity_surcharge" not in values(split_other)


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


# Deka D5: Depot-Tagesauszug mit Ertragsausschüttung / Kauf aus Ertrag (synthetische Werte).
DAILY_HEAD = ("Wertpapierabrechnung\nDepot-Tagesauszug\nDepot: 12345678\nDekaBank\nDeutsche Girozentrale\n"
              "folgende Buchungen haben wir für Ihr Depot durchgeführt:\n")
DAILY_BLOCK_2016 = """ERTRAGSAUSSCHÜTTUNG / KAUF AUS ERTRAG
Ertragstermin: 20.02.2026
Anteilbestand am Ertragstermin: 50,000
Ausschüttung (pro Anteil EUR 1,2000): EUR 60,00
Bezeichnung: Musterfonds
ISIN: DE000A0AAAA0
Verwahrart: GiroSammel
Unterdepot: {sub} Auftragsnummer: 1234 56{sub}
Abrechnungstag: 20.02.2026
Abrechnungsbetrag Betrag in Währung
des Wertpapiers
Wertpapierdaten
je Anteil
Bestandsdaten
in Stück
Ausschüttung EUR 60,00
{tax}=Wiederanlagebetrag EUR {reinvested}
EUR {reinvested}
Kurs/Kaufpreis
EUR 40,0000
Bestand alt: 50,000
Anteilumsatz: {turnover}
Bestand neu: {new}
"""
DAILY_BLOCK_2014 = """ERTRAGSAUSSCHÜTTUNG
Ertragstermin: 21.02.2014
Anteilbestand am Ertragstermin: 50,000
Ausschüttung (pro Anteil EUR 1,2000): EUR 60,00
Bezeichnung: Musterfonds
ISIN: DE000A0AAAA0 Unterdepot: 00 Auftragsnummer: 1111 2222
Verwahrart: GiroSammel Abrechnungstag: 21.02.2014
Abrechnungsbetrag Betrag in Währung Wertpapierdaten Bestandsdaten
des Wertpapiers je Anteil in Stück
Ausschüttung EUR 60,00 Kurs Bestand alt: 50,000
= Wiederanlagebetrag EUR 60,00 EUR 60,00 EUR 40,0000 Anteilumsatz: 1,500
Bestand neu: 51,500
"""


def daily(*blocks):
    return PdfDocument("deka-tag", "d" * 64, (PdfPage(1, DAILY_HEAD + "".join(blocks)),), "Deka-Tagesauszug.pdf")


def block_2016(sub="00", tax=None):
    if tax is None:
        return DAILY_BLOCK_2016.format(sub=sub, tax="", reinvested="60,00", turnover="1,500", new="51,500")
    # Anderes Unterdepot mit anderem Ausschüttungsbetrag (gleicher Betrag am selben Tag wäre eine mögliche Dublette).
    return DAILY_BLOCK_2016.replace("Ausschüttung EUR 60,00", "Ausschüttung EUR 70,00").format(
        sub=sub, tax=f"- Verrechnete Steuern EUR {tax}\n", reinvested="57,40", turnover="1,435", new="51,435")


def test_daily_statement_income_is_distribution_with_reinvestment_and_tax_deka_d5():
    """Deka D5: je Unterdepot Ausschüttung brutto mit verrechneten Steuern als Gesamtsteuer (Aufteilung nicht gedruckt) und
    Wiederanlage mit Stücken, Kurs und Auftragsnummer; Kennung wie im Quartalsbericht (Wiederanlagebetrag, Stück, Tag)."""
    source = daily(block_2016("00"), block_2016("01", tax="12,60"))
    registry = default_registry()
    detection = registry.select(source)
    assert (detection.plugin_id, detection.handler_id) == ("user.deka-quartalsbericht", "ertragsabrechnung")
    result = registry.parse(source, detection)
    assert not validate_parsed_document(result)
    assert [event.kind for event in result.events] == ["DIVIDEND", "REINVESTMENT"] * 2
    plain, _, taxed, buy = result.events
    assert plain.cash_movements[0].amount == Decimal("60.00") and plain.tax_events[0].components == ()
    assert plain.tax_events[0].actually_withheld_tax == Decimal("0")
    component, = taxed.tax_events[0].components
    assert (component.kind, component.amount) == ("TOTAL_WITHHOLDING", Decimal("12.60"))
    assert taxed.cash_movements[0].amount == Decimal("70.00") and taxed.tax_events[0].gross_income == Decimal("70.00")
    assert buy.cash_movements[0].amount == Decimal("-57.40")
    assert buy.security_movements[0].quantity == Decimal("1.435")
    trade, = buy.trades
    assert (trade.price, trade.settlement_amount, trade.quantity) == (Decimal("40.0000"), Decimal("57.40"), Decimal("1.435"))
    assert buy.order_reference == "12345601" and str(buy.event_date) == "2026-02-20"
    assert result.depots[0].depot_number.value == "12345678"


def test_daily_statement_single_line_layout_until_2015_deka_d5():
    source = daily(DAILY_BLOCK_2014)
    result = default_registry().parse(source, default_registry().select(source))
    assert not validate_parsed_document(result)
    dividend, buy = result.events
    assert dividend.cash_movements[0].amount == Decimal("60.00")
    assert buy.trades[0].price == Decimal("40.0000") and buy.security_movements[0].quantity == Decimal("1.500")


def test_daily_statement_rejects_inconsistent_sums_deka_d5():
    """Ausschüttung − Steuern ≠ Wiederanlage bzw. Bestand alt + Umsatz ≠ Bestand neu: nichts liefern statt raten."""
    broken = daily(block_2016("00").replace("Bestand neu: 51,500", "Bestand neu: 51,600"))
    with pytest.raises(ValueError):
        default_registry().parse(broken, default_registry().select(broken))
    broken = daily(block_2016("00", tax="12,50"))
    with pytest.raises(ValueError):
        default_registry().parse(broken, default_registry().select(broken))


def test_daily_statement_shares_event_identity_with_quarterly_report_deka_d5():
    """Gleicher Vorgang im Bericht und im Tagesauszug → gleiche Kennung (Grundlage der Zweitbeleg-Zuordnung in V10)."""
    report_text = ("Deka\nQuartalsbericht per 31.03.2026\nDepot: 12345678\nDepotübersicht\n"
                   f"{ISIN} 00 Musterfonds 2.060,00 +0,00\nGesamt in EUR 2.060,00 +0,00\n")
    turnover = ("Umsatzübersicht\nPreis je Anteil EUR\n"
                f"ISIN: {ISIN} Unterdepot: 00\n"
                "Ausschüttung / Kauf aus Ertrag 60,00 40,0000 +1,500 20.02.2026 20.02.2026\n"
                "Bestand am 31.03.2026 2.060,00 40,0000 51,500\n")
    report = PdfDocument("deka-q", "e" * 64, (PdfPage(1, report_text), PdfPage(2, turnover)), "Deka-Q.pdf")
    registry = default_registry()
    report_ids = {event.event_id for event in registry.parse(report, registry.select(report)).events}
    source = daily(block_2016("00"))
    daily_ids = {event.event_id for event in registry.parse(source, registry.select(source)).events}
    assert len(report_ids) == 2 and daily_ids == report_ids


def test_savings_plan_purchases_in_annual_report_deka_d6():
    """D6 (0.66.0): „Kauf“/„Lastschrifteinzug“ (Sparplan) als Kauf mit Anteilzugang und erwarteter Belastung; Anteile ×
    Preis muss den Betrag bis auf die Rundung der Anteile treffen, sonst bleibt die Zeile unbelegt."""
    original = document()
    turnover = original.pages[1].text + (
        "Lastschrifteinzug 25,00 12,345678 +2,025 15.01.2026 16.01.2026\n"
        "Kauf 50,00 20,000000 +2,500 15.02.2026 16.02.2026\n"
        "Kauf 50,00 20,000000 +3,000 15.03.2026 16.03.2026\n")
    source = PdfDocument("deka-d6", "c" * 64, (original.pages[0], PdfPage(2, turnover)), "Deka.pdf")
    registry = default_registry()
    result = registry.parse(source, registry.select(source))
    buys = [event for event in result.events if event.kind == "BUY"]
    assert [(event.cash_movements[0].amount, event.security_movements[0].quantity, event.cash_movements[0].status) for event in buys] == [
        (Decimal("-25.00"), Decimal("2.025"), CashStatus.EXPECTED), (Decimal("-50.00"), Decimal("2.500"), CashStatus.EXPECTED)]
    assert [issue.code for issue in result.issues] == ["DEKA_TURNOVER_UNSUPPORTED"]  # 3,000 × 20 ≠ 50
    assert not [issue for issue in validate_parsed_document(result) if issue.severity.value in {"ERROR", "CRITICAL"}]


def test_stock_line_before_next_subdepot_header_belongs_to_previous_subdepot_0_69_3():
    """0.69.3: Die Bestandszeile eines Unterdepots kann auf der Folgeseite vor dem nächsten Unterdepotkopf stehen."""
    overview = (
        "Deka\nJahresdepotauszug per 31.12.2013\nDepot: 12345678\nDepotübersicht\n"
        f"{ISIN} 01 Musterfonds 100,00 +0,00\n{ISIN} 02 Musterfonds 50,00 +0,00\nGesamt in EUR 150,00 +0,00\n"
    )
    first = (
        "Umsatzübersicht\n"
        f"ISIN: {ISIN} Unterdepot: 01\n"
        "Bestand am 31.12.2012 90,00 9,000  10,000\n"
    )
    second = (
        "Umsatzübersicht\n"
        "Bestand am 31.12.2013 100,00  10,000000  10,000   \n"
        f"ISIN: {ISIN} Unterdepot: 02\n"
        "Bestand am 31.12.2013 50,00  10,000000  5,000   \n"
    )
    source = PdfDocument("deka-2013", "c" * 64, (PdfPage(1, overview), PdfPage(2, first), PdfPage(3, second)), "Deka.pdf")
    registry = default_registry()
    result = registry.parse(source, registry.select(source))
    quantities = [position.quantity.value for position in result.depot_snapshots[0].positions]
    assert quantities == [Decimal("10.000"), Decimal("5.000")]
    assert not [issue for issue in result.issues if issue.code == "DEKA_QUANTITY_UNVERIFIED"]


def test_accumulation_row_without_shares_is_information_0_71_0():
    """0.71.0: „Thesaurierung / Kauf aus Ertrag“ mit 0,000 Anteilen ändert keinen Bestand; mit Anteilen bleibt sie gemeldet."""
    original = document()
    codes = {}
    for shares, amount in (("0,000", "0,01"), ("2,500", "50,00")):
        turnover = original.pages[1].text + f"Thesaurierung / Kauf aus Ertrag {amount} 20,000000 +{shares} 26.01.2026 29.12.2025\n"
        source = PdfDocument("deka-t", "d" * 64, (original.pages[0], PdfPage(2, turnover)), "Deka.pdf")
        registry = default_registry()
        result = registry.parse(source, registry.select(source))
        codes[shares] = [(issue.code, issue.severity.value) for issue in result.issues]
    assert codes == {"0,000": [("DEKA_TURNOVER_WITHOUT_SHARES", "INFO")], "2,500": [("DEKA_TURNOVER_UNSUPPORTED", "WARNING")]}
