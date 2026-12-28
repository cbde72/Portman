"""V10-388: Überblick mit Hinweisen, Monat, Freistellung und Sparziel."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (AccountInput, ApplicationError, ErrorCode, ExactValue, ExemptionOrderInput, OpeningBalanceInput, TaxSubjectInput)
from portman_v10.application.dashboard_cash import CashTerms
from portman_v10.application.everyday import (EverydaySettings, ExemptionNeed, SavingsGoal, exemption_hints, exemption_plan, missing_payments,
                                              savings_projection, stale_accounts, term_hints)
from portman_v10.domain.rational import RationalAmount as R
from portman_v10.infrastructure.everyday import EVERYDAY_NAME, load_everyday, save_everyday
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
TODAY = date(2026, 12, 24)


def need(key, order, expected, used=0, available=0, withheld=0):
    return ExemptionNeed(key, key, None if order is None else R(order), R(used), R(available), R(withheld),
                         None if expected is None else R(expected))


class EverydayCalculationTests(unittest.TestCase):
    def test_missing_payment_only_for_held_paper_without_payment_near_the_anniversary(self):
        entries = [("a", date(2025, 11, 10), R(50)), ("b", date(2025, 11, 10), R(20)), ("b", date(2026, 11, 28), R(21)),
                   ("sold", date(2025, 11, 10), R(9)), ("late", date(2025, 12, 15), R(5)), (None, date(2025, 11, 10), R(1))]
        found = missing_payments(entries, {"a", "b", "late"}, TODAY)
        self.assertEqual([(item.instrument_id, item.expected, item.previous_amount) for item in found], [("a", date(2026, 11, 10), R(50))])
        unknown = missing_payments([("a", date(2025, 11, 10), None)], {"a"}, TODAY)
        self.assertIsNone(unknown[0].previous_amount, "unbekannter Vorjahresbetrag ist nicht 0")

    def test_quarterly_payer_is_not_reported_while_payments_continue(self):
        days = [date(2025, 9, 15), date(2025, 12, 15), date(2026, 3, 15), date(2026, 6, 15), date(2026, 9, 15), date(2026, 12, 15)]
        self.assertEqual(missing_payments([("q", day, R(1)) for day in days], {"q"}, TODAY), ())

    def test_stale_account_compares_with_its_own_rhythm(self):
        monthly = [TODAY - timedelta(days=60 + 30 * step) for step in range(6)]
        quarterly = [TODAY - timedelta(days=60 + 91 * step) for step in range(4)]
        found = stale_accounts({"monatlich": monthly, "vierteljährlich": quarterly, "selten": monthly[:3]}, TODAY)
        self.assertEqual([(item.account_id, item.usual_gap) for item in found], [("monatlich", 30)])

    def test_term_hints_ignore_inactive_and_distant_terms(self):
        terms = {"bald": CashTerms(end=TODAY + timedelta(days=10)), "vorbei": CashTerms(end=TODAY - timedelta(days=1)),
                 "fern": CashTerms(end=TODAY + timedelta(days=46)), "zu": CashTerms(end=TODAY), "offen": CashTerms(rate=Decimal(2))}
        found = term_hints(terms, {"bald", "vorbei", "fern", "offen"}, TODAY)
        self.assertEqual([(item.subject, item.days, item.urgent) for item in found], [("vorbei", -1, True), ("bald", 10, True)])

    def test_exemption_follows_need_and_keeps_existing_orders(self):
        plan = exemption_plan([need("a", 700, 200), need("b", 300, 600), need("c", None, None)], 1000, 2026)
        self.assertEqual({row.need.tax_subject_id: row.suggested for row in plan.rows}, {"a": 200, "b": 600, "c": 0})
        self.assertEqual((plan.spare, plan.ordered, plan.orders_unknown), (200, R(1000), 1))
        self.assertEqual(plan.saving, R(300) * R(26375, 100000), "300 € mehr freigestellt")

    def test_exemption_never_exceeds_allowance(self):
        plan = exemption_plan([need("a", 600, 900), need("b", 400, 5000), need("c", 200, None)], 1000, 2026)
        self.assertEqual(sum(row.suggested for row in plan.rows), 1000)
        self.assertEqual((plan.spare, plan.exceeded), (0, True))
        self.assertEqual([hint.subject for hint in exemption_hints(plan)], ["summe"])
        self.assertEqual(exemption_plan([need("a", None, None)], 1000, 2026).rows[0].suggested, 0)

    def test_cents_are_rounded_up_to_whole_euros(self):
        plan = exemption_plan([ExemptionNeed("a", "a", None, None, None, None, R(10001, 100))], 1000, 2026)
        self.assertEqual(plan.rows[0].suggested, 101)

    def test_misplaced_exemption_needs_tax_and_spare_room_elsewhere(self):
        self.assertTrue(exemption_plan([need("a", 100, 0, 100, 0, 30), need("b", 900, 0, 0, 900)], 1000, 2026).misplaced)
        self.assertFalse(exemption_plan([need("a", 100, 0, 100, 0, 30), need("b", 900, 0, 890, 10)], 1000, 2026).misplaced)

    def test_allowance_is_derived_from_a_joint_order_unless_chosen(self):
        self.assertEqual(exemption_plan([need("a", 1300, 0)], None, 2026).allowance, 2000)
        self.assertEqual(exemption_plan([need("a", 1000, 0), need("b", 500, 0)], None, 2026).allowance, 1000)
        self.assertTrue(exemption_plan([need("a", 1300, 0)], 1000, 2026).exceeded)

    def test_projection_without_return_is_plain_saving(self):
        goal = SavingsGoal(Decimal(2200), Decimal(100), Decimal(0), Decimal(0), until=date(2027, 12, 24))
        found = savings_projection(Decimal(1000), goal, TODAY)
        self.assertEqual((found.reached, found.needed_monthly, found.real_target), (date(2027, 12, 24), Decimal("100.00"), Decimal("2200.00")))
        self.assertEqual((found.points[-1].value, found.points[-1].paid_in), (Decimal("2200.00"), Decimal("2200.00")))

    def test_projection_compounds_yearly_rate_exactly(self):
        found = savings_projection(Decimal(1000), SavingsGoal(Decimal(1100), rate=Decimal(10), until=date(2027, 12, 24)), TODAY)
        self.assertEqual(found.points[1].value, Decimal("1100.00"), "10 % im Jahr, nicht monatlich 10/12")
        self.assertEqual(found.needed_monthly, Decimal("0.00"))
        self.assertLess(found.scenarios[2].reached, found.scenarios[1].reached)
        never = savings_projection(Decimal(1000), SavingsGoal(Decimal(5000), rate=Decimal(0)), TODAY)
        self.assertIsNone(never.reached)

    def test_settings_roundtrip_and_damaged_file(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            settings = EverydaySettings(2000, SavingsGoal(Decimal("50000.5"), Decimal(250), basis="depots", until=date(2035, 1, 1)))
            save_everyday(folder, settings)
            self.assertEqual(load_everyday(folder), settings)
            save_everyday(folder, EverydaySettings())
            self.assertEqual(load_everyday(folder), EverydaySettings())
            with self.assertRaises(ApplicationError):
                save_everyday(folder, EverydaySettings(1500))
            (folder / EVERYDAY_NAME).write_text("{kaputt", encoding="utf-8")
            self.assertEqual(load_everyday(folder), EverydaySettings())


class EverydayPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        store = SQLiteStore(folder / "v10.sqlite")
        store.migrate()
        self.workflow = ImportWorkflow(store, folder)
        self.addCleanup(self.workflow.close)
        self.today = date.today()
        self.cash = self.workflow.save_account(AccountInput("Festgeld A", "cash", "fixed_term", "Bank A", "EUR"))
        store.record_opening(OpeningBalanceInput("start", self.cash.account_id, self.today - timedelta(days=1), "EUR", ExactValue("1000")))
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, url, status=200):
        response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, status)
        return response.get_data(as_text=True)

    def _post(self, **data):
        self._get("/neu/analyse?tab=ueberblick")
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        return self.client.post("/neu/ueberblick/einstellungen", data={"_csrf_token": token, **data}, base_url=BASE_URL, headers={"Origin": BASE_URL},
                                follow_redirects=True).get_data(as_text=True)

    def test_hints_name_terms_and_failed_checks_do_not_hide_the_rest(self):
        self.assertIn('id="ev-no-hints"', self._get("/neu/analyse?tab=ueberblick"))
        self.assertEqual(self._get("/neu/ueberblick/anzahl").strip(), "")
        self.workflow.save_cash_terms({self.cash.account_id: CashTerms(Decimal(3), None, self.today + timedelta(days=5))})
        with patch.object(ImportWorkflow, "get_exemption_plan", side_effect=ApplicationError(ErrorCode.NOT_FOUND, "defekt")), \
                patch("portman_v10.infrastructure.everyday.build_exemption_plan", side_effect=ApplicationError(ErrorCode.NOT_FOUND, "defekt")):
            html = self._get("/neu/analyse?tab=ueberblick")
        self.assertIn("Festgeld A: Laufzeit läuft in 5 Tagen aus", html)
        self.assertIn("Nicht prüfbar: Freistellungsaufträge.", html)
        self.assertIn("1 Hinweis, davon 1 dringend", self._get("/neu/ueberblick/anzahl"))
        self.assertIn('href="/neu/analyse?tab=ueberblick"', self._get("/neu/ueberblick/anzahl"))
        page = self._get("/neu")
        self.assertIn('hx-get="/neu/ueberblick/anzahl"', page[page.index('<footer class="statusbar">'):], "Hinweise in der Statuszeile")
        self.assertEqual(page.count('hx-get="/neu/ueberblick/anzahl"'), 1)

    def test_overview_is_an_analysis_tab_and_former_addresses_lead_there(self):
        html = self._get("/neu/analyse?tab=ueberblick&ansicht=ziel")
        rail = html[html.index('<nav class="rail"'):html.index("</nav>")]
        self.assertNotIn(">Überblick<", rail)
        self.assertRegex(html, r'<a class="tab is-active"[^>]*>Überblick</a>')
        self.assertRegex(html, r'<a class="subtab is-active"[^>]*>Sparziel</a>')
        self.assertNotIn('id="an-filter"', html, "Depot und Stichtag wirken im Überblick nicht")
        self.assertIn('id="ev-no-hints"', self._get("/neu/analyse?tab=ueberblick&ansicht=unsinn"))
        for former, target in (("/neu/ueberblick", "/neu/analyse?tab=ueberblick"),
                               ("/neu/ueberblick?ansicht=ziel", "/neu/analyse?tab=ueberblick&ansicht=ziel"),
                               ("/neu/ueberblick?ansicht=monat&monat=2026-11", "/neu/analyse?tab=ueberblick&ansicht=monat&monat=2026-11"),
                               ("/neu/ueberblick?ansicht=freistellung", "/neu/steuern?ansicht=freistellung")):
            response = self.client.get(former, base_url=BASE_URL)
            self.assertEqual((response.status_code, response.headers["Location"]), (302, target))

    def test_month_shows_change_and_rejects_future_and_nonsense(self):
        day = self.today - timedelta(days=1)
        html = self._get(f"/neu/analyse?tab=ueberblick&ansicht=monat&monat={day:%Y-%m}")
        self.assertIn("1.000,00\xa0€", html)
        self.assertIn("Keine Erträge gebucht.", html)
        self._get("/neu/analyse?tab=ueberblick&ansicht=monat&monat=2026-13", 400)
        self.assertIn("Der Monat liegt in der Zukunft.", self._get("/neu/analyse?tab=ueberblick&ansicht=monat&monat=2999-01"))

    def test_exemption_page_uses_orders_and_saved_allowance(self):
        self.assertIn("Noch kein Steuerbezug angelegt", self._get("/neu/steuern?ansicht=freistellung"))
        subject = self.workflow.save_tax_subject(TaxSubjectInput("Bank A", "Person", (self.cash.account_id,), None, no_church_tax=True))
        self.workflow.save_exemption_order(ExemptionOrderInput(subject.tax_subject_id, self.today.year, date(self.today.year, 1, 1), None,
                                                               ExactValue("1200"), None))
        self.assertNotIn("über dem Pauschbetrag", self._get("/neu/steuern?ansicht=freistellung"))
        self.assertIn("über dem Pauschbetrag", self._post(section="pauschbetrag", allowance="1000"))
        html = self._post(section="pauschbetrag", allowance="2000")
        self.assertIn("Pauschbetrag gespeichert.", html)
        self.assertNotIn("über dem Pauschbetrag", html)
        self.assertIn("1.200,00\xa0€", html[html.index('id="ev-exemption"'):])

    def test_goal_is_validated_saved_and_removable(self):
        refused = self.client.post("/neu/ueberblick/einstellungen", data={"section": "ziel", "target": "5"}, base_url=BASE_URL, headers={"Origin": BASE_URL})
        self.assertGreaterEqual(refused.status_code, 400)
        self.assertIn("keine gültige Zahl", self._post(section="ziel", target="viel", rate="5"))
        self.assertIsNone(self.workflow.get_everyday_settings().goal)
        html = self._post(section="ziel", target="2.200,00", monthly="100", rate="0", inflation="0", basis="wealth", until="")
        self.assertIn("Ziel erreicht", html)
        self.assertIn("1.000,00\xa0€", html)
        self.assertEqual(self.workflow.get_everyday_settings().goal.target, Decimal("2200.00"))
        self._post(section="ziel", target="1.000.000", monthly="1.500", rate="5", basis="wealth")
        goal = self.workflow.get_everyday_settings().goal
        self.assertEqual((goal.target, goal.monthly), (Decimal(1000000), Decimal(1500)), "Punkte trennen Tausender")
        self.assertNotIn("Ziel erreicht", self._post(section="ziel-entfernen"))


if __name__ == "__main__":
    unittest.main()
