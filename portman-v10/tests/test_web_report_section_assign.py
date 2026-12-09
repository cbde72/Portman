from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, CommitImport, ErrorCode
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf
from web_duplicate_choice import follow_duplicate_choice

BASE_URL = "http://127.0.0.1:8765"
HEADERS = {"Origin": BASE_URL, "Referer": BASE_URL + "/"}
BLZ = "20041133"


def german_iban(account_number):
    """Synthetische, prüfziffernkorrekte IBAN aus BLZ und zehnstelliger Kontonummer."""
    bban = BLZ + account_number
    return f"DE{98 - int(bban + '131400') % 97:02d}{bban}"


GIRO_IBAN = german_iban("0123456700")
PLUS_IBAN = german_iban("0123456705")
OTHER_IBAN = german_iban("0765432105")
# Layout der Finanzreports um 2008: Kontonummer, BLZ und Giro-IBAN nur im Kopf, Abschnitte ohne eigene IBAN.
REPORT = f"""comdirect
Ihre Kontonummer: 1234567
Bankleitzahl: 200 411 33
IBAN: {" ".join(GIRO_IBAN[i:i + 4] for i in range(0, 22, 4))}
Finanzreport Nr. 5 per 02.06.2008
Kontoübersicht
Girokonto +90,00
Tagesgeld PLUS +1.050,00
Girokonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +100,00
Lastschrift Einzug 05.05.2008 05.05.2008 -10,00
SUPERMARKT
Neuer Saldo +90,00
Tagesgeld PLUS
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +1.000,00
Übertrag/Überweisung 08.05.2008 08.05.2008 +50,00
UEBERTRAG AUF TAGESGELD PLUS
Neuer Saldo +1.050,00
Verrechnungskonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +0,00
Übertrag/Überweisung 09.05.2008 09.05.2008 +20,00
UEBERTRAG AUF VERRECHNUNGSKONTO
Neuer Saldo +20,00"""
SETTLEMENT_IBAN = german_iban("0123456740")
DEPOT_REPORT = """comdirect
Finanzreport Nr. 7 per 31.01.2026
Depotnummer: 1234567
Depot
A1JX52 / Girosammelverwahrung
Muster ETF Welt
2,000 10,25 EUR 20,50
+0,00
15,00 +5,50
Depotgesamtwert 20,50 EUR"""


