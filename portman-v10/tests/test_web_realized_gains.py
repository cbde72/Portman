"""Webseite „Realisierte Gewinne“: Werte nur aus get_realized_gains (23. November 2026)."""
from datetime import date
import re

from portman_v10.web.server import create_app
from test_realized_gains import RealizedGainsFixture

BASE_URL = "http://127.0.0.1:8765"


class WebRealizedGainsTests(RealizedGainsFixture):
    def setUp(self):
        super().setUp()
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _get(self, **params):
        response = self.client.get("/realized-gains", base_url=BASE_URL, query_string=params)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_list_totals_years_and_navigation(self):
        self._lot("lot-a", date(2024, 1, 10), "10", "1000")
        self._lot("lot-b", date(2024, 3, 10), "10", "1200")
        self._report("r1", "2024-12-31", "20")
        self._sale("sell-2025", date(2025, 6, 1), "1290", "15")
        html = self._get()
        self.assertIn('href="/realized-gains"', html, "Navigationseintrag")
        listing = html[html.index('id="realized-list"'):]
        listing = listing[:listing.index("<p><small>Erlös")]
        for expected in ("2025-06-01", "Depot", "Fonds A", "1290.00", "10.00", "1300.00", "1600.00", "-300.00",
                         "Kaufposten vom", "2024-01-10", "2024-03-10"):
            self.assertIn(expected, listing)
        totals = html[html.index('id="realized-totals"'):html.index('id="realized-list"')]
        self.assertIn("-300.00", totals)
        self.assertIn('href="/realized-gains?year=2025"', html)
        self.assertIn("Keine Verkäufe im Jahr 2024", self._get(year="2024"))
        self.assertIn("Jahr bitte als Zahl", self._get(year="x"))

    def test_unknown_sale_links_to_prefilled_inbound_delivery(self):
        self._lot("lot-a", date(2024, 1, 10), "5", "500")
        self._report("r1", "2024-12-31", "8")
        self._sale("sell-2025", date(2025, 6, 1), "990", "8")
        html = self._get()
        self.assertIn("3 Stück ohne Kaufposten", html)
        self.assertIn("1 Verkauf mit unsicherem oder unbekanntem Ergebnis", html)
        self.assertIn("kein Verkauf mit bekanntem Ergebnis", html, "keine Summe 0.00 ohne bekanntes Ergebnis")
        link = re.search(r'<a href="([^"]+)">Einlieferung mit Einstand erfassen</a>', html).group(1).replace("&amp;", "&")
        form = self.client.get(link, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('<option value="inbound" selected>', form)
        self.assertIn(f'<option value="{self.fund.instrument_id}" selected>', form)
        self.assertIn('name="quantity" value="3"', form)
        self.assertIn("Kaufposten für Verkauf vom 2025-06-01 nachgereicht", form)
