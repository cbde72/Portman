"""Baader-Prüfbefund B4/B5/B7 (11. Dezember 2026): Nullableitung der Freistellung, 0-€-Auftrag, Einlagenrückgewähr.

Synthetische Werte; keine echten Depot- oder Kontodaten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (AccountInput, ExemptionOrder, ExemptionOrderInput, TaxComponentValue,
                                               TaxSubjectInput)
from portman_v10.application.tax_analysis import (infer_zero_exemption_for_advance, infer_zero_exemption_if_full_tax,
                                                  taxable_gross_components, zero_order_covers_year)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def other(subtype, amount):
    return TaxComponentValue("other", subtype, "EUR", ExactValue(amount) if amount is not None else None)


def tax(subtype, amount):
    return TaxComponentValue("tax", subtype, "EUR", ExactValue(amount))


def derived_zero(components):
    return [value for value in infer_zero_exemption_if_full_tax(tuple(components))
            if value.subtype == "exemption_order_used" and value.derived]


class FullTaxZeroExemptionTests(unittest.TestCase):
    def test_full_tax_on_gross_basis_derives_zero(self):
        # (a) brutto = netto, volle KapESt und Soli auf die Grundlage vor Freistellung
        values = (other("assessment_basis", "100.00"), other("taxable_amount", "100.00"), other("exemption_order_used", None),
                  tax("CAPITAL_GAINS_TAX", "25.00"), tax("SOLIDARITY_SURCHARGE", "1.37"))
        zero, = derived_zero(values)
        self.assertEqual(zero.amount, ExactValue("0"))

    def test_full_tax_on_net_basis_after_exemption_derives_nothing(self):
        # (b) Steuer passt zur Basis nach Freistellung, nicht zur Grundlage davor → kein Nullverbrauch
        values = (other("assessment_basis", "100.00"), other("taxable_amount", "60.00"), other("exemption_order_used", None),
                  tax("CAPITAL_GAINS_TAX", "15.00"), tax("SOLIDARITY_SURCHARGE", "0.82"))
        self.assertEqual(derived_zero(values), [])

    def test_known_creditable_foreign_tax_reduces_expected_tax(self):
        # (c) Fremdwährungsdividende: KapESt = 25 % der Grundlage − angerechnete Quellensteuer
        values = (other("assessment_basis", "100.00"), other("creditable_foreign_tax", "15.00"), other("exemption_order_used", None),
                  tax("CAPITAL_GAINS_TAX", "10.00"), tax("SOLIDARITY_SURCHARGE", "0.55"))
        self.assertEqual(len(derived_zero(values)), 1)
        partly_exempt = values[:3] + (tax("CAPITAL_GAINS_TAX", "5.00"), tax("SOLIDARITY_SURCHARGE", "0.27"))
        self.assertEqual(derived_zero(partly_exempt), [])

    def test_small_dividend_without_printed_solidarity_derives_zero_exemption(self):
        values = (other("assessment_basis", "0.16"), other("taxable_amount", "0.16"),
                  other("creditable_foreign_tax", "0.03"), other("actually_withheld_tax", "0.04"),
                  other("exemption_order_used", None), tax("CAPITAL_GAINS_TAX", "0.01"), tax("WITHHOLDING_TAX", "0.03"))
        self.assertEqual(derived_zero(values)[0].amount, ExactValue("0"))
        self.assertFalse(derived_zero(tuple(value for value in values if value.subtype != "actually_withheld_tax")))
        self.assertFalse(derived_zero(tuple(other("actually_withheld_tax", "0.05") if value.subtype == "actually_withheld_tax" else value
                                            for value in values)))

    def test_empty_details_do_not_block_and_taxable_amount_alone_still_counts(self):
        # (d) leer angelegte Details sind unbelegt; ohne Bemessungsgrundlage gilt wie bisher taxable_amount
        values = (other("assessment_basis", None), other("taxable_amount", "40.00"), other("creditable_foreign_tax", None),
                  other("exemption_order_used", None), tax("CAPITAL_GAINS_TAX", "10.00"), tax("SOLIDARITY_SURCHARGE", "0.55"))
        self.assertEqual(len(derived_zero(values)), 1)

    def test_printed_exemption_is_never_overwritten(self):
        values = (other("assessment_basis", "100.00"), other("exemption_order_used", "3.00"),
                  tax("CAPITAL_GAINS_TAX", "25.00"), tax("SOLIDARITY_SURCHARGE", "1.37"))
        self.assertEqual(derived_zero(values), [])

    def test_advance_notice_uses_same_rule(self):
        items = [{"category": "tax_detail", "kind": "assessment_basis", "amount": "8.00", "currency": "EUR"},
                 {"category": "tax_detail", "kind": "taxable_amount", "amount": "8.00", "currency": "EUR"},
                 {"category": "tax_detail", "kind": "exemption_order_used", "amount": None, "currency": "EUR"},
                 {"category": "tax", "kind": "CAPITAL_GAINS_TAX", "amount": "2.00", "currency": "EUR"},
                 {"category": "tax", "kind": "SOLIDARITY_SURCHARGE", "amount": "0.11", "currency": "EUR"}]
        result = infer_zero_exemption_for_advance(items)
        self.assertEqual(result[2], {**items[2], "amount": "0", "derived": True})
        self.assertIsNot(result, items)
        exempt = [dict(item, amount="4.00") if item["kind"] == "taxable_amount" else item for item in items]
        self.assertIs(infer_zero_exemption_for_advance(exempt), exempt)


class ZeroOrderTests(unittest.TestCase):
    def order(self, amount, valid_from=date(2026, 1, 1), valid_to=None):
        return ExemptionOrder("s", 2026, valid_from, valid_to, ExactValue(amount), 1)

    def test_whole_year_zero_order_covers_year(self):
        self.assertTrue(zero_order_covers_year(self.order("0"), 2026, date(2026, 12, 31)))

    def test_later_start_positive_amount_or_missing_order_do_not(self):
        self.assertFalse(zero_order_covers_year(self.order("0", date(2026, 3, 1)), 2026, date(2026, 12, 31)))
        self.assertFalse(zero_order_covers_year(self.order("1000"), 2026, date(2026, 12, 31)))
        self.assertFalse(zero_order_covers_year(self.order("0", valid_to=date(2026, 6, 30)), 2026, date(2026, 12, 31)))
        self.assertFalse(zero_order_covers_year(None, 2026, date(2026, 12, 31)))


class ZeroOrderSummaryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        self.store.migrate()
        depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Musterbank"), None)
        self.subject = self.store.save_tax_subject(TaxSubjectInput("Musterbank", "Person A", (depot.account_id,), None))

    def save(self, amount, valid_from=date(2026, 1, 1)):
        self.store.save_exemption_order(ExemptionOrderInput(self.subject.tax_subject_id, 2026, valid_from, None, ExactValue(amount), None))

    def test_zero_order_for_whole_year_gives_derived_zero_used_and_available(self):
        self.save("0")
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2026)
        self.assertEqual((summary.used, summary.available, summary.completeness, summary.derived),
                         (ExactValue("0"), ExactValue("0"), "complete", True))

    def test_positive_order_without_evidence_stays_unknown(self):
        self.save("1000")
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2026)
        self.assertEqual((summary.used, summary.completeness, summary.derived), (None, "unknown", False))


class CapitalRepaymentTests(unittest.TestCase):
    def test_repayment_is_removed_from_gross_exactly(self):
        values = (other("gross_income", "10.00"), other("capital_repayment", "4.10"))
        gross = taxable_gross_components(values)[0]
        self.assertEqual((gross.amount, gross.derived), (ExactValue("5.90"), True))

    def test_without_repayment_or_with_unknown_gross_nothing_is_guessed(self):
        plain = (other("gross_income", "10.00"), other("capital_repayment", None))
        self.assertEqual(taxable_gross_components(plain), plain)
        unknown = (other("gross_income", None), other("capital_repayment", "4.10"))
        self.assertIsNone(taxable_gross_components(unknown)[0].amount)

    def test_ing_gross_after_foreign_tax_counts_in_full(self):
        def values(gross, basis, *source_tax):
            return (TaxComponentValue("other", "gross_income", "EUR", ExactValue(gross)),
                    TaxComponentValue("other", "assessment_basis", "EUR", ExactValue(basis)),
                    *(TaxComponentValue("tax", "WITHHOLDING_TAX", "EUR", ExactValue(tax) if tax else None) for tax in source_tax))
        found = taxable_gross_components(values("85", "100", "15"))[0]
        self.assertEqual((found.amount.text, found.derived), ("100", True))
        self.assertEqual(taxable_gross_components(values("84.99", "100", "15"))[0].amount.text, "99.99", "Rundung der Bank")
        for unchanged in (values("100", "100", "15"), values("85", "99", "15"), values("85", "100", None), values("85", "100"),
                          values("85", "100", "0")):
            self.assertEqual(taxable_gross_components(unchanged), unchanged, "Baader nennt den vollen Ertrag; Unklares bleibt")


if __name__ == "__main__":
    unittest.main()
