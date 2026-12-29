"""Kontoreferenz einer Geldbewegung mit Beschriftung „IBAN“ (14. November 2026, ING-Belege)."""
import unittest

from portman_v10.infrastructure.parser_adapter import _iban_from_reference


class IbanReferenceTests(unittest.TestCase):
    def test_labelled_and_plain_iban_give_the_same_identifier(self):
        self.assertEqual(_iban_from_reference("IBAN DE00 0000 0000 0000 0000 01"), "DE00000000000000000001")
        self.assertEqual(_iban_from_reference("iban: DE00000000000000000001"), "DE00000000000000000001")
        self.assertEqual(_iban_from_reference("DE00 0000 0000 0000 0000 01"), "DE00000000000000000001")

    def test_account_numbers_and_missing_references_are_not_ibans(self):
        self.assertIsNone(_iban_from_reference("Baader Konto 1234567005"))
        self.assertIsNone(_iban_from_reference("1234567005"))
        self.assertIsNone(_iban_from_reference(""))
        self.assertIsNone(_iban_from_reference(None))


if __name__ == "__main__":
    unittest.main()
