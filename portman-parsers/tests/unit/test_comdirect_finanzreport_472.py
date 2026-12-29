"""Parserauftrag 4.72: comdirect-Finanzreport im Zellenlayout (ab Dezember 2026).

Der neue PDF-Erzeuger setzt jede Tabellenzelle in eine eigene Textzeile: Kontoname,
IBAN und Saldo untereinander, Saldodatum unter "Alter/Neuer Saldo", je Buchung
Buchungstag, Betrag und Valuta untereinander, Depotwerte vor der Bezeichnung.
Die Seitenfüße tragen das Druckdatum, das Deckblatt den Stichtag.

Alle Daten sind synthetisch: Platzhalternamen, Nullen-IBANs und erfundene Beträge.
"""
from decimal import Decimal

from portman_parsers.api import PdfDocument, PdfPage
from portman_parsers.registry import default_registry

COVER = """Finanzreport Nr. 11 per 01.12.2026
Sehr geehrte Kundin, sehr geehrter Kunde,
comdirect, 25449 Quickborn
Kundennummer:
000 0000001
02.12.2026
"""
TABLE_HEAD = """Buchungstag
Vorgang
Auftraggeber/Empfänger
Buchungstext
Ausgang
Valuta
Referenz
IBAN/BIC
Eingang
"""
FOOTER = """Finanzreport Nr. 11 per 02.12.2026 - Seite {page}
Kundennummer 000 0000001
"""
OVERVIEW = """Kontoübersicht
Ihre aktuellen Salden
IBAN
Saldo in EUR
Girokonto
DE00 0000 0000 0000 0000 01
+1.000,00
Verrechnungskonto
DE00 0000 0000 0000 0000 03
+50,00
Depot
+1.500,00
Gesamtsaldo
{total_date}
+2.550,00
"""
GIRO_START = """Girokonto
Dispositionskredit 1.000 EUR
""" + TABLE_HEAD + """Alter Saldo
03.11.2026
+1.100,00
04.11.2026
-20,00
04.11.2026
Lastschrift /
Belastung
1A2B3C4D5E6F
ABCD/12345
Muster GmbH
Rechnung 4711
15.10.2026
End-to-End-Ref.:
nicht angegeben
"""
GIRO_END_AND_SETTLEMENT = TABLE_HEAD + """05.11.2026
-80,00
05.11.2026
Übertrag /
Überweisung
2B3C4D5E6F7G
BCDE/1
Max Muster
Uebertrag auf Verrechnungskonto
Neuer Saldo
01.12.2026
+1.000,00
Verrechnungskonto
""" + TABLE_HEAD + """Alter Saldo
03.11.2026
-30,00
05.11.2026
+80,00
05.11.2026
Übertrag /
Überweisung
3C4D5E6F7G8H
CDEF/2
Max Muster
Uebertrag auf Verrechnungskonto
Neuer Saldo
01.12.2026
+50,00
"""
DEPOT = """Depot
Depotbestand
EUR
EUR
EUR
WKN / Verwahrart
Anzahl / Nominal
letzter
Währung
Kurswert
Kaufwert
Gewinn / Verlust
Bezeichnung
Kurs
Stückzinsen
A0TEST / Girosammelverwahrung
10,000
100,000
EUR
1.000,00
900,00
+100,00
TEST EUR ETF
+0,00
A1TEST / Wertpapierrechnung
5,000
100,000
EUR
500,00
520,00
-20,00
Irland über AKV
+0,00
TEST WORLD ETF
Gesamtkurswert
1.500,00
1.420,00
+80,00
Stückzinsen gesamt
+0,00
Gesamtwert
1.500,00
"""


def _parse(*, total_date="01.12.2026", depot=True):
    pages = [COVER,
             OVERVIEW.format(total_date=total_date) + GIRO_START + FOOTER.format(page=2),
             GIRO_END_AND_SETTLEMENT + FOOTER.format(page=3)]
    if depot:
        pages.append(DEPOT + FOOTER.format(page=4))
    document = PdfDocument("fr472", "c" * 64, tuple(PdfPage(index + 1, text) for index, text in enumerate(pages)))
    registry = default_registry()
    return registry.parse(document, registry.select(document))


