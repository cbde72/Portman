"""Kleine Listen vollständig laden (22. November 2026): Importliste über den Kerncursor, Obergrenze FULL_LIST_LIMIT.

Damit erfasst die Spaltensortierung im Browser alle Zeilen; größere Listen laden darüber hinaus wie bisher nach.
"""
import unittest
from unittest.mock import patch

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import ImportPage, ImportSummary
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.web import server
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def summary(number: int) -> ImportSummary:
    return ImportSummary(f"import-{number:04d}", f"job-{number}", "2026-11-22T10:00:00", "committed", "completed",
                         (f"beleg-{number}.pdf",), 1, True)


class FullListTests(unittest.TestCase):
    def setUp(self):
        fixture = bridge_tests.PerformanceBridgeTest("test_validation_and_workflow_wiring")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.workflow = ImportWorkflow(fixture.store, fixture.root)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _pages(self, total: int, size_seen: list):
        def list_imports(cursor, limit):
            size_seen.append((cursor, limit))
            start = int(cursor or 0)
            end = min(start + 3, total)  # kleine Kernseiten, damit mehrere Abrufe nötig sind
            return ImportPage(tuple(summary(number) for number in range(start, end)), str(end) if end < total else None, 7, 2)
        return list_imports

    def test_import_list_loads_all_pages(self):
        calls = []
        with patch.object(self.workflow, "list_imports", side_effect=self._pages(8, calls)):
            html = self.client.get("/imports", base_url=BASE_URL, query_string={"view": "imports"}).get_data(as_text=True)
        self.assertEqual([cursor for cursor, _limit in calls], [None, "3", "6"])
        for number in range(8):
            self.assertIn(f"beleg-{number}.pdf", html)
        self.assertNotIn('data-more-for="import-list"', html, "kein Nachladen nötig")

    def test_limit_keeps_paging_for_large_lists(self):
        calls = []
        with patch.object(server, "FULL_LIST_LIMIT", 5), \
                patch.object(self.workflow, "list_imports", side_effect=self._pages(20, calls)):
            html = self.client.get("/imports", base_url=BASE_URL, query_string={"view": "imports"}).get_data(as_text=True)
        self.assertEqual([cursor for cursor, _limit in calls], [None, "3"], "Abbruch nach Erreichen der Obergrenze")
        self.assertIn("beleg-5.pdf", html)
        self.assertNotIn("beleg-6.pdf", html)
        self.assertIn('data-more-for="import-list"', html, "Rest lädt wie bisher nach")
        self.assertIn("cursor=6", html)


if __name__ == "__main__":
    unittest.main()
