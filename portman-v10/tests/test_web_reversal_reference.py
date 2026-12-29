from html import unescape
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from synthetic_pdf import make_text_pdf
import test_web_preview as base

STORNO_TEXT = """comdirect
Storno - Abrechnung Dividendengutschrift
Zu Ihren Lasten EUR 3,68
Stk. 1,000 Fonds, WKN / ISIN: ABC123 / DE0008474511
IBAN DE00000000000000000001
Valuta 03.07.2026
Referenz: DIVREF0002
Referenz der ursprünglichen Abrechnung: DIVREF0001
Ex-Tag der ursprünglichen Gutschrift: 25.06.2026
Stückzahl der ursprünglichen Gutschrift: STK 1,000"""


class WebReversalReferenceTests(unittest.TestCase):
    """Storno: belegter Ursprungsbezug wird angezeigt, bleibt aber ohne Verknüpfung und Buchungsfreigabe."""

    setUp = base.ImportWebPreviewTests.setUp
    _submit = base.ImportWebPreviewTests._submit
    _csrf_token = base.ImportWebPreviewTests._csrf_token

    def test_reversal_shows_original_reference_and_stays_blocked(self):
        job, url = self._submit(make_text_pdf(STORNO_TEXT), "storno.pdf")
        item = self.workflow.get_import_preview(job.import_id).items[0]
        references = dict(item.references)
        self.assertEqual(references["reversal_original_reference"], "DIVREF0001")
        self.assertEqual(references["reversal_original_ex_date"], "2026-06-25")
        self.assertEqual(references["reversal_quantity"], "1")
        self.assertNotEqual(item.review_status, "complete_candidate")
        self.assertIn("Storno-/Korrekturbezug fachlich nicht unterstützt", item.missing_fields)

        html = unescape(self.client.get(url).get_data(as_text=True))
        start = html.index(f'id="reversal-{item.candidate_id}"')
        block = html[start:html.index("</div>", start)]
        self.assertIn("Referenz der ursprünglichen Abrechnung: DIVREF0001", block)
        self.assertIn("Ursprünglicher Ex-Tag: 2026-06-25", block)
        self.assertIn("Ursprüngliche Stückzahl: 1", block)
        link = re.search(r'href="([^"]+)">Ursprungsvorgang in den Buchungen suchen', block).group(1)
        self.assertEqual(urlsplit(link).path, "/transactions")
        self.assertEqual(parse_qs(urlsplit(link).query)["q"], ["DIVREF0001"])

    def test_ordinary_candidate_has_no_reversal_block(self):
        _job, url = self._submit()
        self.assertNotIn('class="reversal-reference"', self.client.get(url).get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
