"""Dokumentation in der Web-Testoberfläche: Liste, Markdown-Ansicht, isolierte HTML-Dokumente, keine Pfade aus der URL."""
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import re
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.docs import _modified, apply_ticks, checklist_items, find_doc, list_docs, linked_doc, load_ticks, render_markdown, save_ticks, sort_tasks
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


class DocsModifiedTests(unittest.TestCase):
    def test_list_shows_german_modification_date_or_unknown(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "Notiz.md"
            path.write_text("# Notiz\n", encoding="utf-8")
            stamp = datetime(2026, 3, 4, 5, 6).timestamp()
            os.utime(path, (stamp, stamp))
            self.assertEqual(list_docs(Path(folder))[0]["modified"], "04.03.2026 05:06")
            self.assertEqual(_modified(Path(folder) / "Fehlt.md"), "unbekannt")

    def test_explicit_external_markdown_is_listed_and_resolved_by_name(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "package-docs"
            root.mkdir()
            external = Path(folder) / "report.md"
            external.write_text("# Parserabdeckung\n", encoding="utf-8")
            docs = {"Bankdokumente-Parserabdeckung.md": external}
            self.assertEqual(list_docs(root, docs)[0]["title"], "Parserabdeckung")
            self.assertEqual(find_doc(root, "Bankdokumente-Parserabdeckung.md", docs), external)
            self.assertIsNone(find_doc(root, "..\\secret.md", docs))


    def test_links_between_external_documents_use_their_published_names(self):
        with TemporaryDirectory() as folder:
            root, other = Path(folder) / "docs", Path(folder) / "server"
            for path in (root / "Performance.md", other / "KURSE.md", other / "API.md"):
                path.parent.mkdir(exist_ok=True)
                path.write_text("# X\n", encoding="utf-8")
            docs = {"Server-Kurse.md": other / "KURSE.md", "Server-API.md": other / "API.md"}
            self.assertEqual(linked_doc(root, "Server-Kurse.md", "API.md", docs), "Server-API.md")
            self.assertEqual(linked_doc(root, "Performance.md", "Performance.md", docs), "Performance.md")
            self.assertIsNone(linked_doc(root, "Performance.md", "API.md", docs))
            self.assertIsNone(linked_doc(root, "Server-Kurse.md", "../docs/Performance.md", docs))


class SortTasksTests(unittest.TestCase):
    TEXT = """# Aufgaben

## Alt (3.11.2026)

- [x] V10-1 **Fertig.** Beleg vom 1. März 2020
- [~] V10-2 **In Arbeit.**
  Fortsetzung der Aufgabe

Ein Nachweis.

## Liste

- [ ] V10-3 **Ohne Tag.** Gilt ab 1. Januar 2027
- [x] V10-9 **Neu und fertig (20. Dezember 2026).**
- [~] V10-7 **Neu (21. Dezember 2026).**
- [~] V10-8 **Auch neu (21. Dezember 2026).**

```
- [ ] kein Eintrag
```
"""

    def test_open_newest_first_then_done_then_prose(self):
        text = sort_tasks(self.TEXT, date(2026, 12, 24))
        order = ["## Offen und in Arbeit (4)", "### 21. Dezember 2026", "V10-8", "V10-7", "### 3. November 2026", "V10-2", "  Fortsetzung der Aufgabe",
                 "### Ohne Datum", "V10-3", "## Abgeschlossen (2)", "### 20. Dezember 2026", "V10-9", "### 3. November 2026", "V10-1 ",
                 "## Beschreibungen und Nachweise", "Ein Nachweis.", "- [ ] kein Eintrag"]
        position = 0
        for part in order:
            position = text.index(part, position) + 1
        for line in self.TEXT.split("\n"):
            if line.strip() and not line.startswith("#"):
                self.assertEqual(text.split("\n").count(line), self.TEXT.split("\n").count(line), line)


class WebDocsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, Path(temporary.name))
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def test_links_in_server_documents_lead_to_documents(self):
        page = self.client.get("/docs/Dataserver-Kursabruf.md", base_url=BASE_URL)
        self.assertEqual(page.status_code, 200)
        targets = re.findall(r'href="(/docs/Dataserver-[^"#]+)"', page.get_data(as_text=True))
        self.assertGreaterEqual(len(targets), 3)
        for target in targets:
            self.assertEqual(self.client.get(target, base_url=BASE_URL).status_code, 200, target)
        missing = self.client.get("/docs/API.md", base_url=BASE_URL)
        self.assertEqual(missing.status_code, 404)
        self.assertIn('id="doc-list"', missing.get_data(as_text=True))

    def test_task_list_is_sorted_by_date_with_file_order_available(self):
        html = self.client.get("/docs/TASKS.md", base_url=BASE_URL).get_data(as_text=True)
        self.assertLess(html.index("Offen und in Arbeit ("), html.index("Abgeschlossen ("))
        plain = self.client.get("/docs/TASKS.md?reihenfolge=datei", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("Offen und in Arbeit (", plain)

    def test_list_markdown_and_isolated_html(self):
        listing = self.client.get("/docs", base_url=BASE_URL)
        self.assertEqual(listing.status_code, 200)
        text = listing.get_data(as_text=True)
        for name in ("TASKS.md", "Performance.md", "Schnittstelle.md", "Bedienungsanleitung.html"):
            self.assertIn(name, text)
        self.assertIn("<th>Letzte Änderung</th>", text)
        self.assertRegex(text, re.compile(r'TASKS\.md</small></td>.*?<td class="doc-modified">\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}</td>', re.S))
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


class ChecklistTests(unittest.TestCase):
    """Abhakbare Checkliste (14. Dezember 2026): Haken werden außerhalb des Repos gespeichert, mit Datum in die
    Dokumentansicht eingesetzt und von Agenten ausgewertet; im Dokument erledigte Punkte bleiben gesperrt."""

    SAMPLE = ('<h2>1. Schritte</h2><table><tr data-punkt="eins"><td class="box"><input type="checkbox" disabled></td>'
              '<td class="what"><strong>Eins</strong></td><td>Tun</td><td class="date">01.12.2026</td><td class="date erledigt">–</td></tr>'
              '<tr data-punkt="zwei" class="done"><td class="box"><input type="checkbox" disabled checked></td>'
              '<td class="what"><strong>Zwei</strong></td><td>Fertig</td><td class="date">01.12.2026</td><td class="date erledigt">02.12.2026</td></tr></table>')

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        store = SQLiteStore(self.folder / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, self.folder)
        self.addCleanup(workflow.close)
        self.ticks = self.folder / "haken" / "doku-haken.json"
        self.client = create_app(workflow, profile="test-web", checklist_file=self.ticks).test_client()

    def _token(self, url):
        page = self.client.get(url, base_url=BASE_URL).get_data(as_text=True)
        return re.search(r'name="_csrf_token" value="([^"]+)"', page).group(1)

    def test_items_carry_section_since_and_document_state(self):
        items = checklist_items(self.SAMPLE)
        self.assertEqual([(i["id"], i["section"], i["title"], i["since"], i["done_in_document"]) for i in items],
                         [("eins", "1. Schritte", "Eins", "01.12.2026", False), ("zwei", "1. Schritte", "Zwei", "01.12.2026", True)])

    def test_apply_ticks_marks_row_with_date_and_leaves_document_done_rows(self):
        html = apply_ticks(self.SAMPLE, {"eins": "2026-12-14", "zwei": "2026-12-14"})
        self.assertIn('<tr data-punkt="eins" class="done">', html)
        self.assertIn('type="checkbox" checked disabled', html)
        self.assertIn("14.12.2026 (Haken)", html)
        self.assertIn('<td class="date erledigt">02.12.2026</td>', html, "im Dokument erledigt bleibt unverändert")
        self.assertEqual(apply_ticks(self.SAMPLE, {}), self.SAMPLE)

    def test_save_keeps_first_date_ignores_unknown_and_document_done_ids(self):
        valid = {"eins", "drei"}
        self.assertEqual(save_ticks(self.ticks, "X.html", {"eins", "fremd"}, valid, "2026-12-14"), {"eins": "2026-12-14"})
        self.assertEqual(save_ticks(self.ticks, "X.html", {"eins", "drei"}, valid, "2026-12-20"),
                         {"drei": "2026-12-20", "eins": "2026-12-14"})
        save_ticks(self.ticks, "Y.html", {"a"}, {"a"}, "2026-12-21")
        self.assertEqual(save_ticks(self.ticks, "X.html", set(), valid, "2026-12-22"), {})
        self.assertEqual(load_ticks(self.ticks, "Y.html"), {"a": "2026-12-21"}, "andere Dokumente bleiben")
        self.ticks.write_text("kaputt", encoding="utf-8")
        self.assertEqual(load_ticks(self.ticks, "X.html"), {})

    def test_offene_punkte_can_be_ticked_and_shows_ticks_in_isolated_view(self):
        url = "/docs/Offene-Punkte.html/haken"
        page = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(page.status_code, 200)
        items = checklist_items((Path(__file__).parents[1] / "docs" / "Offene-Punkte.html").read_text(encoding="utf-8"))
        open_item = next(item for item in items if not item["done_in_document"])
        done_item = next((item for item in items if item["done_in_document"]), None)
        self.assertEqual(len({item["id"] for item in items}), len(items), "Kennungen eindeutig")
        posted = [open_item["id"]] + ([done_item["id"]] if done_item else [])
        response = self.client.post(url, base_url=BASE_URL, data={"_csrf_token": self._token(url), "punkt": posted})
        self.assertEqual(response.status_code, 303)
        stored = load_ticks(self.ticks, "Offene-Punkte.html")
        self.assertEqual(set(stored), {open_item["id"]}, "im Dokument erledigte Punkte werden nicht gespeichert")
        view = self.client.get("/docs/Offene-Punkte.html/ansicht", base_url=BASE_URL)
        self.assertIn("sandbox", view.headers["Content-Security-Policy"])
        self.assertIn(f'<tr data-punkt="{open_item["id"]}" class="done">', view.get_data(as_text=True))
        self.assertIn("(Haken)", view.get_data(as_text=True))
        self.assertIn('href="haken"', view.get_data(as_text=True))

    def test_links_in_offene_punkte_reach_existing_documents(self):
        view = self.client.get("/docs/Offene-Punkte.html/ansicht", base_url=BASE_URL).get_data(as_text=True)
        targets = {link.split("#")[0] for link in re.findall(r'href="([^"]+)"', view)} - {"haken", ""}
        self.assertIn("Pruefliste-Einzelheiten.md", targets)
        for target in targets:
            response = self.client.get(f"/docs/Offene-Punkte.html/{target}", base_url=BASE_URL)
            self.assertEqual((response.status_code, response.headers.get("Location")), (302, f"/docs/{target}"))
            self.assertEqual(self.client.get(f"/docs/{target}", base_url=BASE_URL).status_code, 200, target)
        for wrong in ("Fehlt.md", "..%2FAGENTS.md"):
            self.assertEqual(self.client.get(f"/docs/Offene-Punkte.html/{wrong}", base_url=BASE_URL).status_code, 404, wrong)

    def test_post_without_token_is_rejected_and_unknown_documents_have_no_checklist(self):
        url = "/docs/Offene-Punkte.html/haken"
        self.assertNotEqual(self.client.post(url, base_url=BASE_URL, data={"punkt": ["parser-neu-installieren"]}).status_code, 303)
        self.assertFalse(self.ticks.exists())
        for name in ("Bedienungsanleitung.html", "TASKS.md", "Fehlt.html"):
            self.assertEqual(self.client.get(f"/docs/{name}/haken", base_url=BASE_URL).status_code, 404, name)
