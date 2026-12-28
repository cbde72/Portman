"""Vergleichsliste: Ein nicht erreichbarer Datenserver kostet je Anzeige nur eine Zeitüberschreitung (V10-445)."""
import unittest

from portman_v10.infrastructure.comparison_data import UNREACHABLE, ComparisonData


class UnreachableServerTests(unittest.TestCase):
    def test_options_do_not_wait_twice(self):
        calls = []

        def opener(request, timeout):
            calls.append(request.full_url)
            raise OSError("offline")

        self.assertEqual(UNREACHABLE, ComparisonData("http://datenserver.test", opener).options({}).error)
        self.assertEqual(1, len(calls))


if __name__ == "__main__":
    unittest.main()
