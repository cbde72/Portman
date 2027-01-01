from pathlib import Path
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import ApplicationError, ErrorCode, InstrumentIdentifier, InstrumentInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.openfigi import FigiLookup, MAX_RESPONSE_BYTES, OPENFIGI_URL, RATE_LIMITED, fetch_remote
from portman_v10.infrastructure.sqlite_store import SQLiteStore


APPLE = [{"data": [{
    "figi": "BBG000B9XRY4", "name": "APPLE INC", "ticker": "AAPL", "exchCode": "US",
    "securityType": "Common Stock", "securityType2": "Common Stock", "marketSector": "Equity",
}]}]


class OpenFigiInfrastructureTests(unittest.TestCase):
    def setUp(self):
        # Der Tray-Start (test_background) setzt die Adresse des Kursservers für den ganzen Prozess.
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("PORTMAN_V10_DATASERVER_URL", None)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.calls = []

        def fetch(jobs):
            self.calls.extend(jobs)
            return 200, [APPLE[0] if value == "US0378331005" else {"warning": "not found"}
                         for _kind, value in jobs]

        self.lookup = FigiLookup(self.root / "openfigi", fetcher=fetch)

    def test_http_request_sends_only_the_identifier_to_fixed_https_endpoint(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, _limit):
                return b"[]"

        with patch("portman_v10.infrastructure.openfigi.urlopen", return_value=Response()) as mocked:
            status, payload = fetch_remote([("ID_ISIN", "US0378331005")], api_key="test-secret")
        self.assertEqual((status, payload), (200, []))
        request = mocked.call_args.args[0]
        self.assertEqual((request.full_url, request.method), (OPENFIGI_URL, "POST"))
        self.assertEqual(json.loads(request.data), [{"idType": "ID_ISIN", "idValue": "US0378331005"}])
        self.assertNotIn("test-secret", request.full_url + request.data.decode("ascii"))
        self.assertIsNone(request.get_header("X-openfigi-apikey"))
        self.assertEqual(mocked.call_args.kwargs["timeout"], 10)

    def test_http_response_is_bounded(self):
        class OversizedResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self, limit):
                return b"x" * limit

        with patch("portman_v10.infrastructure.openfigi.urlopen", return_value=OversizedResponse()):
            self.assertEqual(fetch_remote([("ID_ISIN", "US0378331005")]), (0, None))
        self.assertGreater(MAX_RESPONSE_BYTES, 0)

    def test_lookup_caches_positive_and_negative_results_without_real_network(self):
        found = self.lookup.lookup("US0378331005", None)
        self.assertEqual((found.suggestion.name, found.suggestion.figi), ("APPLE INC", "BBG000B9XRY4"))
        self.assertIn("kennt WKN 000000 nicht", self.lookup.lookup(None, "000000").message)
        self.lookup.lookup("US0378331005", None)
        self.lookup.lookup(None, "000000")
        self.assertEqual(self.calls, [("ID_ISIN", "US0378331005"), ("ID_WERTPAPIER", "000000")])

    def test_lookup_enforces_remote_request_quota_and_reopens_after_window(self):
        now = [100.0]
        calls = []

        def fetch(jobs):
            calls.append(tuple(jobs))
            return 200, [{"warning": "not found"} for _ in jobs]

        lookup = FigiLookup(self.root / "quota", fetcher=fetch, request_clock=lambda: now[0])
        results = lookup.lookup_many((None, f"W{index:05d}") for index in range(260))

        self.assertEqual(len(calls), 25)
        self.assertTrue(all(result.message == RATE_LIMITED for result in results[250:]))
        now[0] += 60
        retried = lookup.lookup(None, "W00259")
        self.assertEqual(len(calls), 26)
        self.assertIn("kennt WKN W00259 nicht", retried.message)

    def test_disabled_lookup_never_calls_fetcher(self):
        disabled = FigiLookup(self.root / "disabled", fetcher=lambda jobs: self.fail("Netzwerk ist abgeschaltet"), enabled=False)
        result = disabled.lookup("US0378331005", None)
        self.assertIsNone(result.suggestion)
        self.assertIn("abgeschaltet", result.message)


class OpenFigiApplicationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = SQLiteStore(self.root / "v10.sqlite")
        self.store.migrate()
        self.lookup = FigiLookup(self.root / "openfigi", fetcher=lambda jobs: (200, [APPLE[0] for _ in jobs]))
        self.workflow = ImportWorkflow(self.store, self.root, figi_lookup=self.lookup)
        self.addCleanup(self.workflow.close)
        self.instrument = self.store.save_instrument(InstrumentInput(
            "Name aus Beleg", "stock", isin="US0378331005",
            identifiers=(InstrumentIdentifier("gleif", "LEI", "isin:US0378331005", "5493001KJTIIGC8Y1R12"),),
        ), None)

    def test_suggestion_is_returned_by_application_service_and_only_confirmed_fields_are_applied(self):
        result = self.workflow.suggest_instrument(instrument_id=self.instrument.instrument_id)
        self.assertEqual((result.instrument_id, result.instrument_revision), (self.instrument.instrument_id, 1))
        self.assertEqual(result.suggestion.name, "APPLE INC")
        self.assertEqual(len(self.workflow.list_instrument_suggestions()), 1)

        updated = self.workflow.apply_instrument_suggestion(
            self.instrument.instrument_id, 1, result.suggestion, ("figi", "ticker"),
        )
        self.assertEqual((updated.name, updated.asset_type, updated.isin), ("Name aus Beleg", "stock", "US0378331005"))
        self.assertIn(InstrumentIdentifier("gleif", "LEI", "isin:US0378331005", "5493001KJTIIGC8Y1R12"), updated.identifiers)
        self.assertEqual({(item.provider, item.identifier_type, item.context, item.value) for item in updated.identifiers
                          if item.provider == "openfigi"}, {
            ("openfigi", "FIGI", "US", "BBG000B9XRY4"), ("openfigi", "ticker", "US", "AAPL"),
        })

        with self.assertRaises(ApplicationError) as stale:
            self.workflow.apply_instrument_suggestion(self.instrument.instrument_id, 1, result.suggestion, ("name",))
        self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)

    def test_default_service_lookup_is_offline_and_invalid_acceptance_is_rejected(self):
        offline_root = self.root / "offline"
        offline_root.mkdir()
        offline_store = SQLiteStore(offline_root / "v10.sqlite")
        offline_store.migrate()
        offline = ImportWorkflow(offline_store, offline_root)
        self.addCleanup(offline.close)
        result = offline.suggest_instrument(isin="US0378331005")
        self.assertIn("abgeschaltet", result.message)

        with self.assertRaises(ApplicationError) as rejected:
            self.workflow.apply_instrument_suggestion(
                self.instrument.instrument_id, self.instrument.revision, self.workflow.suggest_instrument(
                    instrument_id=self.instrument.instrument_id).suggestion, ("unreviewed",),
            )
        self.assertEqual(rejected.exception.code, ErrorCode.VALIDATION_ERROR)


if __name__ == "__main__":
    unittest.main()
