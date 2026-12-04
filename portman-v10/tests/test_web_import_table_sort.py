import re
import unittest

import test_web_import_table as base

COLUMNS = ("Nr.", "Datum", "Vorgang", "Konto/Depot", "Wertpapier", "Betrag/Menge", "Einheit", "Status", "Entscheidung", "Quelle", "Prüfpunkte")


class WebImportTableSortTests(unittest.TestCase):
    """Tabellen-Vorschau: jeder Spaltenkopf ist ein Sortierknopf; Sortierwerte exakt, Skript mit CSP-Nonce."""

    setUp = base.WebImportTableTests.setUp
    _upload = base.WebImportTableTests._upload

    def test_headers_are_sort_buttons_with_types_and_exact_sort_values(self):
        _location, job_id = self._upload(table_preview="1")
        response = self.client.get(f"/jobs/{job_id}/table", base_url=base.BASE_URL)
        html = response.get_data(as_text=True)
        head = html[html.index("<thead>"):html.index("</thead>")]
        headers = re.findall(r'<th[^>]*data-sort-type="(\w+)" aria-sort="none"><button type="button" class="sort-header">([^<]+)</button></th>', head)
        self.assertEqual(tuple(label for _type, label in headers), COLUMNS)
        types = dict((label, kind) for kind, label in headers)
        self.assertEqual((types["Nr."], types["Betrag/Menge"], types["Prüfpunkte"], types["Datum"]), ("number", "decimal", "number", "text"))
        body = html[html.index("<tbody>"):html.index("</tbody>")]
        self.assertIn('data-sort-value="10">10</td>', body, "Betrag als exakter Dezimaltext")
        nonce = re.search(r"script-src[^;]*'nonce-([^']+)'", response.headers.get("Content-Security-Policy", ""))
        script = re.search(r'<script nonce="([^"]+)">\s*\(function \(\) \{\s*var table = document.getElementById\("import-table"\)', html)
        self.assertIsNotNone(script, "Sortierskript vorhanden")
        if nonce:
            self.assertEqual(script.group(1), nonce.group(1))
        self.assertNotIn("parseFloat", html)
        self.assertIn('<td class="source">report.pdf</td>', body, "PDF-Quelle je Zeile")


if __name__ == "__main__":
    unittest.main()
