from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, BalanceLine, ImportPage, InstrumentInput, Overview
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import RECENT_IMPORT_WINDOW, create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\n"
          "01.07.2026 01.07.2026 Habenzinsen +10,00")


class OverviewTileTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                                         identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.tagesgeld = self.store.save_account(AccountInput("Tagesgeld", "cash", "savings", "comdirect", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect"), None)
        self.old = self.store.save_account(AccountInput("Altkonto", "cash", "checking", "Bank", "EUR"), None)
        self.store.deactivate_account(self.old.account_id, self.old.revision)
        self.fund = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.stock = self.store.save_instrument(InstrumentInput("Aktie", "stock", isin="US0378331005"), None)
        self.sold = self.store.save_instrument(InstrumentInput("Verkauft", "stock", wkn="A2H57N"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _overview(self, lines):
        def overview(_store, as_of, account_ids=(), *, include_zero=True):
            # Wie der Kern: include_zero=False lässt exakte Nullbestände weg und zählt sie.
            kept = tuple(line for line in lines if include_zero or line.value is None or line.value.text.lstrip("-").strip("0."))
            return Overview(as_of, 7, kept, len(lines) - len(kept))
        with patch.object(SQLiteStore, "get_overview", overview, create=True):
            response = self.client.get("/overview?date=2026-07-31", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _tiles(self, html):
        return html[html.index('id="overview-tiles"'):html.index("Stände je Konto")]

    def test_cash_tiles_per_active_account_without_summing(self):
        tiles = self._tiles(self._overview((
            BalanceLine(self.giro.account_id, ExactValue("1234.56"), "EUR", None, "complete"),
            BalanceLine(self.tagesgeld.account_id, ExactValue("-5.00"), "EUR", None, "complete"),
            BalanceLine(self.old.account_id, ExactValue("99.00"), "EUR", None, "complete"),
        )))
        self.assertIn("1234.56 <small>EUR</small>", tiles)
        self.assertIn('class="tile-value amount-negative">-5.00', tiles)
        self.assertNotIn("Altkonto", tiles, "deaktivierte Konten nicht als Kachel")
        self.assertNotIn("1229.56", tiles, "keine Summe über Konten")
        self.assertIn(f'href="/accounts/{self.giro.account_id}"', tiles)

    def test_position_tile_counts_nonzero_positions_and_flags_unknown(self):
        tiles = self._tiles(self._overview((
            BalanceLine(self.depot.account_id, ExactValue("0.125"), None, self.fund.instrument_id, "complete"),
            BalanceLine(self.depot.account_id, None, None, self.stock.instrument_id, "unknown"),
            BalanceLine(self.depot.account_id, ExactValue("0"), None, self.sold.instrument_id, "complete"),
        )))
        position = tiles[tiles.index('id="tile-positions"'):]
        self.assertIn('<span class="tile-value">2</span>', position, "Nullbestand zählt nicht, unbekannter schon")
        self.assertIn("in 1 Depot ·", position)
        self.assertIn("1 nicht vollständig", position)

    def test_depot_tile_shows_market_value_from_core_totals_with_report_date(self):
        """Depotkachel: Kurswert laut Finanzreport aus DepotHoldings.totals; Lücken werden markiert, nicht als 0 gezählt."""
        from datetime import date
        from portman_v10.application.contracts import DepotHolding, DepotHoldings, DepotMetricTotal

        holding = DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 7, 31), date(2026, 7, 1), None, None, "reported")
        holdings = DepotHoldings(date(2026, 7, 31), 7, (holding,), (), (
            DepotMetricTotal("market_value", "EUR", ExactValue("55893.47"), "incomplete", 2, 1),
            DepotMetricTotal("purchase_value", "EUR", ExactValue("100"), "complete", 2, 0),
        ))
        with patch.object(self.workflow, "get_depot_holdings", return_value=holdings, create=True):
            tiles = self._tiles(self._overview((
                BalanceLine(self.depot.account_id, ExactValue("0.125"), None, self.fund.instrument_id, "complete"),
            )))
        depot = tiles[tiles.index(f'id="tile-depot-{self.depot.account_id}"'):]
        self.assertIn("55893.47 <small>EUR</small>", depot)
        self.assertIn("Kurswert laut Finanzreport vom 2026-07-01", depot)
        self.assertIn("1 Position ohne Kurswert", depot)
        self.assertNotIn("100 <small>EUR</small>", depot, "nur der Kurswert, nicht der Einstandswert")

    def test_without_imports_tiles_say_so(self):
        tiles = self._tiles(self._overview(()))
        self.assertIn("nichts offen", tiles)
        self.assertIn("noch keiner", tiles)
        self.assertNotIn('id="tile-positions"', tiles)
        self.assertNotIn('id="recent-imports"', self._overview(()))

    def test_recent_imports_and_open_preview_count(self):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self.client.get("/", base_url=BASE_URL).get_data(as_text=True)).group(1)
        response = self.client.post("/imports", data={"_csrf_token": token, "pdf": (BytesIO(make_text_pdf(REPORT)), "report.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        job_url = response.headers["Location"]
        self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15)
        html = self._overview(())
        tile = html[html.index('id="tile-open-previews"'):]
        self.assertIn('<span class="tile-value">1</span>', tile)
        self.assertIn("tile-attention", html[html.rindex("<a", 0, html.index('id="tile-open-previews"')):html.index('id="tile-open-previews"')])
        recent = html[html.index('id="recent-imports"'):]
        self.assertIn("report.pdf", recent)
        self.assertIn('data-status="preview"', recent)
        self.assertIn(f'href="{job_url.replace(BASE_URL, "")}"', recent)

    def test_open_count_comes_from_core_independent_of_page(self):
        """V10-47: Kachel und Navigation zeigen ImportPage.open_count, nicht die Treffer der gelesenen Seite."""
        calls = []
        real = SQLiteStore.list_imports

        def counted(store, cursor=None, limit=100):
            calls.append(limit)
            page = real(store, cursor, limit)
            return ImportPage(page.items, "7:100", page.data_revision, open_count=7)
        with patch.object(SQLiteStore, "list_imports", counted):
            html = self._overview(())
        self.assertTrue(calls and max(calls) <= RECENT_IMPORT_WINDOW, "nur begrenzte Seiten, keine Vollhistorie")
        tile = html[html.index('id="tile-open-previews"'):]
        self.assertIn('<span class="tile-value">7</span>', tile)
        self.assertNotIn("mind.", html)
        self.assertIn('id="nav-open-imports"', html)
        self.assertIn(">7 offen</span>", html)

    def test_navigation_has_no_counter_without_open_imports(self):
        self.assertNotIn('id="nav-open-imports"', self._overview(()))

if __name__ == "__main__":
    unittest.main()
