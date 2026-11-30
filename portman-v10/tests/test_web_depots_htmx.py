"""Designsystem und htmx-Stichtagsblättern auf der Seite „Depots“ (29. November 2026).

Geprüft wird das Verhalten an der HTTP-Grenze: dieselbe URL liefert ohne htmx die ganze Seite, mit htmx-Ziel nur den
Inhaltsbereich; Werte stammen weiterhin unverändert aus get_depot_holdings.
"""
from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput, DepotHolding, DepotHoldings, DepotMetricTotal, InstrumentInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HTMX = {"HX-Request": "true", "HX-Target": "depots-content"}


class WebDepotsHtmxTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        self.store = store
        self.depot = store.save_account(AccountInput("Depot A", "position", "depot", "Beispielbank"), None)
        self.etf = store.save_instrument(InstrumentInput("Welt-ETF", "ETF", isin="IE00B4L5Y983"), None)
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _holdings(self, as_of, account_ids, **_kwargs):
        item = DepotHolding(self.depot.account_id, self.etf.instrument_id, as_of, as_of, RationalAmount.from_decimal("2"), None,
                            "reported", "report-1", market_value=ExactValue("200"), market_value_currency="EUR")
        return DepotHoldings(as_of, 5, (item,), totals=(
            DepotMetricTotal("market_value", "EUR", ExactValue("1234.56"), "complete", 1, 0),
            DepotMetricTotal("purchase_value", "EUR", None, "incomplete", 1, 1),
            DepotMetricTotal("gain_loss", "EUR", ExactValue("-5.5"), "complete", 1, 0),
        ))

    def _get(self, query="?date=2026-03-31", headers=None):
        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=self._holdings) as getter:
            response = self.client.get("/depots" + query, base_url=BASE_URL, headers=headers or {})
        self.assertEqual(response.status_code, 200)
        return response, unescape(response.get_data(as_text=True)), getter

    def test_full_page_loads_design_system_and_local_htmx_without_browser_history_cache(self):
        response, html, _getter = self._get()
        head = html[:html.index("</head>")]
        self.assertIn('<link rel="stylesheet" href="/static/css/portman.css">', head)
        self.assertIn('<script src="/static/vendor/htmx-2.0.4.min.js" defer></script>', head)
        self.assertNotIn("<style>", head, "Gestaltung kommt aus der gemeinsamen Datei")
        # Keine Seitenkopien mit Depotwerten im localStorage, keine Ausführung nachgeladener Skripte oder Ausdrücke.
        self.assertIn('"historyCacheSize": 0', head)
        self.assertIn('"allowEval": false', head)
        self.assertIn('"allowScriptTags": false', head)
        toolbar = html[html.index('class="toolbar as-of-toolbar"'):]
        toolbar = toolbar[:toolbar.index("</div>")]
        self.assertIn('hx-boost="true" hx-target="#depots-content" hx-swap="outerHTML"', toolbar)
        self.assertIn('href="/depots?date=2026-02-28"', toolbar, "ohne JavaScript bleibt der Link ein normaler Seitenaufruf")
        self.assertIn('class="app-sidebar"', html)
        self.assertIn("HX-Request", response.headers.get("Vary", ""))

    def test_htmx_request_for_content_area_returns_only_that_area_for_new_date(self):
        response, html, getter = self._get("?date=2026-02-28", HTMX)
        self.assertTrue(html.lstrip().startswith('<div id="depots-content"'), html[:120])
        self.assertNotIn("<html", html)
        self.assertNotIn('class="app-sidebar"', html)
        self.assertIn("Depotübersicht am 2026-02-28", html)
        self.assertEqual({call.args[0] for call in getter.call_args_list}, {date(2026, 2, 28)})
        self.assertIn('href="/depots?date=2026-01-28"', html, "Blättern geht vom neuen Stichtag aus weiter")
        self.assertIn("HX-Target", response.headers.get("Vary", ""))

    def test_history_restore_and_other_targets_get_the_full_page(self):
        _response, restore, _getter = self._get(headers={**HTMX, "HX-History-Restore-Request": "true"})
        self.assertIn("<html", restore)
        _response, other, _getter = self._get(headers={"HX-Request": "true", "HX-Target": "anderer-bereich"})
        self.assertIn("<html", other)

    def test_depot_header_shows_core_market_value_and_gain_loss_pill_only_when_known(self):
        _response, html, _getter = self._get()
        summary = html[html.index(f'id="depot-fold-{self.depot.account_id}"'):]
        summary = summary[:summary.index("</summary>")]
        self.assertIn('data-metric="market_value"', summary)
        self.assertIn('<span class="depot-figure-value">1234.56</span>', summary)
        self.assertIn('<span class="pill pill-negative">-5.5</span>', summary)
        self.assertNotIn('data-metric="purchase_value"', summary, "unvollständige Summe erscheint nicht als Kopfwert")

    def test_gap_message_names_cause_and_lists_affected_positions_and_hides_unreported_interest(self):
        """29. November 2026: Position ohne Wert und Währung ist „kein Wert im Beleg“, nicht „Währung unbekannt“."""
        from portman_v10.application.depot_totals import depot_metric_totals
        other = self.store.save_instrument(InstrumentInput("Ohne-Report-AG", "stock", isin="DE000A0D9PT0"), None).instrument_id

        def holdings(as_of, account_ids, **_kwargs):
            items = (
                DepotHolding(self.depot.account_id, self.etf.instrument_id, as_of, as_of, RationalAmount.from_decimal("2"), None,
                             "reported", "report-1", market_value=ExactValue("200"), market_value_currency="EUR"),
                DepotHolding(self.depot.account_id, other, None, None, None, RationalAmount.from_decimal("1"), "bookings_only"),
            )
            return DepotHoldings(as_of, 5, items, totals=depot_metric_totals(items))

        with patch.object(SQLiteStore, "get_depot_holdings", side_effect=holdings):
            html = unescape(self.client.get("/depots?date=2026-03-31", base_url=BASE_URL).get_data(as_text=True))
        table = html[html.index(f'id="depot-totals-{self.depot.account_id}"'):]
        table = table[:table.index("</table>")]
        self.assertNotIn("Stückzinsen", table, "nicht ausgewiesene Stückzinsen sind keine Lücke")
        self.assertNotIn("Währung bei", table)
        gap = table[table.index('<details class="total-gaps" data-completeness="not_reported">'):]
        gap = gap[:gap.index("</details>")]
        self.assertIn("bei 1 Position kein Wert im Beleg", gap)
        self.assertIn(f'href="/instruments/{other}?date=2026-03-31#holdings">Ohne-Report-AG</a>', gap)
        self.assertIn("kein Report, nur Buchungen", gap)

    def test_static_assets_are_served_with_executable_types(self):
        script = self.client.get("/static/vendor/htmx-2.0.4.min.js", base_url=BASE_URL)
        self.assertEqual(script.status_code, 200)
        self.assertIn("javascript", script.mimetype)
        self.assertIn(b"htmx", script.get_data()[:40])
        script.close()
        style = self.client.get("/static/css/portman.css", base_url=BASE_URL)
        self.assertEqual((style.status_code, style.mimetype), (200, "text/css"))
        self.assertIn(b"--radius-lg", style.get_data())
        style.close()


if __name__ == "__main__":
    unittest.main()
