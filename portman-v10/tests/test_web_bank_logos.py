"""V10-361: Banklogos aus dem lokalen Zwischenspeicher."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web import logos
from portman_v10.web.logos import BANK_ICONS, BankLogoCache, FetchResult, bank_logo_key
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


class BankLogoTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        store = SQLiteStore(self.data_dir / "v10.sqlite")
        store.migrate()
        for name, bank in (("Konto A", "ING"), ("Konto B", "Hausbank Muster")):
            store.save_account(AccountInput(name, "cash", "checking", bank, "EUR"), None)
        self.workflow = ImportWorkflow(store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.calls = []

    def _client(self, enabled=True):
        def fetch(key):
            self.calls.append(key)
            return FetchResult(200, "image/png", PNG)
        cache = BankLogoCache(self.data_dir / "logos" / "banken", fetch, enabled=enabled)
        return create_app(self.workflow, profile="test-web", bank_logo_cache=cache).test_client()

    def test_names_match_whole_words_only(self):
        for name, key in (("ING", "ing"), ("ING-DiBa AG", "ing"), ("Bank of Scotland", "bankofscotland"), ("Miles & More", "milesandmore"),
                          ("Sparkasse Musterstadt", "sparkasse"), ("Baader Bank", "baader"), ("pbb direkt", "pbb"),
                          ("Holding Bank", None), ("Hausbank Muster", None), ("", None), (None, None)):
            self.assertEqual(bank_logo_key(name), key, name)
        self.assertTrue(all(address.startswith("https://") for address in BANK_ICONS.values()))

    def test_banks_page_uses_local_address_and_fetches_once(self):
        client = self._client()
        html = client.get("/neu/banken", base_url=BASE_URL).get_data(as_text=True)
        self.assertEqual(html.count('src="/banks/logos/'), 1, "unbekannte Bank behält ihre Initialen")
        self.assertIn('src="/banks/logos/ing"', html)
        self.assertEqual(self.calls, [], "Seitenaufbau selbst ruft nichts ab")
        for _attempt in range(2):
            answer = client.get("/banks/logos/ing", base_url=BASE_URL)
            self.assertEqual((answer.status_code, answer.data, answer.mimetype), (200, PNG, "image/png"))
            self.assertIn("sandbox", answer.headers["Content-Security-Policy"])
            answer.close()
        self.assertEqual(self.calls, ["ing"])
        self.assertTrue((self.data_dir / "logos" / "banken" / "ing.png").is_file())
        self.assertEqual(client.get("/banks/logos/fremd", base_url=BASE_URL).status_code, 404)
        self.assertEqual(self.calls, ["ing"], "nur feste Adressen")

    def test_switched_off_logos_are_not_linked(self):
        html = self._client(enabled=False).get("/neu/banken", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("/banks/logos/", html)

    def test_png_sent_as_text_is_recognised_and_html_is_not(self):
        class Answer:
            status = 200

            def __init__(self, body):
                self.body = body
                self.headers = self

            def get_content_type(self):
                return "text/plain"

            def read(self, _limit):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *_details):
                return False
        with patch.object(logos, "urlopen", return_value=Answer(PNG)):
            self.assertEqual(logos.fetch_bank_icon("comdirect").content_type, "image/png")
        cache = BankLogoCache(self.data_dir / "x")
        with patch.object(logos, "urlopen", return_value=Answer(b"<html>")):
            self.assertIsNone(cache.get("comdirect"))


if __name__ == "__main__":
    unittest.main()
