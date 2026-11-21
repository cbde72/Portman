"""V10-219: Rückrechnung belegter Vorabpauschalen nach § 18 InvStG (Rechenregel und Kernablauf).

Synthetische Werte; keine echten Depot- oder Kontodaten.
"""
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.advance_tax import (
    advance_per_unit, compare, month_factor, taxable_after_partial_exemption, weighted_units,
)
from portman_v10.application.contracts import (
    BaseRateInput, FundCharacteristicInput, MarketPriceInput, SecurityDeliveryInput,
)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from test_partial_exemption_rate import import_advance


def comdirect_advance(advance_text: str, basis_text: str) -> str:
    return ("comdirect\nSteuerliche Behandlung: Vorabpauschale\nDepotnummer: 123456\n"
            "Wertpapier-Bezeichnung WPKNR/ISIN\nMuster Aktienfonds A1JX52\nLU0274208692\n"
            f"Steuerlicher Zufluss 02.01.2026\nVorabpauschale EUR {advance_text}\nTeilfreistellung 30 %\n"
            f"Steuerbemessungsgrundlage EUR {basis_text}\nVerbrauch des Freistellungsauftrags EUR {basis_text}\n"
            "IBAN DE00000000000000000001\n")


class AdvanceTaxRuleTest(unittest.TestCase):
    def test_base_cap_loss_negative_rate_and_distributions(self):
        rate = R(253, 10000)
        basic = advance_per_unit(R(100), R(110), rate, R(0))
        self.assertEqual((basic.base_yield, basic.cap, basic.advance), (R(1771, 1000), R(10), R(1771, 1000)))
        self.assertEqual(advance_per_unit(R(100), R(1005, 10), rate, R(0)).advance, R(1, 2), "Deckel durch Mehrbetrag")
        self.assertEqual(advance_per_unit(R(100), R(90), rate, R(0)).advance, R(0), "Wertverlust")
        self.assertEqual(advance_per_unit(R(100), R(110), R(-5, 10000), R(0)).advance, R(0), "negativer Basiszins")
        self.assertEqual(advance_per_unit(R(100), R(110), rate, R(2)).advance, R(0), "Ausschüttung größer Basisertrag")
        self.assertEqual(advance_per_unit(R(100), R(110), rate, R(1)).advance, R(771, 1000))
        upper = advance_per_unit(R(100), None, rate, R(0))
        self.assertEqual((upper.cap, upper.advance), (None, R(1771, 1000)), "ohne Jahresendkurs: Obergrenze ohne Deckel")

    def test_twelfths_follow_fifo_from_the_newest_lot(self):
        self.assertEqual(month_factor(date(2025, 3, 15), 2025), R(10, 12))
        self.assertEqual(month_factor(date(2025, 1, 31), 2025), R(1))
        self.assertEqual(month_factor(date(2024, 7, 1), 2025), R(1))
        self.assertEqual(weighted_units(R(10), ((date(2025, 3, 15), R(4)),), 2025), R(6) + R(4) * R(10, 12))
        lots = ((date(2025, 2, 1), R(5)), (date(2025, 11, 1), R(5)))
        self.assertEqual(weighted_units(R(6), lots, 2025), R(5) * R(2, 12) + R(1) * R(11, 12))

    def test_reference_document_and_comparison(self):
        """ING-Beleg 2. Januar 2026: 140,18 EUR, Teilfreistellung 30 % → 98,13 EUR steuerpflichtig."""
        taxable = taxable_after_partial_exemption(R(14018, 100), R(3, 10))
        self.assertEqual(compare(taxable, "98.13")[1], "match")
        self.assertEqual(compare(R(10005, 1000), "10")[1], "match")
        self.assertEqual(compare(R(1005, 100), "10")[1], "rounding")
        self.assertEqual(compare(R(1008, 100), "10")[1], "rounding")
        self.assertEqual(compare(R(11), "10")[1], "deviation")
        self.assertEqual(compare(None, "10"), (None, "unknown"))


