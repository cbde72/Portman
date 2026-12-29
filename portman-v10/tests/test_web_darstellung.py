"""Persönliche Darstellung (V10-441): Einstellungen wirken auf jeder Seite unter /neu, Symbole sind vollständig."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.neu import NEU_NAV
from portman_v10.web.server import create_app

WEB = Path(__file__).parents[1] / "src/portman_v10/web"


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.workflow = ImportWorkflow(SQLiteStore(folder / "v10.sqlite"), folder)
        self.addCleanup(self.workflow.close)
        self.app = create_app(self.workflow, profile="test-web")
        self.client = self.app.test_client()

    def pages(self):
        """Alle ohne Angaben aufrufbaren Seiten unter /neu; neue Seiten sind dadurch automatisch erfasst."""
        for rule in self.app.url_map.iter_rules():
            if str(rule).startswith("/neu") and "GET" in rule.methods and not rule.arguments:
                answer = self.client.get(str(rule))
                html = answer.get_data(as_text=True)
                if answer.status_code == 200 and "<html" in html:
                    yield str(rule), html

    def test_every_new_page_applies_all_settings(self):
        found = dict(self.pages())
        self.assertLessEqual({"/neu", "/neu/bestand", "/neu/analyse", "/neu/onlineabruf", "/neu/kurscache", "/neu/abgleich", "/neu/einstellungen"}, set(found))
        for path, html in found.items():
            with self.subTest(path):
                self.assertEqual(1, html.count("window.applyAppearance = "))
                styles = re.findall(r'<link rel="stylesheet" href="[^"]*/css/([^"]+)"', html)
                self.assertIn("darstellung.css", styles)
                self.assertLess(styles.index("neu.css" if "neu.css" in styles else "portman.css"), styles.index("darstellung.css"))

    def test_old_pages_keep_their_look(self):
        html = self.client.get("/imports").get_data(as_text=True)
        self.assertNotIn("darstellung.css", html)
        self.assertNotIn("data-geruest", html)

    def test_every_used_symbol_exists_and_new_navigation_has_no_duplicates(self):
        for path, html in self.pages():
            with self.subTest(path):
                used = re.findall(r'href="#([nve]-[a-z]+)"', html)
                self.assertEqual(set(), set(used) - set(re.findall(r'<symbol id="([nve]-[a-z]+)"', html)))
                self.assertEqual({name[2:] for name in used if name[0] == "n"}, {name[2:] for name in used if name[0] == "v"})
        symbols = [symbol for _, items in NEU_NAV for _, _, symbol in items]
        self.assertEqual(len(symbols), len(set(symbols)))
        css = (WEB / "static/css/darstellung.css").read_text(encoding="utf-8")
        for symbol in (*symbols, "darstellung"):
            self.assertIn(f'[data-symbol="{symbol}"]', css)

    def test_settings_offer_exactly_the_values_the_pages_accept(self):
        page = (WEB / "templates/neu/einstellungen.html").read_text(encoding="utf-8")
        script = (WEB / "templates/_darstellung.html").read_text(encoding="utf-8")

        def accepted(name):
            return set(re.findall(r"'([a-z]+)'", re.search(rf"choose\('{name}', '[^']+', \[([^]]+)\]", script)[1]))
        html = self.client.get("/neu/einstellungen").get_data(as_text=True)
        self.assertEqual(accepted("icons"), set(re.findall(r'name="design-icons" value="([a-z]+)"', html)))
        skins = re.findall(r'name="design-skin" value="([a-z]+)"', html)
        self.assertEqual(sorted(accepted("skin") | {"standard"}), sorted(skins))
        self.assertEqual(accepted("fontSize") | {"normal"}, set(re.findall(r'value="([a-z]+)"', re.search(r'id="design-font".*?</select>', page)[0])))
        css = (WEB / "static/css/darstellung.css").read_text(encoding="utf-8")
        for value in skins:
            self.assertEqual(1, len(re.findall(rf'\[data-skin="{value}"\] \{{', css)), value)
        for value in accepted("icons") - {"linien"}:
            self.assertIn(f'data-icons="{value}"', css)


if __name__ == "__main__":
    unittest.main()
