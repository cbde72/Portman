"""comdirect-Steuerabgleich (19.12.2026): Steuermitteilungen ohne eigene Ertragsbuchung zählen im Steuerjahr.

Fiktiver Verkauf ohne Stundung, dessen Storno und die Thesaurierung inländischer Fonds belegen Kapitalerträge, ohne dass eine
Ertragsbuchung existiert. Synthetische Belege; keine echten Depot- oder Kontodaten."""
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountIdentifier, AccountInput, AnnualTaxRecord, AnnualTaxValueRecord,
                                               CommitImport, DocumentUpload, ImportStart, InstrumentInput, TaxYearOverview)
from portman_v10.application.tax_analysis import bank_sums
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf

SALE = "Fiktiver Verkauf Investmentfonds ohne Stundung w. Umwandl. vom 25.01.2023"
REVERSAL = "Storno - " + SALE


def sale_notice(treatment: str, basis: str, tax: str = "0,00", soli: str = "0,00", day: str = "25.01.2023") -> str:
    return ("comdirect\nDatum: 26.01.2023\nDepotnummer: 123456\n"
            f"Steuerliche Behandlung: {treatment}\n"
            "Stk. -10,000 Muster Aktienfonds , WKN / ISIN: A1JX52 / LU0274208692\nZu Ihren Gunsten vor Steuern: EUR 0,00\n"
            f"Steuerbemessungsgrundlage vor Verlustverrechnung (1) EUR {basis}\n"
            f"Kapitalertragsteuer EUR {tax}\nSolidaritätszuschlag EUR {soli}\nKirchensteuer EUR 0,00\n"
            f"Zu Ihren Lasten nach Steuern: EUR {tax}\n"
            f"Die Belastung erfolgt mit Valuta {day} auf Konto EUR mit der IBAN DE00000000000000000001\n")


def deferred_notice() -> str:
    return ("comdirect\nSteuerliche Behandlung: Fiktiver Verkauf Investmentfonds w. Investmentsteuerref.\n"
            "Stk. -10,000 Muster Aktienfonds , WKN / ISIN: A1JX52 / LU0274208692\n"
            "Depotnummer: 123456\nZu Ihren Gunsten vor Steuern:\nEUR 0,00\n"
            "Gestundete Steuerbemessungsgrundlage (1)\nEUR 123,45\n"
            "Kapitalertragsteuer\nEUR 0,00\nSolidaritätszuschlag\nEUR 0,00\nKirchensteuer\nEUR 0,00\n"
            "Zu Ihren Gunsten nach Steuern:\nEUR 0,00\n"
            "fiktiver Veräußerungserlös aus Anschaffungsvorgängen\nfiktives Veräußerungsergebnis\n")


def accumulation_notice(basis: str) -> str:
    return ("comdirect\nDatum: 15.01.2018\nDepotnummer: 123456\n"
            "Steuerliche Behandlung: Inländische Investment-Thesaurierung vom 31.12.2017\n"
            "Stk. 10,000 Muster Inlandsfonds , WKN / ISIN: A0H074 / DE000A0H0744\n"
            "Zu Ihren Gunsten vor Steuern: EUR 0,50\n"
            "davon durch die Kapitalanlagegesellschaft bereitgestellte Mittel (20) EUR 0,50\n"
            f"Steuerbemessungsgrundlage vor Verlustverrechnung EUR {basis}\n"
            f"in Anspruch genommener Freistellungsauftrag EUR {basis}\n"
            "Steuerbemessungsgrundlage nach Verlustverrechnung EUR 0,00\n"
            "Kapitalertragsteuer EUR 0,00\nSolidaritätszuschlag EUR 0,00\nKirchensteuer EUR 0,00\n"
            "Die Gutschrift erfolgt mit Valuta 15.01.2018 auf Konto EUR mit der IBAN DE00000000000000000001\n"
            "- inländischen Dividenden EUR 0,00\n")


