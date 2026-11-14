"""Parserauftrag 4.19/4.20: comdirect-Finanzreports 2007–2026 vollständig lesen.

Alle Daten sind synthetisch: Platzhalternamen, Nullen-IBANs, maskierte Karten-
nummern und erfundene Beträge. Die Layouts bilden nur die Zeilenstruktur der
historischen Reports nach (Spaltenlayout 2010–2014, Altlayout 2008/2009,
Kontoübersicht 2026).
"""
from decimal import Decimal
import json

from portman_parsers.api import AccountType, PdfDocument, PdfPage, normalize_result_payload
from portman_parsers.plugins import ComdirectFinanzreportPlugin
from portman_parsers.plugins.comdirect import evidence_recorder
from portman_parsers.registry import default_registry

TABLE_HEAD = """Buchungstag
Valuta
Vorgang
Referenz
Auftraggeber / Empfänger
Kto. / IBAN BLZ / BIC
Buchungstext Ausgang
Eingang
"""
CARD_HEAD = """Buchungstag
Umsatztag
Vorgang
Referenz
Buchungstext Ausgang
Eingang
"""
FOOTER = """comdirect bank AG • 25449 Quickborn • E-Mail: info@comdirect.de • Internet: www.comdirect.de
Finanzreport Nr. 3 per 02.04.2013 - Seite {page}
Kontonummer 1234567 / BLZ 20041133
"""
HINWEIS = """Für Ihre Überweisungen zugunsten Ihrer comdirect-Konten verwenden Sie bitte folgende Kontonummern:
- Girokonto: Konto 123456700 IBAN DE00 0000 0000 0000 0000 01
- Tagesgeld PLUS: Konto 123456705 IBAN DE00 0000 0000 0000 0000 02
"""


def _parse(pages):
    document = PdfDocument("fr420", "d" * 64, tuple(PdfPage(index + 1, text) for index, text in enumerate(pages)))
    registry = default_registry()
    return registry.parse(document, registry.select(document))


def _accounts(result):
    return {account.account_name.value: account for account in result.accounts}


def _amounts(result, account):
    return [movement.amount for event in result.events for movement in event.cash_movements
            if movement.account_id == account.account_id]


def _errors(result):
    return sorted(issue.code for issue in result.issues if issue.severity.value == "ERROR")


def _column_report():
    """Spaltenlayout 2013 mit Seitenwechsel, verschmolzenen Beträgen und Datumszeilen im Text."""
    page1 = """comdirect
Ihre Kontonummer: 1234567
Finanzreport Nr. 3 per 02.04.2013
Kontoübersicht
Ihre aktuellen Salden in
EUR
Girokonto +38,99
Tagesgeld PLUS +1.010,00
Visa-Karte 1234 -14,00
Gesamtsaldo +1.034,99
Girokonto girocard Tages-/WochenlimitEUR 2.000,-EUR 1.000,-/Dispositionskredit
""" + TABLE_HEAD + """Alter Saldo 01.03.2013 +100,00
04.03.2013
04.03.2013
Lastschrift Einzug
AB12345678901234/1001
-29,00VISA-KARTE NR.
****1234
SUMME WOCHENABRECHNUNG
VISA
05.03.2013
05.03.2013
Übertrag/Überweisung
AB12345678901234/1002
-10,00MAX MUSTER
""" + FOOTER.format(page=2)
    page2 = TABLE_HEAD + """RECHNUNG 4711 VOM
14.03.2013
14.03.2013
4711-B
Monatliche Gutschrift fuer Ihr
Girokonto
06.03.2013
06.03.2013
Übertrag/Überweisung
AB12345678901234/1003
-12,00ERIKA MUSTER
Uebertrag auf Tagesgeld PLUS-Konto
07.03.2013
07.03.2013
Auszahlung GAA
AB12345678901234/1004
-10,01GA NR00001234 BLZ20041133 0
06.03/12.16UHR MUSTERSTADT
EUR 10,00 GEB.EUR 0,01
Neuer Saldo 02.04.2013 +38,99
Tagesgeld PLUS
""" + TABLE_HEAD + """Alter Saldo 01.03.2013 +1.000,00
06.03.2013
06.03.2013
Übertrag/Überweisung
AB12345678901234/1005
MAX MUSTER ODER ERIKA MUSTER +10,00
UEBERTRAG AUF TAGESGELD
PLUS-Konto
Neuer Saldo 02.04.2013 +1.010,00
""" + FOOTER.format(page=3)
    page3 = """Visa-Karte 1234 Visa Limit Verfügungslimit am GeldautomatEUR 1.000,-/Woche EUR 500,-/Tag
""" + CARD_HEAD + """Alter Saldo 01.03.2013 0,00
08.03.2013
07.03.2013
Visa-Umsatz
123456789012345
-371,551 MAIN STREET NEW
YORK 400
Betrag: -503,00 USD
Kurs: 1,3538
08.03.2013
08.03.2013
Auslandsentgelt
123456789012346
-0,311.50% ENTGELT AUSLAND
11.03.2013
11.03.2013
Visa-Kartenabrechnung
123456789012347
+357,86SUMME WOCHENABRECHNUNG
VISA
Neuer Saldo 02.04.2013 -14,00
""" + HINWEIS + FOOTER.format(page=4)
    return [page1, page2, page3]


