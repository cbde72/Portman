"""V10-219: Rückrechnung belegter Vorabpauschalen nach § 18 InvStG (Rechenregel und Kernablauf).

Synthetische Werte; keine echten Depot- oder Kontodaten.
"""
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.advance_tax import (
    advance_per_unit, compare, month_factor, reversed_notices, taxable_after_partial_exemption, weighted_units,
    within_price_tolerance,
)
from portman_v10.application.contracts import (
    BaseRateInput, ExchangeRateInput, ExemptionOrderInput, FundCharacteristicInput, MarketPriceInput, SecurityDeliveryInput,
    TaxSubjectInput,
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

    def test_price_tolerance_and_cancelled_notices(self):
        self.assertTrue(within_price_tolerance(R(-9, 10), "100"))
        self.assertFalse(within_price_tolerance(R(11, 10), "100"))
        self.assertFalse(within_price_tolerance(None, "100"))
        self.assertFalse(within_price_tolerance(R(1), None))
        self.assertEqual(reversed_notices((("a", "x", R(5)), ("b", "x", R(-5)), ("c", "x", R(6)))), {"a", "b"})
        self.assertEqual(reversed_notices((("a", "x", R(5)), ("b", "y", R(-5)), ("c", "x", None))), set())
        self.assertEqual(reversed_notices((("a", "x", R(5)), ("b", "x", R(-5)), ("c", "x", R(5)))), {"a", "b"}, "neue Mitteilung bleibt")


class AdvanceTaxFixture(unittest.TestCase):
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


class AdvanceTaxRecalculationTest(AdvanceTaxFixture):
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


class AdvanceTaxFirstPriceTest(AdvanceTaxFixture):
    """V10-431: erster Kurs des Jahres aus dem lokalen Kurscache, Basiszinsen früherer Jahre, Kursunterschiede."""

    def _cache(self, *values):
        workflow = ImportWorkflow(self.store, self.root)
        self.addCleanup(workflow.close)
        with workflow.market_data_cache().connection() as db:
            db.executemany("INSERT INTO observations VALUES('price','LU0274208692','yahoo','EUR','close',?,?,'2026-01-05')", values)

    def test_first_price_of_the_year_comes_from_the_cache(self):
        self._prepare()
        self._cache(("2024-12-30", "100"), ("2025-01-02", "100.5"), ("2025-12-31", "110"))
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.price_start, check.price_start_date), (R(1005, 10), date(2025, 1, 2)))
        self.assertEqual(check.status, "price", "0,5 % Kursunterschied ist kein Fehler")

    def test_cache_of_another_scale_or_without_early_price_is_not_used(self):
        self._prepare()
        self._cache(("2025-01-02", "10100"), ("2025-12-31", "11000"))
        self.assertEqual(self.store.recalculate_advance_tax(2026).checks[0].price_start, R(100))

    def test_missing_start_price_is_filled(self):
        fund = self._prepare()
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM market_prices WHERE instrument_id=? AND as_of='2024-12-31'", (fund.instrument_id,))
        self.assertEqual(self.store.recalculate_advance_tax(2026).checks[0].status, "unknown")
        self._cache(("2025-01-02", "100"), ("2025-12-30", "109"))
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.status, check.reasons), ("match", ()))

    def test_published_base_rates_yield_to_own_entries(self):
        self.assertEqual(self.store.list_base_rates(), (), "die Tabelle zeigt nur eigene Eingaben")
        self.assertEqual(self.store._base_rates_by_year()[2020].rate, ExactValue("0.0007"))
        self.store.save_base_rate(BaseRateInput(2020, ExactValue("0.001"), "eigene Eingabe", None, None))
        self.assertEqual(self.store._base_rates_by_year()[2020].rate, ExactValue("0.001"))
        self.assertNotIn(2025, self.store._base_rates_by_year())


