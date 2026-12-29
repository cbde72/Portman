"""ING-Steuerabgleich (19.12.2026): Jahressumme laut Verlustverrechnung, Erstattungen und Buchungsprüfung mit Quellensteuer.

Synthetische Werte; keine echten Konto- oder Belegdaten."""
import unittest
from datetime import date

from portman_v10.application.contracts import LossOffsetRecord, LossOffsetTaxRecord
from portman_v10.application.tax_analysis import adjustment_refunds, loss_offset_year_statements
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
import test_tax_store


def _tax(kind, holder, after, refund="0"):
    return LossOffsetTaxRecord(kind, holder, None, None, ExactValue(after) if after is not None else None, ExactValue(refund))


def _offset(record_id, as_of, taxes, *, bank="ing", source="LOSS_OFFSET", account="extra-a", year=None):
    return LossOffsetRecord(record_id, "imp-1", "doc-1", bank, source, year or as_of.year, as_of, None, f"ref-{record_id}",
                            account, None, None, None, "EUR", (), tuple(taxes))


class LossOffsetYearStatementTests(unittest.TestCase):
    def test_last_ing_loss_offset_of_year_gives_holder_sum(self):
        offsets = (
            _offset("early", date(2024, 11, 6), (_tax("CAPITAL_GAINS_TAX", 1, "10"), _tax("CAPITAL_GAINS_TAX", 2, "10"))),
            _offset("last", date(2024, 12, 30), (_tax("CAPITAL_GAINS_TAX", 1, "12.5"), _tax("CAPITAL_GAINS_TAX", 2, "12.5"),
                                                 _tax("SOLIDARITY_SURCHARGE", 1, "0.68"), _tax("SOLIDARITY_SURCHARGE", 2, "0.68"),
                                                 _tax("CHURCH_TAX", 1, None))),
            _offset("other-year", date(2025, 1, 3), (_tax("CAPITAL_GAINS_TAX", 1, "99"),)),
            _offset("notice", date(2024, 12, 31), (_tax("CAPITAL_GAINS_TAX", 1, "77"),), source="TAX_NOTICE_STATE"),
            _offset("other-bank", date(2024, 12, 31), (_tax("CAPITAL_GAINS_TAX", 1, "55"),), bank="comdirect"),
            _offset("foreign-account", date(2024, 12, 31), (_tax("CAPITAL_GAINS_TAX", 1, "44"),), account="fremd"),
        )
        (statement,) = loss_offset_year_statements(offsets, ("extra-a", "depot-a"), 2024)
        self.assertEqual(statement.record_id, "loss-offset-year:last")
        self.assertEqual(statement.period_end, date(2024, 12, 30))
        self.assertEqual({value.key: value.amount.text for value in statement.values},
                         {"capital_gains_tax": "25", "solidarity_surcharge": "1.36"})  # Kirchensteuer unbekannt → keine Zeile

    def test_no_ing_loss_offset_gives_no_statement(self):
        self.assertEqual(loss_offset_year_statements((), ("extra-a",), 2024), ())

    def test_ing_loss_offset_refunds_count_like_tax_adjustment(self):
        offsets = (
            _offset("ing", date(2023, 11, 6), (_tax("CAPITAL_GAINS_TAX", 1, "1", "30.15"), _tax("CAPITAL_GAINS_TAX", 2, "1", "30.14"),
                                               _tax("SOLIDARITY_SURCHARGE", 1, "0", "-0.04"))),
            _offset("notice", date(2023, 11, 7), (_tax("CAPITAL_GAINS_TAX", 1, "1", "5"),), source="TAX_NOTICE_STATE"),
            _offset("other-bank", date(2023, 11, 7), (_tax("CAPITAL_GAINS_TAX", 1, "1", "7"),), bank="comdirect"),
        )
        refunds = adjustment_refunds(offsets, ("extra-a",))
        self.assertEqual(refunds, {"capital_gains_tax": RationalAmount.from_decimal("60.29"),
                                   "solidarity_surcharge": RationalAmount.from_decimal("-0.04")})


class IngBookingCheckTests(unittest.TestCase):
    setUp = test_tax_store.TaxStoreTests.setUp
    _subject = test_tax_store.TaxStoreTests._subject

    def test_credit_after_foreign_withholding_is_no_booking_mismatch(self):
        """ING: „gross_income“ liegt schon nach ausländischer Quellensteuer; die Gutschrift zieht nur die deutschen Steuern
        ab, der abgeführte Betrag enthält aber die Quellensteuer."""
        from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput

        subject = self._subject()
        for event_id, credit in (("ing-ok", "7.5"), ("ing-off", "7")):
            self.store.save_event(PersistedEventInput(
                EventInput(event_id, "DIVIDEND", date(2026, 7, 1)),
                (PositionInput(f"{event_id}-cash", "giro-a", date(2026, 7, 1), currency="EUR", amount=ExactValue(credit)),),
                components=(ComponentInput(f"{event_id}-gross", "other", ExactValue("8.5"), "EUR", "gross_income", ()),
                            ComponentInput(f"{event_id}-withheld", "other", ExactValue("2.5"), "EUR", "actually_withheld_tax", ()),
                            ComponentInput(f"{event_id}-source", "tax", ExactValue("1.5"), "EUR", "WITHHOLDING_TAX", ()),
                            ComponentInput(f"{event_id}-tax", "tax", ExactValue("1"), "EUR", "CAPITAL_GAINS_TAX", ()))))
        checks = self.store.get_tax_year_overview(2026, subject.tax_subject_id).checks
        self.assertEqual([(check.kind, check.event_id) for check in checks if check.kind == "booking_mismatch"],
                         [("booking_mismatch", "ing-off")])


if __name__ == "__main__":
    unittest.main()