class AdvanceTaxRecalculationTest(unittest.TestCase):
    """Bestand 10 Stück seit 2024, 4 Stück im März 2025 → 10 + 4 × 10/12; Kurs 100 → 110; Basiszins 2,53 %."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()

    def _prepare(self, advance_text="23,61", basis_text="16,53", *, base_rate=True, confirm=True):
        fund = import_advance(self.store, self.root, (comdirect_advance(advance_text, basis_text),))
        connection = self.store.connect()
        try:
            notice = connection.execute("SELECT depot_account_id,document_id FROM instrument_tax_notices").fetchone()
        finally:
            connection.close()
        depot_id, document_id = notice["depot_account_id"], notice["document_id"]
        with self.store.transaction() as connection:  # Anker: vollständiger Report mit 0 Stück macht den Bestand bekannt
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES('anchor','anchor',?,?,'2024-01-01',1)", (document_id, depot_id))
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,evidence_ids_json) "
                               "VALUES('anchor',?,'p0','0','[]')", (fund.instrument_id,))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            self.store._refresh_balance_index_assets(
                connection, {(depot_id, f"INSTRUMENT:{fund.instrument_id}", None, fund.instrument_id)}, revision)
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)

        def revision_now():
            connection = self.store.connect()
            try:
                return connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            finally:
                connection.close()

        for delivery_id, day, quantity in (("old", date(2024, 5, 1), "10"), ("march", date(2025, 3, 10), "4")):
            workflow.record_security_delivery(SecurityDeliveryInput(
                delivery_id, "inbound", depot_id, fund.instrument_id, ExactValue(quantity), day, revision_now(), acquired_on=day))
        fetched = datetime(2026, 1, 5, tzinfo=timezone.utc).isoformat()
        for day, price in ((date(2024, 12, 31), "100"), (date(2025, 12, 31), "110")):
            self.store.save_market_price(MarketPriceInput(fund.instrument_id, day, ExactValue(price), "EUR", "test", fetched, "complete"))
        if base_rate:
            self.store.save_base_rate(BaseRateInput(2025, ExactValue("0.0253"), "BMF-Schreiben", None, None))
        if confirm:
            self.store.save_fund_characteristic(FundCharacteristicInput(
                fund.instrument_id, "equity", ExactValue("0.3"), date(2025, 1, 1), None, document_id, None))
        return fund

    def test_documented_advance_is_recalculated_and_matches(self):
        self._prepare()
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.calendar_year, check.units, check.weighted_units), (2025, R(14), R(10) + R(4) * R(10, 12)))
        self.assertEqual((check.price_start, check.price_end, check.base_rate), (R(100), R(110), ExactValue("0.0253")))
        self.assertEqual(check.advance_per_unit, R(1771, 1000))
        self.assertEqual(check.advance, R(1771, 1000) * (R(10) + R(4) * R(10, 12)))
        self.assertEqual(check.taxable, check.advance * R(7, 10))
        self.assertEqual((check.stated_advance, check.stated_taxable), (ExactValue("23.61"), ExactValue("16.53")))
        self.assertEqual((check.status, check.reasons), ("match", ()))

    def test_deviation_is_shown_not_corrected(self):
        self._prepare("25,00", "17,50")
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual(check.status, "deviation")
        self.assertEqual(check.advance_difference.display(2), "-1.39")
        self.assertEqual(check.implied_price_start, R(25) / ((R(10) + R(4) * R(10, 12)) * R(253, 10000) * R(7, 10)),
                         "Kurs, mit dem die Bank gerechnet haben muss")
        self.assertEqual(check.implied_price_start.display(4), "105.8724")

    def test_missing_base_rate_and_quota_stay_unknown_with_reasons(self):
        self._prepare(base_rate=False, confirm=False)
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.status, check.advance, check.taxable), ("unknown", None, None))
        self.assertIn("Basiszins 2025 nicht gepflegt", check.reasons)
        self.assertIn("Teilfreistellungsquote nicht bestätigt", check.reasons)
        self.assertEqual(self.store.recalculate_advance_tax(2025).checks, ())


if __name__ == "__main__":
    unittest.main()