def _accounts(result):
    return {account.account_name.value: account for account in result.accounts}


def _events(result, account):
    return [event for event in result.events
            if event.cash_movements and event.cash_movements[0].account_id == account.account_id]


def test_split_layout_reads_accounts_bookings_and_balances_4_72():
    result = _parse()
    accounts = _accounts(result)
    assert set(accounts) == {"Girokonto", "Verrechnungskonto"}
    assert accounts["Girokonto"].iban.value == "DE00000000000000000001"
    assert accounts["Girokonto"].attributes["overview_balance"].value == Decimal("1000.00")
    giro = _events(result, accounts["Girokonto"])
    settlement = _events(result, accounts["Verrechnungskonto"])
    assert [event.cash_movements[0].amount for event in giro] == [Decimal("-20.00"), Decimal("-80.00")]
    assert [event.cash_movements[0].amount for event in settlement] == [Decimal("80.00")]
    # Betrag zwischen Buchungstag und Valuta; eine Datumszeile im Buchungstext beginnt keine Buchung.
    assert [str(event.value_date) for event in giro] == ["2026-11-04", "2026-11-05"]
    booking_text = {item.evidence_id: item.excerpt for item in result.evidence}[giro[0].evidence_ids[0]]
    assert "15.10.2026" in booking_text and "-80,00" not in booking_text
    assert all(event.bank_reference_status == "RECOGNIZED" for event in result.events)
    assert "ABCD/12345" in giro[0].bank_reference.replace(" ", "")
    balances = {(balance.account_id, balance.balance_type.value): balance.amount.value for balance in result.account_balances}
    assert balances[(accounts["Girokonto"].account_id, "opening")] == Decimal("1100.00")
    assert balances[(accounts["Girokonto"].account_id, "closing")] == Decimal("1000.00")
    assert balances[(accounts["Verrechnungskonto"].account_id, "closing")] == Decimal("50.00")
    assert not [issue.code for issue in result.issues if issue.severity.value == "ERROR"]
    assert not [issue.code for issue in result.issues if issue.code in {"ACCOUNT_IBAN_UNRESOLVED", "INCOMPLETE_BOOKING"}]


def test_split_layout_reads_depot_positions_and_cover_date_4_72():
    result = _parse()
    assert result.attributes["report_date"] == "01.12.2026"
    (snapshot,) = result.depot_snapshots
    assert str(snapshot.as_of.value) == "2026-12-01"
    assert snapshot.total_value.value == Decimal("1500.00")
    assert snapshot.completeness.value.value == "COMPLETE"
    first, second = snapshot.positions
    assert (first.security_id.value, first.quantity.value, first.price.value, first.market_value.value) == (
        "A0TEST", Decimal("10.000"), Decimal("100.000"), Decimal("1000.00"))
    # 4.75: gedruckte Kurswährung mit derselben Herkunft wie der Kurs.
    assert first.price_currency.value == "EUR"
    assert first.price_currency.evidence_ids == first.price.evidence_ids
    assert first.security_name.value == "TEST EUR ETF"
    assert (first.purchase_value.value, first.gain_loss.value, first.accrued_interest.value) == (
        Decimal("900.00"), Decimal("100.00"), Decimal("0.00"))
    # Bezeichnung nach den Stückzinsen und AKV-Hinweis: gleiche Zuordnung.
    assert second.security_name.value == "TEST WORLD ETF"
    assert (second.purchase_value.value, second.gain_loss.value) == (Decimal("520.00"), Decimal("-20.00"))
    assert second.custody_type.value == "Wertpapierrechnung"
    evidence = {item.evidence_id: item for item in result.evidence}
    assert evidence[first.quantity.evidence_ids[0]].excerpt == "10,000\n100,000\nEUR\n1.000,00"
    assert evidence[first.security_name.evidence_ids[0]].excerpt == "TEST EUR ETF"
    assert not [issue.code for issue in result.issues if issue.code.startswith("DEPOT_")]


def test_split_layout_print_date_is_no_report_date_without_matching_total_4_72():
    result = _parse(total_date="30.11.2026", depot=False)
    assert result.attributes["report_date"] != "02.12.2026"
    assert result.attributes["report_date"] != "01.12.2026"
