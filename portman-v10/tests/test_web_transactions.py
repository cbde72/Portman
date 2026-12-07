from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, Document, ErrorCode, InstrumentInput, OpeningBalanceInput, TransactionDetail, TransactionPage,
    TransactionSummary,
)
from portman_v10.domain.values import ExactValue
from portman_v10.domain.rational import RationalAmount
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app
from portman_v10.web.transactions import short_description

BASE_URL = "http://127.0.0.1:8765"


class WebTransactionsTests(unittest.TestCase):
    """„Alle Buchungen“ nutzt ausschließlich search_transactions/get_transaction aus dem Anwendungsvertrag."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Giro", "cash", "checking", "comdirect", "EUR"), None)
        self.old = self.store.save_account(AccountInput("Altkonto", "cash", "checking", "Bank", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "comdirect"), None)
        self.fund = self.store.save_instrument(InstrumentInput("Indexfonds", "ETF", isin="DE0008474511"), None)
        self.store.record_opening(OpeningBalanceInput("g1", self.giro.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("1234.56"), note="Start Giro"))
        self.store.record_opening(OpeningBalanceInput("o1", self.old.account_id, date(2025, 6, 1), currency="EUR",
                                                      amount=ExactValue("-5.5"), note="Altlast"))
        self.store.record_opening(OpeningBalanceInput("d1", self.depot.account_id, date(2026, 1, 3), instrument_id=self.fund.instrument_id,
                                                      quantity=ExactValue("0.125"), acquired_on=date(2026, 1, 3),
                                                      acquisition_cost=ExactValue("12.5"), cost_currency="EUR", note="Start Depot"))
        old = self.store.get_account(self.old.account_id)
        # Seit 7. Dezember 2026 geht ein Restsaldo beim Deaktivieren als Übertrag auf ein eigenes Konto.
        collect = self.store.save_account(AccountInput("Sammelkonto", "cash", "checking", "Bank", "EUR"), None)
        self.store.deactivate_account(old.account_id, old.revision, date(2025, 6, 1), collect.account_id)
        workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _get(self, path, status=200):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, status, path)
        return response.get_data(as_text=True)

    def _list(self, html):
        return html[html.index('id="transaction-list"'):html.index("</table>", html.index('id="transaction-list"'))]

    def test_navigation_and_all_bookings_newest_first_including_deactivated(self):
        html = self._get("/transactions")
        self.assertIn('aria-current="page">', html)
        self.assertRegex(html, r'>Buchungen( <span class="nav-count nav-count-neutral" id="nav-booking-count"[^>]*>\d+</span>)?</a>')
        table = self._list(html)
        self.assertLess(table.index("2026-01-03"), table.index("2026-01-02"))
        self.assertLess(table.index("2026-01-02"), table.index("2025-06-01"))
        self.assertIn('class="amount amount-positive">1234.56 EUR</td>', table)
        self.assertIn('class="amount amount-negative">-5.5 EUR</td>', table, "deaktiviertes Konto bleibt sichtbar")
        self.assertIn("(deaktiviert)", table)
        self.assertIn("Eröffnungsbestand", table)
        self.assertIn("Indexfonds", table)
        self.assertIn("0.125 Stück", table)

    def test_filters_combine_and_are_kept_in_the_form(self):
        html = self._get(f"/transactions?q=giro&account={self.giro.account_id}&from=2026-01-01&to=2026-12-31&min=1000")
        table = self._list(html)
        self.assertIn("1234.56 EUR", table)
        self.assertNotIn("-5.5", table)
        self.assertIn('name="q" value="giro"', html)
        self.assertIn(f'<option value="{self.giro.account_id}" selected>', html)
        self.assertIn('name="min" value="1000"', html)
        self.assertIn("Filter zurücksetzen", html)
        self.assertIn("Keine Buchungen zu diesen Filtern.", self._get("/transactions?q=gibtesnicht"))
        only_active = self._list(self._get("/transactions?active_only=1"))
        # Die Gegenseite der Kontoauflösung liegt auf dem aktiven Sammelkonto; ausgeblendet ist das deaktivierte Altkonto.
        self.assertNotIn("Altlast", only_active)
        by_instrument = self._list(self._get(f"/transactions?instrument={self.fund.instrument_id}"))
        self.assertIn("Indexfonds", by_instrument)
        self.assertNotIn("1234.56", by_instrument)

    def test_german_decimal_input_and_invalid_filters(self):
        self.assertIn("-5.5 EUR", self._list(self._get("/transactions?max=-5,5")))
        self.assertIn("Filter ungültig", self._get("/transactions?min=abc", status=400))
        self.assertIn("Filter ungültig", self._get("/transactions?from=2026-02-01&to=2026-01-01", status=400))
        self.assertIn("Filter ungültig", self._get("/transactions?currency=EURO", status=400))

    def test_paging_keeps_filters_and_stale_cursor_is_reported(self):
        first = TransactionPage((TransactionSummary("e2", date(2026, 7, 2), "DIVIDEND", "Ertrag", amount=ExactValue("17.61"), currency="EUR"),), "7:100", 7)
        calls = []

        def search(_store, query):
            calls.append(query)
            if query.cursor == "9:100":
                raise ApplicationError(ErrorCode.STALE_REVISION, "veraltet")
            return first
        with patch.object(SQLiteStore, "search_transactions", search):
            html = self._get("/transactions?q=ertrag&kind=DIVIDEND")
            self.assertIn('id="next-page" data-more-for="transaction-list"', html)
            self.assertIn("cursor=7:100", html)
            self.assertIn("q=ertrag", html.split('id="next-page"', 1)[1].split(">", 1)[0])
            stale = self._get("/transactions?q=ertrag&cursor=9:100", status=409)
        self.assertIn("Buchungen haben sich geändert", stale)
        self.assertEqual(calls[0].kinds, ("DIVIDEND",))
        self.assertEqual(calls[0].text, "ertrag")
        self.assertTrue(calls[0].include_inactive_accounts)

    def test_unknown_amount_is_not_zero(self):
        page = TransactionPage((
            TransactionSummary("a", date(2026, 1, 1), "BUY", "Kauf", amount=None, currency="EUR"),
            TransactionSummary("b", date(2026, 1, 1), "BUY", "Mehrwährung", amount=None, currency=None),
        ), None, 1)
        with patch.object(SQLiteStore, "search_transactions", lambda _store, _query: page):
            table = self._list(self._get("/transactions"))
        self.assertIn(">Unbekannt EUR</td>", table)
        self.assertIn(">siehe Details</td>", table)
        self.assertNotIn(">0", table)

    def test_short_description_never_shows_a_whole_document(self):
        self.assertEqual(short_description("Lastschrift\nHolzhandel GmbH\n-62,50", "CASH_BOOKING"), ("Lastschrift · Holzhandel GmbH · -62,50", False))
        self.assertEqual(short_description("Sehr geehrter Herr X,\n" + "Text " * 200, "CASH_BOOKING"),
                         ("Kontobuchung – Buchungstext nicht einzeln erfasst", True))
        self.assertEqual(short_description("", "BUY"), ("Kauf", False))
        self.assertEqual(short_description("BUY", "BUY"), ("Kauf", False))
        self.assertTrue(short_description("x" * 300, "BUY")[0].endswith("…"))

    def test_report_text_is_not_the_description_and_positions_come_first(self):
        report = "Sehr geehrter Herr X,\nin Ihrem aktuellen Finanzreport finden Sie alle Informationen\n" + "Zeile\n" * 200
        summary = TransactionSummary("r1", date(2017, 11, 6), "CASH_BOOKING", report, (self.giro.account_id,),
                                     amount=ExactValue("-62.5"), currency="EUR", completeness="incomplete")
        detail = TransactionDetail(summary, ((self.giro.account_id, "EUR", ExactValue("-62.5"), "EUR", date(2017, 11, 6)),), (), ("report-doc",), 1)
        with patch.object(SQLiteStore, "search_transactions", lambda _store, _query: TransactionPage((summary,), None, 1)), \
                patch.object(SQLiteStore, "get_transaction", lambda _store, _event_id: detail), \
                patch.object(ImportWorkflow, "get_document", side_effect=AssertionError("Detailansicht darf Bytes nicht laden")), \
                patch.object(ImportWorkflow, "get_document_metadata", return_value=Document("report-doc", "report.pdf", "application/pdf", 12, "a" * 64)):
            listing = self._list(self._get("/transactions"))
            html = self._get("/transactions/r1")
            account_page = self._get(f"/accounts/{self.giro.account_id}")
        self.assertIn("Kontobuchung – Buchungstext nicht einzeln erfasst", listing)
        self.assertNotIn("Sehr geehrter", listing)
        self.assertNotIn("Sehr geehrter", account_page.split('id="booking-list"', 1)[1].split("</table>", 1)[0])
        head = html[:html.index('id="position-list"')]
        self.assertNotIn("Sehr geehrter", head, "Beschreibung oben ohne Belegtext")
        self.assertIn('class="amount amount-negative">-62.5</td>', html)
        self.assertIn('id="document-text-note"', html)
        self.assertIn("report.pdf", html)
        self.assertLess(html.index('id="position-list"'), html.index('id="original-text"'))
        self.assertIn("<details id=\"original-text\"><summary>Originaltext anzeigen", html, "nur zugeklappt")

    def test_detail_shows_positions_components_and_back_link_with_filters(self):
        search_url = f"{BASE_URL}/transactions?q=depot"
        response = self.client.get("/transactions/opening-event-d1", base_url=BASE_URL, headers={"Referer": search_url})
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('href="/transactions?q=depot"', html)
        positions = html[html.index('id="position-list"'):html.index("</table>", html.index('id="position-list"'))]
        self.assertIn("Indexfonds", positions)
        self.assertIn("0.125 Stück", positions)
        self.assertIn('id="acquisition-lots"', html)
        self.assertIn("12.5", html)
        self.assertIn(f'href="/accounts/{self.depot.account_id}"', positions)
        self.assertIn("Kein Beleg verknüpft", html)
        foreign = self.client.get("/transactions/opening-event-d1", base_url=BASE_URL, headers={"Referer": "http://example.com/transactions?q=x"})
        self.assertIn('href="/transactions"', foreign.get_data(as_text=True), "fremde Herkunft nicht übernehmen")
        self._get("/transactions/gibt-es-nicht", status=404)

    def test_sale_detail_shows_exact_fifo_result_and_unknown_cost_review(self):
        summary = TransactionSummary("sale-demo",date(2026,1,4),"SELL","Verkauf",(self.depot.account_id,),
                                     amount=ExactValue("60"),currency="EUR",quantity=ExactValue("-1"),quantity_instrument_id=self.fund.instrument_id)
        detail = TransactionDetail(summary,(),(),(),1,sale_allocations=(("lot-demo",1,ExactValue("1"),RationalAmount(10),RationalAmount(60),RationalAmount(50),"EUR"),),
                                   sale_review=("unknown_costs","Weitere Lotkosten unbekannt"))
        with patch.object(SQLiteStore,"get_transaction",return_value=detail):
            html=self._get("/transactions/sale-demo")
        self.assertIn('id="sale-lot-allocations"',html)
        self.assertIn("lot-demo",html)
        self.assertIn("50.00 EUR",html)
        self.assertIn("Weitere Lotkosten unbekannt",html)


if __name__ == "__main__":
    unittest.main()
