"""V10-502: Monatstabelle beim Sparziel. Nur erfundene Werte."""
import re
import unittest
from datetime import date, timedelta
from decimal import Decimal as D
from html import unescape

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.wealth_table import MonthEntry, MonthValue, build_table, months_to_compute, parse_table
from portman_v10.infrastructure.backup import SETTINGS_FILES
from portman_v10.infrastructure.wealth_table import WEALTH_TABLE_NAME
import test_everyday

PASTED = '''\t\tHaus\tGesamt\t\tFestgeld\t\t\tWertpapier\t\t\tFestgeld + Wertpapier\t\t
\t\t\t\t\t500\t\t\t10\t\t\t510\t\t
2024\t12\t\t\t\t1000\t1000\t\t2000\t2000\t\t3000\t3000\t
2025\t"1
(2025)"\t50000\t3.500\t67,60%\t1.100,50\t100,5\t10%\t1900\t-100\t-5,00%\t3000,5\t0,5\t0,02%
2026\t2\t50000\t4000\t\t1200\t99,5\t9%\t2000\t100\t5%\t3200\t200\t6%
2025\t3\t50000\t4100\t\t1200\t0\t0%\t2100\t100\t5%\t9999\t100\t3%
'''


class WealthTableTests(unittest.TestCase):
    def test_pasted_rows_are_read_and_odd_rows_reported(self):
        found = parse_table(PASTED)
        self.assertEqual(list(found.entries), [(2024, 12), (2025, 1), (2025, 2), (2025, 3)])
        self.assertEqual(found.entries[2025, 1], MonthEntry(D(50000), D(3500), D("1100.50"), D(1900)))
        self.assertEqual(len(found.notes), 2)
        self.assertIn("02/2026 steht nach 01/2025", found.notes[0])
        for text in ("", "nur Text", "2025\tx\t1", "2025\t13\t1", "2025\t1\t\t\t\tabc\t\t\t1", "2025\t1\t\t\t\t5", "2025\t1\t1\n2025\t1\t2"):
            with self.subTest(text), self.assertRaises(ValueError):
                parse_table(text)

    def test_changes_mean_and_yearly_growth(self):
        entries = {(2025, 1): MonthEntry(total=D(3000), cash=D(1000), securities=D(1000)), (2025, 2): MonthEntry(cash=D(1100), securities=D(900)),
                   (2026, 1): MonthEntry(total=D(3600), cash=D(1200), securities=D(1200)), (2026, 2): MonthEntry(total=D(3960), cash=D(1500), securities=D(1200))}
        table = build_table(entries, {}, date(2026, 2, 20))
        rows = {row.month: row for row in table.rows}
        self.assertEqual((rows[2025, 2].cash_change.amount, rows[2025, 2].cash_change.ratio, rows[2025, 2].both_change.amount), (100, D("0.1"), 0))
        self.assertIsNone(rows[2025, 2].total, "eine Lücke in der Tabelle wird nicht fortgeschrieben")
        self.assertIsNone(rows[2026, 1].cash_change.amount, "ohne direkten Vormonat keine Monatsveränderung")
        self.assertEqual((rows[2026, 1].year_growth, rows[2026, 2].year_growth), (D("0.2"), D("0.1")))
        self.assertEqual((table.means[0].amount, table.gains[0]), (D(200), D(400)))

    def test_portman_continues_without_a_false_jump(self):
        entries = {(2026, 12): MonthEntry(D(50000), D(3300), D(1000), D(2000))}
        today = date(2027, 2, 10)
        self.assertEqual(months_to_compute(entries, today), ((2026, 12), (2027, 1), (2027, 2)))
        values = {(2026, 12): MonthValue(D(1500), D(2100)), (2027, 1): MonthValue(D(1600), D(2200)), (2027, 2): MonthValue(D(1600), None, False)}
        entries_without_values = build_table(entries, {(2027, 1): MonthValue(D(1600), D(2200))}, today).rows[-1]
        self.assertIsNone(entries_without_values.total, "ohne Portmans Vergleichsstand kein Gesamtvermögen")
        before, first, second = build_table(entries, values, today).rows
        self.assertEqual((before.cash, before.computed), (1000, False))
        self.assertEqual((first.cash, first.cash_change.amount, first.both_change.amount), (1600, 100, 200))
        self.assertEqual((first.house, first.total, first.carried, first.year_growth), (50000, 3500, True, None))   # 3.300 € und 200 € Veränderung laut Portman
        self.assertEqual((second.cash_change.amount, second.both, second.total, second.complete), (0, None, None, False))
        entries[2027, 1] = MonthEntry(house=D(51000), other=D(0))
        first = build_table(entries, values, today).rows[1]
        self.assertEqual((first.house, first.total, first.carried), (51000, 3800, False))

    def test_computed_months_are_limited(self):
        self.assertEqual(len(months_to_compute({(2000, 1): MonthEntry(house=D(1))}, date(2026, 5, 1))), 36)
        self.assertEqual(months_to_compute({}, date(2026, 2, 1))[0], (2025, 1))


class WealthTablePageTests(test_everyday.EverydayPageTests):
    def setUp(self):
        super().setUp()
        self.page = "/neu/analyse?tab=ueberblick&ansicht=ziel"

    def html(self):
        response = self.client.get(self.page, base_url=test_everyday.BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True)).replace("\u00a0", " ")

    def send(self, **fields):
        token = re.search(r'name="_csrf_token" value="([^"]+)"', self.html()).group(1)
        response = self.client.post("/neu/sparziel/monatswerte", base_url=test_everyday.BASE_URL, headers={"Origin": test_everyday.BASE_URL},
                                    data={"_csrf_token": token, **fields})
        self.assertEqual(response.status_code, 303)
        return self.html()

    def test_paste_edit_and_remove(self):
        html = self.html()
        self.assertIn("Vermögen je Monat", html)
        self.assertIn("1.000 €", html, "Cashbestand aus Portman")
        html = self.send(aktion="einfuegen", tabelle=PASTED)
        self.assertIn("4 Monate übernommen.", html)
        self.assertIn("1.101 €", html)
        html = self.send(aktion="monat", month="2025-03", house="60.000", total="5000", cash="1300", securities="2100")
        self.assertIn("März 2025: gespeichert.", html)
        self.assertIn("60.000 €", html)
        self.assertIn("beide angeben", self.send(aktion="monat", month="2025-03", cash="5"))
        self.assertIn("Zukunft", self.send(aktion="monat", month=f"{date.today() + timedelta(days=40):%Y-%m}", house="5"))
        self.assertIn("Eintrag entfernt", self.send(aktion="monat", month="2025-03"))
        self.assertNotIn("60.000 €", self.html())
        self.assertIn("bestätigen", self.send(aktion="leeren"))
        self.assertIn("gelöscht", self.send(aktion="leeren", bestaetigt="ja"))
        self.assertIn(WEALTH_TABLE_NAME, SETTINGS_FILES)

    def test_damaged_file_is_reported_and_not_overwritten(self):
        path = self.workflow.store.path.parent / WEALTH_TABLE_NAME
        path.write_text("{kaputt", encoding="utf-8")
        self.assertIn("nicht lesbar", self.html())
        with self.assertRaises(ApplicationError):
            self.workflow.save_wealth_entries({(2025, 1): MonthEntry(house=D(1))})
        self.assertEqual(path.read_text(encoding="utf-8"), "{kaputt")


if __name__ == "__main__":
    unittest.main()
