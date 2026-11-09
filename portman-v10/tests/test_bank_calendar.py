import unittest
from datetime import date

from portman_v10.application.bank_calendar import target_closing_reason


class BankCalendarTests(unittest.TestCase):
    def test_target_weekends_and_closing_holidays(self):
        self.assertEqual(target_closing_reason(date(2026, 4, 3)), "Karfreitag")
        self.assertEqual(target_closing_reason(date(2026, 4, 6)), "Ostermontag")
        self.assertEqual(target_closing_reason(date(2026, 5, 1)), "Tag der Arbeit")
        self.assertEqual(target_closing_reason(date(2026, 7, 4)), "Wochenende")
        self.assertIsNone(target_closing_reason(date(2026, 4, 7)))


if __name__ == "__main__":
    unittest.main()
