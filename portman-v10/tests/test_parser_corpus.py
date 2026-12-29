import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from synthetic_pdf import make_text_pdf
from test_web_report_section_assign import REPORT

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "parser_corpus.py"
spec = importlib.util.spec_from_file_location("parser_corpus", SCRIPT)
corpus = importlib.util.module_from_spec(spec)
spec.loader.exec_module(corpus)


class ParserCorpusTests(unittest.TestCase):
    """V10-108: Prüfstand zählt nur Kennzahlen, läuft bei Fehlern weiter und erkennt Verschlechterungen."""

    def test_run_counts_documents_once_and_keeps_going(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            report_pdf = make_text_pdf(REPORT)
            (root / "Finanzreport_Nr.05_vom_02.06.2008_X.pdf").write_bytes(report_pdf)
            (root / "kopie").mkdir()
            (root / "kopie" / "gleicher_inhalt.pdf").write_bytes(report_pdf)
            (root / "kaputt_01.01.2010.pdf").write_bytes(b"kein pdf")
            report = corpus.run(root)
        self.assertEqual(len(report["documents"]), 2, "gleicher Inhalt wird nur einmal gezählt")
        entries = {entry["name"]: entry for entry in report["documents"].values()}
        good = entries["Finanzreport_Nr.05_vom_02.06.2008_X.pdf"]
        self.assertEqual((good["status"], good["year"], good["events"]), ("ok", "2008", 3))
        self.assertEqual((good["sections_balanced"], good["sections_unbalanced"]), (3, 0))
        self.assertEqual(entries["kaputt_01.01.2010.pdf"]["status"], "extraction_error")
        self.assertEqual(report["years"]["2008"]["ok"], 1)
        text = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("SUPERMARKT", text, "keine Buchungstexte im Ergebnis")
        for amount in ("-10.00", "-10,00", "1050", "1.050", "50.00"):
            self.assertNotIn(amount, text, "keine Beträge im Ergebnis")
        self.assertIn("2008", corpus.format_summary(report))

    def test_baseline_years_survive_hash_named_local_copies(self):
        baseline = {"documents": {"a": {"year": "2014"}, "b": {"year": "2026"}}}
        report = {"documents": {"a": {"name": "a.pdf", "year": "unbekannt", "status": "ok"},
                                  "b": {"name": "hash.pdf", "year": "unbekannt", "status": "ok"}}}
        corpus.restore_baseline_years(baseline, report)
        self.assertEqual(report["years"]["2014"]["belege"], 1)
        self.assertEqual(report["years"]["2026"]["belege"], 1)

    def test_compare_flags_regressions_and_improvements(self):
        base = {"documents": {
            "a": {"name": "a.pdf", "status": "ok", "events": 10, "sections_balanced": 3, "sections_unbalanced": 0, "errors": 0},
            "b": {"name": "b.pdf", "status": "abort", "error": "ValueError"},
            "c": {"name": "c.pdf", "status": "ok", "events": 5, "sections_balanced": 1, "sections_unbalanced": 0, "errors": 0},
        }}
        current = {"documents": {
            "a": {"name": "a.pdf", "status": "ok", "events": 9, "sections_balanced": 3, "sections_unbalanced": 1, "errors": 0},
            "b": {"name": "b.pdf", "status": "ok", "events": 4, "sections_balanced": 2, "sections_unbalanced": 0, "errors": 0},
            "c": {"name": "c.pdf", "status": "abort", "error": "ValueError: x"},
        }}
        regressions, improvements = corpus.compare(base, current)
        self.assertIn("a.pdf: events 10 → 9", regressions)
        self.assertIn("a.pdf: sections_unbalanced 0 → 1", regressions)
        self.assertTrue(any(line.startswith("c.pdf: ok → abort") for line in regressions))
        self.assertEqual(improvements, ["b.pdf: abort → ok"])
        self.assertEqual(corpus.compare(current, current), ([], []))


if __name__ == "__main__":
    unittest.main()
