from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, DeleteImportContribution, DeleteImportPreview, ExecuteRollback, InstrumentInput, RollbackSelection,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
from test_web_import_decisions import PURCHASE_TEXT

BASE_URL = "http://127.0.0.1:8765"


class WebDeleteReleaseTests(unittest.TestCase):
    """V10-68: Löschen mit Rückfrage, wenn ein zurückgenommener Import nur noch Instrumentherkunft trägt."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        cash = self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                                    identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect", reference_account_id=cash.account_id,
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        home = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', home).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/imports"}

    def _rolled_back_import_with_edited_instrument(self):
        """Kauf legt das Instrument an, es wird bearbeitet, dann wird der Import zurückgenommen."""
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(PURCHASE_TEXT)), "kauf.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        import_id = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], timeout=15).import_id
        preview = self.workflow.get_import_preview(import_id)
        item = preview.items[0]
        # Belegter Wertpapiername ist Voraussetzung für die automatische Instrumentanlage (Schnittstelle.md).
        references = tuple((key, "Indexfonds" if key == "security_name" else value) for key, value in item.references)
        item = replace(item, review_status="complete_candidate", missing_fields=(), warnings=(), conflicts=(), references=references,
                       instrument_resolution="will_create")
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision, "decision": "accept"})
        revision = self.workflow.get_import_preview(import_id).revision
        committed = self.client.post(f"/imports/{import_id}/commit", base_url=BASE_URL, headers=self.headers,
                                     data={"_csrf_token": self.token, "preview_revision": revision, "request_id": "kauf"})
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        instrument = self.store.list_instruments(None, 10).items[0]
        self.store.save_instrument(InstrumentInput("Indexfonds (bearbeitet)", "ETF", isin=instrument.isin, wkn=instrument.wkn,
                                                   instrument_id=instrument.instrument_id), instrument.revision)
        plan = self.workflow.preview_rollback(RollbackSelection(import_ids=(import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "rueck"))
        return import_id, instrument.instrument_id

    def _delete(self, data):
        return self.client.post("/imports/delete", base_url=BASE_URL, headers=self.headers, data={"_csrf_token": self.token, **data})

    def _revision(self):
        return self.workflow.list_imports(None, 1).data_revision

    def test_confirmation_lists_instruments_and_release_deletes_import_but_keeps_instrument(self):
        import_id, instrument_id = self._rolled_back_import_with_edited_instrument()
        first = self._delete({"delete_id": import_id, "expected_data_revision": self._revision()})
        self.assertEqual(first.status_code, 200)
        html = first.get_data(as_text=True)
        self.assertIn("Importe löschen – Rückfrage", html)
        table = html[html.index('id="delete-instruments"'):html.index("</table>", html.index('id="delete-instruments"'))]
        self.assertIn("Indexfonds (bearbeitet)", table)
        self.assertIn(f'href="/instruments/{instrument_id}"', table)
        self.assertIn('name="release_instrument_origins" value="1"', html)
        self.assertIn(f'name="delete_id" value="{import_id}"', html)
        self.assertEqual(self.workflow.list_imports(None, 10).items[0].import_id, import_id, "Rückfrage löscht noch nichts")

        form = html[html.index('id="delete-confirm-form"'):]
        values = dict(re.findall(r'name="(expected_data_revision|request_id)" value="([^"]+)"', form))
        unconfirmed = self._delete({"delete_id": import_id, "release_instrument_origins": "1", **values})
        self.assertEqual(unconfirmed.status_code, 400)
        self.assertIn("Bitte bestätigen", unconfirmed.get_data(as_text=True))

        confirmed = self._delete({"delete_id": import_id, "release_instrument_origins": "1", "confirm_release": "1", **values})
        self.assertEqual(confirmed.status_code, 303, confirmed.get_data(as_text=True))
        self.assertIn("released=1", confirmed.headers["Location"])
        self.assertEqual(self.workflow.list_imports(None, 10).items, ())
        self.assertEqual(self.store.get_instrument(instrument_id).name, "Indexfonds (bearbeitet)", "Stammdaten bleiben erhalten")
        listing = self.client.get(confirmed.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("1 Import gelöscht", listing)
        self.assertIn("Importherkunft der bestätigten Instrumente wurde gelöst", listing)

        replay = self._delete({"delete_id": import_id, "release_instrument_origins": "1", "confirm_release": "1", **values})
        self.assertEqual(replay.status_code, 303, "gleiche request_id wird vom Kern beantwortet, nicht doppelt ausgeführt")

    def test_import_without_origins_is_deleted_without_confirmation(self):
        plan = DeleteImportPreview(("imp-1",), 7, (), ())
        calls = []
        with patch.object(ImportWorkflow, "preview_delete_imports", return_value=plan), \
                patch.object(ImportWorkflow, "delete_imports", lambda _wf, ids, revision, **options: calls.append((ids, revision, options)) or 1):
            response = self._delete({"delete_id": "imp-1", "expected_data_revision": "7"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(calls, [(("imp-1",), 7, {})], "ohne Herkunft kein Freigabeschalter")

    def test_booking_contributions_block_without_delete_option(self):
        plan = DeleteImportPreview(("imp-1",), 7, (DeleteImportContribution("imp-1", "event", "evt-12345678", "Buchungsbeitrag"),), ())
        with patch.object(ImportWorkflow, "preview_delete_imports", return_value=plan), \
                patch.object(ImportWorkflow, "delete_imports", side_effect=AssertionError("darf nicht löschen")):
            response = self._delete({"delete_id": "imp-1", "expected_data_revision": "7"})
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 409)
        self.assertIn('id="delete-blocked"', html)
        self.assertIn("Buchungsbeitrag", html)
        self.assertNotIn('id="delete-confirm-form"', html)

    def test_changed_data_revision_is_reported_before_confirmation(self):
        plan = DeleteImportPreview(("imp-1",), 8, (), (DeleteImportContribution("imp-1", "instrument", "ins-1", "frei", "Fonds"),))
        with patch.object(ImportWorkflow, "preview_delete_imports", return_value=plan):
            response = self._delete({"delete_id": "imp-1", "expected_data_revision": "7"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("Datenstand hat sich", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
