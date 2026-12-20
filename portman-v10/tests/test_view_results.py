"""Dashboard und Reiter Gewichtung (20.12.2026): Ergebnisse im Rechenstand, neu gerechnet nur bei neuem Datenstand."""
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.result_store import FILE_NAME, ResultStore
from portman_v10.infrastructure.sqlite_store import SQLiteStore

AS_OF = date(2026, 12, 13)


class StoredViewResultTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workflow = ImportWorkflow(SQLiteStore(self.root / "v10.sqlite"), self.root,
                                       result_store=ResultStore(self.root / FILE_NAME))
        self.addCleanup(self.workflow.close)
        self.calls = []
        for name in ("_portfolio_weighting", "_performance_map", "_wealth_by_institution"):
            setattr(self.workflow, name, self._counted(name))
        original_search = self.workflow.search_transactions

        def counted_search(query):
            self.calls.append("search_transactions")
            return original_search(query)
        self.workflow.search_transactions = counted_search

    def _counted(self, name):
        def compute(*args):
            self.calls.append(name)
            return (name, args, self.calls.count(name))
        return compute

    def _views(self):
        return (self.workflow.get_portfolio_weighting(AS_OF, ("d1",), "EUR", 8),
                self.workflow.get_performance_map(AS_OF, ("d1",), "EUR"),
                self.workflow.get_wealth_by_institution(AS_OF),
                self.workflow.transaction_count())

    def _change_data(self):
        connection = sqlite3.connect(self.root / "v10.sqlite")
        with connection:
            connection.execute("UPDATE app_state SET data_revision = data_revision + 1 WHERE singleton = 1")
        connection.close()

    def test_unchanged_data_computes_nothing_again(self):
        first = self._views()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(first[3], 0)  # leeres Profil: null Buchungen, gezählt statt erfunden
        self.assertEqual(self._views(), first)
        self.assertEqual(len(self.calls), 4)  # zweiter Aufruf: alles aus dem Rechenstand

    def test_new_data_revision_computes_again(self):
        self._views()
        self._change_data()
        second = self._views()
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(second[0][2], 2)  # Gewichtung neu gerechnet

    def test_other_parameters_are_separate_results(self):
        self.workflow.get_portfolio_weighting(AS_OF, ("d1",), "EUR", 8)
        self.workflow.get_portfolio_weighting(AS_OF, (), "EUR", 8)
        self.workflow.get_portfolio_weighting(date(2026, 12, 14), ("d1",), "EUR", 8)
        self.assertEqual(self.calls.count("_portfolio_weighting"), 3)


if __name__ == "__main__":
    unittest.main()
