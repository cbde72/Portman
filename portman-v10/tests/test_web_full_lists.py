"""Importverlauf über filtergebundene Kernseiten laden."""
import unittest
from unittest.mock import patch

import test_performance_bridge as bridge_tests
from portman_v10.application.contracts import ImportPage, ImportSummary
from portman_v10.infrastructure.import_workflow import ImportWorkflow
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
        def search_imports(*, cursor=None, limit=50, **filters):
            size_seen.append((cursor, limit))
            start = int(cursor or 0)
            end = min(start + 3, total)  # kleine Kernseiten, damit mehrere Abrufe nötig sind
            return ImportPage(tuple(summary(number) for number in range(start, end)), str(end) if end < total else None, 7, 2)
        return search_imports

    def test_import_list_loads_all_pages(self):
        calls = []
        with patch.object(self.workflow, "search_imports", side_effect=self._pages(8, calls)):
            html = self.client.get("/imports", base_url=BASE_URL, query_string={"view": "imports", "tab": "history"}).get_data(as_text=True)
        self.assertEqual([cursor for cursor, _limit in calls], [None])
        for number in range(3):
            self.assertIn(f"beleg-{number}.pdf", html)
        self.assertIn('id="next-page"', html, "ältere Importe bleiben seitenweise erreichbar")

    def test_limit_keeps_paging_for_large_lists(self):
        calls = []
        with patch.object(self.workflow, "search_imports", side_effect=self._pages(20, calls)):
            html = self.client.get("/imports", base_url=BASE_URL, query_string={"view": "imports", "tab": "history", "q": "abc"}).get_data(as_text=True)
        self.assertEqual([cursor for cursor, _limit in calls], [None], "jede Filterabfrage lädt nur die erste Kernseite")
        self.assertIn("beleg-2.pdf", html)
        self.assertNotIn("beleg-3.pdf", html)
        self.assertIn('id="next-page"', html)
        self.assertIn("q=abc", html)


if __name__ == "__main__":
    unittest.main()
