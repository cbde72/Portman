from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, Conflict, ErrorCode, InstrumentInput, Search
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.preview_codec import encode_preview
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
from test_web_import_decisions import PURCHASE_TEXT

BASE_URL = "http://127.0.0.1:8765"
REPORT = ("comdirect\nFinanzreport Nr. 124 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n"
          "01.07.2026 01.07.2026 Habenzinsen +10,00\n01.07.2026 01.07.2026 Kartenzahlung -2,50\nNeuer Saldo 01.07.2026 107,50")
OVERLAP = "comdirect\nFinanzreport Nr. 125 per 01.07.2026\nGirokonto DE00000000000000000001\n01.07.2026 01.07.2026 Habenzinsen +10,00"
OVERLAP_WITH_SALDO = ("comdirect\nFinanzreport Nr. 125 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 100,00\n"
                      "01.07.2026 01.07.2026 Habenzinsen +10,00\nNeuer Saldo 01.07.2026 110,00")
PURCHASE_REPORT = ("comdirect\nFinanzreport Nr. 126 per 01.07.2026\nGirokonto DE00000000000000000001\nAlter Saldo 01.06.2026 200,00\n"
                   "01.07.2026 01.07.2026 Wertpapierkauf -126,50\nNeuer Saldo 01.07.2026 73,50")
UNMATCHED_BUTTON = 'value="accept_unmatched"'