class WebReportSectionAssignTests(unittest.TestCase):
    """Historischer Finanzreport: Giro-IBAN aus Kontonummer/BLZ, Tagesgeldabschnitt per Vorschlag zuordnen und merken."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput(
            "Giro", "cash", "checking", "comdirect", "EUR", identifiers=(AccountIdentifier("iban", "comdirect", GIRO_IBAN),)), None)
        self.plus = self.store.save_account(AccountInput(
            "Tagesgeld PLUS-Konto", "cash", "savings", "comdirect", "EUR", identifiers=(AccountIdentifier("iban", "comdirect", PLUS_IBAN),)), None)
        self.other = self.store.save_account(AccountInput(
            "Fremdes Tagesgeld", "cash", "savings", "comdirect", "EUR", identifiers=(AccountIdentifier("iban", "comdirect", OTHER_IBAN),)), None)
        self.settlement = self.store.save_account(AccountInput(
            "Verrechnung", "cash", "settlement", "comdirect", "EUR",
            identifiers=(AccountIdentifier("iban", "comdirect", SETTLEMENT_IBAN),)), None)
        self.workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _csrf(self):
        html = self.client.get("/", base_url=BASE_URL).get_data(as_text=True)
        return re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)

    def _import(self, text=REPORT):
        response = self.client.post("/imports", base_url=BASE_URL, headers=HEADERS, content_type="multipart/form-data",
                                    data={"_csrf_token": self._csrf(), "pdf": (BytesIO(make_text_pdf(text)), "report.pdf")})
        response = follow_duplicate_choice(self.client, response, BASE_URL, HEADERS)
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        job = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], timeout=15)
        return job, response.headers["Location"]

    def _cash(self, job):
        movements = [movement for item in self.workflow.get_import_preview(job.import_id).items
                     for movement in item.movements if movement.movement_type == "cash"]
        return {str(movement.amount.text): movement for movement in movements}

    def test_section_suggested_assigned_remembered_and_reused(self):
        job, url = self._import()
        cash = self._cash(job)
        self.assertEqual((cash["-10"].account_id, cash["-10"].account_assignment), (self.giro.account_id, "exact_identifier"),
                         "Giro über die aus Kontonummer und BLZ gebildete IBAN zugeordnet")
        plus = cash["50"]
        self.assertIsNone(plus.account_id)
        self.assertEqual(plus.report_section, "1234567/Tagesgeld PLUS")
        self.assertEqual(plus.account_suggestions, (self.plus.account_id,), "nur gleiche Stammnummer und Kontoart")
        settlement = cash["20"]
        self.assertEqual((settlement.account_id, settlement.report_section), (None, "1234567/Verrechnungskonto"))
        self.assertEqual(settlement.account_suggestions, (self.settlement.account_id,), "Verrechnungskonto nur Unterart Verrechnung")

        html = unescape(self.client.get(url, base_url=BASE_URL).get_data(as_text=True))
        section = html[html.index('id="report-sections"'):]
        section = section[:section.index("</section>")]
        self.assertIn("Abschnitt <strong>Tagesgeld PLUS</strong> (Stammnummer 1234567, 1 Buchung", section)
        self.assertNotIn("<strong>Girokonto</strong>", section)
        self.assertIn(f'<option value="{self.plus.account_id}|{self.plus.revision}" selected>Vorschlag: Tagesgeld PLUS-Konto', section)
        self.assertIn(">Fremdes Tagesgeld", section)
        self.assertNotIn("Vorschlag: Fremdes", section)
        self.assertNotIn("Vorschlag: Giro", section)
        # Reihenfolge der Abschnitte folgt der Parserausgabe; gezielt das Formular des Abschnitts „Tagesgeld PLUS“ nehmen.
        plus_form = next(form for form in section.split("</form>") if "<strong>Tagesgeld PLUS</strong>" in form)
        candidate_id = re.search(r'name="candidate_id" value="([^"]+)"', plus_form).group(1)

        response = self.client.post(f"/imports/{job.import_id}/assign-section", base_url=BASE_URL, headers=HEADERS,
                                    data={"_csrf_token": self._csrf(), "candidate_id": candidate_id,
                                          "account": f"{self.plus.account_id}|{self.plus.revision}"})
        self.assertIn(response.status_code, (302, 303), response.get_data(as_text=True))
        identifiers = self.store.get_account(self.plus.account_id).identifiers
        self.assertIn(AccountIdentifier("report_section", "comdirect", "1234567/Tagesgeld PLUS"), identifiers)

        second, second_url = self._import()
        moved = self._cash(second)["50"]
        self.assertEqual((moved.account_id, moved.account_assignment), (self.plus.account_id, "exact_identifier"))
        self.assertEqual(moved.account_suggestions, ())
        second_html = unescape(self.client.get(second_url, base_url=BASE_URL).get_data(as_text=True))
        self.assertNotIn("<strong>Tagesgeld PLUS</strong>", second_html, "gemerkter Abschnitt erscheint nicht mehr")
        self.assertIn("<strong>Verrechnungskonto</strong>", second_html, "nicht bestätigter Abschnitt bleibt offen")

    def test_unknown_depot_number_suggests_depot_with_subaccount_variant(self):
        suggested = self.store.save_account(AccountInput(
            "Depot A", "position", "depot", "comdirect", identifiers=(AccountIdentifier("depot_number", "comdirect", "123456700"),)), None)
        self.store.save_account(AccountInput(
            "Depot B", "position", "depot", "comdirect", reference_account_id=self.other.account_id), None)
        job, url = self._import(DEPOT_REPORT)
        snapshot = next(item.report_snapshot for item in self.workflow.get_import_preview(job.import_id).items if item.report_snapshot)
        self.assertEqual((snapshot.depot_account_id, snapshot.depot_suggestions), (None, (suggested.account_id,)),
                         "1234567 und 123456700 sind dieselbe Stammnummer; Depot B hat ein fremdes Referenzkonto")
        html = unescape(self.client.get(url, base_url=BASE_URL).get_data(as_text=True))
        form = html[html.index('class="depot-assign"'):]
        form = form[:form.index("</form>")]
        self.assertIn(f'<option value="{suggested.account_id}|{suggested.revision}" selected>Vorschlag: Depot A', form)
        self.assertIn(">Depot B", form)
        self.assertNotIn("Vorschlag: Depot B", form)

    def test_section_belongs_to_one_account_only(self):
        job, _url = self._import()
        candidate = next(item for item in self.workflow.get_import_preview(job.import_id).items
                         if any(movement.report_section for movement in item.movements))
        self.workflow.assign_report_section(job.import_id, candidate.candidate_id, self.plus.account_id, self.plus.revision)
        with self.assertRaises(ApplicationError) as raised:
            self.workflow.assign_report_section(job.import_id, candidate.candidate_id, self.other.account_id, self.other.revision)
        self.assertEqual(raised.exception.code, ErrorCode.SOURCE_CONFLICT)

    def test_account_section_balance_chain_is_shown_in_import_preview(self):
        for account, section_name in ((self.plus, "Tagesgeld PLUS"), (self.settlement, "Verrechnungskonto")):
            updated = self.store.save_account(AccountInput(
                account.name, account.kind, account.subtype, account.institution, account.currency,
                account.reference_account_id, account.account_id,
                (*account.identifiers, AccountIdentifier("report_section", "comdirect", f"1234567/{section_name}")),
            ), account.revision)
            if account.account_id == self.plus.account_id:
                self.plus = updated
            else:
                self.settlement = updated
        first, _first_url = self._import(REPORT)
        first_preview = self.workflow.get_import_preview(first.import_id)
        self.assertTrue(self.workflow.get_import_review_state(first.import_id).commit_ready,
                        self.workflow.get_import_review_state(first.import_id).items)
        first_preview = self.workflow.get_import_preview(first.import_id)
        self.workflow.commit_import(CommitImport(first.import_id, first_preview.revision, "balance-chain-first-report"))

        following = (REPORT.replace("Finanzreport Nr. 5 per 02.06.2008", "Finanzreport Nr. 6 per 02.06.2009")
                     .replace("05.05.2008", "05.05.2009").replace("08.05.2008", "08.05.2009")
                     .replace("09.05.2008", "09.05.2009").replace("Alter Saldo +100,00", "Alter Saldo +91,00"))
        second, url = self._import(following)
        preview = self.workflow.get_import_preview(second.import_id)
        chains = [section for document in preview.documents for section in document.account_sections]
        self.assertTrue(any(section.chain_status == "mismatch" for section in chains), chains)
        html = unescape(self.client.get(url, base_url=BASE_URL).get_data(as_text=True))
        self.assertIn('id="report-balance-chain"', html)
        self.assertIn("Saldoabweichung", html)
        self.assertIn("Vorheriger Schlusssaldo", html)
        self.assertIn("Eröffnungssaldo", html)
        self.assertIn("Alter Saldo weicht vom vorherigen Abschnittsabschluss ab.", html)


if __name__ == "__main__":
    unittest.main()
