from dataclasses import replace
from datetime import date
from html import unescape
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import DividendReversalTarget
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
import test_web_preview as base

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}


class WebReversalAssignTests(unittest.TestCase):
    """V10-75: Storno zuordnen – Paare nur aus dem Kern, Auswahl nebeneinander, Sperre ohne Paar, Formularschutz."""

    setUp = base.ImportWebPreviewTests.setUp
    _submit = base.ImportWebPreviewTests._submit
    _csrf_token = base.ImportWebPreviewTests._csrf_token

    def _reversal(self):
        job, url = self._submit()
        preview = self.workflow.get_import_preview(job.import_id)
        item = replace(preview.items[0], kind="REVERSAL")
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        return job, url, self.workflow.get_import_preview(job.import_id).items[0]

    def _target(self):
        return DividendReversalTarget("event-original", date(2026, 5, 2), ExactValue("12.34"), "EUR", self.cash.account_id,
                                      self.instrument.instrument_id, "event-debit", date(2026, 6, 1), ExactValue("-12.34"), "EUR",
                                      self.cash.account_id, "gleiche Referenz und Stückzahl")

    def test_pair_is_shown_side_by_side_and_decision_passes_both_ids(self):
        job, url, item = self._reversal()
        with patch.object(ImportWorkflow, "list_dividend_reversal_targets", return_value=(self._target(),)):
            html = unescape(self.client.get(url).get_data(as_text=True))
            block = html[html.index(f'id="reversal-assign-{item.candidate_id}"'):]
            block = block[:block.index("</div>")]
            self.assertIn("2026-05-02", block)
            self.assertIn("12.34 EUR", block)
            self.assertIn("-12.34 EUR", block)
            self.assertIn("comdirect Giro", block)
            self.assertIn("Indexfonds", block)
            self.assertIn('value="event-original|event-debit" required checked', block)
            with patch.object(ImportWorkflow, "resolve_import_item", return_value=None) as resolve:
                response = self.client.post(f"/imports/{job.import_id}/review", base_url=BASE_URL, headers=HEADERS, data={
                    "_csrf_token": self._csrf_token(), "candidate_id": item.candidate_id, "candidate_revision": item.revision,
                    "decision": "link", "reversal_pair": "event-original|event-debit"})
                self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
                decision = resolve.call_args.args[1]
                self.assertEqual((decision.decision, decision.target_id, decision.related_event_id), ("link", "event-original", "event-debit"))
                foreign = self.client.post(f"/imports/{job.import_id}/review", base_url=BASE_URL, headers=HEADERS, data={
                    "_csrf_token": self._csrf_token(), "candidate_id": item.candidate_id, "candidate_revision": item.revision,
                    "decision": "link", "reversal_pair": "event-original|event-fremd"})
                self.assertEqual(foreign.status_code, 400)
                self.assertEqual(resolve.call_count, 1)
                missing_token = self.client.post(f"/imports/{job.import_id}/review", base_url=BASE_URL, headers=HEADERS, data={
                    "candidate_id": item.candidate_id, "decision": "link", "reversal_pair": "event-original|event-debit"})
                self.assertEqual(missing_token.status_code, 403)
                self.assertEqual(resolve.call_count, 1)

    def test_without_pair_assignment_is_locked(self):
        _job, url, item = self._reversal()
        with patch.object(ImportWorkflow, "list_dividend_reversal_targets", return_value=()):
            html = unescape(self.client.get(url).get_data(as_text=True))
        block = html[html.index(f'id="reversal-assign-{item.candidate_id}"'):]
        block = block[:block.index("</div>")]
        self.assertIn("Zuordnung gesperrt", block)
        self.assertNotIn("Storno zuordnen</button>", block)


    def test_original_pending_in_same_import_is_named_with_next_steps(self):
        _job, url, item = self._reversal()
        with patch.object(ImportWorkflow, "list_dividend_reversal_targets", return_value=()),                 patch.object(ImportWorkflow, "pending_reversal_original", return_value="Gutschrift-synthetisch.pdf"):
            html = unescape(self.client.get(url).get_data(as_text=True))
        block = html[html.index(f'id="reversal-assign-{item.candidate_id}"'):]
        block = block[:block.index("</div>")]
        self.assertIn("liegt in diesem Import (Gutschrift-synthetisch.pdf)", block)
        self.assertIn("Storno-Beleg danach erneut einreichen", block)
        self.assertNotIn("Storno zuordnen</button>", block)

if __name__ == "__main__":
    unittest.main()
