from dataclasses import replace
from datetime import date
import unittest

from portman_v10.application.contracts import Conflict, ErrorCode, PreviewBalanceCheck, PreviewEvidence
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.preview_codec import encode_preview
from test_web_import_decisions import BASE_URL, ImportDecisionFeedbackTests


class WebPreviewChecksTests(unittest.TestCase):
    """V10-50 Saldenprüfung und V10-51 ausdrückliche Zielauswahl in der Importvorschau (nur Anzeige und Weitergabe)."""

    setUp = ImportDecisionFeedbackTests.setUp
    _events = ImportDecisionFeedbackTests._events
    _commit = ImportDecisionFeedbackTests._commit
    _review = ImportDecisionFeedbackTests._review
    _reimport_same_pdf = ImportDecisionFeedbackTests._reimport_same_pdf

    def _store_item(self, import_id, item, *more):
        preview = self.workflow.get_import_preview(import_id)
        self.store.replace_import_preview_items(import_id, preview.revision, encode_preview(replace(preview, items=(item, *more))))
        return self.workflow.get_import_preview(import_id).items[0]

    def _link(self, import_id, item, target=None):
        data = {"_csrf_token": self.token, "candidate_id": item.candidate_id, "candidate_revision": item.revision, "decision": "link"}
        if target is not None:
            data["target_id"] = target
        return self.client.post(f"/imports/{import_id}/review", base_url=BASE_URL, headers=self.headers, data=data)

    def test_single_target_is_shown_with_booking_data_and_passed_explicitly(self):
        job_url, import_id, item = self._reimport_same_pdf()
        target = item.conflicts[0].related_event_id
        html = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f'name="target_id" value="{target}"', html)
        choice = html[html.index('class="link-target"'):html.index("</p>", html.index('class="link-target"'))]
        self.assertIn(f'href="/transactions/{target}"', choice)
        self.assertIn("Kauf", choice)
        self.assertIn("-126.5 EUR", choice)
        self.assertEqual(self._link(import_id, item, target).status_code, 303)
        after = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        # Entschiedene Kandidaten verlassen die offene Liste; die Rückmeldung bestätigt die Zuordnung.
        self.assertIn("Prüfentscheidung gespeichert: Als Ergänzungsbeleg zugeordnet", after)
        self.assertIn('id="decided-summary"', after)
        self.assertEqual(self.workflow.get_import_preview(import_id).decisions[0].decision.target_id, target)

    def test_several_targets_require_an_explicit_choice(self):
        job_url, import_id, item = self._reimport_same_pdf()
        first = item.conflicts[0].related_event_id
        second = Conflict(ErrorCode.POSSIBLE_DUPLICATE, "Weitere gleiche Geldposition vorhanden", item.candidate_id, "zweiter-vorgang")
        item = self._store_item(import_id, replace(item, conflicts=item.conflicts + (second,)))
        html = self.client.get(job_url, base_url=BASE_URL).get_data(as_text=True)
        fieldset = html[html.index(f'id="link-targets-{item.candidate_id}"'):html.index("</fieldset>")]
        self.assertEqual(fieldset.count('type="radio"'), 2)
        self.assertNotIn("checked", fieldset, "keine Vorauswahl")
        self.assertIn("Vorgang zweiter-", fieldset, "unbekanntes Ziel bleibt ohne erfundene Angaben")
        self.assertIn("Prüfen: 2 mögliche Zielbuchungen", html)

        missing = self._link(import_id, item)
        self.assertEqual(missing.status_code, 400)
        self.assertIn("bitte genau eine auswählen", missing.get_data(as_text=True))
        foreign = self._link(import_id, item, "fremder-vorgang")
        self.assertEqual(foreign.status_code, 400)
        self.assertIn("gehört nicht zu diesem Kandidaten", foreign.get_data(as_text=True))
        self.assertEqual(self.workflow.get_import_preview(import_id).decisions, ())

        self.assertEqual(self._link(import_id, item, first).status_code, 303)
        self.assertEqual(self.workflow.get_import_preview(import_id).decisions[0].decision.target_id, first)

    def test_balance_checks_are_not_shown_in_import_preview(self):
        """Nutzerentscheidung 10. November 2026: Saldenprüfung beim Import nicht anzeigen (Kern liefert sie weiter)."""
        evidence = (PreviewEvidence("e1", 2, "closing_balance", "Neuer Saldo 1.000,00", None),)
        checks = (
            PreviewBalanceCheck("closing", "mismatch", None, date(2026, 6, 30), ExactValue("1000"), ExactValue("990.5"), "EUR",
                                "Endsaldo weicht um 9.5 EUR vom Bestandsindex ab", evidence),
        )
        carrier = replace(self.item, candidate_id=f"{self.item.document_id}:balance:1", review_status="information",
                          kind="information", movements=(), balance_checks=checks)
        self._store_item(self.import_id, replace(self.item, balance_checks=checks), carrier)
        html = self.client.get(self.job_url, base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f'id="candidate-{self.item.candidate_id}"', html, "Buchung bleibt sichtbar")
        for hidden in ("Saldenprüfung", "document-balances", "balance-checks", "balance-reference", "990.5",
                       f'id="candidate-{carrier.candidate_id}"'):
            self.assertNotIn(hidden, html)


if __name__ == "__main__":
    unittest.main()
