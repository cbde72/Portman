"""Belegzuordnung (V10-117): offene Belege anzeigen, Vorschlag zuordnen, verwerfen; Formularschutz und Revision greifen."""
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, ConflictDecision, DocumentUpload, ImportStart, InstrumentInput,
)
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/assignments"}
COMDIRECT_BUY = ("comdirect\nWertpapierkauf\nWertpapier-Bezeichnung WKN/ISIN\nIndexfonds 847451 DE0008474511\n"
                 "Stk. 1,000\nZu Ihren Lasten EUR 126,50\nIBAN DE00000000000000000001\nDepotnummer: 123456\nValuta 01.07.2026")
# Eine Reportzeile, zwei gleiche Kaufbelege: mehrdeutig, also keine Automatik, sondern Auswahl im Fenster.
REPORT = ("comdirect\nFinanzreport Nr. 160 per 03.07.2026\nGirokonto DE00000000000000000001\n"
          "Alter Saldo 30.06.2026 500,00\n02.07.2026 02.07.2026 Wertpapierkauf -126,50\nNeuer Saldo 03.07.2026 373,50")
TWIN_BUY = COMDIRECT_BUY.replace("Valuta 01.07.2026", "Valuta 01.07.2026\nReferenz: TWIN-0002")


class WebDocumentAssignmentTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.store.save_account(AccountInput("comdirect Giro", "cash", "checking", "comdirect", "EUR",
                                             identifiers=(AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),)), None)
        self.store.save_account(AccountInput("comdirect Depot", "position", "depot", "comdirect",
                                             identifiers=(AccountIdentifier("depot_number", "comdirect", "123456"),)), None)
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _import(self, text, name, decision=None):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        preview = self.workflow.get_import_preview(job.import_id)
        if decision:
            item = next(value for value in preview.items if value.movements)
            self.workflow.resolve_import_item(job.import_id, ConflictDecision(item.candidate_id, decision, candidate_revision=item.revision),
                                              preview.revision)
            preview = self.workflow.get_import_preview(job.import_id)
        return self.workflow.commit_import(CommitImport(job.import_id, preview.revision, f"web-{name}"))

    def _page(self, query=""):
        response = self.client.get("/assignments" + query, base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        return unescape(response.get_data(as_text=True))

    def _token(self, html):
        return re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)

    def test_open_document_lists_suggestion_and_assigns_only_on_confirmation(self):
        parked = self._import(COMDIRECT_BUY, "kauf.pdf")
        assignment_id, = parked.parked_assignment_ids
        html = self._page()
        self.assertIn(f'id="assignment-{assignment_id}"', html)
        self.assertIn("Keine Buchung im Zeitraum gefunden", html)
        self.assertIn('href="/transactions"', html, "Hauptbereich Buchungen mit dem Reiter Überträge")
        self.assertIn('href="/assignments"', html, "Navigation führt zur Belegzuordnung")

        twin_id, = self._import(TWIN_BUY, "kauf-zwilling.pdf").parked_assignment_ids
        booked = self._import(REPORT, "report.pdf", decision="accept_unmatched")
        event_id, = booked.created_event_ids
        self.assertEqual(booked.linked_event_ids, (), "zwei passende Belege: keine automatische Zuordnung")
        html = self._page()
        self.assertEqual(html.count(f'name="event_id" value="{event_id}"'), 2)
        self.assertIn("nahe", html)
        row = html[html.index(f'id="assignment-{assignment_id}"'):]
        revision = re.search(r'name="expected_revision" value="(\d+)"', row).group(1)
        self.assertEqual(self.workflow.list_document_assignments().items[0].status, "open", "Anzeige verknüpft nichts")

        without_token = self.client.post("/assignments/assign", data={"assignment_id": assignment_id, "event_id": event_id, "expected_revision": revision},
                                         base_url=BASE_URL, headers=HEADERS)
        self.assertEqual(without_token.status_code, 403)
        self.assertEqual(self.workflow.list_document_assignments().items[0].status, "open")

        token = self._token(html)
        stale = self.client.post("/assignments/assign", data={"_csrf_token": token, "assignment_id": assignment_id, "event_id": event_id,
                                                              "expected_revision": str(int(revision) + 1)},
                                 base_url=BASE_URL, headers=HEADERS)
        self.assertEqual(stale.status_code, 409)
        self.assertIn("neu geladen", unescape(stale.get_data(as_text=True)))

        confirmed = self.client.post("/assignments/assign", data={"_csrf_token": token, "assignment_id": assignment_id, "event_id": event_id,
                                                                  "expected_revision": revision},
                                     base_url=BASE_URL, headers=HEADERS)
        self.assertEqual(confirmed.status_code, 303, confirmed.get_data(as_text=True))
        followed = unescape(self.client.get(confirmed.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="assignment-confirmed"', followed)
        self.assertNotIn(f'id="assignment-{assignment_id}"', followed)
        self.assertIn(f'id="assignment-{twin_id}"', followed, "der zweite Beleg bleibt offen")
        event = self.store.load_event(event_id)
        self.assertEqual((event.event.kind, len(event.positions), len(event.document_ids)), ("BUY", 2, 2))
        assigned = self._page("?status=assigned")
        self.assertIn(f'href="/transactions/{event_id}"', assigned)

    def test_assigned_tab_releases_selected_or_all_assignments_with_checkboxes(self):
        """V10-126: „Zugeordnet“ zeigt Auswahlfelder; gewählte oder alle Zuordnungen werden aufgelöst, Belege wieder offen."""
        first_id, = self._import(COMDIRECT_BUY, "kauf-a.pdf").parked_assignment_ids
        second_id, = self._import(TWIN_BUY, "kauf-b.pdf").parked_assignment_ids
        two_rows = REPORT.replace("02.07.2026 02.07.2026 Wertpapierkauf -126,50",
                                  "02.07.2026 02.07.2026 Wertpapierkauf -126,50\n04.07.2026 04.07.2026 Wertpapierkauf -126,50"
                                  ).replace("373,50", "247,00").replace("03.07.2026", "04.07.2026")
        events = self._import(two_rows, "report-zwei.pdf", decision="accept_unmatched").created_event_ids
        self.assertEqual(len(events), 2)
        from portman_v10.application.contracts import AssignDocument
        for assignment_id, event_id in zip((first_id, second_id), events):
            current = next(item for item in self.workflow.list_document_assignments().items if item.assignment_id == assignment_id)
            self.workflow.assign_document(AssignDocument(assignment_id, event_id, current.revision))

        html = self._page("?status=assigned")
        self.assertIn(f'name="assignment_id" value="{first_id}"', html)
        self.assertIn(f'name="assignment_id" value="{second_id}"', html)
        self.assertIn("Gewählte Zuordnungen auflösen", html)
        self.assertIn("Alle Zuordnungen auflösen", html)
        token = self._token(html)
        revision = re.search(r'name="data_revision" value="(\d+)"', html).group(1)

        no_token = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                    data={"mode": "selected", "assignment_id": first_id, "data_revision": revision})
        self.assertEqual(no_token.status_code, 403)
        empty = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                 data={"_csrf_token": token, "mode": "selected", "data_revision": revision})
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Keine Zuordnung ausgewählt", empty.get_data(as_text=True))
        self.assertEqual(len(self.workflow.list_document_assignments("assigned").items), 2, "ohne Token/Auswahl bleibt alles")

        released = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": token, "mode": "selected", "assignment_id": first_id, "data_revision": revision})
        self.assertEqual(released.status_code, 303)
        self.assertEqual({item.assignment_id for item in self.workflow.list_document_assignments().items}, {first_id})
        self.assertIn("1 Zuordnung aufgelöst", self._page("?status=assigned&released=1"))

        stale = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                 data={"_csrf_token": token, "mode": "all", "data_revision": revision})
        self.assertEqual(stale.status_code, 409, "veralteter Datenstand löst nichts")
        html = self._page("?status=assigned")
        revision = re.search(r'name="data_revision" value="(\d+)"', html).group(1)
        all_released = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                        data={"_csrf_token": token, "mode": "all", "data_revision": revision})
        self.assertEqual(all_released.status_code, 303)
        self.assertEqual(self.workflow.list_document_assignments("assigned").items, ())
        self.assertEqual({item.assignment_id for item in self.workflow.list_document_assignments().items}, {first_id, second_id})

    def test_automatic_assignments_have_their_own_tab_and_release_all_only_touches_them(self):
        """V10-126: „Auto Zuordnung“ zeigt automatisch verknüpfte Belege; „Alle automatischen …“ lässt manuelle stehen."""
        from portman_v10.application.contracts import AssignDocument

        from portman_v10.application.contracts import ReleaseDocumentAssignments

        auto_id, = self._import(COMDIRECT_BUY, "auto-kauf.pdf").parked_assignment_ids
        other_buy = COMDIRECT_BUY.replace("126,50", "99,00").replace("Valuta 01.07.2026", "Valuta 20.07.2026")
        manual_id, = self._import(other_buy, "manuell-kauf.pdf").parked_assignment_ids
        report = ("comdirect\nFinanzreport Nr. 170 per 20.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Wertpapierkauf -126,50\n"
                  "20.07.2026 20.07.2026 Wertpapierkauf -99,00\nNeuer Saldo 20.07.2026 274,50")
        self.assertEqual(len(self._import(report, "auto-report.pdf", decision="accept_unmatched").linked_event_ids), 2)
        self.assertEqual({item.assigned_by for item in self.workflow.list_document_assignments("assigned").items}, {"auto"})
        # Einen der beiden im Fenster neu zuordnen: gilt danach als manuell.
        page = self.workflow.list_document_assignments("assigned")
        target = next(item.assigned_event_id for item in page.items if item.assignment_id == manual_id)
        self.workflow.release_document_assignments(ReleaseDocumentAssignments(page.data_revision, (manual_id,)))
        reopened = next(item for item in self.workflow.list_document_assignments().items if item.assignment_id == manual_id)
        self.workflow.assign_document(AssignDocument(manual_id, target, reopened.revision))

        auto_html = self._page("?status=auto")
        self.assertIn("<strong>Auto Zuordnung</strong>", auto_html)
        self.assertIn(f'name="assignment_id" value="{auto_id}"', auto_html)
        self.assertNotIn(f'value="{manual_id}"', auto_html)
        manual_html = self._page("?status=assigned")
        self.assertIn(f'name="assignment_id" value="{manual_id}"', manual_html)
        self.assertNotIn(f'value="{auto_id}"', manual_html)

        revision = re.search(r'name="data_revision" value="(\d+)"', auto_html).group(1)
        response = self.client.post("/assignments/release", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": self._token(auto_html), "mode": "all", "tab": "auto", "data_revision": revision})
        self.assertEqual(response.status_code, 303)
        self.assertIn("status=auto", response.headers["Location"])
        self.assertEqual({item.assignment_id for item in self.workflow.list_document_assignments().items}, {auto_id})
        self.assertEqual([item.assignment_id for item in self.workflow.list_document_assignments("assigned").items], [manual_id])

    def test_refresh_button_runs_core_refresh_and_reports_counts(self):
        html = self._page()
        self.assertIn('id="refresh-assignments"', html)
        self.assertIn("Vorschläge aktualisieren", html)
        refused = self.client.post("/assignments/refresh", base_url=BASE_URL, headers=HEADERS, data={})
        self.assertEqual(refused.status_code, 403)
        done = self.client.post("/assignments/refresh", base_url=BASE_URL, headers=HEADERS, data={"_csrf_token": self._token(html)})
        self.assertEqual(done.status_code, 303)
        page = unescape(self.client.get(done.headers["Location"], base_url=BASE_URL).get_data(as_text=True))
        self.assertIn("Vorschläge aktualisiert: 0 Belege automatisch zugeordnet, 0 weiterhin offen", page)

    def test_dismiss_requires_token_and_marks_document_dismissed(self):
        parked = self._import(COMDIRECT_BUY, "kauf-verwerfen.pdf")
        assignment_id, = parked.parked_assignment_ids
        html = self._page()
        revision = re.search(r'name="expected_revision" value="(\d+)"', html).group(1)
        rejected = self.client.post("/assignments/dismiss", data={"assignment_id": assignment_id, "expected_revision": revision},
                                    base_url=BASE_URL, headers=HEADERS)
        self.assertEqual(rejected.status_code, 403)
        dismissed = self.client.post("/assignments/dismiss", data={"_csrf_token": self._token(html), "assignment_id": assignment_id,
                                                                   "expected_revision": revision},
                                     base_url=BASE_URL, headers=HEADERS)
        self.assertEqual(dismissed.status_code, 303)
        self.assertEqual(self.workflow.list_document_assignments("dismissed").items[0].assignment_id, assignment_id)
        self.assertIn('id="assignments-empty"', self._page())
        self.assertIn(f'id="assignment-{assignment_id}"', self._page("?status=dismissed"))


    def test_import_preview_preselects_report_booking_named_in_original_text(self):
        """V10-120: Ertragsgutschrift brutto 8,00; Reportbuchung netto 7,00 nennt Betrag und WKN: Ziel steht in der Vorschau fest."""
        report = ("comdirect\nFinanzreport Nr. 161 per 01.07.2026\nGirokonto DE00000000000000000001\n"
                  "Alter Saldo 30.06.2026 500,00\n01.07.2026 01.07.2026 Kupon 847451 Abr.Betrag Brutto 8,00 EUR +7,00\n"
                  "Neuer Saldo 01.07.2026 507,00")
        event_id, = self._import(report, "report-kupon.pdf", decision="accept_unmatched").created_event_ids
        income = ("comdirect\nAbrechnung Dividendengutschrift\nZu Ihren Gunsten EUR 8,00\n"
                  "Stk. 1,000 Fonds, WKN / ISIN: 847451 / DE0008474511\nIBAN DE00000000000000000001\nValuta 01.07.2026")
        uploaded = self.workflow.upload_document(DocumentUpload("ertrag.pdf", make_text_pdf(income)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 10)
        response = self.client.get(f"/imports/{job.import_id}", base_url=BASE_URL, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn(f'name="target_id" value="{event_id}"', html, "Zielbuchung ist ausgewählt")
        self.assertIn("Buchungstext-Treffer", html)
        self.assertIn("7 EUR", html)


if __name__ == "__main__":
    unittest.main()
