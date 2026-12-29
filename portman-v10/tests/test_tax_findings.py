"""V10-472: Steuerprüfung – Steuerjahr, Storno, Altbestand, Zweitausfertigung, Verlusttopf, Bankstände desselben Tages."""
import json
import unittest
from datetime import date
from types import SimpleNamespace

import test_advance_tax
import test_tax_only_notices
import test_tax_store
from portman_v10.application.contracts import (Account, ExemptionOrderInput, Instrument, LossOffsetPotRecord, LossPotActivity,
                                               TaxSubject)
from portman_v10.application.loss_pot_reconciliation import review_loss_pot_history, review_loss_pots
from portman_v10.application.portfolio_health import OpenLot, lot_position, simulate_sale
from portman_v10.application.rebalancing_simulation import PlannedTrade, RebalancingPlan, TaxState, simulate_plan, tax_problem
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.loss_pot_activity import list_loss_pot_activity
from portman_v10.infrastructure.sqlite_store import ComponentInput, EventInput, PersistedEventInput, PositionInput


def fixture(case, kind):
    """Vorbereitung eines anderen Testmoduls nutzen, ohne dessen Testfälle hier noch einmal auszuführen."""
    helper = type("Helper", (kind,), {"runTest": lambda self: None})()
    helper.setUp()
    case.addCleanup(helper.doCleanups)
    return helper


def values(overview):
    return {(item.component_type, item.subtype): item.amount.text for item in overview.totals if item.amount is not None}


class TaxYearTests(unittest.TestCase):
    def setUp(self):
        self.helper = fixture(self, test_tax_store.TaxStoreTests)
        self.store, self.subject = self.helper.store, self.helper._subject()

    def _event(self, key, kind, day, amount, components=(), **dates):
        self.store.save_event(PersistedEventInput(
            EventInput(key, kind, day, **dates), (PositionInput(f"{key}-c", "giro-a", day, currency="EUR", amount=ExactValue(amount)),),
            components=tuple(ComponentInput(f"{key}-{index}", group, ExactValue(value), "EUR", name, ())
                             for index, (group, name, value) in enumerate(components))))

    def _year(self, year):
        return values(self.store.get_tax_year_overview(year, self.subject.tax_subject_id))

    def test_sale_counts_on_trade_day_and_income_on_value_day(self):
        self._event("v", "SELL", date(2025, 12, 30), "1000", (("tax", "CAPITAL_GAINS_TAX", "25"), ("other", "assessment_basis", "100")),
                    trade_date=date(2025, 12, 30), value_date=date(2026, 1, 2))
        self.assertEqual(self._year(2025)["tax", "CAPITAL_GAINS_TAX"], "25")
        self.assertNotIn(("tax", "CAPITAL_GAINS_TAX"), self._year(2026))
        self._event("d", "DIVIDEND", date(2025, 12, 30), "75", (("tax", "CAPITAL_GAINS_TAX", "7"), ("other", "assessment_basis", "28")),
                    value_date=date(2026, 1, 2))
        self.assertEqual((self._year(2025)["tax", "CAPITAL_GAINS_TAX"], self._year(2026)["tax", "CAPITAL_GAINS_TAX"]), ("25", "7"))

    def _reversal(self, day):
        def parts(tax, gross):
            return (("tax", "CAPITAL_GAINS_TAX", tax), ("other", "gross_income", gross), ("other", "assessment_basis", gross))
        self._event("alt", "DIVIDEND", date(2025, 11, 15), "75", parts("25", "100"))
        self._event("neu", "DIVIDEND", day, "60", parts("20", "80"))
        self._event("storno", "CASH_BOOKING", day, "-75")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO imports(import_id,started_at,status,preview_revision) VALUES('ri','2026-01-01','committed',1)")
            connection.execute("INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,"
                               "source_evidence_ids_json,created_at) VALUES('l','ri','l','tax-doc-1','alt','storno','[]','now')")

    def test_later_reversal_keeps_old_year_and_counts_negative_in_its_own(self):
        self._reversal(date(2026, 1, 20))
        old, new = self._year(2025), self._year(2026)
        self.assertEqual((old["other", "gross_income"], old["tax", "CAPITAL_GAINS_TAX"]), ("100", "25"))
        self.assertEqual((new["other", "gross_income"], new["tax", "CAPITAL_GAINS_TAX"]), ("-20", "-5"))
        self.assertEqual([item.basis.text for item in list_loss_pot_activity(self.store, 2025)], ["100"])
        self.assertEqual(sorted(item.basis.text for item in list_loss_pot_activity(self.store, 2026)), ["-100", "80"])

    def test_two_linked_bookings_reverse_an_original_only_once(self):
        self._reversal(date(2026, 1, 20))
        self._event("storno2", "CASH_BOOKING", date(2026, 1, 21), "-1")
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO dividend_reversal_links(link_id,import_id,candidate_id,document_id,original_event_id,cash_event_id,"
                               "source_evidence_ids_json,created_at) VALUES('l2','ri','l2','tax-doc-2','alt','storno2','[]','now')")
        self.assertEqual(self._year(2026)["other", "gross_income"], "-20")
        self.assertEqual(sorted(item.basis.text for item in list_loss_pot_activity(self.store, 2026)), ["-100", "80"])

    def test_reversal_in_same_year_removes_original(self):
        self._reversal(date(2025, 12, 1))
        year = self._year(2025)
        self.assertEqual((year["other", "gross_income"], year["tax", "CAPITAL_GAINS_TAX"]), ("80", "20"))
        self.assertEqual([item.basis.text for item in list_loss_pot_activity(self.store, 2025)], ["80"])
        self.assertEqual(self._year(2026), {})

    def test_last_bank_state_of_a_day_follows_the_chain_not_the_import_order(self):
        self.store.save_exemption_order(ExemptionOrderInput(self.subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), None))
        self.helper._bank_state("s1", "tax-doc-1", "2026-03-15", "970", "900")
        self.helper._bank_state("s2", "tax-doc-2", "2026-03-15", "1000", "970")
        self.assertEqual(self.store.get_tax_summary(self.subject.tax_subject_id, 2026).free.text, "900")

    def test_state_without_exemption_line_does_not_hide_the_known_one(self):
        self.helper._bank_state("s1", "tax-doc-1", "2026-03-15", "970", "900")
        self.helper._bank_state("s2", "tax-doc-2", "2026-04-15", "900", "850")
        with self.store.transaction() as connection:
            stored = json.loads(connection.execute("SELECT values_json FROM tax_year_states WHERE state_id='s2'").fetchone()[0])
            stored = {key: value for key, value in stored.items() if not key.startswith("exemption_available")}
            connection.execute("UPDATE tax_year_states SET values_json=? WHERE state_id='s2'", (json.dumps(stored),))
        summary = self.store.get_tax_summary(self.subject.tax_subject_id, 2026)
        self.assertEqual((summary.bank_available.text, summary.bank_as_of), ("900", date(2026, 3, 15)))


