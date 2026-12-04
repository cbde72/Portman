from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import InstrumentIdentifier, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.openfigi import FigiLookup
from portman_v10.web.server import create_app
from test_web_openfigi import UNKNOWN_ISIN, FakeOpenFigi, valid_isin

BASE_URL = "http://127.0.0.1:8765"


class OpenFigiBatchTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.remote = FakeOpenFigi()
        self.lookup = FigiLookup(Path(temporary.name) / "openfigi", self.remote)

    def test_many_identifiers_are_bundled_and_duplicates_asked_once(self):
        items = [(valid_isin(f"DE0000000{number:02d}"), None) for number in range(25)] + [("US0378331005", None), ("US0378331005", None)]
        results = self.lookup.lookup_many(items)
        self.assertEqual(self.remote.batches, [10, 10, 6], "höchstens 10 Kennungen je Anfrage ohne Schlüssel")
        self.assertEqual(results[-1].suggestion.name, "APPLE INC")
        self.assertEqual(results[-2].suggestion, results[-1].suggestion)
        self.lookup.lookup_many(items)
        self.assertEqual(len(self.remote.batches), 3, "zweiter Lauf nur aus dem Zwischenspeicher")

    def test_rate_limit_stops_and_keeps_received_answers(self):
        items = [(valid_isin(f"DE0000000{number:02d}"), None) for number in range(15)]
        self.remote.answers[valid_isin("DE000000012")] = (429, None)
        results = self.lookup.lookup_many(items)
        self.assertEqual(self.remote.batches, [10, 5])
        self.assertTrue(all("kennt" in result.message for result in results[:10]), "erstes Bündel gespeichert")
        self.assertTrue(all("Anfragegrenze" in result.message for result in results[10:]))
        del self.remote.answers[valid_isin("DE000000012")]
        self.lookup.lookup_many(items)
        self.assertEqual(self.remote.batches, [10, 5, 5], "nur der Rest wird erneut gefragt")


class OpenFigiBulkWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.apple = self.store.save_instrument(InstrumentInput("Apple (Beleg)", "security", isin="US0378331005",
                                                                identifiers=(InstrumentIdentifier("comdirect", "code", "depot", "A1"),)), None)
        self.world = self.store.save_instrument(InstrumentInput("MSCI World", "ETF", isin="IE00B4L5Y983"), None)
        self.unknown = self.store.save_instrument(InstrumentInput("Unbekannt AG", "stock", isin=UNKNOWN_ISIN), None)
        self.remote = FakeOpenFigi()
        self.lookup = FigiLookup(data_dir / "openfigi", self.remote)
        # V10-102: der aktivierte Client wird dem Anwendungskern übergeben, nicht der Weboberfläche.
        workflow = ImportWorkflow(self.store, data_dir, figi_lookup=self.lookup)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        page = self.client.get("/instruments", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)
        self.page = page

    def _post(self, path, data):
        return self.client.post(path, base_url=BASE_URL, headers={"Origin": BASE_URL}, data={"_csrf_token": self.token, **data})

    def _row(self, html, instrument):
        start = html.index(f'id="suggestion-{instrument.instrument_id}"')
        return html[start:html.index("</tr>", start)]

    def test_instrument_page_has_button_and_fetching_changes_nothing(self):
        self.assertIn('action="/instruments/suggestions"', self.page)
        self.assertIn("OpenFIGI-Vorschläge für alle abrufen", self.page)
        response = self._post("/instruments/suggestions", {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.remote.batches, [3], "alle drei in einer Anfrage")
        self.assertEqual(self.store.get_instrument(self.apple.instrument_id).revision, self.apple.revision)

    def test_defaults_keep_names_and_only_preselect_open_types(self):
        html = self._post("/instruments/suggestions", {}).get_data(as_text=True)
        apple = self._row(html, self.apple)
        self.assertIn(f'name="apply_type_{self.apple.instrument_id}" value="1" checked', apple, "Art „security“ ist noch offen")
        self.assertIn(f'name="apply_name_{self.apple.instrument_id}" value="1">', apple, "Name nicht vorausgewählt")
        self.assertIn(f'name="apply_ids_{self.apple.instrument_id}" value="1" checked', apple)
        self.assertIn("Ticker APC (GR)", apple)
        world = self._row(html, self.world)
        self.assertNotIn("apply_type_", world, "Art ist bereits ETF")
        self.assertIn(f"kennt ISIN {UNKNOWN_ISIN} nicht", self._row(html, self.unknown))

    def test_apply_stores_type_and_identifiers_but_keeps_name_and_other_ids(self):
        response = self._post("/instruments/suggestions/apply", {
            "instrument_id": [self.apple.instrument_id, self.world.instrument_id],
            f"expected_revision_{self.apple.instrument_id}": str(self.apple.revision),
            f"apply_type_{self.apple.instrument_id}": "1",
            f"apply_ids_{self.apple.instrument_id}": "1",
            f"expected_revision_{self.world.instrument_id}": str(self.world.revision),
        })
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        saved = self.store.get_instrument(self.apple.instrument_id)
        self.assertEqual((saved.name, saved.asset_type, saved.isin), ("Apple (Beleg)", "stock", "US0378331005"))
        ids = {(value.provider, value.identifier_type, value.context, value.value) for value in saved.identifiers}
        self.assertIn(("openfigi", "FIGI", "GR", "BBG000BCTL71"), ids)
        self.assertIn(("openfigi", "ticker", "GR", "APC"), ids)
        self.assertIn(("comdirect", "code", "depot", "A1"), ids, "andere Kennungen bleiben")
        self.assertEqual(self.store.get_instrument(self.world.instrument_id).revision, self.world.revision, "ohne Haken unverändert")
        notice = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("1 Instrument mit OpenFIGI-Vorschlag aktualisiert.", notice)
        again = self._post("/instruments/suggestions", {}).get_data(as_text=True)
        row = self._row(again, self.apple)
        self.assertNotIn("apply_type_", row, "Art ist übernommen")
        self.assertNotIn("apply_ids_", row, "Kennungen sind hinterlegt")
        self.assertIn("apply_name_", row, "nur der abweichende Name bleibt wählbar")

    def test_name_is_only_changed_when_ticked(self):
        self._post("/instruments/suggestions/apply", {
            "instrument_id": self.apple.instrument_id,
            f"expected_revision_{self.apple.instrument_id}": str(self.apple.revision),
            f"apply_name_{self.apple.instrument_id}": "1",
        })
        self.assertEqual(self.store.get_instrument(self.apple.instrument_id).name, "APPLE INC")

    def test_stale_revision_is_reported_and_nothing_saved(self):
        response = self._post("/instruments/suggestions/apply", {
            "instrument_id": self.apple.instrument_id,
            f"expected_revision_{self.apple.instrument_id}": str(self.apple.revision + 5),
            f"apply_type_{self.apple.instrument_id}": "1",
        })
        self.assertEqual(response.status_code, 409)
        self.assertIn("inzwischen geändert", response.get_data(as_text=True))
        self.assertEqual(self.store.get_instrument(self.apple.instrument_id).asset_type, "security")

    def test_bulk_routes_need_session_token_and_enabled_lookup(self):
        denied = self.client.post("/instruments/suggestions", base_url=BASE_URL, headers={"Origin": BASE_URL}, data={"_csrf_token": "falsch"})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.remote.calls, [])
        self.lookup.enabled = False
        self.assertEqual(self._post("/instruments/suggestions", {}).status_code, 409)
        self.assertNotIn("OpenFIGI-Vorschläge für alle abrufen", self.client.get("/instruments", base_url=BASE_URL).get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
