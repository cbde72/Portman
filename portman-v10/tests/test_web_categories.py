from dataclasses import replace
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, OpeningBalanceInput, Search, TransactionDetail
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebCategoryTests(unittest.TestCase):
    """V10-65: Kategorien pflegen, manuell zuordnen, Gegenparteiregel anlegen – alles über den Anwendungsvertrag."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "Bank", "EUR"), None)
        self.store.record_opening(OpeningBalanceInput("o1", giro.account_id, date(2026, 1, 2), currency="EUR", amount=ExactValue("100")))
        self.event_id = self.store.search_transactions(Search()).items[0].event_id
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/categories")).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/categories"}

    def _get(self, path, status=200):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, status, path)
        return response.get_data(as_text=True)

    def _post(self, path, **data):
        return self.client.post(path, base_url=BASE_URL, headers=self.headers, data={"_csrf_token": self.token, **data})

    def _category(self, name="Energie"):
        self.assertEqual(self._post("/categories", name=name).status_code, 303)
        return next(item for item in self.workflow.list_cash_flow_categories().items if item.name == name)

    def test_create_and_rename_with_revision(self):
        html = self._get("/categories")
        self.assertIn("Noch keine Kategorien", html)
        self.assertIn('href="/categories"', html, "Navigation")
        created = self._post("/categories", name="Energie")
        self.assertEqual(created.status_code, 303)
        listing = self.client.get(created.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Kategorie gespeichert: Energie", listing)
        category = self.workflow.list_cash_flow_categories().items[0]
        self.assertIn(f'href="/transactions?category={category.category_id}"', listing)

        renamed = self._post("/categories", name="Strom", category_id=category.category_id, expected_revision=str(category.revision))
        self.assertEqual(renamed.status_code, 303)
        self.assertEqual(self.workflow.list_cash_flow_categories().items[0].name, "Strom")
        stale = self._post("/categories", name="Gas", category_id=category.category_id, expected_revision=str(category.revision))
        self.assertEqual(stale.status_code, 409)
        self.assertIn("inzwischen geändert", stale.get_data(as_text=True))
        self.assertEqual(self.workflow.list_cash_flow_categories().items[0].name, "Strom")

    def test_manual_assignment_shows_in_detail_list_and_filter_and_can_be_removed(self):
        category = self._category()
        detail = self._get(f"/transactions/{self.event_id}")
        self.assertIn('id="category-form"', detail)
        self.assertIn("Keine Kategorie", detail)
        revision = re.search(r'name="expected_data_revision" value="(\d+)"', detail).group(1)
        saved = self._post(f"/transactions/{self.event_id}/category", category_id=category.category_id, expected_data_revision=revision)
        self.assertEqual(saved.status_code, 303)
        detail = self._get(saved.headers["Location"].replace(BASE_URL, ""))
        self.assertIn("Kategorie gespeichert.", detail)
        self.assertIn("<strong>Energie</strong> (manuell)", detail)

        listing = self._get(f"/transactions?category={category.category_id}")
        table = listing[listing.index('id="transaction-list"'):listing.index("</table>", listing.index('id="transaction-list"'))]
        self.assertIn('data-category-source="manual">Energie</span>', table)
        self.assertIn(f'<option value="{category.category_id}" selected>Energie</option>', listing)

        revision = re.search(r'name="expected_data_revision" value="(\d+)"', detail).group(1)
        removed = self._post(f"/transactions/{self.event_id}/category", category_id="", expected_data_revision=revision)
        self.assertEqual(removed.status_code, 303)
        self.assertIn("Keine Kategorie", self._get(f"/transactions/{self.event_id}"))

    def test_stale_assignment_changes_nothing_and_explains(self):
        category = self._category()
        detail = self._get(f"/transactions/{self.event_id}")
        revision = re.search(r'name="expected_data_revision" value="(\d+)"', detail).group(1)
        self._category("Wasser")  # erhöht die Datenrevision
        stale = self._post(f"/transactions/{self.event_id}/category", category_id=category.category_id, expected_data_revision=revision)
        self.assertEqual(stale.status_code, 303)
        html = self._get(stale.headers["Location"].replace(BASE_URL, ""))
        self.assertIn("inzwischen geändert", html)
        self.assertIn("Keine Kategorie", html)

    def test_rule_from_counterparty_in_detail_and_duplicate_is_refused(self):
        category = self._category()
        real = self.store.get_transaction(self.event_id)
        summary = replace(real.summary, counterparty="Stadtwerke Nord", category_id=category.category_id, category_name="Energie",
                          category_source="rule", category_rule_id="r1")
        with patch.object(SQLiteStore, "get_transaction", return_value=TransactionDetail(summary, real.positions, real.components,
                                                                                         real.source_document_ids, real.revision)):
            detail = self._get(f"/transactions/{self.event_id}")
        self.assertIn("(Regel – Vorschlag aus Gegenparteiregel)", detail)
        form = detail[detail.index('id="category-rule-form"'):detail.index("</form>", detail.index('id="category-rule-form"'))]
        self.assertIn('name="counterparty" value="Stadtwerke Nord"', form)
        self.assertIn(f'name="return_to" value="/transactions/{self.event_id}"', form)

        rule = self._post("/categories/rules", counterparty="Stadtwerke Nord", category_id=category.category_id,
                          return_to=f"/transactions/{self.event_id}")
        self.assertEqual(rule.status_code, 303)
        self.assertTrue(rule.headers["Location"].endswith(f"/transactions/{self.event_id}?rule_saved=1"), "Gegenpartei nicht in der URL")
        duplicate = self._post("/categories/rules", counterparty="stadtwerke  nord", category_id=category.category_id)
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("bereits eine Regel", duplicate.get_data(as_text=True))

    def test_rule_list_change_category_disable_and_stale_revision(self):
        """V10-73: Regeln werden gelistet; Kategorie/Aktiv-Status nur mit erwarteter Revision änderbar."""
        energy, water = self._category(), self._category("Wasser")
        self.assertIn('id="rule-empty"', self._get("/categories"))
        self.assertEqual(self._post("/categories/rules", counterparty="Stadtwerke Nord", category_id=energy.category_id).status_code, 303)
        rule = self.workflow.list_cash_flow_category_rules().items[0]

        html = self._get("/categories")
        row = html[html.index(f'id="rule-{rule.rule_id}"'):html.index("</tr>", html.index(f'id="rule-{rule.rule_id}"'))]
        self.assertIn("<td>Stadtwerke Nord</td>", row)
        self.assertIn("<td>Energie</td>", row)
        self.assertIn('data-enabled="1"', row)
        self.assertIn(f'name="expected_revision" value="{rule.revision}"', row)

        changed = self._post("/categories/rules", rule_id=rule.rule_id, expected_revision=str(rule.revision),
                             counterparty=rule.counterparty, category_id=water.category_id)  # Häkchen fehlt → deaktiviert
        self.assertEqual(changed.status_code, 303)
        self.assertIn("Regel geändert.", self._get(changed.headers["Location"].replace(BASE_URL, "")))
        current = self.workflow.list_cash_flow_category_rules().items[0]
        self.assertEqual((current.category_id, current.enabled, current.revision), (water.category_id, False, rule.revision + 1))
        self.assertIn('data-enabled="0"', self._get("/categories"))

        stale = self._post("/categories/rules", rule_id=rule.rule_id, expected_revision=str(rule.revision),
                           counterparty=rule.counterparty, category_id=energy.category_id, enabled="1")
        self.assertEqual(stale.status_code, 409)
        self.assertIn("inzwischen geändert", stale.get_data(as_text=True))
        self.assertEqual(self.workflow.list_cash_flow_category_rules().items[0].category_id, water.category_id)

    def test_multiple_search_patterns_can_be_saved_for_one_category(self):
        category = self._category("Energie")
        first = self._post("/categories/rules", search_pattern="Fund Purchase", category_id=category.category_id)
        second = self._post("/categories/rules", search_pattern="SEARCH-001", category_id=category.category_id)
        self.assertEqual((first.status_code, second.status_code), (303, 303))
        patterns = {rule.search_pattern for rule in self.workflow.list_cash_flow_category_rules().items if rule.search_pattern}
        self.assertEqual(patterns, {"Fund Purchase", "SEARCH-001"})
        html = self._get("/categories")
        self.assertIn("Gegenpartei / Suchmuster", html)
        self.assertIn("Fund Purchase", html)
        duplicate = self._post("/categories/rules", search_pattern="fund purchase", category_id=category.category_id)
        self.assertEqual(duplicate.status_code, 400)

    def test_foreign_return_path_is_not_followed(self):
        category = self._category()
        response = self._post("/categories/rules", counterparty="Bäcker", category_id=category.category_id, return_to="https://example.com/x")
        self.assertEqual(response.status_code, 303)
        self.assertIn("/categories?rule_saved=1", response.headers["Location"])

    def test_writes_require_session_token(self):
        response = self.client.post("/categories", base_url=BASE_URL, headers=self.headers, data={"name": "Ohne"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workflow.list_cash_flow_categories().items, ())


if __name__ == "__main__":
    unittest.main()