class NoticeTests(unittest.TestCase):
    def _advances(self, *texts):
        helper = fixture(self, test_advance_tax.AdvanceTaxFixture)
        test_advance_tax.import_advance(helper.store, helper.root, texts)
        return helper.store

    def test_second_copy_of_an_advance_notice_counts_once(self):
        text = test_advance_tax.comdirect_advance("140,18", "98,13")
        store = self._advances(text, text + "Seite 1 von 1\n")
        overview = store.get_tax_year_overview(2026)
        self.assertEqual((len(overview.advance_taxes), values(overview)["advance_detail", "assessment_basis"]), (1, "98.13"))
        self.assertEqual([item.basis.text for item in list_loss_pot_activity(store, 2026)], ["98.13"])

    def test_corrected_advance_notice_still_counts(self):
        store = self._advances(test_advance_tax.comdirect_advance("140,18", "98,13"), test_advance_tax.comdirect_advance("10,00", "7,00"))
        self.assertEqual(values(store.get_tax_year_overview(2026))["advance_detail", "assessment_basis"], "105.13")

    def test_fictional_sale_reaches_the_loss_pot(self):
        helper = fixture(self, test_tax_only_notices.TaxOnlyNoticeImportTest)
        helper._import(test_tax_only_notices.sale_notice(test_tax_only_notices.SALE, "-200,00"))
        entry, = list_loss_pot_activity(helper.store, 2023)
        self.assertEqual((entry.kind, entry.basis.text), ("FICTIONAL_SALE", "-200"))


OLD, NEW = date(2007, 5, 2), date(2020, 5, 4)


