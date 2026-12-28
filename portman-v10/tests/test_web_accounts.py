from datetime import date
from html import unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, BalanceLine, DepotHolding, DepotHoldings, InstrumentInput, OpeningBalanceInput, Overview, Search,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from synthetic_pdf import make_text_pdf

BASE_URL = "http://127.0.0.1:8765"
SAME_ORIGIN = {"Origin": BASE_URL, "Referer": BASE_URL + "/accounts"}
PURCHASE_TEXT = """comdirect
Wertpapierkauf
Depotnummer: 123456
Stk. 0,125 Fonds DE0008474511
Provision EUR 1,50
Zu Ihren Lasten EUR 126,50
Valuta 01.07.2026
DE00 0000 0000 0000 0000 01"""


class WebAccountTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.store = SQLiteStore(self.data_dir / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, self.data_dir)
        self.addCleanup(self.workflow.close)
        self.client = create_app(self.workflow, branch="test-branch", commit="abc1234", profile="test-web").test_client()

    def _token(self):
        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        return re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)

    def _post(self, **fields):
        data = {"_csrf_token": self._token(), **fields}
        return self.client.post("/accounts", data=data, base_url=BASE_URL, headers=SAME_ORIGIN)

    def _accounts(self):
        return {account.name: account for account in self.store.list_accounts().items}

    def _create_linked_pair(self):
        cash = self._post(account_type="checking", name="comdirect Giro", institution="comdirect", currency="eur", iban="DE00 0000 0000 0000 0000 01")
        self.assertEqual(cash.status_code, 303, cash.get_data(as_text=True))
        giro = self._accounts()["comdirect Giro"]
        depot = self._post(account_type="depot", name="comdirect Depot", institution="comdirect", depot_number=" 123456 ", reference_account_id=giro.account_id)
        self.assertEqual(depot.status_code, 303, depot.get_data(as_text=True))
        return giro, self._accounts()["comdirect Depot"]

    def test_create_cash_account_and_linked_depot_persist_after_reload(self):
        giro, depot = self._create_linked_pair()
        self.assertEqual((giro.kind, giro.subtype, giro.currency, giro.institution), ("cash", "checking", "EUR", "comdirect"))
        self.assertEqual(giro.identifiers, (AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),))
        self.assertEqual((depot.kind, depot.subtype, depot.currency, depot.reference_account_id), ("position", "depot", None, giro.account_id))
        self.assertEqual(depot.identifiers, (AccountIdentifier("depot_number", "comdirect", "123456"),))

        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("IBAN DE00000000000000000001 (comdirect)", html)
        self.assertIn("Depotnummer 123456 (comdirect)", html)
        depot_row = re.search(r"<tr id=[^>]*>\s*<td><a [^>]*>comdirect Depot</a></td>.*?</tr>", html, re.S).group(0)
        self.assertIn("<td>comdirect Giro</td>", depot_row)
        self.assertIn("test-web", html)

        # Neues Store-Objekt auf derselben Datei: Daten liegen tatsächlich im Profil.
        reopened = SQLiteStore(self.data_dir / "v10.sqlite")
        self.assertEqual({account.name for account in reopened.list_accounts().items}, {"comdirect Giro", "comdirect Depot"})

    def test_comdirect_purchase_preview_assigns_iban_and_depot_number_from_web_accounts(self):
        giro, depot = self._create_linked_pair()
        self.store.save_instrument(InstrumentInput("Indexfonds", "fund", isin="DE0008474511"), None)
        response = self.client.post(
            "/imports",
            data={"_csrf_token": self._token(), "pdf": (BytesIO(make_text_pdf(PURCHASE_TEXT)), "kauf.pdf")},
            content_type="multipart/form-data", base_url=BASE_URL, headers=SAME_ORIGIN,
        )
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        job = self.workflow.wait(response.headers["Location"].rsplit("/", 1)[-1], timeout=15)
        preview = self.workflow.get_import_preview(job.import_id)
        movements = {movement.movement_type: movement for item in preview.items for movement in item.movements}
        self.assertEqual((movements["cash"].account_id, movements["cash"].account_assignment), (giro.account_id, "exact_identifier"))
        self.assertEqual((movements["quantity"].account_id, movements["quantity"].account_assignment), (depot.account_id, "exact_identifier"))
        html = self.client.get(response.headers["Location"], base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("nicht zugeordnet", html)

    def test_account_total_checkbox_and_reactivation_save_independently(self):
        giro, _depot = self._create_linked_pair()
        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('name="active" value="1" checked aria-label="comdirect Giro aktiv"', html)
        self.assertIn('name="include_in_total" value="1" checked aria-label="comdirect Giro im Gesamtsaldo enthalten"', html)

        included = self.client.post(f"/accounts/{giro.account_id}/settings", data={
            "_csrf_token": self._token(), "expected_revision": str(giro.revision), "setting": "include_in_total",
            "include_in_total": "0",
        }, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(included.status_code, 303)
        excluded = self.store.get_account(giro.account_id)
        self.assertEqual((excluded.active, excluded.include_in_total), (True, False))

        inactive = self.store.deactivate_account(excluded.account_id, excluded.revision)
        before_events = self.store.search_transactions(Search()).total_count
        response = self.client.post(f"/accounts/{giro.account_id}/settings", data={
            "_csrf_token": self._token(), "expected_revision": str(inactive.revision), "setting": "active", "active": "1",
        }, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(response.status_code, 303)
        reactivated = self.store.get_account(giro.account_id)
        self.assertEqual((reactivated.active, reactivated.include_in_total), (True, False))
        self.assertEqual(self.store.search_transactions(Search()).total_count, before_events,
                         "Reaktivierung erzeugt keine neue Buchung")

    def test_unchecking_active_opens_closing_summary_without_deactivating(self):
        giro, _depot = self._create_linked_pair()
        self.assertEqual(self._post(account_type="savings", name="Tagesgeld", institution="comdirect", currency="EUR").status_code, 303)
        target = self._accounts()["Tagesgeld"]
        self.store.record_opening(OpeningBalanceInput("closing-preview-opening", giro.account_id, date(2026, 1, 2),
                                                      currency="EUR", amount=ExactValue("80.25")))
        giro = self.store.get_account(giro.account_id)
        response = self.client.post(f"/accounts/{giro.account_id}/settings", data={
            "_csrf_token": self._token(), "expected_revision": str(giro.revision), "setting": "active", "active": "0",
        }, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(response.status_code, 303)
        self.assertIn("deactivate=1#deactivate-form", response.headers["Location"])

        html = self.client.get(response.headers["Location"].split("#", 1)[0], base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Konto deaktivieren: comdirect Giro", html)
        self.assertIn(date.today().isoformat(), html)
        self.assertIn("80.25 EUR", unescape(html))
        self.assertIn(f'<option value="{target.account_id}" selected>', html)
        self.assertTrue(self.store.get_account(giro.account_id).active, "Erst die Bestätigung darf den Status ändern")

    def test_edit_passes_revision_and_keeps_only_checked_identifiers(self):
        giro, _depot = self._create_linked_pair()
        extra = AccountIdentifier("account_number", "comdirect", "987")
        giro = self.store.save_account(AccountInput(giro.name, "cash", "checking", "comdirect", "EUR", account_id=giro.account_id,
                                                     identifiers=(*giro.identifiers, extra)), giro.revision)
        edit_html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn(f'name="expected_revision" value="{giro.revision}"', edit_html)
        self.assertIn('name="keep_identifier" value="0" checked', edit_html)

        common = {"account_id": giro.account_id, "institution": "comdirect", "currency": "EUR", "iban": "DE00000000000000000001"}
        kept = self._post(account_type="settlement", name="Verrechnung", expected_revision=str(giro.revision), keep_identifier="0", **common)
        self.assertEqual(kept.status_code, 303, kept.get_data(as_text=True))
        updated = self.store.get_account(giro.account_id)
        self.assertEqual((updated.name, updated.subtype, updated.revision), ("Verrechnung", "settlement", giro.revision + 1))
        self.assertIn(extra, updated.identifiers)

        dropped = self._post(account_type="settlement", name="Verrechnung", expected_revision=str(updated.revision), **common)
        self.assertEqual(dropped.status_code, 303)
        self.assertEqual(self.store.get_account(giro.account_id).identifiers, (AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),))

    def test_edit_adds_further_identifier_with_bank_context_and_keeps_existing(self):
        giro, _depot = self._create_linked_pair()
        edit_html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('name="extra_identifier_type"', edit_html)
        self.assertIn('<option value="account_number">Kontonummer</option>', edit_html)
        common = {"account_id": giro.account_id, "account_type": "checking", "name": "comdirect Giro", "currency": "EUR",
                  "iban": "DE00000000000000000001"}
        missing_bank = self._post(expected_revision=str(giro.revision), institution="", extra_identifier_type="account_number",
                                  extra_identifier_value="1234567890", **common)
        self.assertEqual(missing_bank.status_code, 400)
        self.assertEqual(self.store.get_account(giro.account_id), giro)
        wrong_type = self._post(expected_revision=str(giro.revision), institution="comdirect", extra_identifier_type="depot_number",
                                extra_identifier_value="1", **common)
        self.assertEqual(wrong_type.status_code, 400)
        added = self._post(expected_revision=str(giro.revision), institution="comdirect", extra_identifier_type="account_number",
                           extra_identifier_value=" 1234567890 ", **common)
        self.assertEqual(added.status_code, 303, added.get_data(as_text=True))
        updated = self.store.get_account(giro.account_id)
        self.assertEqual(set(updated.identifiers), {AccountIdentifier("iban", "comdirect", "DE00000000000000000001"),
                                                    AccountIdentifier("account_number", "comdirect", "1234567890")})
        self.assertEqual(self.store.match_account_identifier("account_number", "comdirect", "1234567890"), (giro.account_id,))
        html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Kontonummer 1234567890 (comdirect)", html)

    def test_edit_adds_customer_number_for_customer_level_tax_certificates(self):
        """P5 (14.12.2026): Kundennummer als weitere Kennung (Bescheinigung je Kunde, z. B. Renault) mit Bankkontext."""
        giro, _depot = self._create_linked_pair()
        self.assertIn('<option value="customer_number">Kundennummer</option>',
                      self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True))
        added = self._post(expected_revision=str(giro.revision), institution="comdirect", extra_identifier_type="customer_number",
                           extra_identifier_value="1234567", account_id=giro.account_id, account_type="checking",
                           name="comdirect Giro", currency="EUR", iban="DE00000000000000000001")
        self.assertEqual(added.status_code, 303, added.get_data(as_text=True))
        self.assertIn(AccountIdentifier("customer_number", "comdirect", "1234567"), self.store.get_account(giro.account_id).identifiers)
        html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("Kundennummer 1234567 (comdirect)", html)

    def test_edit_form_offers_deactivation_with_current_revision(self):
        """Wunsch 7. Dezember 2026: In „Konto bearbeiten“ lässt sich das Konto deaktivieren; danach bietet die Maske
        das nicht mehr an und nennt den Status."""
        giro, _depot = self._create_linked_pair()
        html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        form = re.search(r'<form id="deactivate-form" method="post" action="([^"]+)">(.*?)</form>', html, re.S)
        self.assertIsNotNone(form, html)
        self.assertEqual(form.group(1), f"/accounts/{giro.account_id}/deactivate")
        self.assertIn(f'name="expected_revision" value="{giro.revision}"', form.group(2))
        token = re.search(r'name="_csrf_token" value="([^"]+)"', form.group(2)).group(1)
        response = self.client.post(form.group(1), data={"_csrf_token": token, "expected_revision": str(giro.revision), "confirm": "1"},
                                    base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(response.status_code, 303)
        self.assertFalse(self.store.get_account(giro.account_id).active)
        html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn('id="deactivate-form"', html)
        self.assertIn("Status: deaktiviert", html)

    def test_deactivation_transfers_rest_balance_to_chosen_account(self):
        """Wunsch 7. Dezember 2026: Beim Deaktivieren steht das Geldkonto auf 0; der Restsaldo geht per Übertrag auf
        das gewählte eigene Konto. Ohne Zielkonto meldet die Seite den Restsaldo und deaktiviert nicht."""
        giro, _depot = self._create_linked_pair()
        self.assertEqual(self._post(account_type="savings", name="Tagesgeld", institution="comdirect", currency="EUR").status_code, 303)
        savings = self._accounts()["Tagesgeld"]
        self.store.record_opening(OpeningBalanceInput("giro-start", giro.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("80.25")))
        self.store.record_opening(OpeningBalanceInput("tagesgeld-start", savings.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("0")))
        giro = self.store.get_account(giro.account_id)
        html = self.client.get(f"/accounts/{giro.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        form = re.search(r'<form id="deactivate-form" method="post" action="([^"]+)">(.*?)</form>', html, re.S)
        self.assertIn(f'<option value="{savings.account_id}">Tagesgeld · comdirect</option>', form.group(2))
        self.assertNotIn(f'<option value="{giro.account_id}"', form.group(2))
        data = {"_csrf_token": self._token(), "expected_revision": str(giro.revision), "confirm": "1", "closing_date": "2026-03-31"}
        refused = self.client.post(form.group(1), data=data, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("Restsaldo 80.25 EUR", unescape(refused.get_data(as_text=True)))
        self.assertTrue(self.store.get_account(giro.account_id).active)
        done = self.client.post(form.group(1), data={**data, "target_account_id": savings.account_id},
                                base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(done.status_code, 303)
        self.assertFalse(self.store.get_account(giro.account_id).active)
        overview = {(line.account_id, line.currency): line.value.text if line.value else None
                    for line in self.store.get_overview(date(2026, 3, 31)).lines if line.instrument_id is None}
        self.assertEqual(overview[(giro.account_id, "EUR")], "0")
        self.assertEqual(overview[(savings.account_id, "EUR")], "80.25")

    def test_stale_revision_is_rejected_without_change(self):
        giro, _depot = self._create_linked_pair()
        response = self._post(account_type="checking", account_id=giro.account_id, expected_revision=str(giro.revision - 1 or 99),
                              name="Überschrieben", institution="comdirect", currency="EUR")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Revision ist veraltet", response.get_data(as_text=True))
        self.assertEqual(self.store.get_account(giro.account_id), giro)

    def test_validation_errors_come_from_application_rules_and_store_nothing(self):
        giro, depot = self._create_linked_pair()
        cases = (
            ({"account_type": "depot", "name": "Depot 2", "institution": "comdirect", "reference_account_id": depot.account_id}, "Referenzkonto muss ein Geldkonto sein"),
            ({"account_type": "checking", "name": "Ohne Bank", "currency": "EUR", "iban": "DE11"}, "Bank als Kennungskontext"),
            ({"account_type": "checking", "name": "Ohne Währung", "institution": "x"}, "Währung"),
            ({"account_type": "bausparen", "name": "Unbekannt", "currency": "EUR"}, "gültige Kontoart"),
            ({"account_type": "crypto", "name": "Wallet", "institution": "x", "reference_account_id": depot.account_id}, "Referenzkonto muss ein Geldkonto sein"),
        )
        for fields, message in cases:
            with self.subTest(fields=fields):
                response = self._post(**fields)
                self.assertEqual(response.status_code, 400)
                html = response.get_data(as_text=True)
                self.assertIn(message, html)
                self.assertIn(f'value="{fields["name"]}"', html)
        self.assertEqual(set(self._accounts()), {"comdirect Giro", "comdirect Depot"})

    def test_account_post_requires_session_token_and_local_origin(self):
        self._token()
        missing = self.client.post("/accounts", data={"account_type": "checking", "name": "X", "currency": "EUR"}, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(missing.status_code, 403)
        self.assertIn("Kontenpflege abgelehnt", missing.get_data(as_text=True))
        foreign = self.client.post("/accounts", data={"_csrf_token": self._token(), "account_type": "checking", "name": "X", "currency": "EUR"},
                                   base_url=BASE_URL, headers={"Origin": "http://evil.example"})
        self.assertEqual(foreign.status_code, 403)
        self.assertEqual(self.store.list_accounts().items, ())

    def test_savings_fixed_term_and_crypto_accounts_can_be_created_and_edited(self):
        giro, _depot = self._create_linked_pair()
        for fields in (
            {"account_type": "savings", "name": "Tagesgeld", "institution": "Bank A", "currency": "EUR", "iban": "DE22 2222"},
            {"account_type": "fixed_term", "name": "Festgeld", "institution": "Bank A", "currency": "USD"},
            {"account_type": "crypto", "name": "Wallet", "institution": "Börse", "depot_number": "W-1", "reference_account_id": giro.account_id},
        ):
            with self.subTest(fields["account_type"]):
                self.assertEqual(self._post(**fields).status_code, 303)
        accounts = self._accounts()
        self.assertEqual((accounts["Tagesgeld"].kind, accounts["Tagesgeld"].subtype, accounts["Tagesgeld"].identifiers),
                         ("cash", "savings", (AccountIdentifier("iban", "bank a", "DE222222"),)))
        self.assertEqual((accounts["Festgeld"].subtype, accounts["Festgeld"].currency), ("fixed_term", "USD"))
        wallet = accounts["Wallet"]
        self.assertEqual((wallet.kind, wallet.subtype, wallet.currency, wallet.reference_account_id), ("position", "crypto", None, giro.account_id))
        self.assertEqual(wallet.identifiers, (AccountIdentifier("account_number", "börse", "W-1"),))

        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        self.assertNotIn("nicht in dieser Maske", html)
        for label in ("<td>Tagesgeld</td>", "<td>Festgeld</td>", "<td>Kryptokonto</td>"):
            self.assertIn(label, html)
        edit_html = self.client.get(f"/accounts/{wallet.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('<option value="crypto" selected>Kryptokonto</option>', edit_html)
        self.assertIn('name="depot_number" value="W-1"', edit_html)

        tagesgeld = accounts["Tagesgeld"]
        changed = self._post(account_type="fixed_term", account_id=tagesgeld.account_id, expected_revision=str(tagesgeld.revision),
                             name="Tagesgeld", institution="Bank A", currency="EUR", iban="DE222222")
        self.assertEqual(changed.status_code, 303)
        self.assertEqual(self.store.get_account(tagesgeld.account_id).subtype, "fixed_term")
        self.assertEqual(self.client.get("/accounts/unbekannt/edit", base_url=BASE_URL).status_code, 404)

    def test_account_list_is_grouped_by_bank_in_collapsible_sections(self):
        self._create_linked_pair()
        for fields in ({"account_type": "savings", "name": "Tagesgeld B", "institution": "Bank B", "currency": "EUR"},
                       {"account_type": "savings", "name": "Tagesgeld b2", "institution": "bank b", "currency": "EUR"},
                       {"account_type": "fixed_term", "name": "Ohne Bank", "currency": "EUR"}):
            self.assertEqual(self._post(**fields).status_code, 303)
        html = unescape(self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True))
        listing = html[html.index('id="account-list"'):html.index('id="new-account"')]
        summaries = re.findall(r'<span class="bank-title"><strong>([^<]+)</strong> · (\d+) Kont', listing)
        self.assertEqual(summaries, [("Bank B", "2"), ("comdirect", "2"), ("Ohne Bank", "1")],
                         "alphabetisch, Groß-/Kleinschreibung zusammengefasst, ohne Bank zuletzt")
        self.assertEqual(listing.count('<details class="bank-group"'), 3)
        self.assertEqual(listing.count(" open>"), 0, "standardmäßig eingeklappt")
        comdirect = listing[listing.index("<strong>comdirect</strong>"):listing.index("<strong>Ohne Bank</strong>")]
        self.assertIn(">comdirect Giro</a>", comdirect)
        self.assertIn(">comdirect Depot</a>", comdirect)
        self.assertNotIn("Tagesgeld B", comdirect)

    def test_bank_totals_balances_and_date_are_part_of_the_account_page(self):
        """V10-422: Inhalt der Seite „Banken“ in „Konten & Depots“."""
        giro = self.store.save_account(AccountInput("Giro A", "cash", "checking", "Bank A", "EUR"), None)
        savings = self.store.save_account(AccountInput("Tagesgeld A", "cash", "savings", "Bank A", "EUR"), None)
        old = self.store.save_account(AccountInput("Altkonto", "cash", "checking", "Bank C", "EUR"), None)
        self.store.deactivate_account(old.account_id, old.revision)
        self.store.set_account_total_inclusion(savings.account_id, savings.revision, False)
        days = []

        def overview(as_of, account_ids=(), **_kwargs):
            days.append(as_of)
            return Overview(as_of, 9, (BalanceLine(giro.account_id, ExactValue("1234.5"), "EUR", None, "complete"),
                                       BalanceLine(savings.account_id, ExactValue("-10"), "EUR", None, "complete")))
        with patch.object(SQLiteStore, "get_overview", side_effect=overview):
            response = self.client.get("/accounts?date=2026-03-31&step=week", base_url=BASE_URL)
        self.assertEqual(response.status_code, 200)
        html = unescape(response.get_data(as_text=True))
        self.assertIn(date(2026, 3, 31), days)
        summary = html[html.index('id="account-summary"'):html.index("</section>")]
        self.assertIn('name="date" value="2026-03-31"', summary)
        self.assertIn('<option value="week" selected>', summary)
        self.assertEqual(summary.count("1.234,50\xa0€"), 2, "Gesamtvermögen und Cash ohne das ausgenommene Konto")
        listing = html[html.index('id="account-list"'):html.index('id="new-account"')]
        head = listing[listing.index("<strong>Bank A</strong>"):listing.index("</summary>")]
        self.assertIn("1.234,50\xa0€", head)
        self.assertRegex(listing, rf'<a href="/transactions\?account={giro.account_id}&to=2026-03-31"[^>]*><span class="bank-sum"><span class="amount">1\.234,50')
        self.assertRegex(listing, r'<span class="amount amount-negative">[-−]10,00')
        closed = listing[listing.index("<strong>Bank C</strong>"):]
        self.assertIn('title="Kein aktives Konto">–', closed)
        self.assertIn('title="Deaktivierte Konten zählen nicht mit">–', closed)

        moved = self.client.get("/accounts?date=2026-03-31&step=week&move=previous", base_url=BASE_URL)
        self.assertEqual((moved.status_code, moved.headers["Location"]), (302, "/accounts?date=2026-03-24&step=week"))
        self.assertIn('role="alert"', self.client.get("/accounts?date=31.13.2026", base_url=BASE_URL).get_data(as_text=True))
        saved = self.client.post(f"/accounts/{giro.account_id}/settings", data={
            "_csrf_token": self._token(), "expected_revision": str(giro.revision), "setting": "dashboard_cash", "dashboard_cash": "1",
            "date": "2026-03-31", "step": "week"}, base_url=BASE_URL, headers=SAME_ORIGIN)
        self.assertEqual(saved.status_code, 303)
        self.assertIn("date=2026-03-31&step=week", saved.headers["Location"], "Stichtag bleibt beim Speichern erhalten")

    def test_bank_total_adds_depot_value_and_stays_open_when_it_is_unknown(self):
        """Aus der entfernten Seite „Banken“ (V10-424): Konto und Depot je Bank; ein unbekannter Wert ergibt keine Teilsumme."""
        giro = self.store.save_account(AccountInput("Giro A", "cash", "checking", "Bank A", "EUR"), None)
        depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "Bank A"), None)
        fund = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)

        def page(value):
            three = RationalAmount.from_decimal("3")
            overview = lambda as_of, *_args, **_kwargs: Overview(  # noqa: E731
                as_of, 9, (BalanceLine(giro.account_id, ExactValue("1234.5"), "EUR", None, "complete"),))
            holdings = lambda as_of, *_args, **_kwargs: DepotHoldings(as_of, 9, (DepotHolding(  # noqa: E731
                depot.account_id, fund.instrument_id, as_of, as_of, three, three, "reported", "r1",
                market_value=value, market_value_currency="EUR"),))
            with patch.object(SQLiteStore, "get_overview", side_effect=overview), \
                    patch.object(SQLiteStore, "get_depot_holdings", side_effect=holdings) as calls:
                html = unescape(self.client.get("/accounts?date=2026-12-31", base_url=BASE_URL).get_data(as_text=True))
            listing = html[html.index('id="account-list"'):html.index('id="new-account"')]
            wealth = html[html.index('id="accounts-wealth"'):html.index('id="accounts-cash"')]
            cash = html[html.index('id="accounts-cash"'):html.index("</section>")]
            return calls, listing[listing.index("<strong>Bank A</strong>"):listing.index("</summary>")], listing, wealth, cash

        calls, head, listing, wealth, _cash = page(ExactValue("4200.25"))
        self.assertEqual(calls.call_count, 1, "ein Kernabruf für alle Depots")
        self.assertIs(calls.call_args.kwargs["include_closed"], False)
        self.assertIn("5.434,75\xa0€", head)
        self.assertIn("5.434,75\xa0€", wealth)
        self.assertRegex(listing, rf'<a href="/depot-bestand\?date=2026-12-31&step=month&depot={depot.account_id}"')
        _calls, head, _listing, wealth, cash = page(None)
        self.assertIn("ohne 1 Wert", head)
        self.assertNotIn("1.234,50", head)
        self.assertIn("ohne 1 Wert", wealth, "Gesamtvermögen: Summe der bekannten Werte, gekennzeichnet")
        self.assertIn("1.234,50\xa0€", wealth)
        self.assertNotIn("ohne 1 Wert", cash)

    def test_credit_card_account_requires_card_number_and_can_be_edited(self):
        missing = self._post(account_type="credit_card", name="Visa", institution="comdirect", currency="EUR")
        self.assertEqual(missing.status_code, 400)
        self.assertIn('value="Visa"', missing.get_data(as_text=True))
        self.assertEqual(self._accounts(), {}, "ohne Kartennummer nichts gespeichert (Regel aus AccountInput)")

        created = self._post(account_type="credit_card", name="Visa", institution="comdirect", currency="eur", iban=" 4019 ")
        self.assertEqual(created.status_code, 303, created.get_data(as_text=True))
        card = self._accounts()["Visa"]
        self.assertEqual((card.kind, card.subtype, card.currency), ("cash", "credit_card", "EUR"))
        self.assertEqual(card.identifiers, (AccountIdentifier("card_number", "comdirect", "4019"),))

        html = self.client.get("/accounts", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn("<td>Kreditkarte</td>", html)
        self.assertIn("Kartennummer 4019 (comdirect)", html)
        edit_html = self.client.get(f"/accounts/{card.account_id}/edit", base_url=BASE_URL).get_data(as_text=True)
        self.assertIn('<option value="credit_card" selected>Kreditkarte</option>', edit_html)
        self.assertIn('name="iban" value="4019"', edit_html)
        self.assertIn(">Kartennummer</label>", edit_html)
        renamed = self._post(account_type="credit_card", account_id=card.account_id, expected_revision=str(card.revision),
                             name="Visa 4019", institution="comdirect", currency="EUR", iban="4019")
        self.assertEqual(renamed.status_code, 303, renamed.get_data(as_text=True))
        self.assertEqual(self.store.get_account(card.account_id).name, "Visa 4019")


if __name__ == "__main__":
    unittest.main()
