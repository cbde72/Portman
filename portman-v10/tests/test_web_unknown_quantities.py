"""Web: Käufe ohne Stückzahl einzeln oder gesammelt nachtragen (Nutzerentscheidung 29. November 2026, synthetische Werte)."""
from datetime import date
from html import unescape
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from portman_v10.web.server import create_app
import test_unknown_quantity_purchases as core

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/depots/offene-stueckzahlen"}


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class WebUnknownQuantityTests(unittest.TestCase):
    setUp = core.UnknownQuantityPurchaseTests.setUp
    _cash_purchase = core.UnknownQuantityPurchaseTests._cash_purchase
    _report = core.UnknownQuantityPurchaseTests._report
    _expected = core.UnknownQuantityPurchaseTests._expected

    def _prepare(self):
        self._cash_purchase("kauf-basf", date(2026, 11, 2), "-25", self.basf)
        self._cash_purchase("kauf-sap", date(2026, 11, 3), "-30", self.sap)
        self._cash_purchase("kauf-ohne", date(2026, 12, 5), "-9", self.basf)  # nach dem letzten Report: kein Vorschlag
        self._report("oktober.csv", core.export("01.10.2026", [("DE000BASF111", "BASF SE", "2.5"), ("DE0007164600", "SAP SE", "1")]))
        self._report("dezember.csv", core.export("01.12.2026", [("DE000BASF111", "BASF SE", "3"), ("DE0007164600", "SAP SE", "1.2")]))
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _page(self):
        response = self.client.get("/depots/offene-stueckzahlen", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _post(self, html, **fields):
        form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html))
        return self.client.post("/depots/offene-stueckzahlen", base_url=BASE_URL, headers=HEADERS, data={**form, **fields})

    def test_page_lists_open_purchases_with_suggestion_and_navigation_entry(self, _link):
        self._prepare()
        html = self._page()
        self.assertIn('href="/depots/offene-stueckzahlen" aria-current="page"', html)
        row = html[html.index('id="unknown-kauf-basf"'):]
        row = row[:row.index("</tr>")]
        self.assertIn("2026-11-02", row)
        self.assertIn('<span class="pill" title="Report 2026-10-01: 2.5 Stück, Report 2026-12-01: 3 Stück">0.5</span>', row)
        self.assertIn('name="quantity_kauf-basf"', row)
        without = html[html.index('id="unknown-kauf-ohne"'):]
        self.assertIn('title="kein eindeutiger Vorschlag aus den Reports">–', without[:without.index("</tr>")])
        self.assertIn("Alle Vorschläge übernehmen (2)", html)

    def test_all_suggestions_books_suggested_values_and_entered_values_take_precedence(self, _link):
        self._prepare()
        response = self._post(self._page(), mode="all_suggestions", **{"quantity_kauf-sap": "0,2"})
        self.assertEqual(response.status_code, 303)
        html = unescape(self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("2 Stückzahlen nachgetragen", html)
        self.assertNotIn('id="unknown-kauf-basf"', html)
        self.assertIn('id="unknown-kauf-ohne"', html, "ohne Vorschlag und ohne Eintrag bleibt offen")
        self.assertEqual(self._expected("2026-12-01"), {self.basf: "3", self.sap: "1.2"})

    def test_single_row_saves_only_that_purchase(self, _link):
        self._prepare()
        response = self._post(self._page(), mode="row:kauf-ohne", **{"quantity_kauf-ohne": "0.9", "quantity_kauf-sap": "0.2"})
        self.assertEqual(response.status_code, 303)
        remaining = {item.event_id for item in self.workflow.list_unknown_quantity_purchases().items}
        self.assertEqual(remaining, {"kauf-basf", "kauf-sap"})

    def test_stale_invalid_and_tokenless_posts_book_nothing(self, _link):
        self._prepare()
        html = self._page()
        stale = self._post(html.replace('name="data_revision" value="', 'name="data_revision" value="1'), mode="all_suggestions")
        self.assertEqual(stale.status_code, 409)
        self.assertIn("inzwischen geändert", unescape(stale.get_data(as_text=True)))
        invalid = self._post(html, mode="entered", **{"quantity_kauf-basf": "abc"})
        self.assertEqual(invalid.status_code, 400)
        zero = self._post(html, mode="entered", **{"quantity_kauf-basf": "0"})
        self.assertEqual(zero.status_code, 400)
        tokenless = self._post(html.replace('name="_csrf_token" value="', 'name="_csrf_token" value="x'), mode="all_suggestions")
        self.assertNotEqual(tokenless.status_code, 303)
        self.assertEqual(len(self.workflow.list_unknown_quantity_purchases().items), 3)


if __name__ == "__main__":
    unittest.main()