class OldPurchaseTests(unittest.TestCase):
    def test_stock_bought_before_2009_is_tax_free(self):
        lots = (OpenLot(OLD, R(10), R(1000)), OpenLot(NEW, R(10), R(1500)))
        position = lot_position("d", "i", R(20), R(200), lots, "stock", None, None)
        self.assertEqual((simulate_sale(position, R(10)).taxable, simulate_sale(position, R(20)).taxable), (R(0), R(500)))
        self.assertIn("steuerfrei", position.old_note)
        result = simulate_plan(RebalancingPlan((PlannedTrade("verkauf", "d", "i", None, fee=None),), fee_fixed=20), (position,), {"i": "stock"},
                               {"s": TaxState("s", "Bank", R(0), R(0), R(0), R(0))}, {"d": "s"}).trades[0]
        self.assertEqual((result.gain, result.tax_free, result.taxable), (R(1480), R(990), R(490)))

    def test_loss_from_old_stock_does_not_reach_the_pot(self):
        position = lot_position("d", "i", R(10), R(50), (OpenLot(OLD, R(10), R(1000)),), "stock", None, None)
        self.assertEqual((position.gain, simulate_sale(position, R(10)).taxable), (R(-500), R(0)))

    def test_old_fund_is_taxed_only_on_gain_since_2018(self):
        lots = (OpenLot(OLD, R(10), R(1000), legacy_gain=R(400)),)
        position = lot_position("d", "i", R(10), R(200), lots, "ETF", R(3, 10), None)
        sale = simulate_sale(position, R(5))
        self.assertEqual((sale.taxable, sale.tax_free, sale.legacy_gain), (R(210), R(200), R(0)))
        self.assertIn("100.000", sale.old_note)

    def test_old_bond_and_unknown_class_stay_open(self):
        bond = lot_position("d", "i", R(10), R(200), (OpenLot(OLD, R(10), R(1000)),), "bond", None, None)
        unknown = lot_position("d", "i", R(10), R(200), (OpenLot(NEW, R(10), R(1000)),), None, None, None)
        for position in (bond, unknown):
            self.assertIsNone(position.tax)
            self.assertIn("nicht berechnet", position.tax_note)
        self.assertIsNotNone(tax_problem(bond, "bond"))


class AvailablePotTests(unittest.TestCase):
    account = Account("a", "Depot", "position", "depot", "Bank", None, None, True, 1)
    subject = TaxSubject("o", "Bank", "Person A", ("a",), 1)

    def _state(self, day, before, after, document):
        return SimpleNamespace(account_id=None, depot_account_id="a", as_of=day, currency="EUR", document_id=document, bank="bank",
                               source="TAX_NOTICE_STATE",
                               pots=(LossOffsetPotRecord("STOCK_LOSSES", ExactValue(before) if before else None, ExactValue(after)),))

    def _sale(self, day, basis):
        return LossPotActivity(day, "SELL", ("a",), ("st",), (f"beleg-{day}",), ExactValue(basis))

    def _stock(self, rows):
        return next(row for row in rows if row.pot == "STOCK_LOSSES")

    def test_bank_state_wins_and_later_sales_are_added(self):
        first = self._sale(date(2025, 3, 1), "-300")
        states = (self._state(first.day, "0", "300", first.document_ids[0]), self._state(date(2025, 6, 30), None, "500", "d2"))
        for activity, expected in (((first,), 500), ((first, self._sale(date(2025, 8, 1), "120")), 380)):
            row = self._stock(review_loss_pots(2025, (self.account,), (Instrument("st", "Aktie", "stock"),), (self.subject,), (), states,
                                               date(2025, 12, 15), activity=activity))
            self.assertEqual((row.current, row.available), (R(300) if len(activity) == 1 else R(180), R(expected)))

    def test_bank_state_carries_into_the_next_year(self):
        first = self._sale(date(2024, 3, 1), "-300")
        states = {2024: (self._state(first.day, "0", "300", first.document_ids[0]), self._state(date(2024, 12, 30), None, "500", "d2"))}
        row = self._stock(review_loss_pot_history(
            2025, 2024, (self.account,), (Instrument("st", "Aktie", "stock"),), (self.subject,), (), (), date(2025, 12, 15),
            lambda year: states.get(year, ()), lambda year: (first,) if year == 2024 else ()))
        self.assertEqual((row.current, row.available), (R(300), R(500)))


if __name__ == "__main__":
    unittest.main()