def basis_correction_notice(difference: str) -> str:
    return ("comdirect\nDatum: 21.08.2019\nReferenz-Nr. alt: ALT0001\nReferenz-Nr. neu: NEU0001\nDepotnummer: 123456\n"
            "Ausländische Investment-Ausschüttung vom 21.08.2019\n"
            "Stk. 10 Muster Aktienfonds , WKN / ISIN: A1JX52 / LU0274208692\n"
            f"Ermittelte Differenz Steuerbemessungsgrundlage EUR {difference}\n"
            "Steuerbemessungsgrundlage (1) EUR 0,00\n"
            "Kapitalertragsteuer EUR 0,00\nSolidaritätszuschlag EUR 0,00\nKirchensteuer EUR 0,00\n"
            "Zu Ihren Gunsten nach Steuern: 0,00\n")


def totals_by_key(overview):
    return {(total.component_type, total.subtype): total for total in overview.totals if (total.currency or "EUR") == "EUR"}


class TaxOnlyNoticeImportTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect",
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Muster Aktienfonds", "fund", isin="LU0274208692"), None)
        self.store.save_instrument(InstrumentInput("Muster Inlandsfonds", "fund", isin="DE000A0H0744"), None)
        self.workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(self.workflow.close)

    def _import(self, *texts):
        for text in texts:
            index = self._count = getattr(self, "_count", 0) + 1
            uploaded = self.workflow.upload_document(DocumentUpload(f"stm-{index}.pdf", make_text_pdf(text + f"Ref {index}\n")))
            job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 20)
            preview = self.workflow.get_import_preview(job.import_id)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, f"stm-{index}"))

    def _kinds(self):
        connection = self.store.connect()
        try:
            return sorted(row[0] for row in connection.execute("SELECT notice_kind FROM instrument_tax_notices"))
        finally:
            connection.close()

    def test_fictional_sale_counts_in_its_tax_year_without_booking(self):
        self._import(sale_notice(SALE, "100,00", "-25,00", "-1,37"))
        self.assertEqual(self._kinds(), ["FICTIONAL_SALE"])
        overview = self.workflow.get_tax_year_overview(2023, None)
        totals = totals_by_key(overview)
        self.assertEqual(totals[("other", "assessment_basis")].amount, ExactValue("100"))
        self.assertEqual(totals[("tax", "CAPITAL_GAINS_TAX")].amount, ExactValue("25"))
        self.assertEqual(totals[("tax", "SOLIDARITY_SURCHARGE")].amount, ExactValue("1.37"))
        self.assertEqual(totals[("other", "assessment_basis")].completeness, "complete")
        self.assertEqual(overview.advance_taxes, (), "keine Vorabpauschale")
        notice, = overview.tax_only_notices
        self.assertEqual((notice.notice_kind, notice.accrual_date, notice.counted), ("FICTIONAL_SALE", date(2023, 1, 25), True))
        self.assertEqual(totals_by_key(self.workflow.get_tax_year_overview(2022, None)), {}, "anderes Steuerjahr unberührt")

    def test_reversal_counts_only_with_its_original(self):
        # Jahressummen-Abgleich (19.12.2026): Ein Storno, dessen Ursprungsmitteilung Portman in keinem Jahr kennt, hebt sich
        # mit ihr auf (die Bank zählt beide); er zählt nicht und macht die Summe nicht unbekannt.
        self._import(sale_notice(REVERSAL, "-100,00"))
        overview = self.workflow.get_tax_year_overview(2023, None)
        self.assertNotIn(("other", "assessment_basis"), totals_by_key(overview))
        reversal, = overview.tax_only_notices
        self.assertTrue(reversal.offsets_missing_original)
        self._import(sale_notice(SALE, "100,00"))
        overview = self.workflow.get_tax_year_overview(2023, None)
        self.assertEqual(totals_by_key(overview)[("other", "assessment_basis")].amount, ExactValue("0"))
        self.assertTrue(all(notice.counted for notice in overview.tax_only_notices))

    def test_reversal_of_another_amount_does_not_cancel_a_known_notice(self):
        """Der Storno passt zu keiner bekannten Mitteilung: Er hebt sich mit seiner fehlenden Ursprungsmitteilung auf, die
        bekannte Mitteilung zählt weiter."""
        self._import(sale_notice(REVERSAL, "-100,00"), sale_notice(SALE, "50,00", day="26.01.2023"))
        overview = self.workflow.get_tax_year_overview(2023, None)
        self.assertEqual(totals_by_key(overview)[("other", "assessment_basis")].amount, ExactValue("50"))
        reversal = next(notice for notice in overview.tax_only_notices if notice.notice_kind == "FICTIONAL_SALE_REVERSAL")
        self.assertTrue(reversal.offsets_missing_original)

    def test_accumulation_counts_and_deferred_sale_is_not_recorded(self):
        self._import(accumulation_notice("2,95"), deferred_notice())
        self.assertEqual(self._kinds(), ["ACCUMULATION"], "gestundeter fiktiver Verkauf ohne Bemessungsgrundlage bleibt außen vor")
        totals = totals_by_key(self.workflow.get_tax_year_overview(2017, None))
        self.assertEqual(totals[("other", "assessment_basis")].amount, ExactValue("2.95"))
        self.assertEqual(totals[("other", "exemption_order_used")].amount, ExactValue("2.95"))

    def test_prior_year_basis_correction_counts_in_the_correction_year(self):
        self._import(basis_correction_notice("-1,38"))
        self.assertEqual(self._kinds(), ["BASIS_CORRECTION"])
        overview = self.workflow.get_tax_year_overview(2019, None)
        self.assertEqual(totals_by_key(overview)[("other", "assessment_basis")].amount, ExactValue("-1.38"))
        notice, = overview.tax_only_notices
        self.assertEqual((notice.notice_kind, notice.accrual_date), ("BASIS_CORRECTION", date(2019, 8, 21)))

    def test_basis_correction_without_depot_number_uses_the_only_holding_depot(self):
        from portman_v10.application.contracts import SecurityDeliveryInput

        connection = self.store.connect()
        try:
            depot_id, fund_id = connection.execute(
                "SELECT a.account_id, i.instrument_id FROM accounts a, instruments i "
                "WHERE a.kind='position' AND i.name='Muster Aktienfonds'").fetchone()
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        self.workflow.record_security_delivery(SecurityDeliveryInput(
            "einlieferung", "inbound", depot_id, fund_id, ExactValue("10"), date(2018, 3, 1), revision))
        self._import(basis_correction_notice("-0,85").replace("Depotnummer: 123456\n", ""))
        notice, = self.workflow.get_tax_year_overview(2019, None).tax_only_notices
        self.assertEqual(notice.depot_account_id, depot_id, "einziges Depot mit dem Wertpapier vor dem Stichtag")

    def test_identical_notice_from_a_second_document_counts_once(self):
        self._import(sale_notice(SALE, "100,00"), sale_notice(SALE, "100,00"))
        overview = self.workflow.get_tax_year_overview(2023, None)
        self.assertEqual(totals_by_key(overview)[("other", "assessment_basis")].amount, ExactValue("100"))
        self.assertEqual(len(overview.tax_only_notices), 1)


