from datetime import date
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, CashFlowClassificationInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import EventInput, PersistedEventInput, PositionInput, SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/imports"}
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "Alter Saldo 01.06.2026 100,00\n01.07.2026 01.07.2026 Übertrag Tagesgeld Uebertrag auf Tagesgeld -10,00\n"
          "Neuer Saldo 01.07.2026 90,00")


class WebClassificationClearTests(unittest.TestCase):
    """V10-112: geschützte Buchung eines zurückgenommenen Imports sichtbar machen, Bestätigung aufheben, Rest zurücknehmen."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        savings = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "Bank B", "EUR"), None).account_id
        self.store.save_event(PersistedEventInput(EventInput("manual-in", "CASH_BOOKING", date(2026, 7, 1)),
                                                  (PositionInput("pos-in", savings, date(2026, 7, 1), "EUR", ExactValue("10")),)))
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._get("/").get_data(as_text=True)).group(1)

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return response

    def _html(self, path):
        return unescape(self._get(path).get_data(as_text=True))

    def _post(self, path, **data):
        return self.client.post(path, base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": self.token, **data})

    def _fields(self, html, *names):
        return {name: re.search(rf'name="{name}" value="([^"]+)"', html).group(1) for name in names}

    def _rollback(self, import_id):
        preview = self._post("/rollbacks/preview", import_id=import_id)
        self.assertEqual(preview.status_code, 200, preview.get_data(as_text=True))
        executed = self._post("/rollbacks/execute", **self._fields(preview.get_data(as_text=True), "plan_id", "expected_revision", "request_id"))
        self.assertEqual(executed.status_code, 200, executed.get_data(as_text=True))

    def _imported_transfer(self):
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(REPORT)), "report.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers=HEADERS)
        job = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], timeout=15)
        revision = self.workflow.get_import_preview(job.import_id).revision
        committed = self._post(f"/imports/{job.import_id}/commit", preview_revision=revision, request_id="web-commit-v10-112")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        report = self.workflow.get_commit_report(job.import_id)
        event_ids = report["event_ids"] if isinstance(report, dict) else report.event_ids
        self.assertEqual(len(event_ids), 1)
        outflow = event_ids[0]
        revision = self.workflow.list_imports(None, 1).data_revision
        self.workflow.classify_cash_flow(CashFlowClassificationInput(outflow, "internal_transfer", revision, "manual-in"))
        return job, outflow

    def test_confirmed_transfer_survives_rollback_then_clear_and_roll_back_rest(self):
        job, outflow = self._imported_transfer()
        self._rollback(job.import_id)
        self.assertIsNotNone(self.workflow.get_transaction(outflow), "manuell bestätigter Übertrag bleibt bei der Rücknahme erhalten")

        job_html = self._html(f"/jobs/{job.job_id}")
        retained = job_html[job_html.index('id="retained-after-rollback"'):]
        self.assertIn("aber 1 Buchung sind geblieben", retained)
        self.assertIn("1 davon ist manuell eingeordnet", retained)
        self.assertIn(f'href="/transactions/{outflow}"', retained)
        self.assertIn("Verbliebene Buchungen zurücknehmen (Vorschau)", job_html)

        detail = self._html(f"/transactions/{outflow}")
        panel = detail[detail.index('id="cash-flow"'):detail.index('id="category"') if 'id="category"' in detail else None]
        self.assertIn("Interner Übertrag", panel)
        self.assertIn("manuell bestätigt", panel)
        self.assertIn('href="/transactions/manual-in"', panel)
        form = self._fields(panel, "expected_data_revision")

        stale = self._post(f"/transactions/{outflow}/clear-classification", expected_data_revision=int(form["expected_data_revision"]) - 1)
        self.assertEqual(stale.status_code, 303)
        self.assertIn("classification_error=", stale.headers["Location"])
        self.assertEqual(self.workflow.get_transaction(outflow).summary.cash_flow_source, "manual")
        rejected = self.client.post(f"/transactions/{outflow}/clear-classification", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": "falsch", **form})
        self.assertEqual(rejected.status_code, 403)

        cleared = self._post(f"/transactions/{outflow}/clear-classification", **form)
        self.assertEqual(cleared.status_code, 303, cleared.get_data(as_text=True))
        self.assertIn('id="classification-cleared"', self._html(cleared.headers["Location"].split("#")[0]))
        for event_id in (outflow, "manual-in"):
            summary = self.workflow.get_transaction(event_id).summary
            self.assertNotEqual(summary.cash_flow_source, "manual", "beide Seiten des Übertrags aufgehoben")
            self.assertIsNone(summary.transfer_pair_event_id)

        self.assertIn("lassen sich jetzt zurücknehmen", self._html(f"/jobs/{job.job_id}"))
        self._rollback(job.import_id)
        self.assertIn('id="retained-none"', self._html(f"/jobs/{job.job_id}"))
        self.assertNotIn("Verbliebene Buchungen zurücknehmen", self._html(f"/jobs/{job.job_id}"))
        self.assertIsNotNone(self.workflow.get_transaction("manual-in"), "manuelle Gegenbuchung ohne Import bleibt")

    def test_clear_all_confirmations_of_rolled_back_import(self):
        job, outflow = self._imported_transfer()
        self._rollback(job.import_id)
        html = self._html(f"/jobs/{job.job_id}")
        form = html[html.index('id="clear-all-classifications"'):]
        form = form[:form.index("</form>")]
        self.assertIn("Alle Bestätigungen aufheben (1)", form)
        fields = self._fields(form, "expected_data_revision")

        stale = self._post(f"/imports/{job.import_id}/clear-classifications",
                           expected_data_revision=int(fields["expected_data_revision"]) - 1)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("Keine Bestätigung aufgehoben", unescape(stale.get_data(as_text=True)))
        self.assertEqual(self.workflow.get_transaction(outflow).summary.cash_flow_source, "manual")

        cleared = self._post(f"/imports/{job.import_id}/clear-classifications", **fields)
        self.assertEqual(cleared.status_code, 303, cleared.get_data(as_text=True))
        page = self._html(cleared.headers["Location"].split("#")[0])
        self.assertIn("1 Bestätigung aufgehoben", page)
        self.assertIn("lassen sich jetzt zurücknehmen", page)
        self.assertNotIn('id="clear-all-classifications"', page)
        for event_id in (outflow, "manual-in"):
            self.assertNotEqual(self.workflow.get_transaction(event_id).summary.cash_flow_source, "manual")

    def test_clear_all_refused_for_committed_import(self):
        job, outflow = self._imported_transfer()
        response = self._post(f"/imports/{job.import_id}/clear-classifications",
                              expected_data_revision=self.workflow.list_imports(None, 1).data_revision)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.workflow.get_transaction(outflow).summary.cash_flow_source, "manual")

    def test_committed_import_keeps_plain_rollback_button(self):
        job, _outflow = self._imported_transfer()
        html = self._html(f"/jobs/{job.job_id}")
        self.assertNotIn('id="retained-after-rollback"', html)
        self.assertIn("Diesen Import zurücknehmen (Vorschau)", html)


if __name__ == "__main__":
    unittest.main()