def test_420_evidence_over_page_break_is_split_per_page_without_frame_lines():
    pages = ["Kopf\nAB12345678901234/1002\n-10,00MAX MUSTER\n" + FOOTER.format(page=1),
             TABLE_HEAD + "RECHNUNG 4711 VOM\nGirokonto\n"]
    document = PdfDocument("ev", "e" * 64, tuple(PdfPage(index + 1, text) for index, text in enumerate(pages)))
    ev, _fv, evidence = evidence_recorder(document, "comdirect.finanzreport", "finanzreport", "test")
    excerpt = "AB12345678901234/1002\n-10,00MAX MUSTER\nKontonummer 1234567 / BLZ 20041133\nRECHNUNG 4711 VOM\nGirokonto"
    first = ev("booking", excerpt)
    ids = ev.with_continuations(first)
    parts = [item for item in evidence if item.evidence_id in ids]
    assert [item.page_number for item in parts] == [1, 2]
    assert parts[0].excerpt == "AB12345678901234/1002\n-10,00MAX MUSTER"
    assert parts[1].excerpt == "RECHNUNG 4711 VOM\nGirokonto"


def test_420_column_layout_2013_reads_all_bookings_and_balances():
    result = _parse(_column_report())
    accounts = _accounts(result)

    assert "HANDLER_EXCEPTION" not in {issue.code for issue in result.issues}
    assert _errors(result) == []
    assert not [issue for issue in result.issues if issue.code == "INCOMPLETE_BOOKING"]
    assert set(accounts) == {"Girokonto", "Tagesgeld PLUS", "Visa-Karte"}
    # Punkt 2: führender Betrag direkt am Empfängertext; genau zwei Nachkommastellen.
    assert _amounts(result, accounts["Girokonto"]) == [Decimal("-29.00"), Decimal("-10.00"), Decimal("-12.00"), Decimal("-10.01")]
    assert _amounts(result, accounts["Visa-Karte"]) == [Decimal("-371.55"), Decimal("-0.31"), Decimal("357.86")]
    assert _amounts(result, accounts["Tagesgeld PLUS"]) == [Decimal("10.00")]
    # Punkt 3 und 4: Datumszeilen und Kontoüberschriften im Text bleiben Buchungstext.
    giro_events = [event for event in result.events if event.cash_movements[0].account_id == accounts["Girokonto"].account_id]
    assert "VISA-KARTE NR. ****1234 SUMME WOCHENABRECHNUNG VISA" in giro_events[0].purpose
    assert "14.03.2013 14.03.2013 4711-B" in giro_events[1].purpose
    assert "Monatliche Gutschrift fuer Ihr Girokonto" in giro_events[1].purpose
    assert "Uebertrag auf Tagesgeld PLUS-Konto" in giro_events[2].purpose
    # Punkt 7: Detailzeilen der Bargeldauszahlung sind Text, keine eigene Buchung.
    assert "EUR 10,00 GEB.EUR 0,01" in giro_events[3].purpose
    # Punkt 6: Kartenabschnitt mit Endziffern; Übersichtssaldo aus der Kontoübersicht.
    card = accounts["Visa-Karte"]
    assert card.account_type.value == AccountType.CREDIT_CARD
    assert card.account_number.value == "1234"
    card_section = next(section for section in result.account_sections if section.account_id == card.account_id)
    assert card_section.card_last_four.value == "1234"
    assert card_section.overview_balance.value == Decimal("-14.00")
    assert card_section.closing_balance.value == Decimal("-14.00")
    for section in result.account_sections:
        assert section.opening_balance.value + sum(
            (movement.amount for event in result.events for movement in event.cash_movements
             if movement.account_id == section.account_id), Decimal()) == section.closing_balance.value