class StateGapExplanationTest(unittest.TestCase):
    """Jahressummen-Abgleich (19.12.2026): Abweichung durch Topfänderungen ohne eigene Steuermitteilung."""

    @staticmethod
    def _row(portman, gap, first_booking=None, untaxed=0, key="income_after_loss_offset"):
        from portman_v10.application.contracts import TaxComponentTotal

        totals = (TaxComponentTotal("other", "assessment_basis", "EUR", ExactValue(portman), 1, "complete"),
                  TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("1"), 1, "complete"))
        overview = TaxYearOverview(2017, "s", totals, (), (), False, 1, state_gaps=gap, untaxed_income_events=untaxed,
                                   first_booking=first_booking)
        record = AnnualTaxRecord("r", "i", None, "comdirect", 2017, date(2017, 1, 1), date(2017, 12, 31), "d", None, "EUR",
                                 (AnnualTaxValueRecord(key, ExactValue("110"), "Kapitalerträge", 7),))
        row, = (row for entry in bank_sums(overview, (record,)) for row in entry.rows)
        return row

    @staticmethod
    def _gap(final, documented, unlinked="0"):
        from portman_v10.application.contracts import TaxStateGap

        return (TaxStateGap("income", R.from_decimal(final), R.from_decimal(documented), 2, date(2017, 3, 1),
                            R.from_decimal(unlinked)),)

    def test_gap_without_notice_explains_the_difference(self):
        row = self._row("100", self._gap("110", "100"))
        self.assertEqual((row.portman, row.differs, row.explained), (R(100), True, True))
        self.assertIn("ohne eigene Steuermitteilung", row.note)

    def test_counted_booking_without_state_is_part_of_the_explanation(self):
        row = self._row("100.5", self._gap("110", "100", "0.5"))
        self.assertTrue(row.explained)

    def test_residual_stays_a_deviation(self):
        row = self._row("99", self._gap("110", "100"))
        self.assertEqual((row.differs, row.explained), (True, False))
        self.assertIn("weicht von den belegten Änderungen", row.note)

    def test_final_state_other_than_bank_value_explains_nothing(self):
        row = self._row("100", self._gap("105", "100"))
        self.assertEqual((row.differs, row.explained, row.note), (True, False, None))

    def test_bookings_without_tax_data_make_the_sum_unknown(self):
        row = self._row("100", self._gap("110", "100"), untaxed=3)
        self.assertEqual((row.portman, row.differs), (None, False))
        self.assertIn("ohne Steuerangaben", row.note)

    def test_late_first_booking_is_named(self):
        row = self._row("100", (), first_booking=date(2017, 9, 30))
        self.assertEqual((row.differs, row.explained), (True, False))
        self.assertIn("erst ab 30.09.2017", row.note)

    def test_exemption_line_says_why_it_is_not_compared(self):
        row = self._row("100", (), key="exemption_used")
        self.assertIsNone(row.portman)
        self.assertIn("Sparer-Pauschbetrag", row.note)


