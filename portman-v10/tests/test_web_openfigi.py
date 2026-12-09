from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.openfigi import FOUND_TTL_SECONDS, FigiLookup, asset_type_from, lookup_enabled, normalize_wkn
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def valid_isin(body: str) -> str:
    """Synthetische ISIN mit korrekter Prüfziffer (Kern prüft sie, V10-102)."""
    digits = "".join(str(int(char, 36)) for char in body)
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 == 0 else 1)
        total += value // 10 + value % 10
    return body + str((10 - total % 10) % 10)


UNKNOWN_ISIN = valid_isin("DE000000000")
ERROR_ISIN = valid_isin("DE000000001")
APPLE = [{"data": [
    {"figi": "BBG000B9XRY4", "name": "APPLE INC", "ticker": "AAPL", "exchCode": "US", "securityType": "Common Stock",
     "securityType2": "Common Stock", "marketSector": "Equity"},
    {"figi": "BBG000BCTL71", "name": "APPLE INC", "ticker": "APC", "exchCode": "GR", "securityType": "Common Stock",
     "securityType2": "Common Stock", "marketSector": "Equity"},
]}]
WORLD = [{"data": [{"figi": "BBG000Q3SDT0", "name": "ISHARES CORE MSCI WORLD", "ticker": "IWDA", "exchCode": "NA",
                    "securityType": "ETP", "securityType2": "Mutual Fund", "marketSector": "Equity"}]}]


class FakeOpenFigi:
    """Ersatz für eine gebündelte Anfrage: Antwortliste in Auftragsreihenfolge; ein Fehlerstatus gilt für das ganze Bündel."""

    def __init__(self):
        self.calls = []
        self.batches = []
        self.answers = {"US0378331005": (200, APPLE[0]), "IE00B4L5Y983": (200, WORLD[0]), "865985": (200, APPLE[0])}

    def __call__(self, jobs):
        self.batches.append(len(jobs))
        self.calls.extend(jobs)
        answers = [self.answers.get(value, (200, {"warning": "No identifier found."})) for _id_type, value in jobs]
        failed = next((status for status, _answer in answers if status != 200), None)
        if failed is not None:
            return failed, None
        return 200, [answer for _status, answer in answers]


class Clock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


class OpenFigiAdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "openfigi"
        self.remote = FakeOpenFigi()
        self.clock = Clock()
        self.lookup = FigiLookup(self.root, self.remote, self.clock)

    def test_switch_and_identifier_rules(self):
        self.assertTrue(lookup_enabled({}))
        self.assertFalse(lookup_enabled({"PORTMAN_V10_ONLINE_LOOKUP": "0"}))
        self.assertEqual(normalize_wkn(" 865 985 "), "865985")
        self.assertIsNone(normalize_wkn("86598"))
        off = FigiLookup(self.root, self.remote, self.clock, enabled=False).lookup("US0378331005", None)
        self.assertIsNone(off.suggestion)
        self.assertIn("abgeschaltet", off.message)
        self.assertIn("gültige ISIN oder WKN", self.lookup.lookup("kaputt", "").message)
        self.assertEqual(self.remote.calls, [], "ohne Schalter oder gültige Kennung geht nichts raus")

    def test_type_mapping_leaves_unclear_cases_open(self):
        self.assertEqual(asset_type_from({"securityType": "Common Stock", "securityType2": "Common Stock"}), "stock")
        self.assertEqual(asset_type_from({"securityType": "ETP", "securityType2": "Mutual Fund"}), "ETF")
        self.assertEqual(asset_type_from({"securityType": "ETP", "securityType2": "Commodity", "marketSector": "Comdty"}), "etc")
        self.assertIsNone(asset_type_from({"securityType": "Corp", "securityType2": "Note"}))

    def test_german_listing_is_preferred_and_answer_is_cached(self):
        first = self.lookup.lookup("us0378331005", None).suggestion
        self.assertEqual((first.name, first.asset_type, first.ticker, first.identifier), ("APPLE INC", "stock", "APC", "ISIN US0378331005"))
        self.lookup.lookup("US0378331005", None)
        self.assertEqual(self.remote.calls, [("ID_ISIN", "US0378331005")])
        self.clock.now += FOUND_TTL_SECONDS + 1
        self.lookup.lookup("US0378331005", None)
        self.assertEqual(len(self.remote.calls), 2, "nach Ablauf neu abgefragt")

    def test_isin_has_priority_and_wkn_is_used_without_isin(self):
        self.lookup.lookup("US0378331005", "865985")
        self.lookup.lookup("", "865985")
        self.assertEqual(self.remote.calls, [("ID_ISIN", "US0378331005"), ("ID_WERTPAPIER", "865985")])

    def test_unknown_is_remembered_but_temporary_errors_are_not(self):
        self.assertIn(f"kennt ISIN {UNKNOWN_ISIN} nicht", self.lookup.lookup(UNKNOWN_ISIN, None).message)
        self.lookup.lookup(UNKNOWN_ISIN, None)
        self.assertEqual(len(self.remote.calls), 1)
        self.remote.answers[ERROR_ISIN] = (429, None)
        self.assertIn("Anfragegrenze", self.lookup.lookup(ERROR_ISIN, None).message)
        self.remote.answers[ERROR_ISIN] = (0, None)
        self.assertIn("nicht erreichbar", self.lookup.lookup(ERROR_ISIN, None).message)
        self.assertEqual(self.remote.calls.count(("ID_ISIN", ERROR_ISIN)), 2, "Fehler nicht zwischengespeichert")


class OpenFigiWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        self.remote = FakeOpenFigi()
        self.lookup = FigiLookup(data_dir / "openfigi", self.remote)
        # V10-102: der aktivierte Client wird dem Anwendungskern übergeben, nicht der Weboberfläche.
        workflow = ImportWorkflow(store, data_dir, figi_lookup=self.lookup)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        page = self.client.get("/instruments", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)

    def _form(self, html):
        return html[html.index('id="instrument-form"'):]

    def test_form_offers_lookup_button_after_save_and_names_what_is_sent(self):
        form = self._form(self.client.get("/instruments", base_url=BASE_URL).get_data(as_text=True))
        self.assertLess(form.index(">Anlegen</button>"), form.index("Vorschlag von OpenFIGI holen"), "Enter speichert weiterhin")
        self.assertIn('formaction="/instruments/suggest" formnovalidate', form)
        self.assertIn("sendet nur ISIN bzw. WKN", form)

    def test_opening_from_import_prefills_only_empty_fields(self):
        html = self.client.get("/instruments/new?isin=IE00B4L5Y983&name=iShares%20Core%20MSCI%20World%20(Beleg)", base_url=BASE_URL).get_data(as_text=True)
        form = self._form(html)
        self.assertIn('value="iShares Core MSCI World (Beleg)"', form, "Name aus dem Beleg hat Vorrang")
        self.assertIn('<option value="ETF" selected>', form)
        self.assertIn('id="figi-suggestion"', form)
        self.assertIn("Ticker IWDA", form)

    def test_suggest_button_fills_name_and_type_without_saving(self):
        response = self.client.post("/instruments/suggest", base_url=BASE_URL, headers={"Origin": BASE_URL},
                                    data={"_csrf_token": self.token, "name": "", "asset_type": "", "isin": "US0378331005", "wkn": ""})
        self.assertEqual(response.status_code, 200)
        form = self._form(response.get_data(as_text=True))
        self.assertIn('value="APPLE INC"', form)
        self.assertIn('<option value="stock" selected>', form)
        self.assertIn("Noch keine Instrumente im Testprofil.", response.get_data(as_text=True), "nichts gespeichert")

    def test_suggest_requires_session_token(self):
        response = self.client.post("/instruments/suggest", base_url=BASE_URL, headers={"Origin": BASE_URL},
                                    data={"_csrf_token": "falsch", "isin": "US0378331005"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.remote.calls, [])

    def test_create_app_without_explicit_lookup_never_calls_out(self):
        data_dir = Path(self.lookup.root).parent
        workflow = ImportWorkflow(SQLiteStore(data_dir / "v10.sqlite"), data_dir)
        self.addCleanup(workflow.close)
        client = create_app(workflow, profile="test-web").test_client()
        with patch("portman_v10.infrastructure.openfigi.urlopen", side_effect=AssertionError("Netzabruf in Tests")):
            html = client.get("/instruments/new?isin=US0378331005", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("Vorschlag von OpenFIGI holen", html)

    def test_disabled_lookup_hides_button_and_does_not_call_out(self):
        self.lookup.enabled = False
        html = self.client.get("/instruments/new?isin=US0378331005", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("Vorschlag von OpenFIGI holen", html)
        self.assertNotIn('id="figi-suggestion"', html)
        self.assertEqual(self.remote.calls, [])


if __name__ == "__main__":
    unittest.main()
