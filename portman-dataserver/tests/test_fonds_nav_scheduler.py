"""Regressionen für den offiziellen Deka-Anteilpreisexport."""

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import fonds_nav_scheduler as nav

HEADER = "Datum;Währung;Ausgabepreis;Anteilpreis;Zwischengewinn;\n"


def prices(*rows):
    return (HEADER + "\n".join(rows)).encode("iso-8859-1")


class FondsNavTests(unittest.TestCase):
    def test_teilpreis_und_originalwaehrung(self):
        rows = nav.parse_csv(
            prices("05.02.1962;DEM;51,190;48,630;", "21.12.2026;EUR;111,230;105,670;"),
            nav.INCEPTION, date(2026, 12, 22)
        )
        self.assertAlmostEqual(rows[0]["close"], 48.63 / 1.95583, places=7)
        self.assertEqual(rows[0]["original_currency"], "DEM")
        self.assertEqual(rows[0]["original_close"], 48.63)
        self.assertEqual(rows[1]["close"], 105.67)
        self.assertIsNone(rows[1]["adjusted_close"])

    def test_ueberlappender_abruf_ergaenzt_ohne_dubletten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fonds_nav.json"
            existing = {"securities": [
                {"isin": "OTHER", "quotes": [{"date": "2026-12-18", "close": 9}]},
                {"isin": nav.ISIN, "quotes": [
                    {"date": "1962-02-05", "close": 24.86},
                    {"date": "2026-12-18", "close": 104.44},
                ]},
            ]}
            path.write_text(json.dumps(existing), encoding="utf-8")
            payload = prices("18.12.2026;EUR;109,930;104,440;", "21.12.2026;EUR;111,230;105,670;")
            with patch.object(nav, "fetch_csv", return_value=payload) as fetch:
                result = nav.update(path, today=date(2026, 12, 22))
                self.assertEqual(fetch.call_args.args, (date(2026, 12, 4), date(2026, 12, 22)))
                self.assertEqual(result["new"], 1)
                self.assertEqual(nav.update(path, today=date(2026, 12, 22))["new"], 0)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["securities"][0], existing["securities"][0])
            self.assertEqual([x["date"] for x in data["securities"][1]["quotes"]],
                             ["1962-02-05", "2026-12-18", "2026-12-21"])

    def test_unerwartete_waehrung_und_widerspruch_werden_abgelehnt(self):
        start, end = date(2026, 12, 18), date(2026, 12, 22)
        with self.assertRaises(ValueError):
            nav.parse_csv(prices("18.12.2026;USD;109,930;104,440;"), start, end)
        with self.assertRaises(ValueError):
            nav.parse_csv(prices("18.12.2026;EUR;109,930;104,440;",
                                 "18.12.2026;EUR;109,930;104,450;"), start, end)


if __name__ == "__main__":
    unittest.main()
