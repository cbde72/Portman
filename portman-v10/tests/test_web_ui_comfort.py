from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebUiComfortTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _get(self, path):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def _stylesheet(self):
        """Gestaltung liegt seit dem Designsystem (29.11.2026) in der gemeinsamen Datei statt im Seitenkopf."""
        response = self.client.get("/static/css/portman.css", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        try:
            return response.get_data(as_text=True)
        finally:
            response.close()

    def test_page_starts_with_doctype(self):
        self.assertTrue(self._get("/").startswith("<!doctype html>"))

    def test_every_used_icon_has_a_symbol(self):
        for path in ("/", "/imports", "/overview", "/accounts", "/instruments"):
            with self.subTest(path=path):
                html = self._get(path)
                symbols = set(re.findall(r'<symbol id="i-([a-z]+)"', html))
                used = set(re.findall(r'<use href="#i-([a-z]+)"/>', html))
                self.assertTrue(used, "Seite verwendet Symbole")
                self.assertLessEqual(used, symbols)
                self.assertEqual(html.count('<svg class="icon" aria-hidden="true"'), html.count("<use href="), "Symbole sind dekorativ")

    def test_theme_toggle_works_only_with_javascript_and_is_applied_before_paint(self):
        html = self._get("/imports")
        toggle = re.search(r'<button type="button" id="theme-toggle"[^>]*>', html).group(0)
        self.assertIn(" hidden ", toggle, "ohne JavaScript kein toter Knopf")
        head = html[:html.index("</head>")]
        self.assertIn("localStorage.getItem('v10-theme')", head)
        self.assertRegex(head, r'<script nonce="[^"]+">\s*// Gewähltes Farbschema')
        self.assertIn('<link rel="stylesheet" href="/static/css/portman.css">', head)
        stylesheet = self._stylesheet()
        self.assertIn(':root[data-theme="dark"]', stylesheet)
        self.assertIn(':root:not([data-theme="light"])', stylesheet, "Systemeinstellung gilt nur ohne ausdrückliche Wahl")

    def test_drop_zone_is_a_javascript_enhancement_of_the_normal_file_input(self):
        html = self._get("/")
        zone = re.search(r'<div id="drop-zone"[^>]*>', html).group(0)
        self.assertIn("hidden", zone)
        self.assertIn('role="button" tabindex="0"', zone)
        self.assertIn('<input id="pdf" name="pdf" type="file"', html, "normale Auswahl bleibt")
        self.assertIn("webkitGetAsEntry", html, "Ordner werden beim Ablegen durchsucht")

    def test_table_header_is_sticky_at_the_window_top(self):
        """Seit der Seitenleiste (GUI-Aufräumen 21.11.2026) gibt es keine Kopfleiste mehr über dem Inhalt."""
        html = self._get("/")
        stylesheet = self._stylesheet()
        self.assertIn("thead th { position: sticky; top: 0;", stylesheet)
        self.assertIn('<aside class="app-sidebar">', html)
        table_rule = re.search(r"\ntable \{[^}]*\}", stylesheet).group(0)
        self.assertNotIn("overflow: hidden", table_rule, "overflow würde den festen Kopf aufheben")


if __name__ == "__main__":
    unittest.main()
