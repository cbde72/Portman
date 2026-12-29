"""V10-389: Seite „Import“ – ein Feld für alles, „Zu klären“ mit Sammelentscheidung, Verlauf."""
from dataclasses import replace
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, ConflictDecision
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Accept": "application/json"}
KNOWN, UNKNOWN = "DE00000000000000000001", "DE00000000000000000002"


def report(number, *lines, iban=KNOWN):
    return make_text_pdf(f"comdirect\nFinanzreport Nr. {number} per 01.07.2026\nGirokonto {iban}\n" + "\n".join(lines))


def line(amount, day="01.07.2026", text="Habenzinsen"):
    return f"{day} {day} {text} +{amount}"


class EasyImportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self._account("Giro", KNOWN)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', self._page()).group(1)

    def _account(self, name, iban):
        self.store.save_account(AccountInput(name, "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", iban),)), None)

    def _page(self, view="neu", **query):
        response = self.client.get("/neu/import", query_string={"ansicht": view, **query}, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _post(self, path, data, status=200, headers=HEADERS):
        response = self.client.post(f"/neu/import/{path}", base_url=BASE_URL, headers=headers, data={"_csrf_token": self.token, **data})
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:500])
        return response.get_json() if status == 200 else response

    def _file(self, name, content, path=None):
        return self._post("datei", {"relative_path": path or name, "datei": (BytesIO(content), name)})

    def _groups(self):
        """Je Gruppe: Überschrift, Aktionen, Vorgangswerte."""
        found = []
        for form in re.findall(r'<form[^>]*data-clarify>.*?</form>', self._page("klaeren"), re.S):
            found.append((re.search(r'section-title">(.*?)</h2>', form).group(1), set(re.findall(r'name="aktion" value="(\w+)"', form)),
                          re.findall(r'name="vorgang" value="([^"]+)"', form), re.findall(r'name="einzeln" value="([^"]+)"', form)))
        return found

    def _events(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT count(*) FROM events").fetchone()[0]
        finally:
            connection.close()

    def _open(self):
        return [item.import_id for item in self.workflow.search_imports(status="preview").items]

    def test_clear_file_is_booked_known_file_is_not_a_rejection_and_unreadable_is_logged(self):
        first = report(5, line("1,00"))
        booked = self._file("a.pdf", first, "Belege/2026/a.pdf")
        self.assertEqual((booked["status"], booked["text"], self._events()), ("gebucht", "1 Buchung", 1))
        self.assertEqual(self._file("kopie.pdf", first)["status"], "vorhanden")
        self.assertEqual(self.workflow.list_import_rejections(), (), "bekannte Belege stehen nicht im Ablehnungsprotokoll")
        self.assertEqual(self._file("fremd.pdf", make_text_pdf("Speisekarte\nTagessuppe"))["status"], "fehler")
        self.assertEqual(self._file("bild.png", b"x")["status"], "fehler")
        self.assertEqual({item.original_name for item in self.workflow.list_import_rejections()}, {"fremd.pdf", "bild.png"})
        self.assertEqual((self._events(), self._open()), (1, []))
        folders = {item.folder for item in self.workflow.list_import_folders().items}
        self.assertIn("Belege/2026", folders)

    def test_known_file_with_newer_parser_never_returns_to_clarify(self):
        self._file("a.pdf", report(5, line("1,00")))
        with patch.object(ImportWorkflow, "new_parser_version_available", return_value=True):
            again = self._file("a.pdf", report(5, line("1,00")))
        self.assertEqual((again["status"], self._events(), self._open()), ("vorhanden", 1, []))

    def test_unclear_file_stays_open_until_the_account_exists(self):
        unclear = self._file("neu.pdf", report(6, line("2,00"), iban=UNKNOWN))
        self.assertEqual((unclear["status"], self._events(), len(self._open())), ("klaeren", 0, 1))
        self.assertIn("Konto nicht zugeordnet", unclear["text"])
        self.assertEqual(self.workflow.list_import_rejections(), ())
        self.assertEqual(self._file("neu.pdf", report(6, line("2,00"), iban=UNKNOWN))["import_id"], unclear["import_id"], "keine zweite Vorschau")
        self.assertEqual(self._post("pruefen", {"import_id": unclear["import_id"]})["status"], "klaeren")
        self.assertEqual(len(self._open()), 1, "erneutes Prüfen ersetzt die Vorschau")
        self._account("Neu", UNKNOWN)
        result = self._post("pruefen", {"import_id": self._open()[0]})
        self.assertEqual((result["status"], self._events(), self._open()), ("gebucht", 1, []))

    def test_same_cases_of_several_files_are_decided_together(self):
        for number in (6, 7):
            self._file(f"{number}.pdf", report(number, line(f"{number},00"), iban=UNKNOWN))
        self._file("klar.pdf", report(8, line("8,00")))  # andere Vorschauen sind danach veraltet
        (title, actions, values, _single), = self._groups()
        self.assertEqual((title, actions, len(values)), ("Konto nicht zugeordnet", {"ignorieren"}, 2))
        result = self._post("entscheiden", {"aktion": "ignorieren", "vorgang": values})
        self.assertEqual((result["decided"], result["booked"], result["changed"], result["errors"]), (2, 2, 0, []))
        self.assertEqual((self._open(), self._events()), ([], 1))
        self.assertIn("Nichts zu klären", self._page("klaeren"))
        self.assertEqual(self._post("entscheiden", {"aktion": "ignorieren", "vorgang": values})["errors"],
                         ["Dieser Import wurde inzwischen erledigt oder neu geprüft"])

    def test_forbidden_or_changed_decisions_book_nothing(self):
        self._file("6.pdf", report(6, line("6,00"), iban=UNKNOWN))
        (_title, _actions, (value,), _single), = self._groups()
        self.assertEqual(self._post("entscheiden", {"aktion": "buchen", "vorgang": value})["changed"], 1, "Buchen ist hier nicht erlaubt")
        self._account("Neu", UNKNOWN)
        self._post("entscheiden", {"aktion": "löschen", "vorgang": value}, 400)
        result = self._post("entscheiden", {"aktion": "ignorieren", "vorgang": value})
        self.assertEqual((result["decided"], result["booked"], self._events()), (0, 1, 1), "nach der Kontoanlage eindeutig: gebucht statt ignoriert")

    def test_equal_rows_in_one_document_are_booked_only_one_by_one_and_decisions_survive(self):
        classify = self.workflow._classify_candidates

        def doubled(items, *args, **kwargs):
            """Parser, der wie beim ING-Auszug je gleicher Zeile einen eigenen Kandidaten liefert."""
            if len(items) == 1 and items[0].document_name == "doppelt.pdf":
                items = tuple(replace(items[0], candidate_id=f"{items[0].candidate_id}-{index}") for index in range(2))
            return classify(items, *args, **kwargs)
        self.enterContext(patch.object(self.workflow, "_classify_candidates", side_effect=doubled))
        self._file("doppelt.pdf", report(9, line("3,00")))
        (_title, actions, values, single), = self._groups()
        self.assertEqual((actions, len(values), len(single)), ({"ignorieren"}, 2, 2))
        first = self._post("entscheiden", {"einzeln": single[0]})
        self.assertEqual((first["decided"], first["booked"], self._events()), (1, 0, 0))
        self._file("klar.pdf", report(8, line("8,00")))
        (_title, _actions, remaining, single), = self._groups()
        self.assertEqual(len(remaining), 1)
        last = self._post("entscheiden", {"einzeln": single[0]})
        self.assertEqual((last["decided"], last["booked"], self._events()), (1, 1, 3), "frühere Entscheidung gilt nach dem Neueinlesen weiter")

    def test_renewal_keeps_the_old_preview_when_reading_fails(self):
        opened = self._file("6.pdf", report(6, line("6,00"), iban=UNKNOWN))["import_id"]
        with patch.object(self.workflow, "start_import", side_effect=ApplicationError("STORAGE_ERROR", "Test")):
            self.assertEqual(self._post("pruefen", {"import_id": opened})["status"], "fehler")
        self.assertEqual(self._open(), [opened])
        preview = self.workflow.get_import_preview(opened)
        original = self.workflow.start_import

        def late_decision(value):
            self.workflow.resolve_import_items(opened, (ConflictDecision(preview.items[0].candidate_id, "ignore"),), preview.revision)
            return original(value)
        with patch.object(self.workflow, "start_import", side_effect=late_decision):
            self.assertEqual(self._post("pruefen", {"import_id": opened})["status"], "fehler")
        self.assertEqual(self._open(), [opened], "gleichzeitige Entscheidung geht nicht verloren")

    def test_stale_preview_can_be_shown_but_not_committed(self):
        opened = self._file("6.pdf", report(6, line("6,00"), iban=UNKNOWN))["import_id"]
        self._file("klar.pdf", report(8, line("8,00")))
        shown = self.workflow.get_import_review_state(opened, include_stale=True)
        self.assertEqual((shown.commit_ready, shown.commit_blocker_code), (False, "STALE_REVISION"))
        self.assertIn("ignore", shown.items[0].allowed_actions)
        self.assertEqual(self.workflow.get_import_review_state(opened).items[0].allowed_actions, ())

    def test_discard_history_and_use_without_script(self):
        opened = self._file("6.pdf", report(6, line("6,00"), iban=UNKNOWN))["import_id"]
        self._post("verwerfen", {"import_id": opened})
        self.assertEqual(self._open(), [])
        response = self._post("datei", {"datei": [(BytesIO(report(5, line("1,00"))), "a.pdf"), (BytesIO(report(7, line("2,00"))), "b.pdf")]},
                              303, {"Origin": BASE_URL, "Accept": "text/html"})
        self.assertIn("ansicht=klaeren", response.headers["Location"])
        self.assertIn("Gebucht: 2", self._page("klaeren"))
        history = self._page("verlauf", q="a.pdf")
        self.assertIn(">a.pdf</a>", history)
        self.assertNotIn(">b.pdf</a>", history)
        self.assertNotIn(">6.pdf</a>", self._page("verlauf"), "verworfene Vorschauen stören den Verlauf nicht")
        self.assertIn("Zurücknehmen", history)
        self.assertEqual(self.client.post("/neu/import/datei", base_url=BASE_URL, headers=HEADERS, data={}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
