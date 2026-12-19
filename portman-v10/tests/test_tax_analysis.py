"""Reiter Steuern im Kern (10. Dezember 2026): Summen, Status, Freistellung, Monate, Arten, Wertpapiere, Hinweise."""
from datetime import date
import unittest

from portman_v10.application.contracts import (ExemptionOrder, TaxByInstrument, TaxCheck, TaxComponentTotal,
                                               TaxComponentValue, TaxInstrumentRow, TaxMonthTotal, TaxNoticeEntry,
                                               TaxSummary, TaxYearOverview)
from portman_v10.application.tax_analysis import WITHHELD_KEYS, combine, tax_analysis
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue

YEAR = 2026


def total(ctype, subtype, amount, count=1, completeness="complete", currency="EUR"):
    return TaxComponentTotal(ctype, subtype, currency, ExactValue(amount) if amount is not None else None, count, completeness)


def summary(subject, order, used, available, bank=None):
    return TaxSummary(subject, YEAR, ExemptionOrder(subject, YEAR, date(YEAR, 1, 1), None, ExactValue(order), 1) if order else None,
                      (), ExactValue(used) if used is not None else None, ExactValue(available) if available is not None else None,
                      None, "complete", 1, bank_available=ExactValue(bank) if bank else None)


def overview(totals=(), notices=(), months=(), checks=()):
    return TaxYearOverview(YEAR, None, totals, notices, (), False, 9, checks=checks, months=months)


class CombineTests(unittest.TestCase):
    def test_status_rules(self):
        self.assertEqual(combine((), WITHHELD_KEYS).status, None)
        result = combine((total("tax", "CAPITAL_GAINS_TAX", "100"), total("tax", "SOLIDARITY_SURCHARGE", "5.5")), WITHHELD_KEYS)
        self.assertEqual((result.amount, result.status, result.count), (R(211, 2), "complete", 2))
        result = combine((total("tax", "CAPITAL_GAINS_TAX", "100"),
                          total("tax", "CHURCH_TAX", None, 1, "unknown")), WITHHELD_KEYS)
        self.assertEqual((result.amount, result.status), (R(100), "incomplete"), "Teilsumme der bekannten Beträge")
        result = combine((total("tax", "CHURCH_TAX", None, 1, "unknown"),), WITHHELD_KEYS)
        self.assertEqual((result.amount, result.status), (None, "unknown"), "unbekannt, nie 0")
        result = combine((total("tax", "CAPITAL_GAINS_TAX", "7", currency="USD"),), WITHHELD_KEYS)
        self.assertIsNone(result.status, "nur EUR")


class TaxAnalysisTests(unittest.TestCase):
    def test_orders_ratio_sums_and_bank_difference(self):
        result = tax_analysis(overview(), (summary("a", "1000", "1200", "0", bank="10"), summary("b", "500", "100", "400")), None)
        first, second = result.orders
        self.assertEqual((first.used_ratio, first.bank_differs), (R(1), True), "Quote auf 100 % begrenzt")
        self.assertEqual((second.used_ratio, second.bank_differs), (R(1, 5), False))
        self.assertEqual((result.exemption_used, result.exemption_order), (R(1300), R(1500)))
        result = tax_analysis(overview(), (summary("a", "1000", "200", "800"), summary("b", None, None, None)), None)
        self.assertEqual((result.exemption_used, result.exemption_order), (None, None), "ein unbekannter Wert → keine Summe")
        self.assertIsNone(result.orders[1].used_ratio)

    def test_months_notices_kinds_and_currencies(self):
        notice = TaxNoticeEntry("ev-1", date(YEAR, 3, 15), "DIVIDEND", "Dividende", ("i1",), ("d1",), (), (
            TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("100")),
            TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("20")),
            TaxComponentValue("tax", "SOLIDARITY_SURCHARGE", "EUR", None),
            TaxComponentValue("tax", "CHURCH_TAX", "EUR", ExactValue("0"), derived=True)))
        months = (TaxMonthTotal(3, (total("tax", "CAPITAL_GAINS_TAX", "120"), total("other", "gross_income", "400"))),)
        totals = (total("tax", "CAPITAL_GAINS_TAX", "120"), total("tax", "TOTAL_WITHHOLDING", "120"),
                  total("tax", "SPECIAL_LEVY", "1"), total("tax", "WITHHOLDING_TAX", "3", currency="USD"),
                  total("advance_tax", "CAPITAL_GAINS_TAX", "12.5"))
        result = tax_analysis(overview(totals, (notice,), months), (), None)
        self.assertEqual(len(result.months), 12)
        self.assertEqual([month.month for month in result.months if month.has_data], [3])
        march = result.months[2]
        self.assertEqual((march.withheld.amount, march.columns[0].amount, march.columns[1].status), (R(120), R(400), None))
        (row,) = march.notices
        self.assertEqual([(part.present, part.amount, part.derived) for part in row.parts],
                         [(True, R(120), False), (True, None, False), (True, R(0), True)])
        self.assertEqual([(kind.component_type, kind.subtype) for kind in result.kinds],
                         [("tax", "CAPITAL_GAINS_TAX"), ("advance_tax", "CAPITAL_GAINS_TAX"), ("tax", "SPECIAL_LEVY")],
                         "TOTAL_WITHHOLDING und Fremdwährung nicht als Art in EUR")
        self.assertEqual(result.foreign_currencies, ("USD",))
        self.assertEqual((result.withheld.amount, result.advance_tax.amount), (R(120), R(25, 2)))

    def test_instruments_sorted_by_withheld_tax_and_open_checks_first(self):
        rows = (TaxInstrumentRow("none", None, (total("tax", "CAPITAL_GAINS_TAX", "500"),), 1, 0),
                TaxInstrumentRow("instrument", "small", (total("tax", "CAPITAL_GAINS_TAX", "20"),), 1, 0),
                TaxInstrumentRow("instrument", "unknown", (total("tax", "CAPITAL_GAINS_TAX", None, 1, "unknown"),), 1, 0),
                TaxInstrumentRow("instrument", "big", (total("tax", "CAPITAL_GAINS_TAX", "80"),
                                                       total("advance_tax", "CHURCH_TAX", "1")), 2, 1))
        checks = (TaxCheck("explained", None, "erklärt"), TaxCheck("gap", None, "Lücke"), TaxCheck("booking_mismatch", None, "x"))
        result = tax_analysis(overview(checks=checks), (), TaxByInstrument(YEAR, None, rows, 9))
        self.assertEqual([row.instrument_id for row in result.by_instrument], ["big", "small", "unknown", None])
        big = result.by_instrument[0]
        self.assertEqual((big.withheld.amount, big.advance.amount, big.count), (R(80), R(1), 3))
        self.assertEqual([check.kind for check in result.checks], ["gap", "booking_mismatch", "explained"])
        self.assertEqual(result.open_check_count, 2)


