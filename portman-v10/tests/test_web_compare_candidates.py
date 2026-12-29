from dataclasses import replace
from html import unescape
import re
import unittest

from portman_v10.application.contracts import PreviewIssue
from portman_v10.infrastructure.preview_codec import encode_preview
import test_web_preview as base


class WebCompareCandidatesTests(unittest.TestCase):
    """Dublettenmeldung des Parsers: Prüfzeile öffnet beide Events nebeneinander (nur Anzeige)."""

    setUp = base.ImportWebPreviewTests.setUp
    _submit = base.ImportWebPreviewTests._submit
    _csrf_token = base.ImportWebPreviewTests._csrf_token

    def _two_candidates(self, message_ids=None):
        job, url = self._submit()
        preview = self.workflow.get_import_preview(job.import_id)
        original = preview.items[0]
        document = original.document_id
        first = replace(original, candidate_id=f"{document}:event-aaaaaaaaaaaa", purpose="Sparplan Fonds A")
        ids = message_ids or ("event-aaaaaaaaaaaa", "event-bbbbbbbbbbbb")
        warning = PreviewIssue("POSSIBLE_DUPLICATE", "WARNING",
                               f"Events {ids[0]} and {ids[1]} have the same economic signature; Referenz/Text unbekannt oder gleich.")
        second = replace(original, candidate_id=f"{document}:event-bbbbbbbbbbbb", purpose="Sparplan Fonds B",
                         warnings=(*original.warnings, warning))
        self.store.replace_import_preview_items(job.import_id, preview.revision, encode_preview(replace(preview, items=(first, second))))
        return job, url, first, second

    def test_duplicate_check_links_to_side_by_side_comparison(self):
        job, url, first, second = self._two_candidates()
        html = unescape(self.client.get(url).get_data(as_text=True))
        card = html[html.index(f'id="candidate-{second.candidate_id}"'):]
        card = card[:card.index("</section>")]
        link = re.search(r'<a class="compare-link" href="([^"]+)" target="portman-compare"[^>]*>Prüfen: Events event-aaaaaaaaaaaa', card)
        self.assertIsNotNone(link, "Prüfzeile ist ein Link in eigenes Fenster")

        page = unescape(self.client.get(link.group(1)).get_data(as_text=True))
        table = page[page.index('id="compare-table"'):page.index("</table>")]
        self.assertIn("event-aaaaaaaaaaaa</a></th>", table)
        self.assertIn("event-bbbbbbbbbbbb</a></th>", table)
        purpose = table[table.index("Verwendungszweck"):]
        purpose = purpose[:purpose.index("</tr>")]
        self.assertIn("verschieden", purpose)
        self.assertIn("Sparplan Fonds A", purpose)
        self.assertIn("Sparplan Fonds B", purpose)
        movements = table[table.index(">Bewegungen<"):]
        movements = movements[:movements.index("</tr>")]
        self.assertNotIn("verschieden", movements, "gleiche Geldbewegung wird nicht als Unterschied markiert")
        self.assertIn("-126.5 EUR", movements)
        self.assertIn("noch nicht gebucht", page)

    def test_no_link_without_two_known_candidates_and_unknown_pair_is_404(self):
        job, url, _first, second = self._two_candidates(("event-aaaaaaaaaaaa", "event-cccccccccccc"))
        html = unescape(self.client.get(url).get_data(as_text=True))
        card = html[html.index(f'id="candidate-{second.candidate_id}"'):]
        self.assertNotIn('class="compare-link"', card[:card.index("</section>")])
        self.assertIn("Prüfen: Events event-aaaaaaaaaaaa and event-cccccccccccc", card)
        response = self.client.get(f"/imports/{job.import_id}/compare", query_string={"a": second.candidate_id, "b": "fremd"})
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
