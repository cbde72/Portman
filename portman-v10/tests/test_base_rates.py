"""V10-218: Basiszins der Vorabpauschale je Kalenderjahr (lokale Tabelle, Nutzerentscheidung E1)."""
from datetime import date
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import ApplicationError, BaseRateInput, ErrorCode
from portman_v10.application.fake_service import FakeService
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE = "http://127.0.0.1:8765"


class BaseRateContractTest(unittest.TestCase):
    def test_input_validation(self):
        for year, rate in ((2017, "0.01"), (2101, "0.01"), (2025, "1.5"), (2025, "0.0250")):
            with self.subTest(year=year, rate=rate), self.assertRaises(ValueError):
                BaseRateInput(year, ExactValue(rate), "BMF", None, None)
        with self.assertRaises(ValueError):
            BaseRateInput(2025, ExactValue("0.0253"), "  ", None, None)
        self.assertEqual(BaseRateInput(2022, ExactValue("-0.0005"), "BMF", None, None).rate, ExactValue("-0.0005"))


class BaseRateServiceTest(unittest.TestCase):
    def _services(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = SQLiteStore(Path(temp.name) / "v10.sqlite")
        store.migrate()
        return (store, FakeService())

    def test_create_update_with_revision_and_audit(self):
        for service in self._services():
            with self.subTest(service=type(service).__name__):
                self.assertEqual(service.list_base_rates(), ())
                created = service.save_base_rate(BaseRateInput(2025, ExactValue("0.0253"), "BMF-Schreiben", date(2025, 1, 10), None))
                self.assertEqual((created.tax_year, created.rate, created.revision), (2025, ExactValue("0.0253"), 1))
                with self.assertRaises(ApplicationError) as duplicate:
                    service.save_base_rate(BaseRateInput(2025, ExactValue("0.03"), "BMF", None, None))
                self.assertEqual(duplicate.exception.code, ErrorCode.STALE_REVISION, "zweites Anlegen desselben Jahres")
                updated = service.save_base_rate(BaseRateInput(2025, ExactValue("0.0255"), "BMF korrigiert", None, 1))
                self.assertEqual((updated.rate, updated.revision, updated.published_on), (ExactValue("0.0255"), 2, None))
                with self.assertRaises(ApplicationError) as stale:
                    service.save_base_rate(BaseRateInput(2025, ExactValue("0.03"), "BMF", None, 1))
                self.assertEqual(stale.exception.code, ErrorCode.STALE_REVISION)
                service.save_base_rate(BaseRateInput(2022, ExactValue("-0.0005"), "BMF", None, None))
                self.assertEqual([item.tax_year for item in service.list_base_rates()], [2022, 2025])
                audit = service.list_audit_changes(entity_type="base_rate", entity_id="2025")
                self.assertEqual(sorted(change.operation for change in audit.items), ["create", "update"])

    def test_survives_reopen(self):
        store, _fake = self._services()
        store.save_base_rate(BaseRateInput(2024, ExactValue("0.0229"), "BMF", None, None))
        reopened = SQLiteStore(store.path)
        self.assertEqual(reopened.list_base_rates()[0].rate, ExactValue("0.0229"))


class BaseRateWebTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        workflow = ImportWorkflow(self.store, root)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()
        self.headers = {"Origin": BASE, "Referer": f"{BASE}/tax"}

    def _token(self):
        page = self.client.get("/neu/steuern?ansicht=vorab", base_url=BASE).get_data(as_text=True)
        self.assertIn('id="base-rates"', page)
        return re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)

    def _post(self, **data):
        return self.client.post("/tax/base-rates", base_url=BASE, headers=self.headers, data=data)

    def test_percent_form_creates_and_updates(self):
        token = self._token()
        created = self._post(_csrf_token=token, tax_year="2025", rate_percent="2,53", source="BMF-Schreiben", published_on="2025-01-10")
        self.assertEqual(created.status_code, 303)
        self.assertEqual(self.store.list_base_rates()[0].rate, ExactValue("0.0253"))
        page = self.client.get(created.headers["Location"], base_url=BASE).get_data(as_text=True)
        self.assertIn("Basiszins 2025 gespeichert.", page)
        self.assertIn("2,53 %", page)
        updated = self._post(_csrf_token=token, tax_year="2025", rate_percent="2,55 %", source="BMF", expected_revision="1")
        self.assertEqual(updated.status_code, 303)
        self.assertEqual(self.store.list_base_rates()[0].rate, ExactValue("0.0255"))

    def test_invalid_duplicate_and_unprotected_requests_change_nothing(self):
        token = self._token()
        invalid = self._post(_csrf_token=token, tax_year="2025", rate_percent="abc", source="BMF")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn('value="abc"', invalid.get_data(as_text=True), "Eingabe bleibt stehen")
        self.assertEqual(self._post(_csrf_token=token, tax_year="2025", rate_percent="2,53", source="").status_code, 400)
        self._post(_csrf_token=token, tax_year="2025", rate_percent="2,53", source="BMF")
        duplicate = self._post(_csrf_token=token, tax_year="2025", rate_percent="9", source="BMF")
        self.assertEqual(duplicate.status_code, 409)
        self.assertGreaterEqual(self._post(tax_year="2026", rate_percent="3", source="BMF").status_code, 400)
        self.assertEqual([(item.tax_year, item.rate) for item in self.store.list_base_rates()], [(2025, ExactValue("0.0253"))])


if __name__ == "__main__":
    unittest.main()