class IncomeAndStockGainBankSumTests(unittest.TestCase):
    """18.12.2026: Zeile 7 (Bemessungsgrundlagen inkl. Vorabpauschale), Zeile 8 (Aktienverkäufe) und Zeile 40 laut Portman."""

    @staticmethod
    def _record(*values):
        from portman_v10.application.contracts import AnnualTaxRecord, AnnualTaxValueRecord

        return AnnualTaxRecord("r", "i", None, "baader", YEAR, date(YEAR, 1, 1), date(YEAR, 12, 31), "d", None, "EUR",
                               tuple(AnnualTaxValueRecord(key, ExactValue(amount), key, line) for key, amount, line in values))

    @staticmethod
    def _sale(event_id, instrument_id, basis):
        from portman_v10.application.contracts import TaxComponentValue, TaxNoticeEntry

        components = (TaxComponentValue("other", "assessment_basis", "EUR", ExactValue(basis)),) if basis is not None else ()
        return TaxNoticeEntry(event_id, date(YEAR, 5, 1), "SELL", "", (instrument_id,), ("d",), (), components)

    def _rows(self, totals, notices, stock_ids, record):
        from dataclasses import replace

        from portman_v10.application.tax_analysis import bank_sums

        rows, = (entry.rows for entry in bank_sums(replace(overview(totals, notices), tax_subject_id="s"), (record,),
                                                     stock_instrument_ids=stock_ids))
        return {row.key: row for row in rows}

    def test_income_stock_gains_and_credited_foreign_tax_are_compared(self):
        totals = (total("other", "assessment_basis", "723.49", 3), total("advance_detail", "assessment_basis", "6.99", 2),
                  total("other", "creditable_foreign_tax", "4.63", 3))
        notices = (self._sale("gewinn", "aktie-a", "559.2"), self._sale("verlust", "aktie-b", "-60.58"),
                   self._sale("fonds", "etf", "100"))
        rows = self._rows(totals, notices, frozenset({"aktie-a", "aktie-b"}), self._record(
            ("income_after_loss_offset", "730.48", 7), ("stock_gains_reported", "498.62", 8), ("credited_foreign_tax", "4.63", 40)))
        self.assertEqual(rows["income_after_loss_offset"].portman, R.from_decimal("730.48"), "Abrechnungen + Vorabpauschalen")
        self.assertEqual(rows["stock_gains_reported"].portman, R.from_decimal("498.62"), "Gewinne und Verluste, ohne Fondsverkauf")
        self.assertEqual(rows["credited_foreign_tax"].portman, R.from_decimal("4.63"))
        self.assertFalse(any(row.differs for row in rows.values()))

    def test_stock_sale_without_basis_or_unknown_asset_classes_stay_unknown(self):
        record = self._record(("stock_gains_reported", "10", 8))
        notices = (self._sale("ohne", "aktie-a", None),)
        self.assertIsNone(self._rows((), notices, frozenset({"aktie-a"}), record)["stock_gains_reported"].portman)
        self.assertIsNone(self._rows((), notices, None, record)["stock_gains_reported"].portman)
        row = self._rows((), (), frozenset(), record)["stock_gains_reported"]
        self.assertEqual((row.portman, row.differs), (R(0), True), "kein Aktienverkauf im Depot → 0, Abweichung sichtbar")