class WebFinanzreportTests(unittest.TestCase):
    """Referenzlose Reportzeilen laut Schnittstelle.md: Kein Treffer → automatische Neuanlage, einziger exakter Treffer →
    automatische Zuordnung beim Commit; mögliche/mehrere Treffer und unvollständige Zeilen bleiben prüfpflichtig."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR",
                                                         identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()
        home = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        self.token = re.search(r'name="_csrf_token" value="([^"]+)"', home).group(1)
        self.headers = {"Origin": BASE_URL, "Referer": f"{BASE_URL}/jobs/x"}

    def _upload(self, text, name):
        response = self.client.post("/imports", data={"_csrf_token": self.token, "pdf": (BytesIO(make_text_pdf(text)), name)},
                                    content_type="multipart/form-data", base_url=BASE_URL, headers={"Origin": BASE_URL})
        job_url = response.headers["Location"]
        import_id = self.workflow.wait(job_url.rsplit("/", 1)[-1], timeout=15).import_id
        return job_url, import_id

    def _page(self, job_url):
        return self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)

    def _review(self, import_id, item, decision):
        return self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision, "decision": decision})

    def _commit(self, import_id, request_id):
        revision = self.workflow.get_import_preview(import_id).revision
        return self.client.post(f"/imports/{import_id}/commit", base_url=BASE_URL, headers=self.headers,
                                data={"_csrf_token": self.token, "preview_revision": revision, "request_id": request_id})

    def _events(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT COUNT(*) FROM events WHERE kind<>'opening_balance'").fetchone()[0]
        finally:
            connection.close()

    def test_no_match_rows_are_shown_as_automatic_and_booked_on_commit(self):
        job_url, import_id = self._upload(REPORT, "finanzreport.pdf")
        items = self.workflow.get_import_preview(import_id).items
        self.assertEqual(len(items), 2)
        html = self._page(job_url)
        self.assertEqual(html.count('data-auto-action="create"'), 2)
        self.assertIn("wird beim Übernehmen automatisch als neue Buchung angelegt", html)
        self.assertNotIn(UNMATCHED_BUTTON, html, "automatische Neuanlage braucht keine eigene Entscheidung")
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertNotIn("Prüfen: Kein Treffer", html, "Hinweis steht bei der automatischen Aktion, nicht als Prüfpunkt")
        self.assertNotIn("Prüfen: Bankreferenz fehlt", html)
        self.assertEqual(html.count("Ignorieren (nicht buchen)</button>"), 2, "Ignorieren bleibt möglich")
        self.assertIn("offene Konflikte/Zuordnungen 0", html)
        self.assertIn('<button type="submit" >Übernehmen</button>', html)
        self.assertEqual(self._events(), 0, "Vorschau bucht noch nichts")

        committed = self._commit(import_id, "web-finanzreport")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 2)

    def test_ignored_no_match_row_is_not_booked(self):
        job_url, import_id = self._upload(REPORT, "finanzreport.pdf")
        items = self.workflow.get_import_preview(import_id).items
        self.assertEqual(self._review(import_id, items[0], "ignore").status_code, 303)
        html = self._page(job_url)
        self.assertEqual(html.count('data-auto-action="create"'), 1)
        self.assertNotIn("Alle 2 referenzlosen Reportzeilen", html)
        self.assertEqual(self._commit(import_id, "web-finanzreport-ignore").status_code, 303)
        self.assertEqual(self._events(), 1)

    def _book_purchase(self):
        """Echter comdirect-Kaufbeleg, wie in test_web_import_decisions vervollständigt und übernommen."""
        self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect", reference_account_id=self.cash.account_id,
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        _, import_id = self._upload(PURCHASE_TEXT, "kauf.pdf")
        preview = self.workflow.get_import_preview(import_id)
        item = replace(preview.items[0], review_status="complete_candidate", missing_fields=(), missing_codes=(), warnings=(), conflicts=())
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(item,))))
        self.assertEqual(self._review(import_id, self.workflow.get_import_preview(import_id).items[0], "accept").status_code, 303)
        self.assertEqual(self._commit(import_id, "web-kauf").status_code, 303)
        self.assertEqual(self._events(), 1)

    def test_single_exact_match_to_purchase_is_shown_as_automatic_link(self):
        self._book_purchase()
        job_url, report = self._upload(PURCHASE_REPORT, "finanzreport-kauf.pdf")
        item = self.workflow.get_import_preview(report).items[0]
        self.assertEqual(len(item.conflicts), 1)
        html = self._page(job_url)
        self.assertIn('data-auto-action="link"', html)
        self.assertIn("automatisch als Zweitbeleg zugeordnet zu 2026-07-01 · Kauf · -126.5 EUR", html)
        self.assertNotIn(UNMATCHED_BUTTON, html)
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertNotIn("Prüfen: Gleiche belegte Geldbewegung", html, "Hinweis steht bei der automatischen Aktion")
        self.assertIn('<button type="submit" >Übernehmen</button>', html)

        refused = self._review(report, item, "accept_unmatched")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("nicht neu buchen", refused.get_data(as_text=True))

        committed = self._commit(report, "web-auto-link")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 1, "Reportzeile ergänzt den Kauf, keine zweite Buchung")

    def test_ambiguous_existing_booking_is_ignored_automatically_and_stays_visible(self):
        """V10-355: gleiche oder mehrdeutige vorhandene Buchung → automatisch ignoriert, ohne Rückfrage."""
        self._book_purchase()
        job_url, import_id = self._upload(PURCHASE_REPORT, "finanzreport-mehrdeutig.pdf")
        preview = self.workflow.get_import_preview(import_id)
        item, = preview.items
        ambiguous = replace(item, disposition="conflict", conflicts=(replace(
            item.conflicts[0], code=ErrorCode.SOURCE_CONFLICT, message="Möglicher Treffer; bitte fachlich prüfen."),))
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(ambiguous,))))
        html = self._page(job_url)
        self.assertIn('data-auto-action="ignore"', html)
        self.assertIn("Eine gleiche oder mehrdeutige Buchung ist bereits vorhanden", html)
        self.assertIn("Hinweis: Möglicher Treffer; bitte fachlich prüfen.", html)
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertNotIn(UNMATCHED_BUTTON, html)
        self.assertIn('<button type="submit" >Übernehmen</button>', html)

        committed = self._commit(import_id, "web-auto-ignore")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 1)
        self.assertIn("Ignoriert – nicht gebucht.", self._page(job_url))

    def test_baader_settlement_can_only_be_linked_as_second_document(self):
        """V10-31: Baader-Abrechnung (erwartetes Settlement) nur als Zweitbeleg; Vorschau wie vom Kern geliefert nachgestellt."""
        self._book_purchase()
        target = self.store.search_transactions(Search()).items[0].event_id
        job_url, import_id = self._upload(PURCHASE_REPORT, "baader.pdf")
        preview = self.workflow.get_import_preview(import_id)
        baader = replace(preview.items[0], plugin_id="baader.pdf", handler_id="wertpapierabrechnung", kind="BUY", suggested_kind="BUY",
                         review_status="needs_review", warnings=(), missing_fields=("Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht",),
                         missing_codes=("CASH_EXPECTED_ONLY",),
                         conflicts=(Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Gleiche tatsächliche Kontobewegung gefunden; Baader-Handelsbeleg als "
                                             "Zweitbeleg ausdrücklich zuordnen", preview.items[0].candidate_id, target),))
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(baader,))))
        item = self.workflow.get_import_preview(import_id).items[0]
        html = self._page(job_url)
        self.assertIn("Baader-Abrechnung:", html)
        self.assertIn("Baader-Abrechnung nur als Zweitbeleg", html)
        self.assertIn(f'name="target_id" value="{target}"', html)
        self.assertIn('value="link" type="submit">Als Zweitbeleg zuordnen', html)
        self.assertNotIn('value="accept" type="submit"', html)
        self.assertNotIn("data-auto-action", html, "Baader wird nie automatisch zugeordnet")
        self.assertIn("disabled>Übernehmen</button>", html)

        refused = self._review(import_id, item, "accept")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("nur als Zweitbeleg", refused.get_data(as_text=True))
        linked = self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data={
            "_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision,
            "decision": "link", "target_id": target})
        self.assertEqual(linked.status_code, 303, linked.get_data(as_text=True))
        html = self._page(job_url)
        self.assertIn("Als Ergänzungsbeleg zugeordnet: 2026-07-01 · Kauf", html)
        self.assertNotIn("Prüfen: Geldbewegung ist nur erwartet", html)
        # V10-99: Ob die Zuordnung die Übernahme freigibt, entscheidet der Kern-Reviewzustand; die Oberfläche folgt ihm.
        state = self.workflow.get_import_review_state(import_id)
        self.assertEqual("offene Konflikte/Zuordnungen 0" in html, all(value.resolved for value in state.items))
        self.assertEqual("disabled>Übernehmen</button>" in html, not state.commit_ready)

    def test_report_to_report_follows_core_review_state(self):
        """V10-99: Report → Report – die GUI zeigt genau die automatische Aktion, die der Kern für den Commit meldet."""
        _, first = self._upload(REPORT, "finanzreport.pdf")
        self.assertEqual(self._commit(first, "web-first").status_code, 303)
        job_url, second = self._upload(OVERLAP_WITH_SALDO, "finanzreport-125.pdf")
        state = self.workflow.get_import_review_state(second)
        html = self._page(job_url)
        for item in state.items:
            if item.automatic_action:
                self.assertIn(f'data-auto-action="{item.automatic_action}"', html)
        if not any(item.automatic_action for item in state.items):
            self.assertNotIn("data-auto-action", html)
        self.assertEqual("disabled>Übernehmen</button>" in html, not state.commit_ready)
        self.assertEqual(self._events(), 2)

    def test_exact_cash_booking_match_shows_core_automatic_link(self):
        """V10-99/V10-12: Exakter Treffer auf eine reine Geldbuchung – die GUI zeigt die automatische Aktion aus dem Kern."""
        _, first = self._upload(REPORT, "finanzreport.pdf")
        self.assertEqual(self._commit(first, "web-first").status_code, 303)
        job_url, second = self._upload(OVERLAP, "finanzreport-125.pdf")
        state = self.workflow.get_import_review_state(second).items[0]
        self.assertEqual(state.automatic_action, "link")
        html = self._page(job_url)
        self.assertIn('data-auto-action="link"', html)
        self.assertNotIn("Entscheidung fehlt", html)
        self.assertNotIn("disabled>Übernehmen</button>", html)
        self.assertEqual(self._commit(second, "web-auto-link").status_code, 303)
        self.assertEqual(self._events(), 2, "verknüpft statt neu gebucht")

    def test_row_without_cash_account_is_not_automatic_and_blocks_commit(self):
        job_url, import_id = self._upload(REPORT, "finanzreport.pdf")
        preview = self.workflow.get_import_preview(import_id)
        unassigned = replace(preview.items[0], movements=(replace(preview.items[0].movements[0], account_id=None, account_assignment="unresolved"),))
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(unassigned, preview.items[1]))))
        html = self._page(job_url)
        self.assertEqual(html.count('data-auto-action="create"'), 1, "nur die zugeordnete Zeile wird automatisch gebucht")
        self.assertIn("Geldkonto nicht zugeordnet", html)
        self.assertIn("Entscheidung fehlt", html)
        self.assertIn("disabled>Übernehmen</button>", html)
        refused = self._review(import_id, self.workflow.get_import_preview(import_id).items[0], "accept_unmatched")
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(self.workflow.get_import_preview(import_id).decisions, ())

    def test_document_wide_parser_messages_are_shown_once_and_card_keeps_one_check(self):
        """Nutzerrückmeldung 9. November 2026: Belegmeldungen ohne Buchungsbezug nicht an jeder Karte wiederholen (V10-82)."""
        job_url, import_id = self._upload(REPORT.replace("Neuer Saldo 01.07.2026 107,50", "Neuer Saldo 01.07.2026 999,00"), "finanzreport.pdf")
        items = self.workflow.get_import_preview(import_id).items
        self.assertEqual(len(items), 2)
        self.assertTrue(all(any(value.code == "BALANCE_MISMATCH" for value in item.warnings) for item in items), "Kern hängt die Meldung an jede Zeile")
        html = self._page(job_url)
        block = html[html.index('id="document-warnings-1"'):html.index("</section>", html.index('id="document-warnings-1"'))]
        self.assertIn("ERROR/BALANCE_MISMATCH", block)
        self.assertIn("allen 2 Kandidaten", block)
        self.assertNotIn("Prüfen: Finanzreport balance is inconsistent", html)
        self.assertNotIn("Prüfen: Kein Treffer", html)
        self.assertNotIn("Prüfen: Bankreferenz fehlt", html)
        self.assertNotIn("Außer der fehlenden Bankreferenz", html)
        for item in items:
            card = html[html.index(f'id="candidate-{item.candidate_id}"'):html.index("<details>", html.index(f'id="candidate-{item.candidate_id}"'))]
            self.assertEqual(card.count('class="check-point"'), 1, card)
            self.assertIn("Entscheidung fehlt – Belegmeldungen", card)
            self.assertNotIn(UNMATCHED_BUTTON, card, "Sperrwirkung bleibt: keine Neuanlage bei Belegfehler")
        self.assertIn("disabled>Übernehmen</button>", html)
        self.assertEqual(self._events(), 0)

    def test_equal_rows_in_one_statement_offer_accept_and_book_each_accepted_row(self):
        # Nutzerauftrag 17. November 2026: „Annehmen (Beleg buchen)“ neben „Ignorieren“ bei gleichen Zeilen im selben Beleg.
        job_url, import_id = self._upload(OVERLAP, "gleiche-zeilen.pdf")
        preview = self.workflow.get_import_preview(import_id)
        parsed, = preview.items
        rows = tuple(replace(parsed, candidate_id=f"{parsed.candidate_id}-{index}", conflicts=(), disposition="new",
                             warnings=tuple(value for value in parsed.warnings if value.code != "FINANZREPORT_NO_MATCH"))
                     for index in range(2))
        classified = self.workflow._classify_candidates(rows, import_id)
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=classified)))

        html = self._page(job_url)
        self.assertEqual(html.count(">Annehmen (Beleg buchen)</button>"), 2)
        self.assertEqual(html.count("Ignorieren (nicht buchen)</button>"), 2)
        self.assertIn("Gleiche Zeile mehrfach in diesem Beleg, keine vorhandene Buchung gefunden", html)
        self.assertNotIn("Eine gleiche oder mehrdeutige Buchung ist bereits vorhanden", html)
        self.assertNotIn(">Als neue Buchung übernehmen (ohne Bankreferenz)</button>", html)

        first, second = self.workflow.get_import_preview(import_id).items
        self.assertEqual(self._review(import_id, first, "accept_unmatched").status_code, 303)
        self.assertEqual(self._review(import_id, self.workflow.get_import_preview(import_id).items[1], "accept_unmatched").status_code, 303)
        committed = self._commit(import_id, "web-gleiche-zeilen")
        self.assertEqual(committed.status_code, 303, committed.get_data(as_text=True))
        self.assertEqual(self._events(), 2, "jede angenommene Zeile ist eine eigene Buchung")

    def test_unmatched_is_refused_for_other_document_types(self):
        job_url, import_id = self._upload(REPORT, "finanzreport.pdf")
        preview = self.workflow.get_import_preview(import_id)
        other = replace(preview.items[0], plugin_id="user.comdirect-ertraege", handler_id="wertpapierkauf", kind="BUY")
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(other,))))
        self.assertNotIn(UNMATCHED_BUTTON, self._page(job_url))
        refused = self._review(import_id, self.workflow.get_import_preview(import_id).items[0], "accept_unmatched")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("nur für referenzlose Finanzreportzeilen", refused.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
