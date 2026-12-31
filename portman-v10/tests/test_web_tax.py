from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, ExemptionOrder, ExemptionOrderInput, TaxConsumption, TaxSummary
from portman_v10.application.loss_pot_reconciliation import LossPotComparison, LossPotReview, LossPotTimingAdjustment
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebTaxTests(unittest.TestCase):
    """V10-70/23/24: Steuerbezüge und Freistellungsaufträge über den Vertrag pflegen; Verbrauch/Rest nur aus dem Kern."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro comdirect", "cash", "checking", "comdirect", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot comdirect", "position", "depot", "comdirect", reference_account_id=self.giro.account_id), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/neu/steuern?ansicht=einstellungen")).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/neu/steuern"}

    def _get(self, path, status=200):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, status, path)
        return unescape(response.get_data(as_text=True))

    def _post(self, path, data):
        return self.client.post(path, base_url=BASE_URL, headers=self.headers, data={"_csrf_token": self.token, **data})

    def _subject(self):
        response = self._post("/tax", {"bank_owner_context": "comdirect – Einzelperson", "owner_label": "Test Person",
                                       "account_ids": [self.giro.account_id, self.depot.account_id]})
        self.assertEqual(response.status_code, 303)
        return self.workflow.list_tax_subjects().items[0]

    def test_loss_pot_timing_difference_links_adjustment_document(self):
        gap_day, adjustment_day = date(2025, 10, 30), date(2025, 11, 3)
        zero = RationalAmount(0)
        adjustment = LossPotTimingAdjustment(adjustment_day, "adjustment", "TAX_ADJUSTMENT")
        gap = LossPotComparison(gap_day, ExactValue("20"), zero, RationalAmount(-20), "sale", "", adjustment)
        settled = LossPotComparison(adjustment_day, ExactValue("0"), zero, zero, "adjustment", "")
        row = LossPotReview("Bank", "Test", "STOCK_LOSSES", adjustment_day, zero, zero, 0, 0,
                            ExactValue("0"), "adjustment", current=zero, calculated_at_reference=zero, difference=zero,
                            current_date=date(2025, 12, 31), comparisons=(gap, settled))
        with patch("portman_v10.application.loss_pot_reconciliation.review_loss_pot_history", return_value=(row,)):
            html = self._get("/neu/steuern?ansicht=toepfe&jahr=2025")
        self.assertIn("<strong>Zeitversatz</strong> (−20,00\xa0€)", html)
        self.assertIn('href="/documents/adjustment">Steuerausgleich vom 3. November 2025</a>', html)

    def test_create_subject_and_order_then_change_with_revision(self):
        html = self._get("/neu/steuern")
        self.assertIn('href="/neu/steuern"', html, "Navigation")
        self.assertIn("Noch kein Steuerbezug angelegt", html)
        subject = self._subject()
        self.assertEqual(subject.account_ids, tuple(sorted((self.giro.account_id, self.depot.account_id))))

        page = "/neu/steuern?ansicht=freistellung&jahr=2026"
        detail = self._get(page)
        self.assertIn("/ kein Auftrag", detail)
        self.assertIn('name="valid_from" type="date" required value="2026-01-01"', detail)
        saved = self._post(f"/tax/{subject.tax_subject_id}/order",
                           {"tax_year": "2026", "valid_from": "2026-01-01", "valid_to": "", "amount": "1000,00", "expected_revision": ""})
        self.assertEqual(saved.status_code, 303)
        self.assertIn("jahr=2026", saved.headers["Location"])
        detail = self._get(saved.headers["Location"])
        self.assertIn("Freistellungsauftrag gespeichert.", detail)
        self.assertIn("/ 1.000,00\xa0€", detail)
        self.assertIn('name="expected_revision" value="1"', detail)

        changed = self._post(f"/tax/{subject.tax_subject_id}/order",
                             {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "801", "expected_revision": "1"})
        self.assertEqual(changed.status_code, 303)
        stale = self._post(f"/tax/{subject.tax_subject_id}/order",
                           {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "500", "expected_revision": "1"})
        self.assertEqual(stale.status_code, 409)
        rejected = unescape(stale.get_data(as_text=True))
        self.assertIn("inzwischen geändert", rejected)
        self.assertIn('required value="500"', rejected, "eingegebener Betrag bleibt stehen")
        summary = self.workflow.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual((summary.order.amount.text, summary.order.revision), ("801", 2))

        self.assertIn("/ 801,00\xa0€", self._get(page))
        settings = self._get("/neu/steuern?ansicht=einstellungen")
        self.assertIn("Test Person · Giro comdirect, Depot comdirect" if self.giro.account_id < self.depot.account_id
                      else "Test Person · Depot comdirect, Giro comdirect", settings)

    def test_loss_pot_setting_is_saved_per_institution_with_revision(self):
        default = self.workflow.get_tax_institution_setting("comdirect")
        self.assertEqual((default.track_loss_pots, default.revision), (True, 0))
        response = self._post("/tax/loss-pot-setting", {"institution": "comdirect", "track_loss_pots": "0",
                                                         "expected_revision": "0", "year": "2025"})
        self.assertEqual(response.status_code, 303)
        self.assertIn("Verlusttöpfe comdirect gespeichert.", self._get(response.headers["Location"]))
        saved = self.workflow.get_tax_institution_setting("COMDIRECT")
        self.assertEqual((saved.institution, saved.track_loss_pots, saved.revision), ("comdirect", False, 1))
        stale = self._post("/tax/loss-pot-setting", {"institution": "comdirect", "track_loss_pots": "1",
                                                      "expected_revision": "0", "year": "2025"})
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(self.workflow.get_tax_institution_setting("comdirect").track_loss_pots)
        self.store.save_account(AccountInput("ING Giro", "cash", "checking", "ING", "EUR"), None)
        page = self._get("/neu/steuern?ansicht=einstellungen&jahr=2025")
        self.assertIn('id="loss-pot-settings"', page)
        self.assertIn('value="0" selected', page)
        self.assertIn('value="1" selected', page)

    def test_invalid_order_input_changes_nothing(self):
        subject = self._subject()
        cases = (
            {"tax_year": "2026", "valid_from": "2025-12-01", "amount": "100"},
            {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "-5"},
            {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "1.000,00"},
            {"tax_year": "2026", "valid_from": "", "amount": "100"},
        )
        for data in cases:
            with self.subTest(data=data):
                response = self._post(f"/tax/{subject.tax_subject_id}/order", {**data, "expected_revision": ""})
                self.assertEqual(response.status_code, 400)
                self.assertIn("nicht gespeichert", response.get_data(as_text=True))
        self.assertIsNone(self.workflow.get_tax_summary(subject.tax_subject_id, 2026).order)
        following = {"valid_from": "2027-01-01", "amount": "100", "expected_revision": ""}
        response = self._post(f"/tax/{subject.tax_subject_id}/order", {**following, "tax_year": "2026"})
        self.assertIn("Einen Auftrag für 2027", response.get_data(as_text=True))
        self.assertEqual(self._post(f"/tax/{subject.tax_subject_id}/order", {**following, "tax_year": "2027"}).status_code, 303)
        self.assertEqual(self.workflow.get_tax_summary(subject.tax_subject_id, 2027).order.amount.text, "100")

    def test_subject_needs_account_and_edit_checks_revision(self):
        empty = self._post("/tax", {"bank_owner_context": "Bank", "owner_label": "X"})
        self.assertEqual(empty.status_code, 400)
        rejected = unescape(empty.get_data(as_text=True))
        self.assertIn("mindestens ein Konto", rejected)
        self.assertIn('required maxlength="200" value="Bank"', rejected, "Eingabe bleibt stehen")
        self.assertEqual(self.workflow.list_tax_subjects().items, ())

        subject = self._subject()
        edit = {"tax_subject_id": subject.tax_subject_id, "expected_revision": str(subject.revision),
                "bank_owner_context": "comdirect – Gemeinschaft", "owner_label": "Test Person", "account_ids": [self.giro.account_id]}
        self.assertEqual(self._post("/tax", edit).status_code, 303)
        current = self.workflow.get_tax_subject(subject.tax_subject_id)
        self.assertEqual((current.bank_owner_context, current.account_ids, current.revision),
                         ("comdirect – Gemeinschaft", (self.giro.account_id,), 2))
        stale = self._post("/tax", {**edit, "owner_label": "Andere"})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.workflow.get_tax_subject(subject.tax_subject_id).owner_label, "Test Person")

    def test_consumption_and_unknown_values_come_from_core_unchanged(self):
        subject = self._subject()
        summary = TaxSummary(
            subject.tax_subject_id, 2026, ExemptionOrder(subject.tax_subject_id, 2026, date(2026, 1, 1), None, ExactValue("1000"), 1),
            (TaxConsumption(ExactValue("120.50"), "individual", date(2026, 3, 2), ("doc-a",), "complete"),
             TaxConsumption(None, "cumulative", date(2026, 6, 30), ("doc-b",), "unknown")),
            None, None, date(2026, 6, 30), "unknown", 7)
        with patch.object(SQLiteStore, "get_tax_summary", return_value=summary):
            detail = self._get("/neu/steuern?ansicht=freistellung&jahr=2026")
        orders = detail[detail.index('id="an-tax-orders"'):]
        self.assertIn("frei: unbekannt", orders)
        self.assertIn("Beleg bis 30. Juni 2026", orders)
        self.assertIn("2 Verbrauchsmitteilungen der Bank", orders)
        self.assertRegex(orders, "02.03.2026</td><td>Einzelverbrauch</td><td class=\"num\">120,50\xa0€")
        self.assertIn("30.06.2026</td><td>kumulierter Stand", orders)
        self.assertIn('href="/documents/doc-b"', orders)
        self.assertNotRegex(orders[:orders.index("</details>")], ">0,00", "unbekannt ist nicht null")

    def test_tax_year_overview_shows_core_totals_notices_and_advance_tax(self):
        """V10-129: Jahressummen, Einzelmitteilungen und Vorabpauschalen nur aus get_tax_year_overview; unbekannt bleibt sichtbar."""
        from portman_v10.application.contracts import (
            AdvanceTaxEntry, TaxComponentTotal, TaxComponentValue, TaxNoticeEntry, TaxYearOverview,
        )

        overview = TaxYearOverview(2026, None, (
            TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("4.82"), 2, "complete"),
            TaxComponentTotal("other", "taxable_amount", "EUR", ExactValue("19.98"), 2, "incomplete"),
            TaxComponentTotal("other", "exemption_order_used", "EUR", None, 2, "unknown"),
            TaxComponentTotal("advance_detail", "advance_before_partial_exemption", "EUR", ExactValue("37.75"), 1, "complete"),
        ), (
            TaxNoticeEntry("event-1", date(2026, 2, 18), "DIVIDEND", "Ertrag", (), (self.giro.account_id,), ("doc-1",), (
                TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("3.82")),
                TaxComponentValue("other", "exemption_order_used", "EUR", None),
            )),
        ), (
            AdvanceTaxEntry("notice-1", "instrument-x", self.depot.account_id, date(2026, 1, 2), None, (
                TaxComponentValue("advance_detail", "advance_before_partial_exemption", "EUR", ExactValue("37.75")),
            )),
        ), False, 3)
        with patch.object(self.workflow, "get_tax_year_overview", return_value=overview):
            html = self._get("/neu/steuern?ansicht=belege&jahr=2026")
        totals = html[html.index('id="tax-totals-section"'):html.index('id="tax-notices-section"')]
        self.assertIn("Kapitalertragsteuer", totals)
        self.assertIn("4,82\xa0€", totals)
        self.assertIn("unvollständig", totals)
        missing = totals[totals.index('id="tax-missing-details"'):]
        self.assertIn("In Anspruch genommener Freistellungsauftrag", missing[:400], "durchgehend unbekannt: als Hinweis")
        notices = html[html.index('id="tax-notices"'):html.index('id="tax-advance-section"')]
        self.assertIn("/transactions/event-1", notices)
        self.assertIn("3,82\xa0€", notices)
        self.assertIn("unbekannt", notices)
        advance = html[html.index('id="tax-advance"'):]
        self.assertIn("Depot comdirect", advance)
        self.assertIn("37,75\xa0€", advance)

    def test_unassigned_accounts_are_named_and_church_tax_is_shown(self):
        """Nutzerauftrag 20.11.2026: Konten ohne Bezug stehen unter „Offene Punkte“; Kirchensteuer in den Einstellungen."""
        from portman_v10.application.contracts import TaxComponentValue, TaxNoticeEntry, TaxYearOverview

        ing = self.store.save_account(AccountInput("Depot ING", "position", "depot", "ING"), None)
        response = self._post("/tax", {"bank_owner_context": "comdirect – Einzelperson", "owner_label": "Test Person",
                                       "account_ids": [self.giro.account_id, self.depot.account_id], "no_church_tax": "1"})
        self.assertEqual(response.status_code, 303)
        subject = self.workflow.list_tax_subjects().items[0]
        self.assertTrue(subject.no_church_tax)
        notice = TaxNoticeEntry("event-ing", date(2026, 2, 18), "DIVIDEND", "Ertrag", (), (ing.account_id,), (), (
            TaxComponentValue("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("0")),))
        overview = TaxYearOverview(2026, None, (), (notice,), (), False, 3)
        with patch.object(self.workflow, "get_tax_year_overview", return_value=overview):
            html = self._get("/neu/steuern?jahr=2026")
        points = html[html.index('id="tax-points"'):]
        self.assertIn("ohne Steuerbezug: Depot ING", points)
        self.assertIn("ansicht=einstellungen", points)
        settings = self._get("/neu/steuern?ansicht=einstellungen")
        self.assertIn("keine Kirchensteuer", settings)
        self.assertIn('name="no_church_tax" value="1" checked', settings)

    def test_tax_year_overview_shows_core_month_totals(self):
        """Monatsansicht: Zeile je Monat aus TaxYearOverview.months; unbekannt/unvollständig sichtbar markiert, nie 0."""
        from portman_v10.application.contracts import TaxComponentTotal, TaxMonthTotal, TaxYearOverview

        overview = TaxYearOverview(2026, None, (TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("4.82"), 2, "complete"),),
                                   (), (), False, 3, months=(
            TaxMonthTotal(3, (TaxComponentTotal("tax", "CAPITAL_GAINS_TAX", "EUR", ExactValue("3.82"), 1, "complete"),
                              TaxComponentTotal("other", "exemption_order_used", "EUR", None, 1, "unknown"))),
            TaxMonthTotal(5, (TaxComponentTotal("other", "gross_income", "EUR", ExactValue("8"), 2, "incomplete"),)),
        ))
        with patch.object(self.workflow, "get_tax_year_overview", return_value=overview):
            html = self._get("/neu/steuern?ansicht=belege&jahr=2026")
        table = html[html.index('id="an-tax-months"'):html.index('id="an-tax-kinds-section"')]
        march = table[table.index(">März<"):table.index(">Mai<")]
        self.assertIn("3,82\xa0€", march)
        self.assertIn("unbekannt", march)
        may = table[table.index(">Mai<"):]
        self.assertIn("8,00\xa0€", may)
        self.assertIn("unvollständig", may)
        self.assertNotIn(">Januar<", table, "nur Monate mit Belegen")

    def test_every_view_works_without_documents(self):
        """Leeres Profil und angelegter Steuerbezug: jeder Bereich baut sich auf, Kennungen bleiben eindeutig."""
        for prepared in (False, True):
            if prepared:
                self._subject()
            for view in ("uebersicht", "freistellung", "toepfe", "vorab", "belege", "einstellungen", "unbekannt"):
                for year in (2020, date.today().year, date.today().year + 1):
                    with self.subTest(view=view, year=year, prepared=prepared):
                        html = self._get(f"/neu/steuern?ansicht={view}&jahr={year}")
                        self.assertNotIn('role="alert"', html)
                        self.assertEqual(html.count('aria-current="page">' + {"freistellung": "Freistellung", "toepfe": "Verlusttöpfe",
                                                                              "vorab": "Vorabpauschale", "belege": "Belege & Abgleich",
                                                                              "einstellungen": "Einstellungen"}.get(view, "Übersicht")), 1)
                        ids = re.findall(r'\sid="([^"]+)"', html)
                        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("Keine einbehaltenen Steuern belegt", self._get("/neu/steuern?ansicht=belege&jahr=2020"))

    def test_year_navigation_and_former_addresses(self):
        subject = self._subject()
        key = subject.tax_subject_id
        page = self._get(f"/neu/steuern?ansicht=belege&jahr=2025&subject={key}")
        self.assertIn(f'href="/neu/steuern?ansicht=belege&jahr=2024&subject={key}"', page)
        self.assertIn(f'href="/neu/steuern?ansicht=belege&jahr=2026&subject={key}"', page)
        self.assertIn(f'value="{key}" selected', page)
        self.assertIn(f"Steuern {date.today().year}", self._get("/neu/steuern?jahr=abc"))
        for old, new in (("/tax", "/neu/steuern"), ("/tax?year=2025", "/neu/steuern?jahr=2025"),
                         (f"/tax/{key}?year=2025", f"/neu/steuern?ansicht=freistellung&jahr=2025&subject={key}"),
                         (f"/neu/analyse?tab=steuern&date=31.12.2025&subject={key}", f"/neu/steuern?ansicht=belege&jahr=2025&subject={key}"),
                         ("/neu/ueberblick?ansicht=freistellung", "/neu/steuern?ansicht=freistellung")):
            with self.subTest(old=old):
                response = self.client.get(old, base_url=BASE_URL)
                self.assertEqual((response.status_code, response.headers["Location"]), (302, new))
        self._get("/tax/unbekannt", status=404)

    def test_open_points_name_missing_order_only_from_this_year(self):
        self._subject()
        self.assertIn("Kein Freistellungsauftrag", self._get("/neu/steuern"))
        self.assertNotIn("Kein Freistellungsauftrag", self._get("/neu/steuern?jahr=2020"))

    def test_unlimited_order_continues_until_another_amount_is_entered(self):
        """V10-488: 2027 gilt der Auftrag aus 2026, solange für 2027 nichts eingetragen ist."""
        key = self._subject().tax_subject_id
        first = self.workflow.save_exemption_order(ExemptionOrderInput(key, 2026, date(2026, 1, 1), None, ExactValue("800"), None))
        page = "/neu/steuern?ansicht=freistellung&jahr=2027"
        html = self._get(page)
        self.assertIn("Auftrag aus 2026 übernommen", html)
        self.assertIn("Anderen Betrag eintragen", html)
        self.assertIn('name="expected_revision" value=""', html)
        self.assertIn('name="valid_from" type="date" required value="2027-01-01"', html)
        self.assertNotIn("Auftrag aus", self._get("/neu/steuern?ansicht=freistellung&jahr=2026"))
        self.assertIsNone(self.workflow.get_tax_summary(key, 2025).order, "nicht rückwirkend")
        changed = self.workflow.save_exemption_order(ExemptionOrderInput(key, 2026, date(2026, 1, 1), None, ExactValue("700"), first.revision))
        order = self.workflow.get_tax_summary(key, 2027).order
        self.assertEqual((order.amount, order.carried_from, order.revision), (ExactValue("700"), 2026, 0), "folgt der Änderung von 2026")
        response = self.client.post(f"/tax/{key}/order", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "tax_year": "2027", "expected_revision": "", "amount": "0", "valid_from": "2027-01-01", "valid_to": ""})
        self.assertEqual(response.status_code, 303)
        order = self.workflow.get_tax_summary(key, 2027).order
        self.assertEqual((order.amount, order.carried_from), (ExactValue("0"), None), "eigener Betrag hat Vorrang, auch 0")
        self.assertEqual(self.workflow.get_tax_summary(key, 2028).order.carried_from, 2027)
        self.workflow.save_exemption_order(ExemptionOrderInput(
            key, 2026, date(2026, 1, 1), date(2026, 12, 31), ExactValue("700"), changed.revision))
        self.assertEqual(self.workflow.get_tax_summary(key, 2027).order.amount, ExactValue("0"))

    def test_expired_own_order_stays_visible_for_changes(self):
        key = self._subject().tax_subject_id
        self.workflow.save_exemption_order(ExemptionOrderInput(key, 2026, date(2026, 1, 1), date(2026, 6, 30), ExactValue("750"), None))
        html = self._get("/neu/steuern?ansicht=freistellung&jahr=2026")
        self.assertIsNone(self.workflow.get_tax_summary(key, 2026).order)
        self.assertIn("Auftrag ändern", html)
        self.assertIn('value="750"', html)
        self.assertIn('value="2026-06-30"', html)

    def test_earlier_years_and_limited_orders_do_not_continue(self):
        key = self._subject().tax_subject_id
        self.workflow.save_exemption_order(ExemptionOrderInput(key, 2020, date(2020, 1, 1), None, ExactValue("0"), None))
        self.assertIsNone(self.workflow.get_tax_summary(key, 2023).order, "belegte Vorjahre bleiben unverändert")
        first = self.workflow.save_exemption_order(ExemptionOrderInput(key, 2026, date(2026, 1, 1), None, ExactValue("800"), None))
        self.workflow.save_exemption_order(ExemptionOrderInput(
            key, 2026, date(2026, 1, 1), date(2026, 12, 31), ExactValue("800"), first.revision))
        self.assertIsNone(self.workflow.get_tax_summary(key, 2027).order)

    def test_writes_require_session_token(self):
        response = self.client.post("/tax", base_url=BASE_URL, headers=self.headers,
                                    data={"bank_owner_context": "B", "owner_label": "X", "account_ids": [self.giro.account_id]})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workflow.list_tax_subjects().items, ())


if __name__ == "__main__":
    unittest.main()
