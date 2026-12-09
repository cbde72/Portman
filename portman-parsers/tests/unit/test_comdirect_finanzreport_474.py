"""Parserauftrag 4.74: Alter Saldo ohne Datum im Altlayout (2007 bis September 2009).

Der Altreport druckt "Alter Saldo +100,00" ohne Datum. Der Saldo steht vor allen Buchungen des Abschnitts,
sein Datum ist aber nicht belegt und bleibt unbekannt (nicht der Reportstichtag). Der Neue Saldo gilt per
Reportstichtag. Alle Daten sind synthetisch.
"""
from datetime import date
from decimal import Decimal

from portman_parsers.api import MissingValue, PdfDocument, PdfPage
from portman_parsers.registry import default_registry

LEGACY = """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 1 per 01.02.2007
Kontoübersicht
Girokonto +90,00
Girokonto ec Tages-/Wochenlimit
EUR 1.000,-/EUR 2.000,-
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo {opening}
Auszahlung GAA 23.01.2007 23.01.2007 -10,00
GA NR00001234 BLZ20041133 0
Neuer Saldo +90,00
"""


def _parse(text):
    document = PdfDocument("fr474", "e" * 64, (PdfPage(1, text),))
    registry = default_registry()
    return registry.parse(document, registry.select(document))


def _balances(result):
    return {balance.balance_type.value: (balance.as_of.value, balance.amount.value) for balance in result.account_balances}


def test_474_undated_opening_balance_has_unknown_date_and_closing_keeps_report_date():
    result = _parse(LEGACY.format(opening="+100,00"))
    assert result.attributes["layout_path"] == "legacy"
    assert not [issue for issue in result.issues if issue.severity.value == "ERROR"]
    balances = _balances(result)
    assert isinstance(balances["opening"][0], MissingValue)
    assert balances["opening"][1] == Decimal("100.00")
    assert balances["closing"] == (date(2007, 2, 1), Decimal("90.00"))
    section, = result.account_sections
    assert isinstance(section.opening_date.value, MissingValue)
    assert section.opening_balance.value == Decimal("100.00")


def test_474_printed_opening_date_in_legacy_layout_is_kept():
    result = _parse(LEGACY.format(opening="02.01.2007 +100,00"))
    assert _balances(result)["opening"] == (date(2007, 1, 2), Decimal("100.00"))
