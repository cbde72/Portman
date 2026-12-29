from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.logos import LogoCache, logos_enabled
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebLogoSwitchTests(unittest.TestCase):
    """V10-39: Umgebungsvariable schaltet den Logo-Abruf ab; dann nur Initialen und kein Netzverkehr."""

    def test_environment_values(self):
        self.assertTrue(logos_enabled({}))
        self.assertTrue(logos_enabled({"PORTMAN_V10_LOGOS": "1"}))
        for value in ("0", "false", "Nein", "aus", " OFF "):
            self.assertFalse(logos_enabled({"PORTMAN_V10_LOGOS": value}), value)

    def test_disabled_cache_never_fetches_and_pages_show_initials_only(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        store = SQLiteStore(root / "v10.sqlite")
        store.migrate()
        store.save_instrument(InstrumentInput("iShares Core MSCI World", "ETF", isin="IE00B4L5Y983"), None)
        calls = []
        cache = LogoCache(root / "logos", fetcher=lambda isin: calls.append(isin), enabled=False)
        workflow = ImportWorkflow(store, root)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web", logo_cache=cache).test_client()

        html = client.get("/instruments", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('class="monogram">IC<', html)
        self.assertNotIn('class="instrument-logo"', html)
        self.assertEqual(client.get("/instruments/logos/IE00B4L5Y983", base_url=BASE_URL).status_code, 404)
        self.assertEqual(calls, [], "kein Abruf bei abgeschaltetem Schalter")


if __name__ == "__main__":
    unittest.main()
