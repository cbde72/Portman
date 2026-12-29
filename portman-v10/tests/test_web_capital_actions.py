"""Webmaske Fusion/Umtausch mit Liste und Rücknahme auf der Depotseite (22. November 2026)."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, InstrumentInput, OpenDocumentCapitalAction, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL}


class WebCapitalActionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None)
        self.old = self.store.save_instrument(InstrumentInput("Fonds Alt", "ETF", isin="DE0008474511"), None)
        self.new = self.store.save_instrument(InstrumentInput("Fonds Neu", "ETF", isin="IE0000000001"), None)
        self.store.record_opening(OpeningBalanceInput("start", self.depot.account_id, date(2025, 12, 31),
                                                      instrument_id=self.old.instrument_id, quantity=ExactValue("10"),
                                                      acquired_on=date(2019, 5, 1), acquisition_cost=ExactValue("1000"),
                                                      cost_currency="EUR"))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.base = f"/accounts/{self.depot.account_id}"

    @staticmethod
    def _value(html, name):
        return re.search(rf'name="{name}" value="([^"]*)"', html).group(1)

    def _post(self, **fields):
        html = self.client.get(f"{self.base}/capital-actions/new", base_url=BASE_URL).get_data(as_text=True)
        data = {"_csrf_token": self._value(html, "_csrf_token"), "event_id": self._value(html, "event_id"),
                "expected_data_revision": self._value(html, "expected_data_revision"), "kind": "merger",
                "source_instrument_id": self.old.instrument_id, "destination_instrument_id": self.new.instrument_id,
                "source_quantity": "10", "destination_quantity": "10", "effective_date": "2026-02-01",
                "description": "Fusion laut Report", **fields}
        return self.client.post(f"{self.base}/capital-actions", base_url=BASE_URL, headers=HEADERS, data=data), data

    def test_merger_is_booked_listed_and_reverted(self):
        response, data = self._post(source_quantity="10,0", destination_quantity="10")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        page = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Kapitalmaßnahme gebucht.", page)
        table = page[page.index('id="capital-action-list"'):]
        table = table[:table.index("</table>")]
        for expected in ("2026-02-01", "Fusion (Verschmelzung)", "Fonds Alt", "Fonds Neu", "10 Stück mit Kosten übertragen",
                         "Fusion laut Report", "Zurücknehmen"):
            self.assertIn(expected, table)
        # Erneutes Absenden desselben Formulars bucht nicht doppelt.
        again = self.client.post(f"{self.base}/capital-actions", base_url=BASE_URL, headers=HEADERS, data=data)
        self.assertEqual(again.status_code, 303)
        self.assertEqual(len(self.workflow.list_capital_actions(self.depot.account_id)), 1)
        revert = re.search(r'action="([^"]+/revert)"', table).group(1)
        revision = re.search(r'name="expected_data_revision" value="([^"]+)"', table).group(1)
        token = self._value(page, "_csrf_token")
        done = self.client.post(revert, base_url=BASE_URL, headers=HEADERS,
                                data={"_csrf_token": token, "expected_data_revision": revision})
        self.assertEqual(done.status_code, 303, done.get_data(as_text=True))
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())
        self.assertIn("Noch keine Kapitalmaßnahmen", self.client.get(self.base, base_url=BASE_URL).get_data(as_text=True))

    def test_core_rejection_is_shown_with_entered_values(self):
        response, _data = self._post(source_quantity="7")
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("Nicht gebucht: Quellmenge 7 passt weder zum belegten Tranchenrest 10", html)
        self.assertIn('name="source_quantity" value="7"', html)
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())

    def test_form_validation_and_prefill(self):
        response, _data = self._post(destination_instrument_id=self.old.instrument_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Altes und neues Wertpapier müssen verschieden sein.", response.get_data(as_text=True))
        html = self.client.get(f"{self.base}/capital-actions/new", base_url=BASE_URL, query_string={
            "source_instrument_id": self.old.instrument_id, "source_quantity": "10", "effective_date": "2026-02-01"}
        ).get_data(as_text=True)
        self.assertIn('name="source_quantity" value="10"', html)
        self.assertIn('name="effective_date" value="2026-02-01"', html)
        self.assertIn(f'<option value="{self.old.instrument_id}" selected>', html)

    def test_suggestion_from_reports_opens_prefilled_form_and_disappears_after_booking(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO documents(document_id,sha256,original_name,relative_path,imported_at) "
                               "VALUES('report-doc',?,'report.pdf','report.pdf','2026-01-01T00:00:00+00:00')", ("b" * 64,))
            for report_id, day, instrument in (("r1", "2026-01-31", self.old), ("r2", "2026-03-01", self.new)):
                connection.execute("INSERT INTO depot_report_snapshots(report_id,parser_snapshot_id,document_id,depot_account_id,"
                                   "as_of,complete) VALUES(?,?,'report-doc',?,?,1)", (report_id, report_id, self.depot.account_id, day))
                connection.execute("INSERT INTO depot_report_positions(report_id,instrument_id,source_position_id,quantity_decimal,"
                                   "evidence_ids_json) VALUES(?,?,?,'10','[]')", (report_id, instrument.instrument_id, f"{report_id}-p"))
            revision = connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0]
            SQLiteStore._rebuild_balance_index(connection, revision)
        page = self.client.get(self.base, base_url=BASE_URL).get_data(as_text=True)
        table = page[page.index('id="capital-action-suggestion-list"'):]
        table = table[:table.index("</table>")]
        self.assertIn("2026-01-31 → 2026-03-01", table)
        self.assertIn("Fonds Alt", table)
        self.assertIn("Fonds Neu", table)
        link = re.search(r'<a href="([^"]+)">Erfassen</a>', table).group(1).replace("&amp;", "&")
        form = self.client.get(link, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('name="effective_date" value="2026-03-01"', form)
        self.assertIn('name="destination_quantity" value="10"', form)
        self.assertIn(f'<option value="{self.new.instrument_id}" selected>', form)
        self.assertIn("Wechsel laut Reports 2026-01-31 bis 2026-03-01; Beleg fehlt", form)
        response, _data = self._post(effective_date="2026-03-01")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertNotIn('id="capital-action-suggestion-list"', self.client.get(self.base, base_url=BASE_URL).get_data(as_text=True))

    def test_post_without_token_is_rejected(self):
        response = self.client.post(f"{self.base}/capital-actions", base_url=BASE_URL, headers=HEADERS,
                                    data={"kind": "merger"})
        self.assertIn(response.status_code, (400, 403))
        self.assertEqual(self.workflow.list_capital_actions(self.depot.account_id), ())

    def test_open_document_capital_action_is_shown_with_reason_and_document_link(self):
        from unittest.mock import patch

        action = OpenDocumentCapitalAction("record-1", "import-1", "document-1", "STOCK_SPLIT",
                                           "US0000000001", ExactValue("12"), date(2026, 8, 31),
                                           date(2026, 8, 28), "1", "3", "Bestand am Stichtag ist unbekannt", None)
        with patch.object(self.workflow, "list_open_document_capital_actions", return_value=(action,)):
            page = self.client.get(self.base, base_url=BASE_URL).get_data(as_text=True)
        table = page[page.index('id="open-document-capital-actions"'):]
        table = table[:table.index("</table>")]
        for expected in ("Offene Kapitalmaßnahme-Belege", "2026-08-31", "Aktiensplit", "US0000000001",
                         "12", "1:3", "Bestand am Stichtag ist unbekannt", "/documents/document-1"):
            self.assertIn(expected, table)


if __name__ == "__main__":
    unittest.main()
