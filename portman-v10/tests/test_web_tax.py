from datetime import date
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, ExemptionOrder, TaxConsumption, TaxSummary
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
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/tax")).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/tax"}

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
            html = self._get("/tax?year=2025")
        self.assertIn("<strong>Zeitversatz</strong> (-20.00 EUR)", html)
        self.assertIn('href="/documents/adjustment">Steuerausgleich vom 03.11.2025</a>', html)

    def test_create_subject_and_order_then_change_with_revision(self):
        html = self._get("/tax")
        self.assertIn('href="/tax"', html, "Navigation")
        self.assertIn("Noch keine Steuerbezüge", html)
        subject = self._subject()
        self.assertEqual(subject.account_ids, tuple(sorted((self.giro.account_id, self.depot.account_id))))

        page = f"/tax/{subject.tax_subject_id}?year=2026"
        detail = self._get(page)
        self.assertIn('id="tax-order">kein Auftrag', detail)
        self.assertIn('name="valid_from" type="date" required value="2026-01-01"', detail)
        saved = self._post(f"/tax/{subject.tax_subject_id}/order",
                           {"tax_year": "2026", "valid_from": "2026-01-01", "valid_to": "", "amount": "1000,00", "expected_revision": ""})
        self.assertEqual(saved.status_code, 303)
        self.assertIn("year=2026", saved.headers["Location"])
        detail = self._get(page)
        self.assertIn('id="tax-order">1000 EUR', detail)  # Kern speichert kanonisch
        self.assertIn("gültig 2026-01-01 bis offen · Revision 1", detail)

        changed = self._post(f"/tax/{subject.tax_subject_id}/order",
                             {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "801", "expected_revision": "1"})
        self.assertEqual(changed.status_code, 303)
        stale = self._post(f"/tax/{subject.tax_subject_id}/order",
                           {"tax_year": "2026", "valid_from": "2026-01-01", "amount": "500", "expected_revision": "1"})
        self.assertEqual(stale.status_code, 409)
        self.assertIn("inzwischen geändert", stale.get_data(as_text=True))
        summary = self.workflow.get_tax_summary(subject.tax_subject_id, 2026)
        self.assertEqual((summary.order.amount.text, summary.order.revision), ("801", 2))

        listing = self._get("/tax?year=2026")
        row = listing[listing.index(f'id="tax-{subject.tax_subject_id}"'):listing.index("</tr>", listing.index(f'id="tax-{subject.tax_subject_id}"'))]
        self.assertIn("801 EUR", row)
        self.assertIn("Giro comdirect", row)
        self.assertIn("Depot comdirect", row)

    def test_loss_pot_setting_is_saved_per_institution_with_revision(self):
        default = self.workflow.get_tax_institution_setting("comdirect")
        self.assertEqual((default.track_loss_pots, default.revision), (True, 0))
        response = self._post("/tax/loss-pot-setting", {"institution": "comdirect", "track_loss_pots": "0",
                                                         "expected_revision": "0", "year": "2025"})
        self.assertEqual(response.status_code, 303)
        self.assertIn("saved=loss-pots", response.headers["Location"])
        saved = self.workflow.get_tax_institution_setting("COMDIRECT")
        self.assertEqual((saved.institution, saved.track_loss_pots, saved.revision), ("comdirect", False, 1))
        stale = self._post("/tax/loss-pot-setting", {"institution": "comdirect", "track_loss_pots": "1",
                                                      "expected_revision": "0", "year": "2025"})
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(self.workflow.get_tax_institution_setting("comdirect").track_loss_pots)
        self.store.save_account(AccountInput("ING Giro", "cash", "checking", "ING", "EUR"), None)
        page = self._get("/tax?year=2025")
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

    def test_subject_needs_account_and_edit_checks_revision(self):
        empty = self._post("/tax", {"bank_owner_context": "Bank", "owner_label": "X"})
        self.assertEqual(empty.status_code, 400)
        self.assertIn("mindestens ein Konto", empty.get_data(as_text=True))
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
            detail = self._get(f"/tax/{subject.tax_subject_id}?year=2026")
        self.assertIn('id="tax-used">Unbekannt<', detail)
        self.assertIn('id="tax-available">Unbekannt<', detail)
        self.assertIn('id="tax-source">2026-06-30', detail)
        table = detail[detail.index('id="tax-consumptions"'):detail.index("</table>", detail.index('id="tax-consumptions"'))]
        self.assertIn("Einzelverbrauch", table)
        self.assertIn("120.50 EUR", table)
        self.assertIn("kumulierter Stand", table)
        self.assertIn('href="/documents/doc-b"', table)
        self.assertNotIn("0 EUR", table.replace("120.50 EUR", ""))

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
            html = self._get("/tax?year=2026")
        section = html[html.index('id="tax-year-overview"'):html.index("</section>")]
        self.assertIn("Steuerübersicht 2026", section)
        self.assertIn("Kapitalertragsteuer", section)
        self.assertIn("4.82 EUR", section)
        self.assertIn("unvollständig", section)
        missing = section[section.index('id="tax-missing-details"'):]
        self.assertIn("In Anspruch genommener Freistellungsauftrag", missing[:400], "durchgehend unbekannt: als Hinweis")
        # Nutzerauftrag 20.11.2026: Mitteilungen im aufklappbaren Monat (Zuflussmonat), standardmäßig zu.
        self.assertIn('<details class="tax-month" id="tax-month-2">', section)
        self.assertNotIn("Einzelne Steuermitteilungen", section)
        notices = section[section.index('id="tax-notices-2"'):]
        self.assertIn("/transactions/event-1", notices)
        self.assertIn("3.82 EUR", notices)
        self.assertIn("unbekannt", notices)
        advance = section[section.index('id="tax-advance"'):]
        self.assertIn("Depot comdirect", advance)
        self.assertIn("37.75 EUR", advance)

    def test_overview_per_subject_is_collapsed_and_unassigned_accounts_are_named(self):
        """Nutzerauftrag 20.11.2026: Freistellung je Bank/Steuerbezug eingeklappt; Konten ohne Bezug als Hinweis; KiSt-Einstellung."""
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
            html = self._get("/tax?year=2026")
        self.assertIn(f'<details class="section-fold tax-subject-fold" id="tax-fold-{subject.tax_subject_id}">', html)
        self.assertIn("keine KiSt", html)
        self.assertIn('<details class="section-fold" id="tax-fold-all">', html)
        self.assertIn("ohne Steuerbezug: Depot ING", html)
        self.assertLess(html.index('id="tax-subject-list"'), html.index('id="tax-fold-all"'), "Aufträge zuerst")
        detail = self._get(f"/tax/{subject.tax_subject_id}?year=2026")
        self.assertIn('name="no_church_tax" value="1" checked', detail)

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
            html = self._get("/tax?year=2026")
        months = html[html.index('id="tax-months"'):]
        months = months[:months.index("Monat des Zuflusses")]
        self.assertIn("Ertrag brutto", months)
        march = months[months.index("März"):months.index("Mai")]
        self.assertIn("3.82 EUR", march)
        self.assertIn('<span class="check-point">unbekannt</span>', march)
        self.assertIn("8 EUR (unvollständig)", months[months.index("Mai"):])
        self.assertNotIn("Januar", months, "nur Monate mit Belegen")

    def test_tax_year_overview_says_when_nothing_is_documented(self):
        html = self._get("/tax?year=2026")
        self.assertIn('id="tax-year-empty"', html)

    def test_year_navigation_and_unknown_subject(self):
        subject = self._subject()
        detail = self._get(f"/tax/{subject.tax_subject_id}?year=2025")
        self.assertIn(f'href="/tax/{subject.tax_subject_id}?year=2024"', detail)
        self.assertIn(f'href="/tax/{subject.tax_subject_id}?year=2026"', detail)
        self.assertIn("Freistellungsaufträge 2026", self._get("/tax?year=abc").replace(str(date.today().year), "2026"))
        self._get("/tax/unbekannt", status=404)

    def test_writes_require_session_token(self):
        response = self.client.post("/tax", base_url=BASE_URL, headers=self.headers,
                                    data={"bank_owner_context": "B", "owner_label": "X", "account_ids": [self.giro.account_id]})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workflow.list_tax_subjects().items, ())


if __name__ == "__main__":
    unittest.main()
