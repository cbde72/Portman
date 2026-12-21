"""Depotbestände im Rechenstand (20.12.2026): je Datenstand einmal abgefragt, nie als veralteter Stand gezeigt."""
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import FILE_NAME, ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore

AS_OF = date(2026, 12, 13)


class HoldingsCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root,
                                       result_store=ResultStore(self.root / FILE_NAME))
        self.addCleanup(self.workflow.close)
        original = self.workflow.store.get_depot_holdings
        self.calls = []

        def counted(*args, **kwargs):
            self.calls.append(kwargs)
            return original(*args, **kwargs)

        patcher = patch.object(self.workflow.store, "get_depot_holdings", side_effect=counted)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _change_data(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        with connection:
            connection.execute("UPDATE app_state SET data_revision = data_revision + 1 WHERE singleton = 1")
        connection.close()

    def test_same_data_state_reads_holdings_once_per_variant(self):
        first = self.workflow.get_depot_holdings(AS_OF, (), include_history=False)
        again = self.workflow.get_depot_holdings(AS_OF, (), include_history=False)
        self.assertEqual(1, len(self.calls))
        self.assertEqual(first, again)
        self.workflow.get_depot_holdings(AS_OF, (), include_history=True)
        self.assertEqual(2, len(self.calls), "andere Abfragevariante wird getrennt abgelegt")

    def test_changed_data_reads_holdings_again_even_with_stale_results_allowed(self):
        self.workflow.serve_stale_results = True
        self.workflow.precompute_views(AS_OF)
        before = len(self.calls)
        self._change_data()
        self.workflow.get_depot_holdings(AS_OF, (), include_history=False)
        self.assertEqual(before + 1, len(self.calls), "nach einer Datenänderung nie den alten Bestand zeigen")


if __name__ == "__main__":
    unittest.main()