class AdvanceTaxInputCorrectionTest(AdvanceTaxFixture):
    """11.12.2026 (Profilprüfung): Fremdwährungskurs, Split und Tranchen, die erst nach dem Jahresende entstehen."""

    def _end_price_in_usd(self, fund, *, with_rate=True):
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM market_prices WHERE instrument_id=? AND as_of='2025-12-31'", (fund.instrument_id,))
        fetched = datetime(2026, 1, 5, tzinfo=timezone.utc).isoformat()
        self.store.save_market_price(MarketPriceInput(fund.instrument_id, date(2025, 12, 31), ExactValue("121"), "USD", "test",
                                                      fetched, "complete"))
        if with_rate:
            self.store.save_exchange_rate(ExchangeRateInput("EUR", "USD", date(2025, 12, 30), ExactValue("1.1"), "ezb", fetched))

    def test_foreign_currency_price_is_converted_with_ecb_rate(self):
        fund = self._prepare()
        self._end_price_in_usd(fund)
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual(check.price_end, R(110), "121 USD ÷ 1,1 USD je EUR (EZB-Kurs bis 7 Tage vor dem Kurstag)")
        self.assertEqual((check.status, check.reasons), ("match", ()))

    def test_foreign_currency_price_without_ecb_rate_stays_unknown(self):
        fund = self._prepare()
        self._end_price_in_usd(fund, with_rate=False)
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.status, check.price_end), ("unknown", None))
        self.assertIn("Kurs zum 2025-12-31 in USD: EZB-Kurs vom 2025-12-31 fehlt", check.reasons)

    def test_price_before_a_split_is_scaled_to_year_end_units(self):
        """Kurs Jahresanfang 100 vor einem Split 1:2 → 50 je heutigem Stück; Kurs Jahresende 110 gilt nach dem Split."""
        from decimal import Decimal
        self._prepare("12,40", "8,68")
        self.store.instrument_split_steps = lambda instrument_id: ((date(2025, 6, 2), Decimal(2)),)
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.price_start, check.price_end), (R(50), R(110)))
        self.assertEqual(check.advance_per_unit, R(50) * R(253, 10000) * R(7, 10))
        self.store.instrument_split_steps = lambda instrument_id: ((date(2025, 6, 2), None),)
        unknown, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((unknown.status, unknown.price_start), ("unknown", None))

    def test_lot_created_after_year_end_is_not_weighted(self):
        """Eine Tranche mit Anschaffungsdatum im Jahr, die erst nach dem Jahresende ins Depot kommt (z. B. Split-Tranche),
        zählt nicht für die Zwölftelung des Jahres."""
        fund = self._prepare()
        depot_id = next(account.account_id for account in self.store.list_accounts().items if account.kind == "position")
        connection = self.store.connect()
        try:
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
        finally:
            connection.close()
        ImportWorkflow(self.store, self.root).record_security_delivery(SecurityDeliveryInput(
            "late", "inbound", depot_id, fund.instrument_id, ExactValue("6"), date(2026, 2, 2), revision,
            acquired_on=date(2025, 11, 3)))
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.units, check.weighted_units), (R(14), R(10) + R(4) * R(10, 12)))
        self.assertEqual(check.status, "match")


