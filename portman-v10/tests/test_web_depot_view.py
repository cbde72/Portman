from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, DepotHolding, DepotHoldings, InstrumentIdentifier, InstrumentInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def qty(text):
    return RationalAmount.from_decimal(text)


class WebDepotViewTests(unittest.TestCase):
    """Depotansicht im Finanzreport-Layout: Werte ausschließlich aus get_depot_holdings und Instrumentstammsatz."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        giro = store.save_account(AccountInput("Verrechnung", "cash", "settlement", "Bank", "EUR"), None)
        self.depot = store.save_account(AccountInput("Depot A", "position", "depot", "Bank", reference_account_id=giro.account_id), None)
        self.etf = store.save_instrument(InstrumentInput(
            "Welt-ETF", "ETF", isin="IE00B4L5Y983", wkn="A0RPWH",
            identifiers=(InstrumentIdentifier("openfigi", "ticker", "XETR", "EUNL"),)), None)
        self.fund = store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _page(self, holdings):
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings):
            response = self.client.get(f"/accounts/{self.depot.account_id}?date=2026-03-31", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    @staticmethod
    def _row(view, marker):
        start = view.rindex("<tr", 0, view.index(marker))
        return view[start:view.index("</tr>", start)]

    def test_columns_and_report_values_with_identifiers(self):
        holdings = DepotHoldings(date(2026, 3, 31), 9, (
            DepotHolding(self.depot.account_id, self.etf.instrument_id, date(2026, 3, 31), date(2026, 3, 31),
                         qty("12.5"), qty("12.5"), "reported", "report-2",
                         market_value=ExactValue("1234.56"), market_value_currency="EUR",
                         purchase_value=ExactValue("1000"), purchase_value_currency="EUR",
                         gain_loss=ExactValue("234.56"), gain_loss_currency="EUR",
                         accrued_interest=ExactValue("1.2"), accrued_interest_currency="EUR",
                         price=ExactValue("98.7648"), price_date=date(2026, 3, 30)),
            DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 3, 31), date(2026, 3, 31),
                         qty("3"), qty("3"), "reported", "report-2",
                         gain_loss=ExactValue("-5"), gain_loss_currency="EUR"),
        ))
        html = self._page(holdings)
        start = html.index('id="depot-view"')
        view = html[start:html.index("</table>", start)]
        head = view[view.index("<thead>"):view.index("</thead>")]
        for label in ("WKN", "Verwahrart", "Bezeichnung", "ISIN · Ticker", "Anzahl / Nominal", "letzter Kurs", "Währung",
                      "Kurswert", "Stückzinsen", "Kaufwert", "Gewinn / Verlust"):
            self.assertIn(label, head)

        etf = self._row(view, ">Welt-ETF<")
        self.assertIn("A0RPWH", etf)
        self.assertIn("IE00B4L5Y983 · EUNL (XETR)", etf)
        self.assertIn("12.5<br><small>2026-03-31</small>", etf)
        self.assertIn('<span class="amount-value">1234.56</span> EUR<br><small><span class="amount-value">1.2</span> EUR', etf)
        self.assertIn('<span class="amount-value">1000</span> EUR', etf)
        self.assertIn('<span class="amount-value amount-positive">234.56</span> EUR', etf)
        self.assertIn('href="/documents/report-2"', etf)
        self.assertIn('<span class="amount-value">98.7648</span><br><small>2026-03-30</small>', etf)

        fund = self._row(view, ">Indexfonds<")
        self.assertIn('<span class="amount-value amount-negative">-5</span> EUR', fund)
        self.assertIn('title="nicht belegt">–</span>', fund, "fehlender Kurswert bleibt unbekannt, nicht 0")
        self.assertNotIn(">0<", fund)
        self.assertIn('title="nicht belegt">–</span><br><small>–</small>', fund, "ohne Kurs: Kurs und Kursdatum unbekannt")
        self.assertLess(html.index('id="depot-view"'), html.index('id="depot-report-holdings"'), "Depotansicht vor der Fortschreibung")

    def test_without_report_no_depot_view(self):
        html = self._page(DepotHoldings(date(2026, 3, 31), 9, ()))
        self.assertNotIn('id="depot-view"', html)


if __name__ == "__main__":
    unittest.main()
