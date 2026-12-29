from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit

from portman_v10.application.contracts import AccountIdentifier, AccountInput, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
from web_duplicate_choice import follow_duplicate_choice

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}
REPORT_TEXT = """comdirect
Finanzreport Nr. 8 per 31.01.2026
Depotnummer: 12345
Depot
DE0008474511 2,000 50,00 EUR 100,00 EUR 31.01.2026
Depotgesamtwert 100,00 EUR"""


class WebReportInstrumentCreateTests(unittest.TestCase):
    """Historische Wertpapiere nur im Finanzreport: Stammsatz aus der Vorschau anlegen, Bestand danach zuordenbar."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput(
            "comdirect Depot", "position", "depot", "comdirect",
            identifiers=(AccountIdentifier("depot_number", "comdirect", "12345"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _submit_report(self, filename):
        html = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        response = self.client.post("/imports", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                    data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(REPORT_TEXT)), filename)})
        response = follow_duplicate_choice(self.client, response, BASE_URL, HEADERS)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        job_url = response.headers["Location"]
        self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15)
        return unescape(self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)), job_url

    def _snapshot_table(self, html):
        start = html.index('class="report-snapshot-positions"')
        return html[start:html.index("</table>", start)]

    def test_unknown_report_position_offers_prefilled_create_link_then_maps(self):
        html, job_url = self._submit_report("finanzreport-historisch.pdf")
        table = self._snapshot_table(html)
        self.assertIn("Wertpapierzuordnung offen", table)
        href = re.search(r'class="create-instrument" href="([^"]+)"', table).group(1)
        url = urlsplit(href)
        self.assertEqual(url.path, "/instruments/new")
        params = parse_qs(url.query)
        self.assertEqual(params["isin"], ["DE0008474511"])
        self.assertNotIn("wkn", params)
        self.assertEqual(params["return_to"], [urlsplit(job_url).path])

        self.store.save_instrument(InstrumentInput("Historischer ETF", "ETF", isin="DE0008474511"), None)
        html, _job_url = self._submit_report("finanzreport-historisch-2.pdf")
        table = self._snapshot_table(html)
        self.assertIn("Historischer ETF", table)
        self.assertIn("zugeordnet", table)
        self.assertNotIn("create-instrument", table)

    def test_report_snapshot_shows_report_date_in_card_and_table(self):
        html, job_url = self._submit_report("finanzreport-stichtag.pdf")
        self.assertIn("Reportstichtag: 2026-01-31", html)
        card = html[html.index(":depot-report:"):]
        dates = card[card.index("<h4>Datumsangaben</h4>"):card.index("<h4>Gebühren")]
        self.assertIn("<li>Reportstichtag: 2026-01-31</li>", dates)
        job_id = job_url.rstrip("/").rsplit("/", 1)[-1]
        table = unescape(self.client.get(f"/jobs/{job_id}/table", base_url=BASE_URL).get_data(as_text=True))
        rows = table[table.index("<tbody>"):table.index("</tbody>")]
        snapshot_row = next(row for row in rows.split("<tr") if "depot_report_snapshot" in row)
        self.assertRegex(snapshot_row, r'data-sort-value="\d+">\d+</td>\s*<td>2026-01-31</td>\s*<td>depot_report_snapshot</td>')


if __name__ == "__main__":
    unittest.main()
