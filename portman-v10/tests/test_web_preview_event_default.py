from dataclasses import replace
import re
import unittest

from portman_v10.infrastructure.preview_codec import encode_preview

import test_web_preview as base


class PreviewEventNumberAndDefaultTests(unittest.TestCase):
    """Importvorschau: Parser-Eventnummer sichtbar; vollständige Kandidaten haben „annehmen“ vorgewählt."""

    setUp = base.ImportWebPreviewTests.setUp
    _submit = base.ImportWebPreviewTests._submit
    _csrf_token = base.ImportWebPreviewTests._csrf_token

    def _complete_candidate(self):
        """Wie test_web_preview: gespeicherte Vorschau auf einen vollständigen Kandidaten setzen."""
        job, url = self._submit()
        preview = self.workflow.get_import_preview(job.import_id)
        item = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), warnings=(), conflicts=())
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        return job, url, self.workflow.get_import_preview(job.import_id).items[0]

    def _card(self, html, candidate_id):
        start = html.index(f'id="candidate-{candidate_id}"')
        return html[start:html.index("</section>", start)]

    def test_complete_candidate_shows_event_number_and_preselects_accept(self):
        _job, url, item = self._complete_candidate()
        event_number = item.candidate_id.partition(":")[2]
        self.assertTrue(event_number.startswith("event-"))

        card = self._card(self.client.get(url).get_data(as_text=True), item.candidate_id)
        self.assertIn(f"Event: <code>{event_number}</code>", card)
        # V10-117: Eine Kaufabrechnung ohne Reportzeile wird automatisch offen abgelegt; „annehmen“ bleibt möglich,
        # ist aber nicht mehr vorgewählt.
        self.assertIn('data-auto-action="park"', card)
        accept = re.search(r'<button name="decision" value="accept"[^>]*>', card).group(0)
        self.assertNotIn('class="default-choice"', accept)
        self.assertNotIn("Vorgewählt: annehmen", card)

    def test_card_shows_pdf_source_with_link(self):
        job, url = self._submit(filename="kauf-juli.pdf")
        item = self.workflow.get_import_preview(job.import_id).items[0]
        card = self._card(self.client.get(url).get_data(as_text=True), item.candidate_id)
        self.assertIn(f'Quelle: <a href="/documents/{item.document_id}">kauf-juli.pdf</a>', card)

    def test_after_decision_no_preselection(self):
        job, url, item = self._complete_candidate()
        response = self.client.post(f"/imports/{job.import_id}/review", base_url=self.base_url,
                                    headers={"Origin": self.base_url, "Referer": self.base_url + url},
                                    data={"_csrf_token": self._csrf_token(), "candidate_id": item.candidate_id,
                                          "candidate_revision": item.revision, "decision": "ignore"})
        self.assertIn(response.status_code, (200, 303), response.get_data(as_text=True))
        html = self.client.get(url).get_data(as_text=True)
        # Entschiedene Kandidaten verlassen die offene Liste; es bleibt keine Vorauswahl stehen.
        self.assertNotIn(f'id="candidate-{item.candidate_id}"', html)
        self.assertIn('id="decided-summary"', html)
        self.assertNotIn('class="default-choice"', html)


if __name__ == "__main__":
    unittest.main()
