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

    def test_pure_tax_debit_is_not_listed_as_notice(self):
        """Nutzerwunsch 20.12.2026: reine Steuerlastschrift (abgeleitete Grundlage 0) ohne Betrag nicht als Mitteilung."""
        credit = TaxNoticeEntry("zins", date(YEAR, 2, 27), "CASH_BOOKING", "", (), ("tg",), (), (
            TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("20")),
            TaxComponentValue("other", "gross_income", "EUR", ExactValue("100"), derived=True)))
        debit = TaxNoticeEntry("kest", date(YEAR, 2, 27), "CASH_BOOKING", "", (), ("tg",), (), (
            TaxComponentValue("other", "assessment_basis", "EUR", ExactValue("0"), derived=True),))
        february = tax_analysis(overview((), (credit, debit)), (), None).months[1]
        self.assertEqual([row.event_id for row in february.notices], ["zins"])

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

    def test_stock_losses_stay_in_their_pot(self):
        """V10-431: Ein Überhang an Aktienverlusten mindert weder Zeile 7 noch Zeile 8 (§ 20 Abs. 6 EStG)."""
        totals = (total("other", "assessment_basis", "70", 3),)
        notices = (self._sale("gewinn", "aktie-a", "20"), self._sale("verlust", "aktie-b", "-50"))
        rows = self._rows(totals, notices, frozenset({"aktie-a", "aktie-b"}), self._record(
            ("income_after_loss_offset", "100", 7), ("stock_gains_reported", "0", 8)))
        self.assertEqual((rows["income_after_loss_offset"].portman, rows["stock_gains_reported"].portman), (R(100), R(0)))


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
            "CREATE TABLE positions(event_id, account_id, instrument_id, position_id, currency, amount_decimal);"
            "CREATE TABLE position_cash_types(position_id, movement_type);"
            "CREATE TABLE event_instrument_attributions(event_id, instrument_id);"
            "CREATE TABLE account_identifiers(account_id, identifier_type, value);"
            "CREATE TABLE fund_characteristics(characteristic_id, instrument_id, fund_type, partial_exemption_rate, valid_from,"
            " valid_to, source_document_id, revision);"
            "INSERT INTO positions(event_id,account_id,instrument_id) VALUES('zins','giro',NULL),('aus','depot','fonds'),('alt','depot','fonds');"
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


class PortmanOnlySumTests(unittest.TestCase):
    """Jahressummen je Bank und Jahr (20.12.2026): ohne Bescheinigung nur die selbst berechnete Portman-Summe."""

    @staticmethod
    def _record():
        from portman_v10.application.contracts import AnnualTaxRecord

        return AnnualTaxRecord("portman:s", "", None, "Bank", YEAR, date(YEAR, 1, 1), date(YEAR, 12, 31), None, None, "EUR", ())

    def _rows(self, totals, refunds=None, used=None, **changes):
        from dataclasses import replace

        from portman_v10.application.tax_analysis import portman_sums

        entry = portman_sums(replace(overview(totals), tax_subject_id="s", **changes), self._record(), refunds, frozenset(), used)
        self.assertTrue(entry.portman_only)
        self.assertTrue(all(row.bank is None and not row.differs for row in entry.rows))
        return {row.key: row for row in entry.rows}

    def test_sums_from_notices_with_refund_and_exemption(self):
        rows = self._rows((total("other", "assessment_basis", "100"), total("advance_detail", "assessment_basis", "5"),
                           total("tax", "CAPITAL_GAINS_TAX", "20"), total("advance_tax", "CAPITAL_GAINS_TAX", "1"),
                           total("tax", "SOLIDARITY_SURCHARGE", "1.1")),
                          refunds={"capital_gains_tax": R(3)}, used=R(50))
        self.assertEqual(rows["income_after_loss_offset"].portman, R(105))
        self.assertEqual(rows["capital_gains_tax"].portman, R(18), "Erstattung aus Steuerausgleich abgezogen")
        self.assertEqual(rows["solidarity_surcharge"].portman, R(11, 10))
        self.assertEqual(rows["church_tax"].portman, R(0), "ohne Kirchensteuer-Vorgang belegt 0")
        self.assertEqual(rows["exemption_used"].portman, R(50))
        self.assertEqual(rows["stock_gains_reported"].portman, R(0))
        self.assertNotIn("withheld_total", rows)

    def test_incomplete_or_untaxed_income_stays_unknown(self):
        rows = self._rows((total("other", "assessment_basis", "100", count=2, completeness="incomplete"),
                           total("tax", "CAPITAL_GAINS_TAX", "20")))
        self.assertIsNone(rows["income_after_loss_offset"].portman)
        self.assertIn("unvollständig", rows["income_after_loss_offset"].note)
        self.assertIsNone(rows["exemption_used"].portman)
        untaxed = self._rows((total("tax", "CAPITAL_GAINS_TAX", "20"),), untaxed_income_events=1)
        self.assertIsNone(untaxed["capital_gains_tax"].portman)
        self.assertIn("ohne Steuerangaben", untaxed["capital_gains_tax"].note)

    def test_total_only_tax_gives_sum_row(self):
        from portman_v10.application.tax_analysis import UNSPLIT_TAX_KEY

        rows = self._rows((total(*UNSPLIT_TAX_KEY, "7"), total("tax", "CAPITAL_GAINS_TAX", "3")),
                          refunds={"capital_gains_tax": R(1)})
        self.assertIsNone(rows["capital_gains_tax"].portman)
        self.assertEqual(rows["withheld_total"].portman, R(9))