class AdvanceTaxConflictingPriceTest(AdvanceTaxFixture):
    """12.12.2026 (Profilprüfung): Kursquellen widersprechen sich am Jahresanfang (z. B. zwei Banken, Rundung je
    Unterdepot) → Kurs aus dem Depotauszug dieses Depots; ohne eindeutigen Auszugskurs bleibt er unbekannt."""

    def _conflicting_start(self, fund, own_price: str | None):
        fetched = datetime(2026, 1, 5, tzinfo=timezone.utc).isoformat()
        self.store.save_market_price(MarketPriceInput(fund.instrument_id, date(2024, 12, 31), ExactValue("101"), "EUR", "andere",
                                                      fetched, "complete"))
        if own_price is None:
            return
        depot_id, document_id = next(iter(self._notice()))
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,as_of,complete) "
                               "VALUES('ultimo','ultimo',?,?,'2024-12-31',1)", (document_id, depot_id))
            connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                               "price_decimal,price_currency,price_date,evidence_ids_json) "
                               "VALUES('ultimo',?,'p1','10',?,'EUR','2024-12-30','[]')", (fund.instrument_id, own_price))
            revision = self.store._bump_metadata_revision(connection, refresh_index_revision=False)
            self.store._refresh_balance_index_assets(
                connection, {(depot_id, f"INSTRUMENT:{fund.instrument_id}", None, fund.instrument_id)}, revision)

    def _notice(self):
        connection = self.store.connect()
        try:
            return [(row[0], row[1]) for row in connection.execute("SELECT depot_account_id,document_id FROM instrument_tax_notices")]
        finally:
            connection.close()

    def test_own_depot_report_price_is_used_when_sources_conflict(self):
        fund = self._prepare()
        self._conflicting_start(fund, "100")
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual(check.price_start, R(100))
        self.assertIn("Kurs zum 2024-12-31 laut Depotauszug dieses Depots (Kursquellen widersprechen sich)", check.reasons)
        self.assertEqual(check.advance_per_unit, R(1771, 1000))

    def test_conflict_without_own_report_price_stays_unknown(self):
        fund = self._prepare()
        self._conflicting_start(fund, None)
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.status, check.price_start), ("unknown", None))
        self.assertIn("Kurs zum 2024-12-31 unbekannt", check.reasons)


class AdvanceTaxStatedGrossTest(AdvanceTaxFixture):
    """12.12.2026 (Profilprüfung): Ausschüttung ohne Bruttokomponente → eindeutiger Ertrag brutto laut Steuermitteilung
    (wie die Ertragsübersicht); abweichende Angaben bleiben unbekannt."""

    def _distribution(self, fund, *amounts):
        depot_id = next(account.account_id for account in self.store.list_accounts().items if account.kind == "position")
        with self.store.transaction() as connection:
            import_id = connection.execute("SELECT import_id FROM import_jobs LIMIT 1").fetchone()[0]
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) "
                               "VALUES('dist','DIVIDEND','2025-06-02','complete',1)")
            connection.execute("INSERT INTO event_instrument_attributions(event_id,import_id,instrument_id,depot_account_id) "
                               "VALUES('dist',?,?,?)", (import_id, fund.instrument_id, depot_id))
            for index, amount in enumerate(amounts):
                connection.execute("INSERT INTO event_components(component_id,event_id,component_type,component_subtype,"
                                   "amount_decimal,currency) VALUES(?,'dist','other','gross_income',?,'EUR')", (f"g{index}", amount))

    def test_stated_gross_income_counts_as_distribution(self):
        fund = self._prepare()
        self._distribution(fund, "14", "14")  # zwei Mitteilungen, gleicher Wert → einmal
        check, = self.store.recalculate_advance_tax(2026).checks
        # 14 € auf 14 Stück = 1 € je Anteil: Basisertrag 1,771 − 1 = 0,771 je Anteil.
        self.assertEqual(check.advance_per_unit, R(771, 1000))
        self.assertFalse(any("Ausschüttung vom" in reason for reason in check.reasons), check.reasons)
        self.assertTrue(any("zehren den Basisertrag" in reason for reason in check.reasons), "Hinweis bei Abweichung")

    def test_conflicting_stated_gross_income_stays_unknown(self):
        fund = self._prepare()
        self._distribution(fund, "14", "15")
        check, = self.store.recalculate_advance_tax(2026).checks
        self.assertEqual((check.status, check.advance_per_unit), ("unknown", None))
        self.assertIn("Ausschüttung vom 2025-06-02 ohne eindeutigen Bruttobetrag oder Bestand", check.reasons)