class PlaceholderTest(unittest.TestCase):
    def test_placeholder_is_dropped_only_next_to_exactly_one_known_value(self):
        from portman_v10.infrastructure.sqlite_store import _drop_placeholders_with_known_value
        from types import SimpleNamespace as V

        known, empty = V(component_type="other", subtype="assessment_basis", amount=1), V(component_type="other",
                                                                                          subtype="assessment_basis", amount=None)
        other_empty = V(component_type="other", subtype="gross_income", amount=None)
        self.assertEqual(_drop_placeholders_with_known_value((empty, known, other_empty)), (known, other_empty))
        self.assertEqual(_drop_placeholders_with_known_value((empty, known, known)), (empty, known, known))
        self.assertEqual(_drop_placeholders_with_known_value((empty,)), (empty,))


class CreditedForeignTaxTest(unittest.TestCase):
    """Zeile 51/40: angerechnete Quellensteuer ist 0, wenn belegt keine Kapitalertragsteuer anfiel."""

    @staticmethod
    def _row(totals):
        from portman_v10.application.contracts import TaxComponentTotal

        overview = TaxYearOverview(2017, "s", tuple(TaxComponentTotal(t, s, "EUR", ExactValue(a), 1, "complete") for t, s, a in totals),
                                   (), (), False, 1)
        record = AnnualTaxRecord("r", "i", None, "comdirect", 2017, date(2017, 1, 1), date(2017, 12, 31), "d", None, "EUR",
                                 (AnnualTaxValueRecord("credited_foreign_tax", ExactValue("0"), "angerechnet", 51),))
        row, = (row for entry in bank_sums(replace(overview, tax_subject_id="s"), (record,)) for row in entry.rows)
        return row

    def test_no_withheld_tax_means_nothing_credited(self):
        row = self._row((("other", "creditable_foreign_tax", "14.91"), ("tax", "CAPITAL_GAINS_TAX", "0")))
        self.assertEqual((row.portman, row.differs), (R(0), False))

    def test_withheld_tax_keeps_the_creditable_sum(self):
        row = self._row((("other", "creditable_foreign_tax", "4.63"), ("tax", "CAPITAL_GAINS_TAX", "10")))
        self.assertEqual((row.portman, row.differs), (R.from_decimal("4.63"), True))


if __name__ == "__main__":
    unittest.main()
