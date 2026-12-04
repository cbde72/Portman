from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.infrastructure import parser_adapter
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.bank_codes import (
    BankCodeDirectory, IMPORT_BANK_CONTEXTS, german_bank_code, iban_checksum_valid, import_bank_name, parse_bank_code_line,
)
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}


def iban(blz, account):
    bban = blz + account
    return f"DE{98 - int(bban + '131400') % 97:02d}{bban}"


def record(blz, feature, name, short, bic):
    """Synthetischer Satz im Bundesbank-Format (feste Spalten, 174 Zeichen)."""
    line = (blz + feature + name.ljust(58) + "12345" + "Musterstadt".ljust(35) + short.ljust(27) + "00000"
            + (bic or "").ljust(11) + "00" + "000001" + "U" + "0" + "00000000" + "000000")
    assert len(line) == 174
    return line


SYNTHETIC = "\n".join((
    record("20041133", "1", "comdirect - eine Marke der Commerzbank AG", "comdirect Quickborn", "COBADEHD001"),
    record("20041133", "2", "comdirect Filiale", "comdirect Filiale", None),
    record("12345678", "1", "Musterbank Beispiel eG", "Musterbank Beispiel", "MUSTDEXXXXX"),
)) + "\n"


class BankCodeTests(unittest.TestCase):
    """V10-41: Prüfziffer lokal, Bankleitzahlendatei aus dem Profil, kein Onlinedienst."""

    def test_checksum_and_bank_code(self):
        valid = iban("20041133", "0123456700")
        self.assertTrue(iban_checksum_valid(valid))
        self.assertTrue(iban_checksum_valid(" ".join(valid[i:i + 4] for i in range(0, 22, 4)).lower()))
        self.assertFalse(iban_checksum_valid("DE00000000000000000001"))
        self.assertEqual(german_bank_code(valid), "20041133")
        self.assertIsNone(german_bank_code("DE00000000000000000001"), "falsche Prüfziffer: keine BLZ")

    def test_file_format_prefers_payment_service_provider_record(self):
        entry, primary = parse_bank_code_line(SYNTHETIC.splitlines()[0])
        self.assertTrue(primary)
        self.assertEqual((entry.short_name, entry.bic), ("comdirect Quickborn", "COBADEHD001"))
        self.assertIsNone(parse_bank_code_line("Kopfzeile"))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bankleitzahlen.txt"
            path.write_bytes(SYNTHETIC.encode("iso-8859-1"))
            self.assertEqual(BankCodeDirectory(path).lookup("20041133").bic, "COBADEHD001")
            self.assertIsNone(BankCodeDirectory(Path(folder) / "fehlt.txt").lookup("20041133"))

    def test_import_contexts_match_parser_adapter(self):
        adapter_contexts = {"comdirect", *parser_adapter._PARSER_BANK_CONTEXT.values()}
        self.assertEqual(set(IMPORT_BANK_CONTEXTS), adapter_contexts, "Vorausgefüllte Bank muss dem Importkontext entsprechen")
        self.assertEqual(import_bank_name("comdirect Quickborn"), "comdirect")
        self.assertEqual(import_bank_name("ING-DiBa"), "ING")
        self.assertIsNone(import_bank_name("Musterbank Beispiel"))


class WebBankPrefillTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "bankleitzahlen.txt").write_bytes(SYNTHETIC.encode("iso-8859-1"))
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        workflow = ImportWorkflow(self.store, root)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _token(self):
        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        return re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)

    def _accounts(self):
        return {account.name: account for account in self.store.list_accounts().items}

    def test_lookup_requires_form_token_and_returns_import_context(self):
        self.assertEqual(self.client.post("/bank-codes/lookup", base_url=BASE_URL, headers=HEADERS,
                                          data={"iban": iban("20041133", "0123456700")}).status_code, 403)
        data = self.client.post("/bank-codes/lookup", base_url=BASE_URL, headers=HEADERS,
                                data={"_csrf_token": self._token(), "iban": iban("20041133", "0123456700")}).get_json()
        self.assertEqual((data["checksum"], data["bank_code"], data["bank"], data["bic"]), (True, "20041133", "comdirect", "COBADEHD001"))
        wrong = self.client.post("/bank-codes/lookup", base_url=BASE_URL, headers=HEADERS,
                                 data={"_csrf_token": self._token(), "iban": "DE00000000000000000001"}).get_json()
        self.assertEqual((wrong["checksum"], wrong["bank"]), (False, None))

    def test_save_fills_empty_bank_but_keeps_own_input(self):
        common = {"_csrf_token": self._token(), "account_type": "checking", "currency": "EUR"}
        filled = self.client.post("/accounts", base_url=BASE_URL, headers=HEADERS,
                                  data={**common, "name": "Giro", "iban": iban("20041133", "0123456700")})
        self.assertEqual(filled.status_code, 303, filled.get_data(as_text=True))
        giro = self._accounts()["Giro"]
        self.assertEqual(giro.institution, "comdirect")
        self.assertEqual(giro.identifiers, (AccountIdentifier("iban", "comdirect", iban("20041133", "0123456700")),),
                         "Kennungskontext wie beim Import")
        own = self.client.post("/accounts", base_url=BASE_URL, headers=HEADERS,
                               data={**common, "_csrf_token": self._token(), "name": "Eigen", "institution": "Meine Bank",
                                     "iban": iban("12345678", "0000000001")})
        self.assertEqual(own.status_code, 303)
        self.assertEqual(self._accounts()["Eigen"].institution, "Meine Bank")

    def test_existing_account_with_same_bank_code_wins_over_file(self):
        self.store.save_account(AccountInput("Alt", "cash", "checking", "Mein Bankname", "EUR",
                                             identifiers=(AccountIdentifier("iban", "mein bankname", iban("12345678", "0000000001")),)), None)
        data = self.client.post("/bank-codes/lookup", base_url=BASE_URL, headers=HEADERS,
                                data={"_csrf_token": self._token(), "iban": iban("12345678", "0000000002")}).get_json()
        self.assertEqual(data["bank"], "Mein Bankname")
        self.assertEqual(data["bic"], "MUSTDEXXXXX")


if __name__ == "__main__":
    unittest.main()
