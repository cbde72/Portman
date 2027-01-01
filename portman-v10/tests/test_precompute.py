"""Stufe 3 der Hintergrundanwendung (docs/Hintergrunddienst.md): vorberechnete Ansichten in rechenstand.sqlite."""
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from portman_v10.application.contracts import PrecomputeReport, PrecomputeStatus
from portman_v10.infrastructure.background import BackgroundRunner
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import FILE_NAME, ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

AS_OF = date(2026, 12, 13)
BRIDGE = "portman_v10.infrastructure.performance_bridge.build_period_returns"


class _Counter:
    """Ersatz für die teure Rechnung: liefert je Aufruf ein unterscheidbares, abspeicherbares Ergebnis."""

    def __init__(self, workflow):
        self.workflow, self.calls = workflow, 0

    def __call__(self, store, date_to, account_ids, currency, progress=None, date_from=None, **_options):
        self.calls += 1
        revision = int(self.workflow.get_result_stamp().split(":")[0])
        return SimpleNamespace(call=self.calls, data_revision=revision, account_ids=account_ids)


class PrecomputeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workflow = self._open()

    def _open(self):
        workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root, result_store=ResultStore(self.root / FILE_NAME))
        self.addCleanup(workflow.close)
        # Das Dashboard baut auf echten Renditen auf; hier zählt nur die Ablage, nicht seine Rechnung.
        workflow._dashboard_returns = lambda *args: "dashboard"
        workflow.get_net_efficiency = lambda *args: None  # braucht echte Renditejahre
        return workflow

    def _change_data(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        with connection:
            connection.execute("UPDATE app_state SET data_revision = data_revision + 1 WHERE singleton = 1")
        connection.close()

    def test_nested_results_reuse_outer_stamp_and_are_stored(self):
        """Steuerreiter (20.12.2026): Innere Rechnungen prüfen den Datenstand nicht erneut, werden aber abgelegt."""
        stamps = []
        original = self.workflow.get_result_stamp

        def counted():
            stamps.append(1)
            return original()
        self.workflow.get_result_stamp = counted
        inner_calls = []

        def inner():
            inner_calls.append(1)
            return "innen"
        outer = self.workflow._stored("aussen", (1,), lambda: [self.workflow._stored("innen", (n,), inner) for n in (1, 2)])
        self.assertEqual(outer, ["innen", "innen"])
        self.assertEqual(len(stamps), 2)  # vor und nach der äußeren Rechnung, nicht je innerem Aufruf
        self.assertEqual(self.workflow._stored("innen", (1,), inner), "innen")
        self.assertEqual(len(inner_calls), 2)  # gespeichert: der spätere äußere Aufruf rechnet nicht neu
        self._change_data()
        self.workflow._stored("innen", (1,), inner)
        self.assertEqual(len(inner_calls), 3)  # neuer Datenstand: neu gerechnet

    def test_result_is_reused_until_data_changes(self):
        counter = _Counter(self.workflow)
        with patch(BRIDGE, counter):
            first = self.workflow.get_period_returns(AS_OF, ("d1",))
            self.assertEqual(self.workflow.get_period_returns(AS_OF, ("d1",)).call, first.call)
            self.workflow.get_period_returns(AS_OF, ("d2",))  # andere Auswahl: eigener Eintrag
            self.assertEqual(counter.calls, 2)
            self._change_data()
            self.assertEqual(self.workflow.get_period_returns(AS_OF, ("d1",)).call, 3)

    def test_stored_result_survives_restart_and_code_change_invalidates(self):
        counter = _Counter(self.workflow)
        with patch(BRIDGE, counter):
            self.workflow.get_period_returns(AS_OF, ())
            restarted = self._open()
            self.assertEqual(restarted.get_period_returns(AS_OF, ()).call, 1)
            restarted._result_code = "neue-version"
            self.assertEqual(restarted.get_period_returns(AS_OF, ()).call, 2)

    def test_stale_result_only_with_running_background_and_only_precomputed(self):
        day = date.today() + timedelta(days=1)  # weder archivierter Vormonat noch heute (Livekurse): nur dann gilt ein alter Stand
        counter = _Counter(self.workflow)
        with patch(BRIDGE, counter):
            self.workflow.get_period_returns(day, ("oberflaeche",))  # von der Oberfläche gerechnet
            report = self.workflow.precompute_views(day)
            self.assertTrue(report.complete)
            precomputed = self.workflow.get_period_returns(day, ()).call
            self._change_data()
            self.workflow.serve_stale_results = True
            # Vorberechnet und veraltet: alter Stand sofort, ohne Rechnung.
            self.assertEqual(self.workflow.get_period_returns(day, ()).call, precomputed)
            calls = counter.calls
            # Nur von der Oberfläche gerechnet: kein alter Stand, frisch rechnen.
            self.assertEqual(self.workflow.get_period_returns(day, ("oberflaeche",)).call, calls + 1)
            status = self.workflow.get_precompute_status()
            self.assertTrue(status.stale)
            self.assertIsNotNone(status.computed_at)
            self.workflow.serve_stale_results = False
            self.assertEqual(self.workflow.get_period_returns(day, ()).call, calls + 2)

    def test_stale_result_of_other_code_version_is_recomputed(self):
        """15.12.2026: Ein mit älterem Code gespeicherter Stand kann andere Dataclass-Felder haben (pickle setzt sie
        verschoben ein, /neu/analyse stürzte ab). Auch mit laufendem Hintergrund wird er nicht gezeigt."""
        values = iter(range(100))
        self.workflow._result_local.refresh = set()  # vorberechnet
        try:
            self.assertEqual(self.workflow._stored("prognose", (), lambda: next(values)), 0)
        finally:
            self.workflow._result_local.refresh = None
        self.workflow.serve_stale_results = True
        self.workflow._result_code = "neue-version"
        self.assertEqual(self.workflow._stored("prognose", (), lambda: next(values)), 1)

    def test_stale_result_is_never_a_building_block_of_a_fresh_result(self):
        self.workflow.serve_stale_results = True
        values = iter(range(100))
        self.workflow._result_local.refresh = set()  # wie ein Vorberechnungslauf
        try:
            self.workflow._stored("innen", (), lambda: next(values))
        finally:
            self.workflow._result_local.refresh = None
        self._change_data()
        outer = self.workflow._stored("aussen", (), lambda: ("aus", self.workflow._stored("innen", (), lambda: next(values))))
        self.assertEqual(outer, ("aus", 1))  # nicht der alte innere Wert 0
        self.assertEqual(self.workflow._stored("innen", (), lambda: next(values)), 1)  # inzwischen aktuell gespeichert

    def test_precompute_skips_current_results_and_reports_interruption(self):
        counter = _Counter(self.workflow)
        with patch(BRIDGE, counter):
            self.assertTrue(self.workflow.precompute_views(AS_OF).complete)
            calls = counter.calls
            self.assertTrue(self.workflow.precompute_views(AS_OF).complete)
            self.assertEqual(counter.calls, calls)  # nichts geändert: nichts neu gerechnet
            stopped = self.workflow.precompute_views(AS_OF, should_stop=lambda: True)
            self.assertFalse(stopped.complete)
            self.assertEqual(stopped.computed, 0)
        status = self.workflow.get_precompute_status()
        self.assertEqual((status.stale, status.running), (False, False))
        self.assertGreater(status.stored, 0)

    def test_result_not_saved_when_data_changes_during_computation(self):
        def compute():
            self._change_data()
            return "zwischendurch geändert"
        self.workflow._stored("art", (), compute)
        self.assertEqual(self.workflow.results.summary(self.workflow.get_result_stamp())[0], 0)
        self.assertIsNone(self.workflow.results.get("art|()"))

    def test_unreadable_entry_counts_as_missing(self):
        store = self.workflow.results
        store.put("kaputt", "art", "s", "wert", True)
        connection = sqlite3.connect(store.path)
        with connection:
            connection.execute("UPDATE ergebnisse SET daten=X'00' WHERE schluessel='kaputt'")
        connection.close()
        self.assertIsNone(store.get("kaputt"))

    def test_without_result_store_nothing_changes(self):
        workflow = ImportWorkflow(SQLiteStore(self.root / "ohne" / "v10.sqlite"), self.root / "ohne")
        self.addCleanup(workflow.close)
        counter = _Counter(workflow)
        with patch(BRIDGE, counter):
            workflow.get_period_returns(AS_OF, ())
            workflow.get_period_returns(AS_OF, ())
        self.assertEqual(counter.calls, 2)
        self.assertFalse(workflow.get_precompute_status().enabled)
        self.assertFalse((self.root / "ohne" / FILE_NAME).exists())


class _Service:
    def __init__(self):
        self.stamp, self.calls, self.complete = "1", 0, True

    def get_result_stamp(self):
        return self.stamp

    def precompute_views(self, as_of, should_stop=None):
        self.calls += 1
        return PrecomputeReport(3, 0, 0.1, self.complete)


class PrecomputeRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.now = [0.0]
        self.service = _Service()
        self.runner = BackgroundRunner(self.service, Path(temporary.name), sleep=lambda _: None, clock=lambda: self.now[0],
                                       today=lambda: AS_OF, precompute=True, precompute_quiet=60)
        self.runner._last.update(kurse=0.0)  # Kursabruf hier nicht prüfen

    def _tasks(self):
        return [run.task for run in self.runner.run_due()]

    def test_first_run_immediately_then_only_after_quiet_period(self):
        self.assertEqual(self._tasks(), ["rechnen"])
        self.assertEqual(self._tasks(), [])  # nichts geändert
        self.service.stamp = "2"
        self.assertEqual(self._tasks(), [])  # Änderung gesehen, Ruhezeit beginnt
        self.now[0] += 30
        self.service.stamp = "3"  # weitere Änderung: Ruhezeit beginnt neu
        self.assertEqual(self._tasks(), [])
        self.now[0] += 59
        self.assertEqual(self._tasks(), [])
        self.now[0] += 1
        self.assertEqual(self._tasks(), ["rechnen"])
        self.assertEqual(self.service.calls, 2)

    def test_interrupted_run_is_retried_after_quiet_period(self):
        self.service.complete = False
        runs = self.runner.run_due()
        self.assertEqual([run.outcome for run in runs], ["uebersprungen"])
        self.service.complete = True
        self.assertEqual(self._tasks(), [])
        self.now[0] += 60
        self.assertEqual(self._tasks(), ["rechnen"])

    def test_new_day_triggers_run(self):
        self._tasks()
        self.runner._today = lambda: date(2026, 12, 14)
        self.assertEqual(self._tasks(), [])
        self.now[0] += 60
        self.assertEqual(self._tasks(), ["rechnen"])

    def test_without_precompute_flag_nothing_runs(self):
        self.runner.precompute = False
        self.assertEqual(self._tasks(), [])
        self.assertEqual(self.service.calls, 0)


class PrecomputeNoticeWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.workflow = ImportWorkflow(SQLiteStore(root / "v10.sqlite"), root, result_store=ResultStore(root / FILE_NAME))
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow).test_client()

    def _page(self, status):
        with patch.object(self.workflow, "get_precompute_status", return_value=status):
            return self.client.get("/neu/analyse?tab=kapital", base_url="http://127.0.0.1:8765").get_data(as_text=True)

    def test_analysis_does_not_show_precompute_notice(self):
        stale = PrecomputeStatus(True, 4, 1, "2026-12-13T10:15:00+01:00", True, True)
        page = self._page(stale)
        self.assertNotIn('id="precompute-stale"', page)
        self.assertNotIn("Rechenwerte (Rendite, Dashboard, Gebühren, Steuern)", page)
        self.assertNotIn('id="precompute-stale"', self._page(PrecomputeStatus(True, 4, 4, "2026-12-13T10:15:00+01:00", False, True)))
        # Ohne laufenden Hintergrund wird nie ein alter Stand gezeigt, also auch kein Hinweis.
        self.assertNotIn('id="precompute-stale"', self._page(PrecomputeStatus(True, 4, 1, "2026-12-13T10:15:00+01:00", False, False)))


if __name__ == "__main__":
    unittest.main()