class AdvanceTaxForecastTest(AdvanceTaxFixture):
    """V10-220: gleiche Ausgangslage, Stichtag 30. November 2025 mit Kurs 108 vom 28. November."""

    def _forecast_setup(self, *, church_tax_free=True, order="10"):
        fund = self._prepare()
        fetched = datetime(2025, 11, 30, tzinfo=timezone.utc).isoformat()
        self.store.save_market_price(MarketPriceInput(fund.instrument_id, date(2025, 11, 28), ExactValue("108"), "EUR", "test",
                                                      fetched, "complete"))
        depot_id = next(account.account_id for account in self.store.list_accounts().items if account.kind == "position")
        subject = self.store.save_tax_subject(TaxSubjectInput("comdirect", "Person A", (depot_id,), None,
                                                              no_church_tax=church_tax_free))
        if order is not None:
            self.store.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, 2026, date(2026, 1, 1), None,
                                                                ExactValue(order), None))
        return fund, depot_id

    def test_upper_bound_estimate_and_expected_tax(self):
        fund, depot_id = self._forecast_setup()
        forecast = self.store.forecast_advance_tax(date(2025, 11, 30))
        self.assertEqual((forecast.calendar_year, forecast.accrual_year), (2025, 2026))
        line, = forecast.lines
        weighted = R(10) + R(4) * R(10, 12)
        self.assertEqual((line.instrument_id, line.units, line.weighted_units), (fund.instrument_id, R(14), weighted))
        self.assertEqual((line.price_estimate, line.price_estimate_date), (R(108), date(2025, 11, 28)))
        self.assertEqual(line.upper_advance, R(1771, 1000) * weighted)
        self.assertEqual(line.estimated_advance, line.upper_advance, "Kursplus 8 > Basisertrag: Deckel greift nicht")
        self.assertEqual(line.upper_taxable, line.upper_advance * R(7, 10))
        subject, = forecast.subjects
        self.assertEqual((subject.depot_account_ids, subject.exemption_available), ((depot_id,), ExactValue("10")))
        expected = (line.upper_taxable - R(10)) * R(1, 4) * R(1055, 1000)
        self.assertEqual((subject.upper_tax, subject.estimated_tax), (expected, expected))
        self.assertEqual(subject.upper_tax.display(2), "1.72")

    def test_cap_from_estimate_and_unknown_tax_with_church_tax(self):
        fund, _depot = self._forecast_setup(church_tax_free=False)
        fetched = datetime(2025, 11, 30, tzinfo=timezone.utc).isoformat()
        self.store.save_market_price(MarketPriceInput(fund.instrument_id, date(2025, 11, 29), ExactValue("100.5"), "EUR", "test",
                                                      fetched, "complete"))
        forecast = self.store.forecast_advance_tax(date(2025, 11, 30))
        line, = forecast.lines
        self.assertEqual(line.estimated_advance, R(1, 2) * line.weighted_units, "Schätzung gedeckelt durch Kursplus 0,50")
        self.assertLess(line.estimated_advance, line.upper_advance)
        subject, = forecast.subjects
        self.assertIsNone(subject.upper_tax)
        self.assertTrue(any("Kirchensteuer" in reason for reason in subject.reasons))

    def test_stale_balance_index_is_repaired_before_reading_units(self):
        """30.11.2026: Bestände kommen direkt aus dem Index; ein Index alter Datenrevision wird wie bei get_overview
        zuerst neu aufgebaut, statt veraltete Stückzahlen zu lesen."""
        self._forecast_setup()
        expected = self.store.forecast_advance_tax(date(2025, 11, 30))
        with self.store.transaction() as connection:
            connection.execute("UPDATE balance_index SET data_revision=data_revision-1")
        self.assertEqual(self.store.forecast_advance_tax(date(2025, 11, 30)).lines, expected.lines)
        with self.store.transaction() as connection:
            stale = connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
            self.assertIsNone(connection.execute("SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (stale,)).fetchone())

    def test_missing_order_keeps_tax_unknown(self):
        self._forecast_setup(order=None)
        subject, = self.store.forecast_advance_tax(date(2025, 11, 30)).subjects
        self.assertIsNone(subject.upper_tax)
        self.assertIn("Freistellungsauftrag 2026 nicht erfasst", subject.reasons)


if __name__ == "__main__":
    unittest.main()
