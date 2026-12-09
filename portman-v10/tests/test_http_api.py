import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from synthetic_pdf import make_text_pdf

from portman_v10.application.contracts import AccountIdentifier, AccountInput, ConflictDecision, DocumentUpload, ImportStart, InstrumentInput
from portman_v10.application.fake_service import FakeService
from portman_v10.infrastructure.http_api import API_VERSION, create_json_api
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore


class JsonApiTests(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.app = create_json_api(self.service)

    def call_api(self, method, payload, path=None):
        raw = json.dumps(payload).encode("utf-8")
        environ = {
            "REQUEST_METHOD": "POST", "PATH_INFO": path or f"/api/v{API_VERSION}/{method}",
            "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw),
        }
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        body = b"".join(self.app(environ, start_response))
        captured["body"] = json.loads(body)
        return captured

    def test_search_round_trip_keeps_exact_decimal_text_and_dates(self):
        result = self.call_api("search_transactions", {
            "api_version": API_VERSION,
            "arguments": {"query": {"account_ids": ["demo-old-depot"], "limit": 1}},
        })
        self.assertEqual(result["status"], "200 OK")
        item = result["body"]["result"]["items"][0]
        self.assertEqual(item["event_id"], "synthetic-inactive-001")
        self.assertEqual(item["booking_date"], "2024-08-01")
        self.assertEqual(item["amount"]["text"], "0.01")
        self.assertEqual(result["body"]["result"]["data_revision"], self.service.data_revision)

    def test_possible_duplicate_list_is_available_through_application_http_contract(self):
        result = self.call_api("list_possible_duplicate_transactions", {
            "api_version": API_VERSION,
            "arguments": {"limit": 10},
        })
        self.assertEqual(result["status"], "200 OK")
        self.assertEqual(result["body"]["result"]["items"], [])
        self.assertIsNone(result["body"]["result"]["next_cursor"])
        self.assertEqual(result["body"]["result"]["total_count"], 0)
        self.assertEqual(result["body"]["result"]["data_revision"], self.service.data_revision)

    def test_performance_delivery_and_income_tax_calls_round_trip_through_http(self):
        """Neue Anwendungsfunktionen (V10-192, V10-209, Steuer zu Erträgen) über den generischen JSON-Vertrag."""
        bridge = self.call_api("get_performance_bridge", {"api_version": API_VERSION, "arguments": {
            "date_from": "2025-12-31", "date_to": "2026-06-30", "account_ids": ["demo-depot"]}})
        self.assertEqual(bridge["status"], "200 OK", bridge["body"])
        result = bridge["body"]["result"]
        self.assertEqual((result["date_from"], result["currency"], result["account_ids"]), ("2025-12-31", "EUR", ["demo-depot"]))
        self.assertEqual([item["category"] for item in result["categories"]][0], "initial_value")
        invalid = self.call_api("get_performance_bridge", {"api_version": API_VERSION, "arguments": {
            "date_from": "2026-06-30", "date_to": "2025-12-31"}})
        self.assertEqual(invalid["body"]["error"]["code"], "VALIDATION_ERROR")

        delivery = self.call_api("record_security_delivery", {"api_version": API_VERSION, "arguments": {"value": {
            "delivery_id": "http-1", "kind": "inbound", "account_id": "demo-depot", "instrument_id": "demo-fund",
            "quantity": {"text": "2.5"}, "effective_date": "2026-02-01", "expected_data_revision": self.service.data_revision,
            "acquisition_cost": {"text": "100"}, "cost_currency": "EUR"}}})
        self.assertEqual(delivery["status"], "200 OK", delivery["body"])
        self.assertEqual(delivery["body"]["result"]["quantity"], {"text": "2.5"})
        listed = self.call_api("list_security_deliveries", {"api_version": API_VERSION, "arguments": {"account_id": "demo-depot"}})
        self.assertEqual([item["delivery_id"] for item in listed["body"]["result"]], ["http-1"])
        duplicate = self.call_api("record_security_delivery", {"api_version": API_VERSION, "arguments": {"value": {
            "delivery_id": "http-1", "kind": "inbound", "account_id": "demo-depot", "instrument_id": "demo-fund",
            "quantity": {"text": "1"}, "effective_date": "2026-02-01", "expected_data_revision": self.service.data_revision}}})
        self.assertEqual(duplicate["body"]["error"]["code"], "POSSIBLE_DUPLICATE")
        deleted = self.call_api("delete_security_delivery", {"api_version": API_VERSION, "arguments": {
            "delivery_id": "http-1", "expected_data_revision": self.service.data_revision}})
        self.assertEqual(deleted["body"]["result"], self.service.data_revision)

        status = self.call_api("get_income_tax_status", {"api_version": API_VERSION, "arguments": {"event_id": "synthetic-dividend-001"}})
        self.assertTrue(status["body"]["result"]["is_income"])
        confirmed = self.call_api("set_income_tax_confirmation", {"api_version": API_VERSION, "arguments": {
            "event_id": "synthetic-dividend-001", "confirmed": True, "expected_data_revision": self.service.data_revision}})
        self.assertTrue(confirmed["body"]["result"]["confirmed_no_tax"], confirmed["body"])

    def test_version_and_unknown_method_have_stable_error_envelopes(self):
        wrong_version = self.call_api("check_integrity", {"api_version": "2", "arguments": {}})
        self.assertEqual(wrong_version["status"], "400 Bad Request")
        self.assertEqual(wrong_version["body"]["error"]["code"], "VALIDATION_ERROR")
        unknown = self.call_api("not_a_contract", {"api_version": API_VERSION, "arguments": {}})
        self.assertEqual(unknown["status"], "404 Not Found")
        self.assertEqual(unknown["body"]["error"]["code"], "NOT_FOUND")

    def test_non_post_request_is_rejected(self):
        captured = {}

        def start_response(status, headers):
            captured["status"] = status

        body = b"".join(self.app({"REQUEST_METHOD": "GET", "PATH_INFO": "/api/v1/check_integrity"}, start_response))
        self.assertEqual(captured["status"], "405 Method Not Allowed")
        self.assertEqual(json.loads(body)["error"]["code"], "METHOD_NOT_ALLOWED")

    def test_request_id_is_injected_into_command_and_replayed_by_application(self):
        started = self.call_api("start_import", {
            "api_version": API_VERSION,
            "arguments": {"value": {"document_ids": ["demo-buy-note"]}},
        })
        self.assertEqual(started["status"], "200 OK")
        import_id = started["body"]["result"]["import_id"]
        command = {"import_id": import_id, "preview_revision": 1}
        payload = {"api_version": API_VERSION, "request_id": "http-commit-1", "arguments": {"command": command}}
        first = self.call_api("commit_import", payload)
        second = self.call_api("commit_import", payload)
        self.assertEqual(first["status"], "200 OK")
        self.assertFalse(first["body"]["result"]["replayed"])
        self.assertTrue(second["body"]["result"]["replayed"])

    def test_loopback_server_refuses_non_loopback_host(self):
        from portman_v10.infrastructure.http_api import make_loopback_server

        with self.assertRaisesRegex(ValueError, "Loopback"):
            make_loopback_server(self.service, "0.0.0.0", 0)

    def test_sqlite_store_uses_the_same_json_contract_for_exact_values(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteStore(Path(directory) / "profile.sqlite3")
            store.migrate()
            api = create_json_api(store)
            raw = json.dumps({"api_version": API_VERSION, "arguments": {
                "value": {"name": "Testkonto", "kind": "cash", "subtype": "checking", "currency": "EUR"},
                "expected_revision": None,
            }}).encode("utf-8")
            captured = {}

            def start_response(status, headers):
                captured["status"] = status

            response = b"".join(api({"REQUEST_METHOD": "POST", "PATH_INFO": "/api/v1/save_account",
                                      "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}, start_response))
            body = json.loads(response)
            self.assertEqual(captured["status"], "200 OK")
            self.assertEqual(body["result"]["name"], "Testkonto")
            account_id = body["result"]["account_id"]
            page_request = json.dumps({"api_version": API_VERSION, "arguments": {}}).encode("utf-8")
            page = json.loads(b"".join(api({"REQUEST_METHOD": "POST", "PATH_INFO": "/api/v1/list_accounts",
                                             "CONTENT_LENGTH": str(len(page_request)), "wsgi.input": io.BytesIO(page_request)}, start_response)))
            self.assertEqual(page["result"]["items"][0]["account_id"], account_id)

    def test_sqlite_import_workflow_replays_commit_through_http(self):
        report = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SQLiteStore(root / "profile.sqlite3")
            store.migrate()
            store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                            identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
            store.save_account(AccountInput("Depot", "position", "depot", "comdirect",
                                            identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
            store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
            workflow = ImportWorkflow(store, root)
            try:
                uploaded = workflow.upload_document(DocumentUpload("purchase.pdf", make_text_pdf(report)))
                job = workflow.wait(workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
                self.assertEqual(job.state, "needs_review")
                preview = workflow.get_import_preview(job.import_id)
                candidate = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), disposition="unclassified",
                                    movements=tuple(replace(value, account_assignment="exact_identifier") for value in preview.items[0].movements))
                store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(candidate,))))
                preview = workflow.get_import_preview(job.import_id)
                preview = workflow.resolve_import_item(job.import_id,
                                                       ConflictDecision(candidate.candidate_id, "accept", candidate_revision=candidate.revision),
                                                       preview.revision)
                api = create_json_api(workflow)

                def send(payload):
                    raw = json.dumps(payload).encode("utf-8")
                    response = {}

                    def start_response(status, headers):
                        response["status"] = status

                    data = b"".join(api({"REQUEST_METHOD": "POST", "PATH_INFO": "/api/v1/commit_import",
                                          "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}, start_response))
                    return response["status"], json.loads(data)

                payload = {"api_version": API_VERSION, "request_id": "sqlite-http-commit",
                           "arguments": {"command": {"import_id": job.import_id, "preview_revision": preview.revision}}}
                first_status, first = send(payload)
                second_status, second = send(payload)
                self.assertEqual(first_status, "200 OK", first)
                self.assertEqual(second_status, "200 OK")
                self.assertFalse(first["result"]["replayed"])
                self.assertTrue(second["result"]["replayed"])
            finally:
                workflow.close()


if __name__ == "__main__":
    unittest.main()
