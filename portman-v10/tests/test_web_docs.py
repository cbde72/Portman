"""Dokumentation in der Web-Testoberfläche: Liste, Markdown-Ansicht, isolierte HTML-Dokumente, keine Pfade aus der URL."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.docs import render_markdown
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class MarkdownRendererTests(unittest.TestCase):
    def test_escapes_raw_html_and_renders_structure(self):
        html = str(render_markdown(
            "# Titel <script>x</script>\n\nText mit **fett**, `code<b>` und [Link](Performance.md#abschnitt).\n\n"
            "- [x] erledigt\n- [ ] offen\n\n| A | B |\n|---|---|\n| 1 | <img src=x> |\n\n```\n<raw>\n```\n"
            "[böse](javascript:alert(1))", lambda name: f"/docs/{name}"))
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("javascript:", html)
        self.assertIn('<h1 id="titel-scriptxscript">', html)
        self.assertIn("<strong>fett</strong>", html)
        self.assertIn("<code>code&lt;b&gt;</code>", html)
        self.assertIn('<a href="/docs/Performance.md#abschnitt">Link</a>', html)
        self.assertIn("<li>☑ erledigt</li>", html)
        self.assertIn("<th>A</th>", html)
        self.assertIn("&lt;raw&gt;", html)


class WebDocsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, Path(temporary.name))
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def test_list_markdown_and_isolated_html(self):
        listing = self.client.get("/docs", base_url=BASE_URL)
        self.assertEqual(listing.status_code, 200)
        text = listing.get_data(as_text=True)
        for name in ("TASKS.md", "Performance.md", "Schnittstelle.md", "Bedienungsanleitung.html"):
            self.assertIn(name, text)
        self.assertIn('href="/docs"', self.client.get("/", base_url=BASE_URL).get_data(as_text=True), "Navigationseintrag")
        page = self.client.get("/docs/Performance.md", base_url=BASE_URL)
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="doc-body"', page.get_data(as_text=True))
        self.assertIn("<table>", page.get_data(as_text=True))
        redirect = self.client.get("/docs/Bedienungsanleitung.html", base_url=BASE_URL)
        self.assertEqual(redirect.status_code, 302)
        raw = self.client.get(redirect.headers["Location"], base_url=BASE_URL)
        self.assertEqual(raw.status_code, 200)
        self.assertIn("sandbox", raw.headers["Content-Security-Policy"])
        self.assertIn("default-src 'none'", raw.headers["Content-Security-Policy"])

    def test_unknown_or_traversal_names_are_not_found(self):
        for name in ("Fehlt.md", "..%2FAGENTS.md", "../AGENTS.md", "AGENTS.md"):
            self.assertEqual(self.client.get(f"/docs/{name}", base_url=BASE_URL).status_code, 404, name)
        self.assertEqual(self.client.get("/docs/TASKS.md/ansicht", base_url=BASE_URL).status_code, 404, "Markdown nie roh")
