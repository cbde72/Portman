from contextlib import closing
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
PAGE = "/haushalt?ansicht=kategorien"


class WebCategoryTests(unittest.TestCase):
    """V10-430: Reiter „Kategorien“ im Haushaltsbuch und Zuordnung im Buchungsdetail, alles über den Anwendungsvertrag."""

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
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get(PAGE)).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/haushalt"}

    def _get(self, path, status=200):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, status, path)
        return response.get_data(as_text=True)

    def _post(self, path, **data):
        return self.client.post(path, base_url=BASE_URL, headers=self.headers, data={"_csrf_token": self.token, **data})

    def _save(self, **data):
        """Eingabe der Haushaltsbuchseite und die danach gezeigte Seite."""
        response = self._post("/haushalt/speichern", **data)
        self.assertEqual(response.status_code, 303)
        return self._get(response.headers["Location"].replace(BASE_URL, ""))

    def _rule(self):
        return self.workflow.list_cash_flow_category_rules().items[0]

    def _category(self, name="Energie"):
        self._save(section="kategorie-neu", name=name, kind="expense")
        return next(item for item in self.workflow.list_cash_flow_categories().items if item.name == name)

    def test_create_rename_and_kind_with_revision(self):
        self.assertIn("Noch keine Kategorien", self._get(PAGE))
        old = self.client.get("/categories", base_url=BASE_URL)
        self.assertEqual((old.status_code, old.headers["Location"].replace(BASE_URL, "")), (302, PAGE), "alte Adresse führt zum Reiter")
        listing = self._save(section="kategorie-neu", name="Energie", kind="expense")
        self.assertIn("Kategorie „Energie“ angelegt.", listing)
        category = self.workflow.list_cash_flow_categories().items[0]
        self.assertIn(f'href="/transactions?category={category.category_id}"', listing)
        self.assertNotIn("Revision</th>", listing)

        renamed = self._save(section="kategorie", category=category.category_id, name="Strom", kind="neutral", revision=str(category.revision))
        self.assertIn("Kategorie „Strom“ gespeichert.", renamed)
        self.assertIn(f'id="hb-cat-{category.category_id}" open', renamed, "die bearbeitete Kategorie bleibt offen")
        self.assertEqual(self.workflow.get_household_settings().kinds[category.category_id], "neutral")
        stale = self._save(section="kategorie", category=category.category_id, name="Gas", kind="expense", revision=str(category.revision))
        self.assertIn('class="alert"', stale)
        self.assertEqual(self.workflow.list_cash_flow_categories().items[0].name, "Strom")
        self.assertEqual(self.workflow.get_household_settings().kinds[category.category_id], "neutral", "bei veraltetem Stand nichts gespeichert")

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
        duplicate = self._post("/categories/rules", counterparty="stadtwerke  nord", category_id=category.category_id,
                               return_to=f"/transactions/{self.event_id}")
        self.assertEqual(duplicate.status_code, 303)
        self.assertIn("category_error=Regel+nicht+gespeichert", duplicate.headers["Location"])
        self.assertEqual(len(self.workflow.list_cash_flow_category_rules().items), 1)

    def test_rule_can_be_removed_and_used_again_only_with_current_revision(self):
        energy = self._category()
        self._post("/categories/rules", counterparty="Stadtwerke Nord", category_id=energy.category_id)
        rule = self._rule()
        self.assertIn("Empfänger „Stadtwerke Nord“", self._get(PAGE))

        removed = self._save(section="regel-aus", rule=rule.rule_id, category=energy.category_id, revision=str(rule.revision))
        self.assertIn("Regel „Stadtwerke Nord“ entfernt.", removed)
        self.assertIn('id="hb-removed"', removed)
        self.assertFalse(self._rule().enabled)
        self.assertIn('class="alert"', self._save(section="regel-an", rule=rule.rule_id, revision=str(rule.revision)), "alter Stand")
        self.assertFalse(self._rule().enabled)
        again = self._save(section="regel-an", rule=rule.rule_id, revision=str(self._rule().revision))
        self.assertNotIn('id="hb-removed"', again)
        self.assertTrue(self._rule().enabled)

    def test_same_text_moves_the_rule_and_a_removed_rule_leaves_the_next_match(self):
        """V10-430: Text erneut speichern stellt die Regel um; fällt die längere weg, gilt die kürzere wieder."""
        with closing(self.store.connect()) as connection, connection:
            connection.execute("UPDATE events SET original_text='Lastschrift Stadtwerke Nord Strom' WHERE event_id=?", (self.event_id,))
        energy, home = self._category("Energie"), self._category("Wohnen")

        def current():
            return self.store.get_transaction(self.event_id).summary.category_name
        self._save(section="regel", ansicht="kategorien", pattern="Stadtwerke Nord", category=energy.category_id)
        self._save(section="regel", ansicht="kategorien", pattern="Stadtwerke", category=home.category_id)
        self.assertEqual(current(), "Energie", "der längere Text zählt")
        rule = next(item for item in self.workflow.list_cash_flow_category_rules().items if item.search_pattern == "Stadtwerke Nord")
        self._save(section="regel-aus", rule=rule.rule_id, category=energy.category_id, revision=str(rule.revision))
        self.assertEqual(current(), "Wohnen")
        page = self._save(section="regel", ansicht="kategorien", pattern="stadtwerke", category=energy.category_id)
        self.assertIn(f'id="hb-cat-{energy.category_id}" open', page)
        self.assertEqual(current(), "Energie")
        self.assertEqual(len(self.workflow.list_cash_flow_category_rules().items), 2, "umgestellt, nicht doppelt")

    def test_foreign_return_path_is_not_followed(self):
        category = self._category()
        response = self._post("/categories/rules", counterparty="Bäcker", category_id=category.category_id, return_to="https://example.com/x")
        self.assertEqual(response.status_code, 303)
        self.assertIn("/categories?rule_saved=1", response.headers["Location"])

    def test_writes_require_session_token(self):
        response = self.client.post("/haushalt/speichern", base_url=BASE_URL, headers=self.headers, data={"section": "kategorie-neu", "name": "Ohne"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workflow.list_cash_flow_categories().items, ())


if __name__ == "__main__":
    unittest.main()