if __name__ == "__main__":
    unittest.main()


class CustomerLevelBankSumTests(unittest.TestCase):
    """P5 (14.12.2026): Bescheinigung je Kunde (ohne Depot) im Abgleich des Steuerbezugs."""

    @staticmethod
    def _record(covers, customer="1234567"):
        from portman_v10.application.contracts import AnnualTaxRecord, AnnualTaxValueRecord

        return AnnualTaxRecord("r", "i", None, "renault", YEAR, date(YEAR, 1, 1), date(YEAR, 12, 31), None, None, "EUR",
                               (AnnualTaxValueRecord("capital_gains_tax", ExactValue("25"), "Kapitalertragsteuer", 37),),
                               customer, covers)

    def _rows(self, totals, *records):
        from dataclasses import replace

        from portman_v10.application.tax_analysis import bank_sums

        return [row for entry in bank_sums(replace(overview(totals), tax_subject_id="s"), records) for row in entry.rows]

    def test_covering_certificate_is_compared_against_complete_sum(self):
        row, = self._rows((total("tax", "CAPITAL_GAINS_TAX", "20"),), self._record(True))
        self.assertEqual((row.portman, row.differs), (R(20), True))

    def test_missing_tax_component_is_unknown_not_zero(self):
        row, = self._rows((), self._record(True))
        self.assertIsNone(row.portman, "Steuer als eigene Kontobuchung möglich → keine Scheinabweichung")

    def test_partial_customer_certificate_does_not_block_depot_comparison(self):
        """Prüfbefund M3: teilabdeckende Bescheinigung je Kunde sperrt den Abgleich der Depot-Jahressumme nicht."""
        from dataclasses import replace

        depot = replace(self._record(False), record_id="depot", depot_account_id="d", customer_reference=None)
        partial = replace(self._record(False), record_id="kunde")
        taxes = (total("tax", "CAPITAL_GAINS_TAX", "25"),)
        self.assertEqual(self._rows(taxes, depot)[0].portman, R(25))
        rows = self._rows(taxes, depot, partial)
        self.assertEqual([row.portman for row in rows], [R(25), None])

    def test_partial_cover_or_two_customers_are_not_compared(self):
        taxes = (total("tax", "CAPITAL_GAINS_TAX", "25"),)
        self.assertIsNone(self._rows(taxes, self._record(False))[0].portman)
        self.assertTrue(all(row.portman is None for row in self._rows(taxes, self._record(True), self._record(True, "7654321"))))


