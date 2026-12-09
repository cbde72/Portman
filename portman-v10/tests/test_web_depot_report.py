from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, DepotHolding, DepotHoldings, DepotReportReconciliation, InstrumentInput, OpeningBalanceInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def qty(text):
    return RationalAmount.from_decimal(text)


class WebDepotReportTests(unittest.TestCase):
    """V10-79: Bankbestand laut Finanzreport, Fortschreibung und Abweichung – Werte nur aus get_depot_holdings."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        giro = store.save_account(AccountInput("Verrechnung", "cash", "settlement", "Bank", "EUR"), None)
        self.depot = store.save_account(AccountInput("Depot A", "position", "depot", "Bank", reference_account_id=giro.account_id), None)
        self.fund = store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.other = store.save_instrument(InstrumentInput("Neuer Fonds", "ETF", isin="DE0007164600"), None)
        store.record_opening(OpeningBalanceInput("o1", self.depot.account_id, date(2026, 1, 2), instrument_id=self.fund.instrument_id,
                                                 quantity=ExactValue("100")))
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self, path, holdings):
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings):
            response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return unescape(response.get_data(as_text=True))

    @staticmethod
    def _section(html, marker, end="</table>"):
        start = html.index(marker)
        return html[start:html.index(end, start)]

    def test_user_example_report_104_bookings_105_difference_minus_one(self):
        """Report 1 = 100, Käufe 5, Report 2 = 104 → Bankbestand 104, laut Buchungen 105, Differenz −1."""
        holdings = DepotHoldings(date(2026, 3, 31), 9, (
            DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 3, 31), date(2026, 3, 31),
                         qty("104"), qty("104"), "reported", "report-2", qty("105"), qty("-1")),
        ), (
            DepotReportReconciliation("r2", self.depot.account_id, self.fund.instrument_id, date(2026, 3, 31),
                                      qty("104"), qty("105"), qty("-1"), "report-2"),
        ))
        html = self._page(f"/accounts/{self.depot.account_id}?date=2026-03-31", holdings)
        row = self._section(html, 'id="depot-report-holdings"')
        self.assertIn("Indexfonds", row)
        self.assertIn('data-status="reported">Bankbestand (belegt)', row)
        self.assertIn("104 Stück", row)
        self.assertIn('<span class="check-point">-1 Stück</span>', row, "Abweichung hervorgehoben")
        self.assertIn('href="/documents/report-2"', row)
        deviations = self._section(html, 'id="depot-report-deviations"')
        # Spalten (22. November 2026): Vorreport, Buchungen seit Vorreport, Laut Buchungen, Bankbestand, Differenz.
        self.assertIn("<td class=\"amount\">105 Stück</td><td class=\"amount\">104 Stück</td>", deviations)
        self.assertIn("-1 Stück", deviations)
        self.assertLess(html.index('id="depot-report-holdings"'), html.index('id="depot-positions"'), "Bankbestand steht vor dem Buchungsbestand")
        self.assertIn("Stückbestand laut Buchungen", html)

    def test_calculated_bookings_only_and_unknown_values_are_marked_and_never_unit_suffixed(self):
        holdings = DepotHoldings(date(2026, 4, 15), 9, (
            DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 4, 15), date(2026, 3, 31),
                         qty("104"), qty("110"), "calculated", "report-2"),
            DepotHolding(self.depot.account_id, self.other.instrument_id, date(2026, 4, 15), None, None, qty("3"), "bookings_only"),
        ), (
            DepotReportReconciliation("r1", self.depot.account_id, self.other.instrument_id, date(2026, 1, 31),
                                      qty("2"), None, None, "report-1"),
        ))
        html = self._page(f"/accounts/{self.depot.account_id}?date=2026-04-15", holdings)
        table = self._section(html, 'id="depot-report-holdings"')
        self.assertIn('data-status="calculated">berechnet', table)
        self.assertIn("110 Stück", table)
        self.assertIn('data-status="bookings_only">nur Buchungen', table)
        self.assertIn("Kein Report", table)
        self.assertNotIn("Unbekannt Stück", html)
        self.assertIn("kein Beleg", table)
        self.assertIn(f'href="/transactions?account={self.depot.account_id}&instrument={self.fund.instrument_id}"', table)

    def test_instrument_page_lists_depots_with_link(self):
        holdings = DepotHoldings(date(2026, 3, 31), 9, (
            DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 3, 31), date(2026, 3, 31),
                         qty("104"), qty("104"), "reported", "report-2", qty("105"), qty("-1")),
        ))
        html = self._page(f"/instruments/{self.fund.instrument_id}?date=2026-03-31", holdings)
        table = self._section(html, 'id="instrument-report-holdings"')
        self.assertIn(f'href="/accounts/{self.depot.account_id}?date=2026-03-31#holdings">Depot A</a>', table)

    def test_without_reports_nothing_extra_is_shown(self):
        html = self._page(f"/accounts/{self.depot.account_id}?date=2026-03-31", DepotHoldings(date(2026, 3, 31), 1, ()))
        self.assertNotIn('id="depot-report-holdings"', html)
        self.assertNotIn("Stückbestand laut Buchungen", html)


if __name__ == "__main__":
    unittest.main()
