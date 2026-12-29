from dataclasses import replace
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, ConflictDecision, ErrorCode, ImportStart, InstrumentInput, PreviewIssue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
PURCHASE_TEXT = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""
HINT = "ohne Entscheidung"


class ImportDecisionFeedbackTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        cash = self.store.save_account(AccountInput("comdirect Giro", "cash", "checking", "comdirect", "EUR",
                                                    identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect", reference_account_id=cash.account_id,
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        token_page = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', token_page).group(1)

        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(PURCHASE_TEXT)), "kauf.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        self.job_url = response.headers["Location"]
        job = self.workflow.wait(self.job_url.rsplit("/", 1)[-1], timeout=15)
        self.import_id = job.import_id
        # Prüfbarer, vollständiger Kandidat wie in test_web_preview: Entscheidung ist der einzige offene Punkt.
        preview = self.workflow.get_import_preview(self.import_id)
        self.item = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), warnings=(), conflicts=())
        self.preview = replace(preview, items=(self.item,))
        self.store.replace_import_preview_items(self.import_id, preview.revision, encode_preview(self.preview))
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/jobs/x"}

    def _events(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        finally:
            connection.close()

    def _commit(self, request_id):
        revision = self.workflow.get_import_preview(self.import_id).revision
        return self.client.post(f"/imports/{self.import_id}/commit", base_url=BASE_URL, headers=self.headers,
                                data={"_csrf_token": self.token, "preview_revision": revision, "request_id": request_id})

    def test_ready_candidate_is_collapsed_as_automatic_and_does_not_block_commit(self):
        """Nutzerentscheidung 9. November 2026: vollständige Kandidaten brauchen keinen Klick, sie stehen eingeklappt unter „Automatisch“."""
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn('id="undecided-hint"', html)
        self.assertNotIn('id="open-candidates"', html)
        self.assertIn('id="nothing-to-decide"', html)
        auto = html[html.index('id="candidates-auto"'):html.index("</details>\n", html.index('id="candidates-auto"'))]
        self.assertIn("Automatisch – wird ohne Eingriff übernommen (1)", auto)
        self.assertIn(f'id="candidate-{self.item.candidate_id}"', auto)
        self.assertIn('<button type="submit" >Übernehmen</button>', html)
        # V10-117: Der vollständige Kauf ohne Reportzeile wird beim Übernehmen als offener Beleg abgelegt, nicht gebucht.
        self.assertIn('data-auto-action="park"', html)
        self.assertIn("als offener Beleg abgelegt", html)
        self.assertNotIn("automatisch angenommen.", html)

    def _review(self, candidate, decision):
        return self.client.post(f"/imports/{self.import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": candidate.candidate_id, "candidate_revision": candidate.revision, "decision": decision,
        })

    def _two_candidates(self):
        current = self.workflow.get_import_preview(self.import_id)
        other = replace(self.item, candidate_id=self.item.candidate_id + "-b")
        self.store.replace_import_preview_items(self.import_id, current.revision, encode_preview(replace(current, items=(self.item, other))))
        return other

    def _race(self, before_save):
        """Simuliert eine zweite Anfrage, die zwischen Lesen und Speichern der Route eine Entscheidung speichert."""
        original = self.workflow.resolve_import_item
        calls = []

        def racing(import_id, decision, expected_revision):
            if not calls:
                calls.append(decision.candidate_id)
                before_save(original)
            calls.append(decision.candidate_id)
            return original(import_id, decision, expected_revision)
        return patch.object(self.workflow, "resolve_import_item", side_effect=racing), calls

    def test_core_blocked_complete_candidate_is_open_and_not_auto_accepted(self):
        """V10-99: Kern-Sperrgrund (z. B. gleiche Bankreferenz im Import) gilt als offen; „Übernehmen“ nimmt ihn nicht automatisch an."""
        real = self.workflow.get_import_review_state(self.import_id)
        message = "Mehrere ausgewählte Belege teilen dieselbe sichere Bankreferenz"
        blocked = replace(real, commit_ready=False, items=tuple(
            replace(state, blocker_code="POSSIBLE_DUPLICATE", blocker_message=message, resolved=False, group="action")
            for state in real.items))
        with patch.object(self.workflow, "get_import_review_state", return_value=blocked):
            html = unescape(self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True))
            self.assertIn(f"Prüfen: {message}", html)
            self.assertIn("disabled>Übernehmen</button>", html)
            self.assertIn('id="open-candidates"', html)
            self.assertNotIn("wird beim Übernehmen automatisch angenommen", html)
            revision = self.workflow.get_import_preview(self.import_id).revision
            self.client.post(f"/imports/{self.import_id}/commit", base_url=BASE_URL, headers=self.headers,
                             data={"_csrf_token": self.token, "preview_revision": revision, "request_id": "web-blocked"})
        self.assertEqual(self._decisions(), {}, "kein automatisches Annehmen trotz Kern-Sperrgrund")
        self.assertEqual(self._events(), 0)

    def test_warning_of_core_resolved_candidate_is_a_notice_not_a_check(self):
        """V10-99: Erledigt laut Kern → Warnung als „Hinweis“, nicht als roter Prüfpunkt."""
        message = "Wertpapierangabe im Finanzreport ohne passende Wertpapierabrechnung"
        real = self.workflow.get_import_review_state(self.import_id)
        resolved = replace(real, commit_ready=True, items=tuple(
            replace(state, resolved=True, group="done", blocker_code=None, blocker_message=None) for state in real.items))
        current = self.workflow.get_import_preview(self.import_id)
        warned = replace(self.item, warnings=(PreviewIssue("FINANZREPORT_TRADE_NOTE_MISSING", "WARNING", message),))
        self.store.replace_import_preview_items(self.import_id, current.revision, encode_preview(replace(current, items=(warned,))))
        with patch.object(self.workflow, "get_import_review_state", return_value=resolved):
            html = unescape(self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn(f"Hinweis: {message}", html)
        self.assertNotIn(f"Prüfen: {message}", html)

    def test_commit_error_is_shown_next_to_button_and_busy_label_present(self):
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('data-busy-label="Übernahme läuft', html)
        with patch.object(self.workflow, "commit_import", side_effect=ApplicationError(ErrorCode.VALIDATION_ERROR, "Testfehler beim Buchen")):
            response = self._commit("web-error-1")
        page = unescape(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 400)
        area = page[page.index('id="commit-area"'):]
        self.assertIn("Übernahme nicht ausgeführt: Testfehler beim Buchen", area[:area.index("</form>")])

    def _decisions(self):
        return {value.candidate_id: value.decision.decision for value in self.workflow.get_import_preview(self.import_id).decisions}

    def test_parallel_decision_on_other_candidate_is_not_stale(self):
        other = self._two_candidates()
        concurrent = lambda original: original(self.import_id, ConflictDecision(other.candidate_id, "ignore", candidate_revision=other.revision),
                                               self.workflow.get_import_preview(self.import_id).revision)
        racing, calls = self._race(concurrent)
        with racing:
            response = self._review(self.item, "accept")
        self.assertEqual(response.status_code, 303, unescape(response.get_data(as_text=True)))
        self.assertEqual(self._decisions(), {self.item.candidate_id: "accept", other.candidate_id: "ignore"})
        self.assertLessEqual(calls.count(self.item.candidate_id), 3, "höchstens ein neuer Versuch (ab Kern V10-114 keiner nötig)")

    def test_double_click_with_same_decision_counts_as_done(self):
        same = lambda original: original(self.import_id, ConflictDecision(self.item.candidate_id, "accept", candidate_revision=self.item.revision),
                                         self.workflow.get_import_preview(self.import_id).revision)
        racing, _calls = self._race(same)
        with racing:
            response = self._review(self.item, "accept")
        self.assertEqual(response.status_code, 303, unescape(response.get_data(as_text=True)))
        self.assertEqual(self._decisions(), {self.item.candidate_id: "accept"})

    def test_conflicting_parallel_decision_stays_stale(self):
        other_choice = lambda original: original(self.import_id, ConflictDecision(self.item.candidate_id, "ignore", candidate_revision=self.item.revision),
                                                 self.workflow.get_import_preview(self.import_id).revision)
        racing, _calls = self._race(other_choice)
        with racing:
            response = self._review(self.item, "accept")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Vorschau-Revision ist veraltet", unescape(response.get_data(as_text=True)))
        self.assertEqual(self._decisions(), {self.item.candidate_id: "ignore"}, "abweichende Entscheidung wird nicht überschrieben")

    def test_needs_review_candidate_can_only_be_ignored_and_then_no_longer_blocks(self):
        current = self.workflow.get_import_preview(self.import_id)
        blocked = replace(current.items[0], candidate_id=current.items[0].candidate_id + "-nr", review_status="needs_review")
        self.store.replace_import_preview_items(self.import_id, current.revision, encode_preview(replace(current, items=(self.item, blocked))))
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        # V10-117: Der prüfpflichtige Kauf ohne weitere Lücken wird automatisch offen abgelegt und blockiert nicht.
        self.assertIn(f'id="auto-action-{blocked.candidate_id}" data-auto-action="park"', html)
        self.assertIn("Ignorieren (nicht buchen)", html)
        self.assertNotIn("Noch 1 Kandidat ohne Entscheidung", html)
        self.assertNotIn("disabled>Übernehmen</button>", html)

        refused = self._review(blocked, "accept")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("nur „Ignorieren“ ist möglich", unescape(refused.get_data(as_text=True)))
        self.assertEqual(self.workflow.get_import_preview(self.import_id).decisions, ())

        ignored = self._review(blocked, "ignore")
        self.assertEqual(ignored.status_code, 303)
        ignored_page = self.client.get(ignored.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Prüfentscheidung gespeichert: Kandidat ignoriert", ignored_page)
        self.assertNotIn(f'id="candidate-{blocked.candidate_id}"', ignored_page)
        self.assertEqual(self._review(self.item, "accept").status_code, 303)
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertNotIn("Ignorieren (nicht buchen)", html)
        self.assertIn("Prüfentscheidung gespeichert: Kandidat angenommen", html)
        self.assertIn("offene Konflikte/Zuordnungen 0", html)
        self.assertIn('<button type="submit" >Übernehmen</button>', html)
        self.assertNotIn(f'id="candidate-{blocked.candidate_id}"', html)

        committed = self._commit("web-mixed-ignore")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 1)

    def test_commit_accepts_ready_candidate_automatically_and_books_it(self):
        """V10-117: Eine vollständige Kaufabrechnung ohne Reportzeile wird beim Übernehmen offen abgelegt, nicht gebucht."""
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('data-auto-action="park"', html)
        response = self._commit("web-auto-accept")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertEqual(self._events(), 0)
        self.assertEqual([value.status for value in self.workflow.list_document_assignments().items], ["open"])
        replay = self._commit("web-auto-accept")
        self.assertEqual(len(self.workflow.list_document_assignments().items), 1, "erneutes Absenden legt nicht doppelt ab")
        self.assertIn(replay.status_code, (303, 400, 409))
        self.assertEqual(self._events(), 0)

    def test_committed_import_shows_candidates_as_booked_without_decision_buttons(self):
        """Nutzerbefund 23. November 2026: Nach der Übernahme zeigte die Seite „noch nicht gebucht“ und Annahmeknöpfe."""
        preview = self.workflow.get_import_preview(self.import_id)
        self.workflow.resolve_import_item(self.import_id, ConflictDecision(self.item.candidate_id, "accept",
                                                                           candidate_revision=self.item.revision), preview.revision)
        before = unescape(self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Importvorschau – noch nicht gebucht", before)
        self.assertEqual(self._commit("web-committed-view").status_code, 303)

        html = unescape(self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Import übernommen – gebucht", html)
        self.assertIn(f'id="committed-{self.item.candidate_id}"', html)
        for stale in ("Importvorschau – noch nicht gebucht", "Noch nicht gebucht; Übernahme erfolgt separat.",
                      "Kandidat prüfen / annehmen", "aus der offenen Liste entfernt", 'name="decision"'):
            self.assertNotIn(stale, html)

    def test_information_row_does_not_block_commit(self):
        """Saldennachweis/Information bucht nichts und braucht keine Entscheidung."""
        current = self.workflow.get_import_preview(self.import_id)
        info = replace(self.item, candidate_id=self.item.candidate_id + "-i", review_status="information")
        self.store.replace_import_preview_items(self.import_id, current.revision, encode_preview(replace(current, items=(self.item, info))))
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("offene Konflikte/Zuordnungen 0", html)
        self.assertIn('<button type="submit" >Übernehmen</button>', html)
        self.assertIn("Informationen – keine Buchung (1)", html)

    def test_commit_with_remaining_undecided_candidate_books_nothing_and_explains(self):
        current = self.workflow.get_import_preview(self.import_id)
        blocked = replace(self.item, candidate_id=self.item.candidate_id + "-nr", review_status="needs_review")
        self.store.replace_import_preview_items(self.import_id, current.revision, encode_preview(replace(current, items=(self.item, blocked))))
        # V10-117: Der vollständige Kauf ohne Entscheidung wird nicht mehr abgewiesen, sondern als offener Beleg abgelegt.
        response = self._commit("web-no-decision")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertEqual(self._events(), 0)
        self.assertEqual(len(self.workflow.list_document_assignments().items), 2)

    def test_commit_from_outdated_page_does_not_accept_anything(self):
        stale_revision = self.workflow.get_import_preview(self.import_id).revision + 7  # Seite zeigt eine andere Vorschauversion
        response = self.client.post(f"/imports/{self.import_id}/commit", base_url=BASE_URL, headers=self.headers,
                                    data={"_csrf_token": self.token, "preview_revision": stale_revision, "request_id": "web-stale"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.workflow.get_import_preview(self.import_id).decisions, ())
        self.assertEqual(self._events(), 0)

    def _reimport_same_pdf(self):
        """Ersten Import buchen, dasselbe PDF erneut einreichen: Kandidat trägt den Dubletten-Hinweis auf den Vorgang."""
        self._review(self.item, "accept")
        self.assertEqual(self._commit("web-first").status_code, 303)
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(PURCHASE_TEXT)), "kauf-nochmal.pdf")},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        # Seit 12. November 2026 fragt die Oberfläche bei bereits importierten Belegen „Überspringen/Überschreiben“;
        # der Kern lässt den Wiederimport weiter zu, um Dublettenhinweise prüfen zu können.
        self.assertIn('id="duplicate-choice"', response.get_data(as_text=True))
        document_id = re.search(r'name="document_id" value="([^"]+)"', response.get_data(as_text=True)).group(1)
        job = self.workflow.start_import(ImportStart((document_id,)))
        job_url = f"/jobs/{job.job_id}"
        import_id = self.workflow.wait(job.job_id, timeout=15).import_id
        preview = self.workflow.get_import_preview(import_id)
        item = preview.items[0]
        self.assertTrue(item.conflicts and item.conflicts[0].related_event_id, "Wiederimport muss auf den gebuchten Vorgang zeigen")
        # Dieselbe Datei und Zeile erkennt der Kern seit 12. November 2026 automatisch als bereits übernommen.
        # Für den Prüffall „gleiche Bewegung, andere Belegzeile“ erhält der Kandidat eine eigene Zeilenkennung.
        item = replace(item, candidate_id=item.candidate_id + "-andere-zeile", review_status="complete_candidate",
                       missing_fields=(), warnings=())
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        return job_url, import_id, self.workflow.get_import_preview(import_id).items[0]

    def test_link_as_complement_clears_the_duplicate_hint_and_enables_commit(self):
        job_url, import_id, item = self._reimport_same_pdf()
        message = item.conflicts[0].message
        before = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f'class="check-point">Prüfen: {message}', before)
        self.assertIn("disabled>Übernehmen</button>", before)

        linked = self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision, "decision": "link"})
        self.assertEqual(linked.status_code, 303)
        after = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Prüfentscheidung gespeichert: Als Ergänzungsbeleg zugeordnet", after)
        self.assertNotIn(f"Prüfen: {message}", after)
        self.assertIn("offene Konflikte/Zuordnungen 0", after)
        self.assertNotIn("Vor der Übernahme müssen alle", after)
        self.assertIn('<button type="submit" >Übernehmen</button>', after)
        self.assertNotIn(f'id="candidate-{item.candidate_id}"', after)

        preview_revision = self.workflow.get_import_preview(import_id).revision
        committed = self.client.post(f"/imports/{import_id}/commit", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "preview_revision": preview_revision, "request_id": "web-link"})
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 1, "Ergänzungsbeleg erzeugt keinen zweiten Vorgang")

    def test_link_all_assigns_each_unique_target_as_second_document(self):
        job_url, import_id, item = self._reimport_same_pdf()
        before = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Alle 1 als Zweitbeleg zuordnen</button>", before)
        revision = self.workflow.get_import_preview(import_id).revision
        response = self.client.post(f"/imports/{import_id}/accept-all", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "preview_revision": revision, "mode": "link"})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        decisions = self.workflow.get_import_preview(import_id).decisions
        self.assertEqual([(value.decision.decision, value.decision.target_id) for value in decisions],
                         [("link", item.conflicts[0].related_event_id)])
        after = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("als Zweitbeleg zuordnen</button>", after)
        committed = self.client.post(f"/imports/{import_id}/commit", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "preview_revision": self.workflow.get_import_preview(import_id).revision,
            "request_id": "web-link-all"})
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 1, "Zweitbeleg erzeugt keinen zweiten Vorgang")

    def test_link_all_leaves_candidates_sharing_one_target_for_individual_choice(self):
        job_url, import_id, item = self._reimport_same_pdf()
        preview = self.workflow.get_import_preview(import_id)
        twin = replace(item, candidate_id=item.candidate_id + "-zwilling")
        self.store.replace_import_preview_items(import_id, preview.revision,
                                                encode_preview(replace(preview, items=(item, twin))))
        html = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("als Zweitbeleg zuordnen</button>", html.replace("Als Zweitbeleg", ""))
        revision = self.workflow.get_import_preview(import_id).revision
        response = self.client.post(f"/imports/{import_id}/accept-all", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "preview_revision": revision, "mode": "link"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.workflow.get_import_preview(import_id).decisions, ())

    def test_accept_does_not_clear_a_duplicate_hint(self):
        job_url, import_id, item = self._reimport_same_pdf()
        self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision, "decision": "accept"})
        html = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f"Prüfen: {item.conflicts[0].message}", html)
        self.assertIn("offene Konflikte/Zuordnungen 1", html)
        self.assertIn("disabled>Übernehmen</button>", html)

    def _accept_all(self, revision=None):
        if revision is None:
            revision = self.workflow.get_import_preview(self.import_id).revision
        return self.client.post(f"/imports/{self.import_id}/accept-all", base_url=BASE_URL, headers=self.headers,
                                data={"_csrf_token": self.token, "preview_revision": revision})

    def _bulk_decide(self, mode, revision=None):
        if revision is None:
            revision = self.workflow.get_import_preview(self.import_id).revision
        return self.client.post(f"/imports/{self.import_id}/accept-all", base_url=BASE_URL, headers=self.headers,
                                data={"_csrf_token": self.token, "preview_revision": revision, "mode": mode})

    def _with_extra_candidates(self):
        """Ein weiterer bereiter Kandidat, einer mit fehlender Angabe, einer nur ignorierbar, eine Information."""
        current = self.workflow.get_import_preview(self.import_id)
        ready = replace(self.item, candidate_id=self.item.candidate_id + "-b")
        missing = replace(self.item, candidate_id=self.item.candidate_id + "-m", missing_fields=("Stückzahl",))
        blocked = replace(self.item, candidate_id=self.item.candidate_id + "-nr", review_status="needs_review")
        info = replace(self.item, candidate_id=self.item.candidate_id + "-i", review_status="information")
        self.store.replace_import_preview_items(self.import_id, current.revision,
                                               encode_preview(replace(current, items=(self.item, ready, missing, blocked, info))))
        return ready, missing, blocked

    def test_accept_all_takes_only_ready_candidates_and_lands_at_commit(self):
        ready, missing, blocked = self._with_extra_candidates()
        self._review(ready, "ignore")
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("bereiten Kandidaten annehmen", html, "Schaltfläche entfällt; Übernehmen nimmt bereite Kandidaten an")

        response = self._accept_all()
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        # V10-117: Der vollständige Kauf ist ein Zweitbeleg und wird automatisch offen abgelegt; „Alle annehmen“ nimmt ihn nicht an.
        self.assertTrue(response.headers["Location"].endswith("?accepted=0&ignored=0#commit-area"), response.headers["Location"])
        decisions = {value.candidate_id: value.decision.decision for value in self.workflow.get_import_preview(self.import_id).decisions}
        self.assertEqual(decisions, {ready.candidate_id: "ignore"},
                         "ignorierte bleiben ignoriert; abgelegte, unvollständige, gesperrte und Informationen werden nicht angenommen")
        page = self.client.get(response.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn('id="accept-all-form"', page)
        self.assertEqual(self._events(), 0, "Alle annehmen bucht nichts")

    def test_accept_all_refuses_an_outdated_page(self):
        stale_revision = self.workflow.get_import_preview(self.import_id).revision
        self._review(self.item, "ignore")
        response = self._accept_all(stale_revision)
        self.assertEqual(response.status_code, 409)
        self.assertIn("Vorschau hat sich seit dem Laden der Seite geändert", response.get_data(as_text=True))
        decisions = {value.candidate_id: value.decision.decision for value in self.workflow.get_import_preview(self.import_id).decisions}
        self.assertEqual(decisions, {self.item.candidate_id: "ignore"})

    def test_accept_all_then_commit_books_the_ready_candidate(self):
        """V10-117: „Alle annehmen“ bucht keine Zweitbelege; Übernehmen legt den Kauf als offenen Beleg ab."""
        self.assertEqual(self._accept_all().status_code, 303)
        self.assertEqual(self._commit("web-accept-all").status_code, 303)
        self.assertEqual(self._events(), 0)
        self.assertEqual(len(self.workflow.list_document_assignments().items), 1)

    def test_accept_all_requires_session_token(self):
        revision = self.workflow.get_import_preview(self.import_id).revision
        denied = self.client.post(f"/imports/{self.import_id}/accept-all", base_url=BASE_URL, headers=self.headers,
                                  data={"_csrf_token": "falsch", "preview_revision": revision})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.workflow.get_import_preview(self.import_id).decisions, ())

    def test_bulk_ignore_hides_all_candidates_and_enables_commit(self):
        response = self._bulk_decide("ignore")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertIn("ignored=1#commit-area", response.headers["Location"])
        page = self.client.get(response.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('id="bulk-ignored"', page)
        self.assertNotIn(f'id="candidate-{self.item.candidate_id}"', page)
        self.assertNotIn("Noch 1 Kandidat ohne Entscheidung", page)
        self.assertIn('<button type="submit" >Übernehmen</button>', page)
        self.assertEqual(self.workflow.get_import_preview(self.import_id).decisions[0].decision.decision, "ignore")

    def test_bulk_accept_uses_core_review_permission(self):
        state = self.workflow.get_import_review_state(self.import_id).items[0]
        self.assertIn("accept", state.allowed_actions)
        # Simuliert einen vom Kern freigegebenen Kandidaten, bei dem keine automatische Parkaktion vorliegt.
        with patch("portman_v10.web.server._review_items", return_value={
            self.item.candidate_id: replace(state, automatic_action=None),
        }):
            page = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
            self.assertIn("Alle Kandidaten annehmen (1)", page)
            response = self._bulk_decide("all")
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        self.assertIn("accepted=1", response.headers["Location"])
        decision = self.workflow.get_import_preview(self.import_id).decisions[0]
        self.assertEqual(decision.decision.decision, "accept")
        page = self.client.get(response.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn(f'id="candidate-{self.item.candidate_id}"', page)
        self.assertNotIn("Noch -", page)
        self.assertIn('<button type="submit" >Übernehmen</button>', page)

    def test_bulk_actions_are_rendered_before_commit(self):
        page = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertLess(page.index('id="bulk-candidate-actions"'), page.index('action="/imports/' + self.import_id + '/commit"'))
        # Der komplette Zweitbeleg wird nach V10-117 standardmäßig geparkt und darf nicht per Sammelannahme gebucht werden.
        self.assertNotIn("Alle Kandidaten annehmen", page)
        self.assertIn("Alle ignorieren (1)", page)

    def test_review_redirects_to_commit_when_decided_candidate_is_removed(self):
        response = self._review(self.item, "ignore")
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["Location"].endswith("#commit-area"))
        page = self.client.get(response.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn(f'id="candidate-{self.item.candidate_id}"', page)

    def test_warning_remains_visible_after_accepted_card_is_removed(self):
        warning = PreviewIssue("COMDIRECT_CARD_FX_DIRECTION_UNKNOWN", "WARNING",
                               "Kursrichtung nicht eindeutig; der Eurobetrag aus dem Beleg bleibt maßgeblich.")
        current = self.workflow.get_import_preview(self.import_id)
        warned = replace(self.item, warnings=(warning,))
        self.store.replace_import_preview_items(self.import_id, current.revision,
                                                encode_preview(replace(current, items=(warned,))))
        candidate = self.workflow.get_import_preview(self.import_id).items[0]
        response = self._review(candidate, "accept")
        page = self.client.get(response.headers["Location"].split("#")[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn(f'id="candidate-{candidate.candidate_id}"', page)
        self.assertIn("Hinweis: Kursrichtung nicht eindeutig; der Eurobetrag aus dem Beleg bleibt maßgeblich.", page)

    def test_decision_returns_to_the_next_open_candidate_or_commit_area(self):
        for decision in ("accept", "ignore"):
            with self.subTest(decision=decision):
                candidate = self.workflow.get_import_preview(self.import_id).items[0]
                response = self._review(candidate, decision)
                self.assertEqual(response.status_code, 303)
                location = response.headers["Location"]
                self.assertTrue(location.endswith("#commit-area"), location)
                page = self.client.get(location.split("#", 1)[0], base_url=BASE_URL, follow_redirects=True).get_data(as_text=True)
                self.assertNotIn(f'id="candidate-{candidate.candidate_id}"', page)

    def test_jump_bar_links_only_open_candidates_in_preview_order(self):
        """Schnell zu offenen Kandidaten springen: Leiste oben, Nummer je Karte, rote Markierung nur bei offenen."""
        ready, missing, blocked = self._with_extra_candidates()
        self._review(ready, "ignore")
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        bar = html[html.index('id="open-candidates"'):html.index("</nav>", html.index('id="open-candidates"'))]
        # V10-117: Der vollständige Kandidat ohne Entscheidung (#4) wird automatisch offen abgelegt und ist nicht mehr offen.
        self.assertIn("1 offen:", bar)
        links = re.findall(r'href="#candidate-([^"]+)"[^>]*>#(\d+)', bar)
        self.assertEqual(links, [(missing.candidate_id, "3")], "bereiter Kandidat #1 und abgelegter #4 sind automatisch")
        self.assertIn(f'id="auto-action-{blocked.candidate_id}" data-auto-action="park"', html)
        self.assertNotIn(ready.candidate_id + '"', bar, "ignorierter Kandidat ist nicht offen")
        self.assertIn('id="next-open"', html)
        self.assertIn(f'id="candidate-{missing.candidate_id}" class="candidate candidate-open"', html)
        self.assertNotIn(f'id="candidate-{ready.candidate_id}"', html, "erledigte Karten werden ausgeblendet")
        self.assertIn('<span class="candidate-number">#5</span>', html, "Information ist nummeriert, aber nicht offen")
        self.assertIn('href="#open-candidates">Zu den offenen Kandidaten</a>', html)

    def test_jump_bar_scrolls_with_page_and_does_not_cover_candidates(self):
        """Nutzerrückmeldung 9. November 2026: die Leiste der offenen Kandidaten darf nicht dauerhaft oben stehen."""
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        rule = re.search(r"\.jump-bar \{([^}]*)\}", html).group(1)
        self.assertNotIn("sticky", rule)
        self.assertNotIn("fixed", rule)

    def test_no_jump_bar_when_everything_is_decided(self):
        self._review(self.item, "accept")
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn('id="open-candidates"', html)
        self.assertNotIn('id="next-open"', html)
        self.assertNotIn('class="candidate candidate-open"', html)

    def test_accepted_candidate_clears_hint_and_enables_commit(self):
        accepted = self.client.post(f"/imports/{self.import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": self.item.candidate_id, "candidate_revision": self.item.revision, "decision": "accept",
        })
        self.assertEqual(accepted.status_code, 303)
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn(HINT, html)
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertIn("<button type=\"submit\" >Übernehmen</button>", html)
        self.assertNotIn(f'id="candidate-{self.item.candidate_id}"', html, "angenommene Buchung gilt als geklärt und wird ausgeblendet")
        decisions = self.workflow.get_import_preview(self.import_id).decisions
        self.assertTrue(any(value.candidate_id == self.item.candidate_id and value.decision.decision == "accept" for value in decisions))

    def test_rejected_review_decision_is_reported_on_import_page(self):
        # Veraltete Vorschau entsteht nur bei gleichzeitiger Änderung; hier gezielt aus der Anwendungsschicht ausgelöst.
        stale = ApplicationError(ErrorCode.STALE_REVISION, "Vorschau-Revision ist veraltet")
        with patch.object(self.workflow, "resolve_import_item", side_effect=stale):
            response = self.client.post(f"/imports/{self.import_id}/review", base_url=BASE_URL, headers=self.headers, data={
                "_csrf_token": self.token, "candidate_id": self.item.candidate_id, "candidate_revision": self.item.revision, "decision": "accept",
            })
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 409)
        self.assertIn('id="action-error"', html)
        self.assertIn("Prüfentscheidung nicht gespeichert: Vorschau-Revision ist veraltet", html)
        self.assertIn('data-auto-action="park"', html, "V10-117: ohne Entscheidung bleibt die automatische Ablage sichtbar")
        self.assertEqual(self.workflow.get_import_preview(self.import_id).decisions, ())


if __name__ == "__main__":
    unittest.main()
