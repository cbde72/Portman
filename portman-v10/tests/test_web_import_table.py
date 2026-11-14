from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Habenzinsen +10,00")


class WebImportTableTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                        identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.home = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self.home).group(1)

    def _upload(self, **extra):
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(REPORT)), "report.pdf"), **extra},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        self.assertEqual(response.status_code, 303)
        location = response.headers["Location"]
        job_id = location.split("/jobs/", 1)[1].split("?", 1)[0]
        self.workflow.wait(job_id, timeout=15)
        return location, job_id

    def test_checkbox_sits_next_to_start_button_and_is_off_by_default(self):
        form = self.home[self.home.index('id="upload-form"'):self.home.index("</form>", self.home.index('id="upload-form"'))]
        self.assertLess(form.index('id="upload-submit"'), form.index('id="table-preview"'))
        self.assertIn('<input id="table-preview" type="checkbox" name="table_preview" value="1">', form, "nicht vorausgewählt")
        self.assertIn("Tabellen-Vorschau", form)
        self.assertIn("window.open('', 'portman-import-table')", self.home, "Fenster wird beim Klick geöffnet")

    def test_without_checkbox_no_table_link(self):
        location, _job_id = self._upload()
        self.assertNotIn("table=1", location)
        self.assertNotIn('id="table-link"', self.client.get(location, base_url=BASE_URL).get_data(as_text=True))

    def test_checkbox_without_javascript_leads_to_table_link_on_job_page(self):
        location, job_id = self._upload(table_preview="1")
        self.assertIn("table=1", location)
        job_page = self.client.get(location, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f'href="/jobs/{job_id}/table" target="portman-import-table"', job_page)

    def test_table_lists_each_movement_with_exact_amount_and_open_checks(self):
        _location, job_id = self._upload(table_preview="1")
        response = self.client.get(f"/jobs/{job_id}/table", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        table = html[html.index('id="import-table"'):html.index("</table>")]
        rows = re.findall(r"<tr[^>]*>\s*<td class=\"number\"[^>]*>", table)
        self.assertEqual(len(rows), 1, "eine Bewegung aus dem Finanzreport")
        self.assertIn("2026-07-01", table)
        self.assertIn('class="amount amount-positive" data-sort-value="10">10</td>', table, "kanonischer Dezimaltext unverändert")
        self.assertIn("<td>EUR</td>", table)
        self.assertIn("Giro", table)
        # V10-99: referenzlose Reportzeile ohne Treffer legt der Kern automatisch an; die Tabelle zeigt das statt „offen“.
        self.assertIn("<td>automatisch: neue Buchung</td>", table)
        self.assertNotIn("<td>offen</td>", table)
        self.assertIn("noch nicht gebucht", html)
        self.assertIn("1 Kandidat · 1 Bewegung", html)
        self.assertNotIn('http-equiv="refresh"', html, "fertige Vorschau lädt nicht neu")

    def test_running_job_refreshes_until_preview_is_ready(self):
        _location, job_id = self._upload()
        real = ImportWorkflow.get_job
        with patch.object(ImportWorkflow, "get_job", lambda workflow, value: replace(real(workflow, value), state="running", progress=40)):
            html = self.client.get(f"/jobs/{job_id}/table", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('<meta http-equiv="refresh" content="2">', html)
        self.assertIn("Vorschau wird erstellt … 40 %", html)
        self.assertNotIn('id="import-table"', html)

    def test_unknown_job_is_not_found(self):
        self.assertEqual(self.client.get("/jobs/gibt-es-nicht/table", base_url=BASE_URL).status_code, 404)


if __name__ == "__main__":
    unittest.main()
