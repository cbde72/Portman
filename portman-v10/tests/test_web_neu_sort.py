"""Sortierbare Listen der neuen Oberfläche (V10-409): Sortierwerte aus deutscher Schreibweise, feste Tabellen."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

WEB = Path(__file__).resolve().parents[1] / "src" / "portman_v10" / "web"
SCRIPT = (WEB / "static" / "js" / "neu.js").read_text(encoding="utf-8")
# Reihenfolge gehört zum Inhalt (Rechenweg, Raster, Kurve) oder die Liste ist nur seitenweise geladen.
FIXED = {"_ist_soll.html": 2, "_korrelation.html": 1, "_korrelation_klassen.html": 1, "_optimization_budget_details.html": 1, "_optimization_constraints.html": 1, "_optimization_details.html": 1,
         "_server_abgleich_lauf.html": 1, "_steuer_belege.html": 1, "_steuer_vorab.html": 1, "analyse.html": 2, "dashboard.html": 2, "dividenden.html": 1,
         "import.html": 1, "imports_reprocessing.html": 1, "kurscache.html": 1, "optimierung.html": 1, "_ueberblick.html": 1, "_rebalancing.html": 4, "_vermoegen_monate.html": 1}


class NeuSortTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node fehlt")
    def test_visible_german_text_becomes_exact_sort_value(self):
        cases = {"1.234,56 €": "1234.56", "≈ −1.234,50 €": "-1234.50", "+0,89 %": "+0.89", "↓ 5,20 %": "-5.20", "↑ 3 %": "3", "12 Käufe": "12",
                 "ø 7,5 €": "7.5", "0,1 %": "0.1", "24.12.2026": "20261224.0000", "24.12.26": "20261224.0000", "2026-12-25 04:07": "20261225.0407",
                 "24. Dezember 2026": "20261224", "März": "00300", "Dezember": "01200", "–": "", "unbekannt": "", "Beispiel AG": "Beispiel AG",
                 "3M Beispiel": "3M Beispiel", "2026": "2026"}
        parts = re.search(r"  const MONTHS = .*?\n(?=  const sortValue)", SCRIPT, re.S).group(0)
        code = parts + f"process.stdout.write(JSON.stringify({json.dumps(list(cases))}.map(parseText)));"
        done = subprocess.run(["node", "-e", code], capture_output=True, encoding="utf-8", timeout=30, check=True)
        self.assertEqual(dict(zip(cases, json.loads(done.stdout))), cases)

    def test_only_fixed_tables_are_excluded(self):
        found = {path.name: count for path in (WEB / "templates" / "neu").glob("*.html")
                 if (count := path.read_text(encoding="utf-8").count("data-no-sort"))}
        self.assertEqual(found, FIXED)

    def test_choice_is_kept_per_page_and_table(self):
        self.assertIn("`v10-neu-sort:${location.pathname}#${table.id || table.getAttribute('aria-label') || labels.join('|')}`", SCRIPT)
        self.assertNotIn("parseFloat", SCRIPT[SCRIPT.index("const parseText"):SCRIPT.index("// Positionen: Auswahl")])


if __name__ == "__main__":
    unittest.main()
