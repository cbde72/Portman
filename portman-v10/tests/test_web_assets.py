from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


class WebLayoutAndScriptPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        store = SQLiteStore(data_dir / "v10.sqlite")
        store.migrate()
        workflow = ImportWorkflow(store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _home(self):
        response = self.client.get("/", base_url=BASE_URL)
        html = response.get_data(as_text=True)
        nonce = re.search(r"script-src 'self' 'nonce-([A-Za-z0-9_-]+)'", response.headers["Content-Security-Policy"]).group(1)
        return html, nonce

    def test_upload_script_carries_the_nonce_the_csp_allows(self):
        html, nonce = self._home()
        scripts = re.findall(r"<script([^>]*)>", html)
        inline = [attributes for attributes in scripts if "src=" not in attributes]
        self.assertEqual(inline, [f' nonce="{nonce}"'] * 3, "jedes eingebettete Skript (Farbschema, Seite, Basis) braucht die Nonce, sonst blockiert die CSP es")
        # Dateiskripte nur vom eigenen Server (CSP 'self'): htmx liegt lokal im Paket, kein CDN.
        self.assertEqual([attributes for attributes in scripts if "src=" in attributes],
                         [' src="/static/js/position.js"', ' src="/static/vendor/htmx-2.0.4.min.js" defer'])
        self.assertIn("getElementById('upload-status')", html)
        self.assertIn("a[data-more-for]", html)
        self.assertNotIn("'unsafe-inline'", self.client.get("/", base_url=BASE_URL).headers["Content-Security-Policy"].split("style-src")[0])

    def test_enhancement_markers_point_at_existing_elements(self):
        templates = Path(__file__).resolve().parents[1] / "src" / "portman_v10" / "web" / "templates"
        for name, table_id in (("account.html", "booking-list"), ("imports.html", "import-list")):
            with self.subTest(template=name):
                source = (templates / name).read_text(encoding="utf-8")
                self.assertIn(f'<table id="{table_id}">', source)
                self.assertIn(f'id="next-page" data-more-for="{table_id}" href=', source)
        rollback = (templates / "rollback.html").read_text(encoding="utf-8")
        self.assertRegex(rollback, r"execute_rollback_route'\) \}\}\" data-confirm=\"Rücknahme jetzt ausführen\?")

    def test_nonce_changes_with_every_response(self):
        self.assertNotEqual(self._home()[1], self._home()[1])

    def test_layout_marks_the_current_page_in_the_navigation(self):
        for path, label in (("/", "Import"), ("/imports", "Importe"), ("/overview", "Übersicht"),
                            ("/accounts", "Konten &amp; Depots"), ("/instruments", "Wertpapiere")):
            with self.subTest(path=path):
                html = self.client.get(path, base_url=BASE_URL).get_data(as_text=True)
                self.assertEqual(re.findall(r'aria-current="page">(?:<svg[^>]*>.*?</svg>)?([^<]+)<', html), [label])
                self.assertIn("Datenbankprofil: test-web", html)

    # Getrennte Oberflächen (Nutzerauftrag 14. Dezember 2026): jede Navigation nur mit eigenen Seiten, Wechsel per Knopf
    # in einem neuen Tab, wo es eine gibt auf die passende Gegenseite.
    SWITCH = re.compile(r'<a class="(?:nav-item )?ui-switch" id="ui-switch" href="([^"]+)" target="_blank" rel="noopener"')

    def test_classic_navigation_has_eight_areas_and_switches_in_new_tab(self):
        for path, target in (("/", "/neu"), ("/overview", "/neu"), ("/performance", "/neu/analyse?tab=rendite"),
                             ("/depots", "/neu/bestand"), ("/accounts", "/neu")):
            with self.subTest(path=path):
                html = self.client.get(path, base_url=BASE_URL).get_data(as_text=True)
                nav = html[html.index('<nav class="app-nav"'):html.index("</nav>")]
                self.assertEqual(re.findall(r'<a class="classic-area[^"]*"[^>]*title="([^"]+)"', nav),
                                 ["Vermögen", "Auswertungen", "Buchungen", "Import",
                                  "Marktdaten", "Steuern", "Stammdaten", "Dokumentation"])
                self.assertEqual(nav.count('class="classic-area'), 8)
                self.assertIn('href="/neu/onlineabruf?oberflaeche=klassisch"', nav)
                self.assertEqual(self.SWITCH.findall(html), [target])
                self.assertIn(">Zur neuen Oberfläche ↗</a>", html)

    def test_classic_tabs_keep_functions_and_date_across_shared_pages(self):
        for path, group, labels in (
            ("/", "Import", ("Import", "Importe", "Belege")),
            ("/overview?date=2026-03-31&step=week", "Vermögen", ("Übersicht", "Depots", "Bestände", "Bestandsabgleich")),
            ("/performance", "Auswertungen", ("Performance", "Erträge", "Zahlungen", "Realisierte Gewinne", "Haushaltsbuch")),
            ("/haushalt", "Auswertungen", ("Performance", "Erträge", "Zahlungen", "Realisierte Gewinne", "Haushaltsbuch")),
            ("/transactions", "Buchungen", ("Buchungen", "Überträge", "Offene Stückzahlen", "Kategorien")),
            ("/accounts", "Stammdaten", ("Konten &amp; Depots", "Wertpapiere")),
            ("/neu/onlineabruf?oberflaeche=klassisch", "Marktdaten", ("Onlineabruf", "Kurscache")),
            ("/neu/kurscache?oberflaeche=klassisch", "Marktdaten", ("Onlineabruf", "Kurscache")),
            ("/neu/abgleich?oberflaeche=klassisch", "Vermögen", ("Übersicht", "Depots", "Bestände", "Bestandsabgleich")),
        ):
            with self.subTest(path=path):
                response = self.client.get(path, base_url=BASE_URL)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                tabs = html[html.index(f'aria-label="Reiter {group}"'):html.index("</nav>", html.index(f'aria-label="Reiter {group}"'))]
                self.assertEqual(tuple(re.findall(r'<a href="[^"]+"[^>]*>([^<]+)</a>', tabs)), labels)
        html = self.client.get("/neu/abgleich?date=2026-03-31&step=week&oberflaeche=klassisch", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('aria-label="Reiter Vermögen"', html)
        self.assertIn('href="/overview?date=2026-03-31&amp;step=week"', html)
        # V10-427: Die zentrale Seite „Steuern“ gehört zu beiden Oberflächen.
        html = self.client.get("/neu/steuern?oberflaeche=klassisch", base_url=BASE_URL).get_data(as_text=True)
        self.assertRegex(html, r'<a class="nav-item classic-area is-active" href="/neu/steuern\?oberflaeche=klassisch"')
        self.assertIn('id="ui-switch" href="/neu/steuern"', html)
        # V10-424: Die Seite „Banken“ ist entfernt, ihr Inhalt steht in „Konten & Depots“; alte Lesezeichen führen dorthin.
        for old, new in (("/neu/banken", "/accounts"), ("/neu/banken?date=2026-03-31&step=week&oberflaeche=klassisch", "/accounts?date=2026-03-31&step=week")):
            moved = self.client.get(old, base_url=BASE_URL)
            self.assertEqual((moved.status_code, moved.headers["Location"]), (302, new))

    def test_household_book_belongs_to_the_classic_surface(self):
        """V10-425: eigene Adresse, bisherige Navigation ohne Zusatz in der Adresse; alte Lesezeichen leiten um."""
        html = self.client.get("/haushalt?ansicht=budget", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("classic-rail", html)
        self.assertEqual(self.SWITCH.findall(html), ["/neu"])
        self.assertIn("Zur neuen Oberfläche", html)
        tabs = html[html.index('aria-label="Reiter Auswertungen"'):]
        self.assertIn('<a href="/haushalt" aria-current="page">Haushaltsbuch</a>', tabs)
        moved = self.client.get("/neu/haushalt?ansicht=budget&monat=2026-03&fremd=1", base_url=BASE_URL)
        self.assertEqual((moved.status_code, moved.headers["Location"]), (302, "/haushalt?ansicht=budget&monat=2026-03"))

    def test_new_navigation_has_only_new_pages_and_switches_in_new_tab(self):
        for path in ("/neu/", "/neu", "/neu/hintergrund"):
            with self.subTest(path=path):
                response = self.client.get(path, base_url=BASE_URL)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                rail = html[html.index('<nav class="rail"'):html.index('<div class="rail-foot">')].replace(self.SWITCH.search(html).group(0), "")
                links = re.findall(r'<a class="[^"]*" href="([^"]+)"', rail)
                self.assertGreaterEqual(len(links), 8)
                self.assertTrue(all(link.startswith("/neu") for link in links), links)
                self.assertFalse({"/neu/banken", "/neu/haushalt", "/haushalt"} & set(links), links)
                self.assertEqual(self.SWITCH.findall(html), ["/overview"])
                self.assertIn('<span class="label">Zur bisherigen Oberfläche</span>', html)
                self.assertNotIn("data-classic", html)


if __name__ == "__main__":
    unittest.main()