def test_420_booking_over_page_break_keeps_per_page_evidence_and_purpose():
    result = _parse(_column_report())
    accounts = _accounts(result)
    event = [event for event in result.events if event.cash_movements[0].account_id == accounts["Girokonto"].account_id][1]
    evidence = [item for item in result.evidence if item.evidence_id in event.evidence_ids]
    assert [item.page_number for item in evidence] == [1, 2]
    assert all("Kontonummer" not in item.excerpt and "Seite" not in item.excerpt for item in evidence)
    assert "RECHNUNG 4711 VOM" in evidence[1].excerpt
    assert event.cash_movements[0].evidence_ids == event.evidence_ids


def test_420_overview_card_lines_are_balances_not_sections():
    result = _parse(_column_report())
    assert not [issue for issue in result.issues if issue.code == "ACCOUNT_SECTION_UNRECOGNIZED"]
    assert len([account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD]) == 1


def test_420_json_roundtrip_of_column_layout():
    result = _parse(_column_report())
    payload = json.loads(json.dumps(result.to_dict(), default=str))
    normalized = normalize_result_payload(payload)
    assert normalized["events"] == payload["events"]
    assert normalized["account_sections"] == payload["account_sections"]


def _depot_block(name="MUSTER AG O.N."):
    return """Depot
Depotbestand EUR EUR EUR
Bezeichnung Anzahl/Nominal letzter Kurs Währung Kurswert Kaufwert Gewinn/Verlust
Stückzinsen
A1B2C3 2,000 6,54 EUR 13,08 11,64 +1,44
""" + name + """
X9Y8Z7 1,000 0,50 0,50 ----- -----
MUSTER AG BEZUGSRECHT
Gesamtkurswert 13,58 11,64 +1,44
Stückzinsen gesamt 0,00
Gesamtwert 13,58
Steuerübersicht1
Steuerliche Daten EUR
Gewinne/Verluste Sonstige (Verrechnungssaldo) +12,34
Verlustverrechnung Aktien 0,00
"""


def test_420_one_line_depot_layout_in_column_report_is_snapshot():
    pages = _column_report()
    pages[2] = pages[2].replace(HINWEIS, _depot_block() + HINWEIS)
    pages[0] = pages[0].replace("Visa-Karte 1234 -14,00\n", "Depot +13,58\nVisa-Karte 1234 -14,00\n")
    result = _parse(pages)
    assert _errors(result) == []
    snapshot = result.depot_snapshots[0]
    positions = {position.security_id.value: position for position in snapshot.positions}
    assert set(positions) == {"A1B2C3", "X9Y8Z7"}
    assert positions["A1B2C3"].quantity.value == Decimal("2.000")
    assert positions["A1B2C3"].market_value.value == Decimal("13.08")
    assert positions["A1B2C3"].purchase_value.value == Decimal("11.64")
    assert positions["A1B2C3"].gain_loss.value == Decimal("1.44")
    assert positions["A1B2C3"].security_name.value == "MUSTER AG O.N."
    assert positions["X9Y8Z7"].purchase_value.value.__class__.__name__ == "MissingValue"
    assert snapshot.total_value.value == Decimal("13.58")


def test_420_legacy_2008_depot_and_tax_lines_are_not_bookings():
    text = """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 11 per 01.12.2008
Kontoübersicht
Girokonto +90,00
Depot +13,58
Girokonto ec Tages-/Wochenlimit
EUR 1.000,-/EUR 2.000,-
Visa Tageslimit
EUR 1.000,-
Dispositionskredit
EUR 500,-
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +100,00
Auszahlung GAA 04.11.2008 04.11.2008 -10,00
GA NR00001234 BLZ20041133 0
03.11/12.14UHR MUSTERSTADT
EUR 10,00 GEB.EUR 0,00
Neuer Saldo +90,00
""" + _depot_block()
    result = _parse([text])
    assert result.attributes["layout_path"] == "legacy"
    assert _errors(result) == []
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-10.00")]
    assert "EUR 10,00 GEB.EUR 0,00" in result.events[0].purpose
    assert not [account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD]
    snapshot = result.depot_snapshots[0]
    assert {position.security_id.value for position in snapshot.positions} == {"A1B2C3", "X9Y8Z7"}
    assert snapshot.total_value.value == Decimal("13.58")