class PrintedRateConversionTests(unittest.TestCase):
    """Nutzerentscheidung 19.12.2026 („Kurs vom Beleg“): Fremdwährungs-Steuerdetails einer Buchung mit gedrucktem Kurs."""

    def test_gross_in_fund_currency_is_converted_with_the_printed_rate_and_rate_is_dropped(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        from portman_v10.infrastructure.sqlite_store import _convert_with_printed_rate
        result = _convert_with_printed_rate((
            V("other", "printed_exchange_rate", "USD", ExactValue("1.25")),
            V("other", "gross_income", "USD", ExactValue("10.01")),
            V("other", "assessment_basis", "USD", None),
            V("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("1")),
        ))
        self.assertEqual([(v.subtype, v.currency, v.amount and v.amount.text, v.derived) for v in result], [
            ("gross_income", "EUR", "8.01", True),  # 10,01 ÷ 1,25 = 8,008 → 8,01
            ("assessment_basis", "EUR", None, False),  # unbekannt bleibt unbekannt
            ("CAPITAL_GAINS_TAX", "EUR", "1", False)])

    def test_without_or_with_two_rates_nothing_is_converted(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        from portman_v10.infrastructure.sqlite_store import _convert_with_printed_rate
        gross = V("other", "gross_income", "USD", ExactValue("10"))
        self.assertEqual(_convert_with_printed_rate((gross,)), (gross,))
        two = _convert_with_printed_rate((V("other", "printed_exchange_rate", "USD", ExactValue("1.2")),
                                          V("other", "printed_exchange_rate", "USD", ExactValue("1.3")), gross))
        self.assertEqual(two, (gross,))


class DerivedBasesTests(unittest.TestCase):
    """Jahressummen-Abgleich 19.12.2026: Inlandszins ohne ausländische Steuer, Fonds-Bemessungsgrundlage aus der Teilfreistellung."""

    def _connection(self):
        import sqlite3
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(
            "CREATE TABLE positions(event_id, account_id, instrument_id);"
            "CREATE TABLE event_instrument_attributions(event_id, instrument_id);"
            "CREATE TABLE account_identifiers(account_id, identifier_type, value);"
            "CREATE TABLE fund_characteristics(characteristic_id, instrument_id, fund_type, partial_exemption_rate, valid_from,"
            " valid_to, source_document_id, revision);"
            "INSERT INTO positions VALUES('zins','giro',NULL),('aus','depot','fonds'),('alt','depot','fonds');"
            "INSERT INTO account_identifiers VALUES('giro','iban','DE00PLATZHALTER');"
            "INSERT INTO fund_characteristics VALUES('c','fonds','equity','0.3','2018-01-01',NULL,NULL,1);")
        return connection

    def _derive(self, event_id, kind, day, components):
        from portman_v10.infrastructure.sqlite_store import SQLiteStore
        return SQLiteStore._derive_domestic_and_fund_bases(SQLiteStore.__new__(SQLiteStore), self._connection(),
                                                           {"event_id": event_id, "kind": kind, "tax_day": day}, components)

    def test_domestic_interest_has_no_creditable_foreign_tax(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        (value,) = self._derive("zins", "CASH_BOOKING", "2024-12-31", (V("other", "creditable_foreign_tax", "EUR", None),))
        self.assertEqual((value.amount.text, value.derived), ("0", True))

    def test_fund_distribution_basis_is_gross_times_one_minus_partial_exemption(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        components = (V("other", "gross_income", "EUR", ExactValue("10.01")), V("other", "assessment_basis", "EUR", None))
        derived = self._derive("aus", "DIVIDEND", "2023-02-24", components)
        self.assertEqual((derived[1].amount.text, derived[1].derived), ("7.007", True))  # exakt, ohne Rundung
        # Vor 2018 (altes Investmentsteuerrecht) kein Satz hinterlegt → bleibt unbekannt.
        self.assertIsNone(self._derive("alt", "DIVIDEND", "2016-02-19", components)[1].amount)

    def test_fund_distribution_since_2018_has_no_creditable_foreign_tax(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        (value,) = self._derive("aus", "DIVIDEND", "2023-02-24", (V("other", "creditable_foreign_tax", "EUR", None),))
        self.assertEqual((value.amount.text, value.derived), ("0", True))
        (old,) = self._derive("alt", "DIVIDEND", "2016-02-19", (V("other", "creditable_foreign_tax", "EUR", None),))
        self.assertIsNone(old.amount)

    def test_income_line_is_compared_even_if_documents_only_name_the_total_tax(self):
        from types import SimpleNamespace
        from portman_v10.application import tax_analysis as module
        from portman_v10.application.contracts import TaxComponentTotal
        totals = (TaxComponentTotal("other", "assessment_basis", "EUR", ExactValue("5"), 1, "complete"),
                  TaxComponentTotal(*module.UNSPLIT_TAX_KEY, "EUR", ExactValue("1"), 1, "complete"))
        overview = SimpleNamespace(totals=totals, notices=(), tax_subject_id="s", truncated=False)
        record = SimpleNamespace(depot_account_id="d", customer_reference=None, currency="EUR", period_start=None, values=(
            SimpleNamespace(key="income_after_loss_offset", amount=ExactValue("5"), label="Kapitalerträge", form_line=7),
            SimpleNamespace(key="capital_gains_tax", amount=ExactValue("1"), label="KapESt", form_line=None)))
        income, tax = module.bank_sums(overview, (record,))[0].rows
        self.assertEqual(income.portman, R(5))
        self.assertIsNone(tax.portman)

    def test_rounding_of_derived_bases_is_explained_up_to_one_cent_per_distribution(self):
        from types import SimpleNamespace
        from portman_v10.application.contracts import TaxComponentValue as V
        from portman_v10.application.tax_analysis import _explain
        notices = tuple(SimpleNamespace(components=(V("other", "assessment_basis", "EUR", ExactValue("1"), derived=True),))
                        for _ in range(2))
        overview = SimpleNamespace(notices=notices)
        record = SimpleNamespace(period_start=None)
        _portman, note, explained = _explain(overview, record, "income_after_loss_offset", R(1000, 100), R(10015, 1000))
        self.assertTrue(explained)
        self.assertIn("Rundung", note)
        self.assertFalse(_explain(overview, record, "income_after_loss_offset", R(1000, 100), R(1003, 100))[2])
