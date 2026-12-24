"""Historische Monatsstände und Laufzeitdetails des Hintergrunddienstes."""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountInput, InstrumentInput, MarketPriceInput, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.background import BackgroundRunner
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app


class HistoricalPrecomputeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.today = date.today()
        self.month = self.today.replace(day=1) - timedelta(days=1)
        self.previous = self.month.replace(day=1) - timedelta(days=1)
        self.depot = self.store.save_account(AccountInput("Historisches Depot", "position", "depot", "Bank"), None)
        self.instrument = self.store.save_instrument(InstrumentInput("Fonds", "fund"), None)
        self.store.record_opening(OpeningBalanceInput("opening", self.depot.account_id, self.previous.replace(day=1),
            instrument_id=self.instrument.instrument_id, quantity=ExactValue("2")))
        self._price(self.previous, "10")
        self._price(self.month, "11")
        self.workflow = self._workflow()

    def _workflow(self):
        result = ImportWorkflow(self.store, self.root, result_store=ResultStore(self.root / "rechenstand.sqlite"))
        self.addCleanup(result.close)
        return result

    def _price(self, day, value):
        self.store.save_market_price(MarketPriceInput(self.instrument.instrument_id, day, ExactValue(value), "EUR",
            "kurs-api:test", datetime.now().astimezone().isoformat(), "complete"))

    def test_archive_survives_daily_pruning_and_validates_later_dates(self):
        self.assertEqual(self.workflow.next_historical_date(self.today), self.month)
        report = self.workflow.precompute_historical_views(self.month)
        self.assertTrue(report.complete)
        self.assertGreater(report.recomputed, 0)
        self.assertEqual(len(report.details), report.recomputed)
        self.assertTrue(all(0 <= detail.own_seconds <= detail.seconds for detail in report.details))
        self.assertIn("Historisches Depot", {detail.scope for detail in report.details})
        status = self.workflow.get_historical_precompute_status(self.today)
        self.assertEqual((status.total, status.completed, status.next_as_of), (2, 1, self.previous.isoformat()))
        self.assertGreater(status.archived_results, 0)
        # Die normale Tagesvorberechnung darf archivierte Monatsergebnisse nicht löschen.
        self.assertTrue(self.workflow.precompute_views(self.today).complete)
        self.workflow = self._workflow()
        self.assertGreaterEqual(self.workflow.get_historical_precompute_status(self.today).archived_results,
                                status.archived_results)
        # Eine Kursänderung weit nach einem älteren Stichtag kann ihn nicht beeinflussen.
        self._price(self.month + timedelta(days=12), "12")
        self.assertEqual(self.workflow.next_historical_date(self.today), self.previous)
        self.assertEqual(self.workflow.get_historical_precompute_status(self.today).completed, 1)
        # Die Korrektur macht den betroffenen Stichtag erneut fällig; noch fehlende Monate haben Vorrang.
        self._price(self.month, "13")
        self.assertEqual(self.workflow.get_historical_precompute_status(self.today).completed, 0)
        self.assertEqual(self.workflow.next_historical_date(self.today), self.previous)
        self.assertTrue(self.workflow.precompute_historical_views(self.previous).complete)
        self.assertEqual(self.workflow.next_historical_date(self.today), self.month)
        corrected = self.workflow.precompute_historical_views(self.month)
        self.assertTrue(corrected.complete)
        self.assertGreater(corrected.recomputed, 0)
        self.assertIsNone(self.workflow.next_historical_date(self.today))

    def test_details_are_persisted_and_rendered(self):
        runner = BackgroundRunner(self.workflow, self.root, precompute=True, historical=True)
        run = runner.run_historical(self.month)
        self.assertEqual(run.task, "historie")
        self.assertEqual(run.outcome, "ok")
        self.assertGreater(len(run.details), 0)
        self.assertEqual(runner.get_background_status().runs[0].details, run.details)
        same = runner.run_historical(self.month)
        self.assertEqual(same.details, ())
        client = create_app(self.workflow, background=runner).test_client()
        response = client.get("/neu/hintergrund", base_url="http://127.0.0.1:8765")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for text in ("Historische Rechenstände", "neu berechnete Ansichten · eigene Rechenzeit", "Historische Monatsenden"):
            self.assertIn(text, html)
        # V10-375: Die Tabelle kommt erst beim Aufklappen; ohne JavaScript über den Link.
        self.assertNotIn("Eigene Zeit (s)", html)
        query = {"lauf": run.started_at, "auftrag": "historie"}
        fragment = client.get("/neu/hintergrund/lauf-details", query_string=query, base_url="http://127.0.0.1:8765").get_data(as_text=True)
        page = client.get("/neu/hintergrund", query_string=query, base_url="http://127.0.0.1:8765").get_data(as_text=True)
        for text in ("Einzelne neu berechnete Ansichten", "Eigene Zeit (s)", "Historisches Depot"):
            self.assertIn(text, fragment)
            self.assertIn(text, page)
        self.assertNotIn("<html", fragment)
        unknown = client.get("/neu/hintergrund/lauf-details", query_string={"lauf": "x", "auftrag": "historie"}, base_url="http://127.0.0.1:8765")
        self.assertIn("nicht mehr im Protokoll", unknown.get_data(as_text=True))

    def test_overview_counts_match_the_full_index(self):
        self.workflow.precompute_historical_views(self.month)
        self.workflow.precompute_historical_views(self.previous)
        results = self.workflow.results
        with results._connect() as connection:  # ein Stichtag mit veraltetem und fehlendem Ergebnis
            keys = [row[0] for row in connection.execute("SELECT schluessel FROM historie_ergebnisse WHERE stichtag=? ORDER BY 1",
                                                         (self.month.isoformat(),))]
            connection.execute("UPDATE ergebnisse SET stempel='alt' WHERE schluessel=?", (keys[0],))
            connection.execute("INSERT INTO historie_ergebnisse VALUES (?,'fehlt')", (self.month.isoformat(),))
        stamp = self.workflow.get_result_stamp()
        dates, members, count = results.historical_index()
        self.assertEqual(results.historical_overview(stamp), (dates, {
            day: (len(rows), sum(row[1] != stamp for row in rows)) for day, rows in members.items()}, count))
        self.assertGreaterEqual(results.historical_overview(stamp)[1][self.month.isoformat()][1], 2)

    def test_history_waits_while_pages_are_opened(self):
        """V10-375: Seitenaufrufe halten die historische Rechnung an, nicht aber die aktuelle."""
        now = [100.0]
        runner = BackgroundRunner(self.workflow, self.root, clock=lambda: now[0], precompute=True, historical=True)
        runner._last["kurse"] = now[0]
        client = create_app(self.workflow, background=runner).test_client()
        client.get("/health", base_url="http://127.0.0.1:8765")
        client.get("/static/css/neu.css", base_url="http://127.0.0.1:8765").close()
        self.assertFalse(runner._user_active(), "Stylesheets und Statusabfrage zählen nicht")
        client.get("/neu/hintergrund", base_url="http://127.0.0.1:8765")
        self.assertEqual([run.task for run in runner.run_due()], ["rechnen"])
        self.assertEqual(runner.run_due(), [])
        run = runner.run_historical(self.month)  # Aufruf mitten im Lauf
        self.assertEqual(run.outcome, "uebersprungen")
        self.assertIn("Pausiert, weil Seiten geöffnet wurden", run.message)
        now[0] += 31
        self.assertEqual([(run.task, run.outcome) for run in runner.run_due()], [("historie", "ok")])

    def test_historical_request_is_archived_even_off_month_end(self):
        day = self.previous + timedelta(days=4)
        self.workflow.get_depot_holdings(day, (self.depot.account_id,), include_history=False)
        self.assertGreater(self.workflow.get_historical_precompute_status(self.today).archived_results, 0)
        members = self.workflow.results.historical_members(day.isoformat())
        self.assertTrue(members)
        self.workflow.results.prune(set(), keep_days=0)
        self.assertEqual(self.workflow.results.historical_members(day.isoformat()), members)

    def test_current_work_has_priority_and_history_can_pause(self):
        from portman_v10.application.contracts import PrecomputeReport

        class Service:
            stamp = "one"
            calls = []
            def get_result_stamp(self):
                return self.stamp
            def precompute_views(self, today, should_stop=None):
                self.calls.append("current")
                return PrecomputeReport(1, 0, 0, True, result_stamp=self.stamp)
            def next_historical_date(self, today):
                return today.replace(day=1) - timedelta(days=1)
            def precompute_historical_views(self, day, should_stop=None):
                self.calls.append("history")
                return PrecomputeReport(1, 0, 0, True, result_stamp=self.stamp)

        service = Service()
        runner = BackgroundRunner(service, self.root, today=lambda: self.today, clock=lambda: 0,
                                  precompute=True, historical=True)
        runner._last["kurse"] = 0
        self.assertEqual([run.task for run in runner.run_due()], ["rechnen"])
        self.assertEqual([run.task for run in runner.run_due()], ["historie"])
        (self.root / "hintergrund.json").write_text('{"historie": false, "kurse": false}', encoding="utf-8")
        self.assertEqual(runner.run_due(), [])
        self.assertEqual(service.calls, ["current", "history"])

    def test_incomplete_history_is_resumed(self):
        report = self.workflow.precompute_historical_views(self.month, should_stop=lambda: True)
        self.assertFalse(report.complete)
        self.assertEqual(self.workflow.get_historical_precompute_status(self.today).completed, 0)
        self.assertEqual(self.workflow.next_historical_date(self.today), self.month)


if __name__ == "__main__":
    unittest.main()