def test_420_visa_limit_header_lines_and_section_heading_only_at_section_head():
    text = """comdirect
Finanzreport Nr. 5 per 01.06.2017
Kontoübersicht
Girokonto DE00 0000 0000 0000 0000 01 +50,00
Visa-Karte 1234 +0,00
Gesamtsaldo 01.06.2017 +50,00
Girokonto DE00 0000 0000 0000 0000 01
Umsätze EUR
Buchungstag Valuta Vorgang Soll / Haben
Alter Saldo 02.05.2017 +60,00
03.05.2017 03.05.2017 Übertrag / Überweisung -10,00
Uebertrag auf Tagesgeld PLUS-Konto
Neuer Saldo 01.06.2017 +50,00
Visa-Karte 1234 Visa Limit
EUR 1.000/Woche
Verfügungslimit am Geldautomat
EUR 500/Tag
Buchungstag
Valuta
Alter Saldo 02.05.2017 +0,00
Neuer Saldo 01.06.2017 +0,00
"""
    result = _parse([text])
    accounts = _accounts(result)
    assert _errors(result) == []
    assert set(accounts) == {"Girokonto", "Visa-Karte"}
    assert accounts["Visa-Karte"].account_number.value == "1234"
    assert "Uebertrag auf Tagesgeld PLUS-Konto" in result.events[0].purpose
    assert not result.section_unconsumed_lines


def test_420_overview_amount_on_own_line_is_consumed():
    text = """comdirect
Finanzreport Nr. 7 per 03.08.2026
Kontoübersicht
Girokonto DE00 0000 0000 0000 0000 01
+50,00
Tagesgeld PLUS-Konto DE00 0000 0000 0000 0000 02
+100,00
Gesamtsaldo 03.08.2026
+150,00
Girokonto Dispositionskredit 1.500
EUR
Buchungstag
Valuta
Alter Saldo 01.07.2026 +60,00
03.07.2026 03.07.2026 Lastschrift / Belastung -10,00
Neuer Saldo 03.08.2026 +50,00
"""
    result = _parse([text])
    assert _errors(result) == []
    assert not [issue for issue in result.issues if issue.code == "SECTION_UNCONSUMED_AMOUNT"]
    giro = _accounts(result)["Girokonto"]
    section = next(section for section in result.account_sections if section.account_id == giro.account_id)
    assert section.overview_balance.value == Decimal("50.00")


def test_420_plugin_never_raises_on_unlocatable_cross_page_block():
    pages = _column_report()
    # Ein Buchungsblock ohne Betrag über den Seitenwechsel bleibt eine Warnung mit Fundstelle.
    pages[0] = pages[0].replace("-10,00MAX MUSTER\n", "MAX MUSTER\n")
    pages[1] = pages[1].replace("RECHNUNG 4711 VOM\n", "RECHNUNG 4711 VOM\n06.03.2013\n06.03.2013\nÜbertrag/Überweisung\nAB12345678901234/1009\n-10,00MAX MUSTER\n", 1)
    document = PdfDocument("fr420b", "f" * 64, tuple(PdfPage(index + 1, text) for index, text in enumerate(pages)))
    plugin = ComdirectFinanzreportPlugin()
    result = plugin.parse(document, plugin.detect(document)[0])
    assert "HANDLER_EXCEPTION" not in {issue.code for issue in result.issues}


def test_421_card_section_2013_delivers_reference_and_purpose():
    """4.21: Kartenabschnitt 2012–2014 liefert Kartenreferenz und Buchungstext ohne Vorgang und Referenz."""
    result = _parse(_column_report())
    card = _accounts(result)["Visa-Karte"]
    evidence = {item.evidence_id: item for item in result.evidence}
    events = [event for event in result.events if event.cash_movements[0].account_id == card.account_id]
    assert [(event.bank_reference, event.bank_reference_status) for event in events] == [
        ("123456789012345", "RECOGNIZED"), ("123456789012346", "RECOGNIZED"), ("123456789012347", "RECOGNIZED")]
    assert [event.purpose for event in events] == [
        "1 MAIN STREET NEW YORK 400", "1.50% ENTGELT AUSLAND", "SUMME WOCHENABRECHNUNG VISA"]
    for event in events:
        assert [evidence[item].excerpt for item in event.bank_reference_evidence_ids] == [event.bank_reference]
        assert event.purpose_evidence_ids and "\n".join(evidence[item].excerpt for item in event.purpose_evidence_ids).replace("\n", " ") == event.purpose
    # Fremdwährungs- und Kurszeilen bleiben strukturiert, nicht im Buchungstext.
    assert events[0].cash_movements[0].original_amount == Decimal("-503.00")
    assert "Betrag" not in events[0].purpose and "Kurs" not in events[0].purpose
