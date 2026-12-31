from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from portman_v10.application.contracts import InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.logos import LOGO_TTL_SECONDS, MISSING_TTL_SECONDS, FetchResult, LogoCache, normalize_isin
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
APPLE = "US0378331005"


class FakeRemote:
    def __init__(self):
        self.calls = []
        self.answers = {}

    def __call__(self, isin):
        self.calls.append(isin)
        return self.answers.get(isin, FetchResult(404))


class Clock:
    def __init__(self):
        self.now = time.time()  # Dateizeitstempel sind echte Zeit

    def __call__(self):
        return self.now


class WebInstrumentLogoTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.remote = FakeRemote()
        self.remote.answers[APPLE] = FetchResult(200, "image/svg+xml", SVG)
        self.clock = Clock()
        self.cache = LogoCache(self.data_dir / "logos", self.remote, self.clock)
        self.client = create_app(self.workflow, profile="test-web", logo_cache=self.cache).test_client()

    def _logo(self, isin):
        return self.client.get(f"/instruments/logos/{isin}", base_url=BASE_URL)

    def test_normalize_isin_accepts_only_formally_valid_values(self):
        self.assertEqual(normalize_isin(" us0378331005 "), APPLE)
        for value in (None, "", "A2H57N", "US037833100", "US03783310/5", "../../etc/passwd"):
            self.assertIsNone(normalize_isin(value), value)

    def test_bitcoin_uses_bundled_logo_without_request(self):
        """V10-489: Elbstream kennt Bitcoin nicht; das Logo liegt bei."""
        response = self._logo("XC000A2YY6Q6")
        self.addCleanup(response.close)
        self.assertEqual((response.status_code, response.mimetype), (200, "image/svg+xml"))
        self.assertIn(b"<svg", response.data)
        self.assertEqual(self.remote.calls, [])

    def test_list_points_to_local_logo_route_with_attribution(self):
        self.store.save_instrument(InstrumentInput("Apple", "stock", isin=APPLE), None)
        self.store.save_instrument(InstrumentInput("Nur WKN", "stock", wkn="A2H57N"), None)
        response = self.client.get("/instruments", base_url=BASE_URL)
        html = response.get_data(as_text=True)
        self.assertEqual(html.count('class="instrument-logo"'), 1, "ohne ISIN kein Logo")
        self.assertIn(f'src="/instruments/logos/{APPLE}"', html)
        self.assertNotIn("api.elbstream.com", html, "Browser fragt nur den lokalen Server")
        self.assertIn('href="https://elbstream.com/logos"', html)
        self.assertNotIn("elbstream", response.headers["Content-Security-Policy"])
        self.assertEqual(self.remote.calls, [], "Seitenaufbau selbst ruft nichts ab")

    def test_logo_is_fetched_once_and_then_served_from_profile(self):
        first = self._logo(APPLE)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data, SVG)
        self.assertEqual(first.mimetype, "image/svg+xml")
        self.assertIn("max-age=86400", first.headers["Cache-Control"])
        self.assertIn("sandbox", first.headers["Content-Security-Policy"])
        first.close()
        self.assertTrue((self.data_dir / "logos" / f"{APPLE}.svg").is_file())
        self._logo(APPLE).close()
        self.assertEqual(self.remote.calls, [APPLE])

    def test_logo_is_refreshed_after_expiry_and_kept_on_temporary_failure(self):
        self._logo(APPLE).close()
        self.clock.now += LOGO_TTL_SECONDS + 1
        self.remote.answers[APPLE] = FetchResult(0)
        stale = self._logo(APPLE)
        self.assertEqual((stale.status_code, stale.data), (200, SVG), "altes Logo bei Netzfehler weiter zeigen")
        stale.close()
        self.assertEqual(self.remote.calls, [APPLE, APPLE])

    def test_unknown_isin_is_remembered_until_missing_ttl_expires(self):
        unknown = "DE0000000001"
        self.assertEqual(self._logo(unknown).status_code, 404)
        self.assertEqual(self._logo(unknown).status_code, 404)
        self.assertEqual(self.remote.calls, [unknown])
        self.clock.now += MISSING_TTL_SECONDS + 1
        self._logo(unknown)
        self.assertEqual(self.remote.calls, [unknown, unknown])

    def test_invalid_answers_and_paths_are_not_stored(self):
        self.remote.answers["DE0000000002"] = FetchResult(200, "text/html", b"<script>")
        self.assertEqual(self._logo("DE0000000002").status_code, 404)
        self.assertEqual(self._logo("us0378331005").status_code, 404, "nur kanonische ISIN")
        self.assertEqual(self._logo("..%2Fv10.sqlite").status_code, 404)
        self.assertEqual(self.remote.calls, ["DE0000000002"])
        self.assertEqual(sorted(path.name for path in (self.data_dir / "logos").glob("*")), [], "Fehlantworten nicht vermerkt")


if __name__ == "__main__":
    unittest.main()
