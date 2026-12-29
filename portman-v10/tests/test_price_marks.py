"""V10-400 Kursmarken und V10-401 gleitende Durchschnitte; nur synthetische Daten."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import ApplicationError
from portman_v10.application.price_history import moving_average, price_history
from portman_v10.application.price_marks import MarkQuote, PriceMarks, mark_hints, reached
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.backup import SETTINGS_FILES
from portman_v10.infrastructure.price_marks import MARKS_NAME, load_marks, save_marks

DAY = date(2026, 12, 24)


def D(value):
    return RationalAmount.from_decimal(str(value))


class MarkTests(unittest.TestCase):
    marks = PriceMarks(Decimal("80"), Decimal("120.50"), "Notiz")

    def test_price_on_the_mark_counts_as_reached(self):
        self.assertEqual([reached(self.marks, D(value)) for value in ("79", "80", "80.01", "120.49", "120.5")],
                         ["unten", "unten", None, None, "oben"])

    def test_hints_name_the_side_and_missing_or_old_prices(self):
        marks = {key: self.marks for key in "abcd"}
        hints = mark_hints(marks, {"a": MarkQuote(D(130), DAY), "b": MarkQuote(D(100), DAY), "c": MarkQuote(D(130), DAY - timedelta(days=8))}, DAY)
        self.assertEqual([hint.urgent for hint in hints], [True, False, False])
        self.assertEqual([hint.note for hint in hints], ["oben", "ohne-kurs", "ohne-kurs"])

    def test_invalid_marks_are_named(self):
        for marks in (PriceMarks(Decimal(5), Decimal(5)), PriceMarks(Decimal(0)), PriceMarks(None, Decimal("NaN")), PriceMarks(note="nur Notiz"),
                      PriceMarks(Decimal(5), note="x" * 201)):
            self.assertIsNotNone(marks.problem(), marks)
        self.assertIsNone(self.marks.problem())
        self.assertIsNone(PriceMarks().problem())

    def test_storage_keeps_other_entries_and_never_overwrites_a_broken_file(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            save_marks(folder, "a", self.marks)
            save_marks(folder, "b", PriceMarks(Decimal(1)))
            save_marks(folder, "a", PriceMarks())
            self.assertEqual(load_marks(folder), {"b": PriceMarks(Decimal(1))})
            with self.assertRaises(ApplicationError):
                save_marks(folder, "a", PriceMarks(Decimal(5), Decimal(4)))
            (folder / MARKS_NAME).write_text("{kaputt", encoding="utf-8")
            with self.assertRaises(ApplicationError):
                save_marks(folder, "a", self.marks)
            self.assertEqual((folder / MARKS_NAME).read_text(encoding="utf-8"), "{kaputt")
        self.assertIn(MARKS_NAME, SETTINGS_FILES)


class HistoryTests(unittest.TestCase):
    def test_average_starts_with_the_full_window(self):
        self.assertEqual(moving_average([Decimal(value) for value in (1, 2, 3, 7)], 3), (None, None, Decimal(2), Decimal(4)))

    def test_high_and_distances(self):
        closes = [(date(2026, 1, 1) + timedelta(days=index), Decimal(100)) for index in range(49)]
        history = price_history([(date(2026, 3, 1), Decimal(150)), *closes])
        self.assertEqual((history.high, history.high_day, history.from_high), (Decimal(150), date(2026, 3, 1), D(0)))
        self.assertEqual(history.points[-1].averages, (Decimal(101), None))
        self.assertAlmostEqual(history.from_averages[0].numerator / history.from_averages[0].denominator, 150 / 101 - 1, places=9)
        self.assertEqual((price_history((), "Ausfall").points, price_history((), "Ausfall").error), ((), "Ausfall"))


if __name__ == "__main__":
    unittest.main()
