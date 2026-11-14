"""Sperrgründe der Vorschau: fehlendes Instrument eines Depotstands hat einen eigenen Code."""
import unittest

from portman_v10.infrastructure.parser_adapter import _missing_codes


class MissingCodesTest(unittest.TestCase):
    def test_depot_snapshot_without_instrument_is_instrument_unresolved(self):
        self.assertEqual(_missing_codes(("Instrument nicht eindeutig zugeordnet: A1B2C3",)), ("INSTRUMENT_UNRESOLVED",))

    def test_unknown_message_stays_unknown(self):
        self.assertEqual(_missing_codes(("völlig neuer Prüfgrund",)), ("UNKNOWN",))


if __name__ == "__main__":
    unittest.main()
