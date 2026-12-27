"""Alle Seiten des Kursservers tragen dieselbe Navigation; keine Seite ist nur über Umwege erreichbar."""
import re
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import server


class NavigationTests(unittest.TestCase):
    def setUp(self):
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(SimpleNamespace(get=dict)))
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.port = http.server_address[1]

    def page(self, path):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")

    def test_every_page_links_all_pages_and_marks_the_current_one(self):
        expected = [path for path, (_, title) in server.WEB_PAGES.items() if title]
        for path in server.WEB_PAGES:
            with self.subTest(path):
                status, text = self.page(path)
                self.assertEqual(status, 200)
                navigation = re.findall(r'<nav class="pm-nav".*?</nav>', text, re.S)
                self.assertEqual(len(navigation), 1)
                self.assertEqual(re.findall(r'href="([^"]+)"', navigation[0]), expected)
                current = re.findall(r'href="([^"]+)" aria-current="(\w+)"', navigation[0])
                self.assertEqual(current, [("/factsheets", "true")] if path == "/factsheets/help" else [(path, "page")])
        self.assertIn('href="/factsheets/help"', self.page("/factsheets")[1])      # Unterseite ohne eigenen Eintrag

    def test_no_page_file_is_left_out(self):
        self.assertEqual({name for name, _ in server.WEB_PAGES.values()}, {path.name for path in server.WEB_DIR.glob("*.html")})

    def test_missing_page_reports_an_error(self):
        with TemporaryDirectory() as folder, patch.object(server, "WEB_DIR", Path(folder)):
            self.assertEqual(self.page("/kurse")[0], 500)
        self.assertEqual(self.page("/gibt-es-nicht")[0], 404)


if __name__ == "__main__":
    unittest.main()