class GrossInterestBasisTests(unittest.TestCase):
    """Renault-Zinsen (20.12.2026): Bemessungsgrundlage einer brutto gebuchten Inlands-Zinsgutschrift = Gutschrift."""

    def _connection(self):
        import sqlite3
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(
            "CREATE TABLE events(event_id, value_date, booking_date);"
            "CREATE TABLE positions(position_id, event_id, account_id, currency, amount_decimal, instrument_id);"
            "CREATE TABLE position_cash_types(position_id, movement_type);"
            "CREATE TABLE event_components(event_id, component_type, component_subtype, amount_decimal);"
            "CREATE TABLE account_identifiers(account_id, identifier_type, value);"
            "INSERT INTO account_identifiers VALUES('tg','iban','DE00PLATZHALTER1'),('fg','iban','DE00PLATZHALTER2'),"
            "('aus','iban','GB00PLATZHALTER');")
        return connection

    @staticmethod
    def _book(connection, event_id, account, amount, movement, day="2024-02-29", taxes=()):
        connection.execute("INSERT INTO events VALUES(?,?,?)", (event_id, day, day))
        connection.execute("INSERT INTO positions VALUES(?,?,?,'EUR',?,NULL)", (event_id, event_id, account, amount))
        connection.execute("INSERT INTO position_cash_types VALUES(?,?)", (event_id, movement))
        for subtype, value in taxes:
            connection.execute("INSERT INTO event_components VALUES(?,'tax',?,?)", (event_id, subtype, value))

    @staticmethod
    def _derive(connection, event_id, components, day="2024-02-29"):
        from portman_v10.infrastructure.sqlite_store import SQLiteStore
        return SQLiteStore._derive_gross_interest_basis(connection, {"event_id": event_id, "kind": "CASH_BOOKING",
                                                                     "tax_day": day}, components)

    @staticmethod
    def _components(*taxes):
        from portman_v10.application.contracts import TaxComponentValue as V
        return (*(V("tax", subtype, "EUR", ExactValue(value)) for subtype, value in taxes),
                V("other", "assessment_basis", "EUR", None), V("other", "assessment_basis", "EUR", None))

    @staticmethod
    def _basis(components):
        found = [value for value in components if value.subtype == "assessment_basis"]
        return [(value.amount.text if value.amount else None, value.derived) for value in found]

    def test_taxes_booked_as_separate_debits_make_credit_gross(self):
        connection = self._connection()
        taxes = (("CAPITAL_GAINS_TAX", "20"), ("SOLIDARITY_SURCHARGE", "1.1"))
        self._book(connection, "zins", "tg", "100", "INTEREST_CREDIT", taxes=taxes)
        self._book(connection, "kest", "tg", "-20", "TAX_DEBIT")
        self._book(connection, "soli", "tg", "-1.1", "TAX_DEBIT")
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components(*taxes))), [("100", True)])
        # Die Lastschriften selbst sind kein Ertrag.
        self.assertEqual(self._basis(self._derive(connection, "kest", self._components())), [("0", True)])

    def test_gross_income_placeholder_is_filled_for_credit_and_dropped_for_tax_debit(self):
        from portman_v10.application.contracts import TaxComponentValue as V
        connection = self._connection()
        taxes = (("CAPITAL_GAINS_TAX", "20"),)
        self._book(connection, "zins", "tg", "100", "INTEREST_CREDIT", taxes=taxes)
        self._book(connection, "kest", "tg", "-20", "TAX_DEBIT")
        placeholders = (V("other", "gross_income", "EUR", None), V("other", "gross_income", "EUR", None))

        def gross(components):
            return [(value.amount.text if value.amount else None, value.derived) for value in components
                    if value.subtype == "gross_income"]
        self.assertEqual(gross(self._derive(connection, "zins", self._components(*taxes) + placeholders)), [("100", True)])
        self.assertEqual(gross(self._derive(connection, "kest", self._components() + placeholders)), [])

    def test_untaxed_credit_without_debit_is_gross_also_without_placeholders(self):
        connection = self._connection()
        self._book(connection, "zins", "tg", "50", "INTEREST_CREDIT")
        derived = self._derive(connection, "zins", ())
        self.assertEqual(self._basis(derived), [("50", True)])
        self.assertIn(("creditable_foreign_tax", "0"), [(value.subtype, value.amount.text) for value in derived])
        self.assertIn(("gross_income", "50"), [(value.subtype, value.amount.text) for value in derived])

    def test_taxes_withdrawn_individually_from_account_without_iban_make_credit_gross(self):
        """Bank of Scotland (20.12.2026): Festgeld ohne IBAN, Steuern als Abhebung genau ihres Betrags am selben Tag."""
        connection = self._connection()
        taxes = (("CAPITAL_GAINS_TAX", "25"), ("SOLIDARITY_SURCHARGE", "1.37"))
        self._book(connection, "zins", "fest", "100", "INTEREST_CREDIT", taxes=taxes)
        self._book(connection, "kest", "fest", "-25", "WITHDRAWAL")
        self._book(connection, "soli", "fest", "-1.37", "WITHDRAWAL")
        self._book(connection, "netto", "fest", "-73.63", "WITHDRAWAL")
        self._book(connection, "kapital", "fest", "-5000", "WITHDRAWAL")
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components(*taxes))), [("100", True)])

    def test_account_without_iban_needs_german_tax_and_each_tax_withdrawn(self):
        connection = self._connection()
        self._book(connection, "zins", "fest", "100", "INTEREST_CREDIT")  # keine KapESt: Inland nicht belegt
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components())), [(None, False), (None, False)])
        connection = self._connection()
        taxes = (("CAPITAL_GAINS_TAX", "25"), ("SOLIDARITY_SURCHARGE", "1.37"))
        self._book(connection, "zins", "fest", "100", "INTEREST_CREDIT", taxes=taxes)
        self._book(connection, "kest", "fest", "-25", "WITHDRAWAL")  # Soli nicht abgebucht → Gutschrift könnte netto sein
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components(*taxes))), [(None, False), (None, False)])

    def test_tax_debit_row_has_note_and_account_ids(self):
        """Steuermitteilungen (20.12.2026): reine Steuerlastschrift mit Hinweis statt leerer Zeile; Konten für das Institut."""
        from datetime import date

        from portman_v10.application.contracts import TaxComponentValue as V, TaxNoticeEntry
        from portman_v10.application.tax_analysis import _notice

        debit = TaxNoticeEntry("kest", date(2026, 2, 27), "CASH_BOOKING", "", (), ("tg",), (),
                               (V("other", "assessment_basis", "EUR", ExactValue("0"), derived=True),))
        row = _notice(debit)
        self.assertEqual((row.account_ids, row.note), (("tg",), "Steuerlastschrift: Steuer beim Zinsabschluss desselben Tages gezählt"))
        credit = TaxNoticeEntry("zins", date(2026, 2, 27), "CASH_BOOKING", "", (), ("tg",), (),
                                (V("other", "assessment_basis", "EUR", ExactValue("0")),))
        self.assertIsNone(_notice(credit).note, "nur bei abgeleiteter Grundlage 0")

    def test_fixed_deposit_debits_with_own_taxes_do_not_count_against_credit(self):
        connection = self._connection()
        self._book(connection, "zins", "fg", "300", "INTEREST_CREDIT", "2024-12-30")
        self._book(connection, "kest", "fg", "-75", "TAX_DEBIT", "2024-12-30", (("CAPITAL_GAINS_TAX", "75"),))
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components(), "2024-12-30")), [("300", True)])

    def test_reversal_of_credit_is_negative_basis_but_other_interest_debit_is_not(self):
        connection = self._connection()
        self._book(connection, "zins", "tg", "5", "INTEREST_CREDIT", "2022-07-29")
        self._book(connection, "storno", "tg", "-5", "INTEREST_DEBIT", "2022-08-05")
        self.assertEqual(self._basis(self._derive(connection, "storno", (), "2022-08-05")), [("-5", True)])
        self._book(connection, "soll", "tg", "-3", "INTEREST_DEBIT", "2022-08-31")  # kein passender Zins → kein Storno
        self.assertEqual(self._derive(connection, "soll", (), "2022-08-31"), ())

    def test_tax_refund_is_no_income(self):
        connection = self._connection()
        self._book(connection, "erstattung", "tg", "3", "TAX_REFUND", taxes=(("CAPITAL_GAINS_TAX", "-3"),))
        self.assertEqual(self._basis(self._derive(connection, "erstattung", self._components(("CAPITAL_GAINS_TAX", "-3")))),
                         [("0", True)])

    def test_net_credit_or_unexplained_debit_or_foreign_account_stays_unknown(self):
        connection = self._connection()
        taxes = (("CAPITAL_GAINS_TAX", "12"),)
        self._book(connection, "netto", "tg", "80", "INTEREST_CREDIT", taxes=taxes)  # Steuer schon abgezogen
        self.assertEqual(self._basis(self._derive(connection, "netto", self._components(*taxes))), [(None, False)] * 2)
        connection = self._connection()
        self._book(connection, "zins", "tg", "50", "INTEREST_CREDIT")
        self._book(connection, "offen", "tg", "-5", "TAX_DEBIT")  # Steuer ohne Zuordnung → Gutschrift evtl. netto
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components())), [(None, False)] * 2)
        connection = self._connection()
        self._book(connection, "zins", "aus", "50", "INTEREST_CREDIT")
        self.assertEqual(self._basis(self._derive(connection, "zins", self._components())), [(None, False)] * 2)
