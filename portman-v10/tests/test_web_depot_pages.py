from datetime import date
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountInput, ApplicationError, BalanceHistoryPage, BalanceHistoryPoint, BalanceLine, DepotHolding, DepotHoldings,
    DepotReportReconciliation, Overview, ErrorCode, InstrumentIdentifier, InstrumentInput, OpeningBalanceInput,
)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import _quantity_text, create_app

BASE_URL = "http://127.0.0.1:8765"


class WebDepotPagesTests(unittest.TestCase):
    """Depot- und Wertpapierseite zeigen nur get_overview-/search_transactions-Ergebnisse; unbekannt bleibt unbekannt."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data_dir = Path(temporary.name)
        self.store = SQLiteStore(data_dir / "v10.sqlite")
        self.store.migrate()
        self.giro = self.store.save_account(AccountInput("Verrechnung", "cash", "settlement", "comdirect", "EUR"), None)
        self.depot = self.store.save_account(AccountInput("Depot A", "position", "depot", "comdirect",
                                                          reference_account_id=self.giro.account_id), None)
        self.depot_b = self.store.save_account(AccountInput("Depot B", "position", "depot", "Andere Bank"), None)
        self.fund = self.store.save_instrument(InstrumentInput(
            "Indexfonds", "ETF", isin="DE0008474511", wkn="847451",
            identifiers=(InstrumentIdentifier("openfigi", "FIGI", "XETR", "BBG000000001"),)), None)
        self.other = self.store.save_instrument(InstrumentInput("Ausgebucht AG", "stock", isin="DE0007164600"), None)
        self.store.record_opening(OpeningBalanceInput("g1", self.giro.account_id, date(2026, 1, 2), currency="EUR",
                                                      amount=ExactValue("1234.56")))
        self.store.record_opening(OpeningBalanceInput("d1", self.depot.account_id, date(2026, 1, 3), instrument_id=self.fund.instrument_id,
                                                      quantity=ExactValue("0.125")))
        self.store.record_opening(OpeningBalanceInput("b1", self.depot_b.account_id, date(2026, 1, 5), instrument_id=self.fund.instrument_id,
                                                      quantity=ExactValue("3")))
        workflow = ImportWorkflow(self.store, data_dir)
        self.addCleanup(workflow.close)
        self.client = create_app(workflow, profile="test-web").test_client()

    def _get(self, path, status=200):
        response = self.client.get(path, base_url=BASE_URL)
        self.assertEqual(response.status_code, status, path)
        return unescape(response.get_data(as_text=True))

    @staticmethod
    def _section(html, marker):
        start = html.index(marker)
        return html[start:html.index("</table>", start)]

    def test_depot_page_shows_positions_reference_balance_and_filtered_links(self):
        html = self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01")
        self.assertIn("Bestand am 2026-02-01", html)
        positions = self._section(html, 'id="depot-positions"')
        self.assertIn("Indexfonds", positions)
        self.assertIn("0.125 Stück", positions)
        self.assertIn("vollständig", positions)
        self.assertIn(f"/transactions?account={self.depot.account_id}&instrument={self.fund.instrument_id}", positions)
        self.assertIn(f"/instruments/{self.fund.instrument_id}?date=2026-02-01", positions)
        self.assertNotIn("Depot B", html, "nur das eigene Depot")
        reference = html[html.index('id="depot-reference"'):html.index("</p>", html.index('id="depot-reference"'))]
        self.assertIn("Verrechnung", reference)
        self.assertIn("1234.56 EUR", reference)
        self.assertIn("date=2026-03-01", html, "Monat vor")
        self.assertIn("date=2026-01-01", html, "Monat zurück")

    def test_depot_before_opening_shows_unknown_not_zero(self):
        html = self._get(f"/accounts/{self.depot.account_id}?date=2026-01-01")
        self.assertNotIn('id="depot-positions"', html)
        self.assertIn("Kein Bestand zu diesem Stichtag bekannt", html)
        reference = html[html.index('id="depot-reference"'):html.index("</p>", html.index('id="depot-reference"'))]
        self.assertIn("unbekannt", reference)
        self.assertNotIn("Unbekannt (unbekannt)", reference, "Nutzerrückmeldung 9. November 2026: kein doppeltes „unbekannt“")
        self.assertNotIn("0 EUR", reference)
        hint = html[html.index('id="reference-no-start"'):html.index("</p>", html.index('id="reference-no-start"'))]
        self.assertIn("kein Ausgangsstand belegt", hint)
        self.assertIn(f'href="/accounts/{self.depot.reference_account_id}#opening-form"', hint)

    def test_invalid_date_falls_back_to_today_and_cash_account_has_no_depot_section(self):
        html = self._get(f"/accounts/{self.depot.account_id}?date=kein-datum")
        self.assertIn("Ungültiges Datum", html)
        self.assertIn(f"Bestand am {date.today().isoformat()}", html)
        self.assertNotIn('id="holdings"', self._get(f"/accounts/{self.giro.account_id}"))

    def test_zero_position_is_hidden_but_counted(self):
        unknown = BalanceLine(self.depot.account_id, None, None, self.fund.instrument_id, "unknown")
        zero = BalanceLine(self.depot.account_id, ExactValue("0"), None, self.other.instrument_id, "complete")

        def overview(_store, as_of, account_ids=(), *, include_zero=True):
            # Kernvertrag V10-103: ohne Nullbestände plus Anzahl der ausgeblendeten Zeilen.
            return Overview(as_of, 9, (zero, unknown) if include_zero else (unknown,), 0 if include_zero else 1)
        with patch.object(SQLiteStore, "get_overview", overview):
            html = self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01")
        positions = self._section(html, 'id="depot-positions"')
        self.assertNotIn("Ausgebucht AG", positions)
        self.assertIn("1 ausgebuchte Position (Bestand 0) ausgeblendet", html)
        self.assertIn("Unbekannt</td>", positions, "fehlender Wert ohne Einheit und nicht 0")
        self.assertIn('class="check-point">unbekannt', positions)

    def test_stale_index_is_reported_without_values(self):
        stale = ApplicationError(ErrorCode.STALE_REVISION, "Bestandsindex ist veraltet und muss neu aufgebaut werden")
        with patch.object(SQLiteStore, "get_overview", side_effect=stale):
            html = self._get(f"/accounts/{self.depot.account_id}")
            instrument = self._get(f"/instruments/{self.fund.instrument_id}")
        self.assertIn("Bestandsindex ist veraltet", html)
        self.assertNotIn("Kein Bestand zu diesem Stichtag bekannt", html)
        self.assertIn("Bestandsindex ist veraltet", instrument)

    def test_instrument_page_shows_master_data_holdings_per_depot_and_bookings(self):
        html = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01")
        master = html[html.index('id="instrument-master-data"'):html.index("</dl>")]
        for value in ("ETF", "DE0008474511", "847451", "openfigi/FIGI BBG000000001 (XETR)"):
            self.assertIn(value, master)
        holdings = self._section(html, 'id="instrument-holdings"')
        self.assertIn("Depot A", holdings)
        self.assertIn("0.125 Stück", holdings)
        self.assertIn("Depot B", holdings)
        self.assertIn("3 Stück", holdings)
        self.assertNotIn("Verrechnung", holdings)
        self.assertIn(f"/transactions?account={self.depot_b.account_id}&instrument={self.fund.instrument_id}", holdings)
        bookings = self._section(html, 'id="instrument-bookings"')
        self.assertLess(bookings.index("2026-01-05"), bookings.index("2026-01-03"), "neueste zuerst")
        self.assertIn(f'href="/transactions?instrument={self.fund.instrument_id}"', html)
        early = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-01-04")
        self.assertNotIn("Depot B", self._section(early, 'id="instrument-holdings"'), "Depot B erst ab 5. Januar")

    def test_depot_and_instrument_pages_show_report_current_and_report_difference(self):
        self.assertEqual(_quantity_text(RationalAmount(1, 3)), "1/3", "nicht terminierende Mengen werden exakt als Bruch gezeigt")
        history = (
            DepotReportReconciliation("report-1", self.depot.account_id, self.fund.instrument_id, date(2026, 1, 31),
                                      RationalAmount.from_decimal("0.125"), RationalAmount.from_decimal("0.1"),
                                      RationalAmount.from_decimal("0.025"), "report-document"),
            DepotReportReconciliation("report-2", self.depot.account_id, self.fund.instrument_id, date(2026, 2, 1),
                                      RationalAmount.from_decimal("0.125"), RationalAmount.from_decimal("0.125"),
                                      RationalAmount.from_decimal("0"), "matching-report"),
        )
        holdings = DepotHoldings(date(2026, 2, 1), 10, (
            DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 2, 1), date(2026, 1, 31),
                         RationalAmount.from_decimal("0.125"), RationalAmount.from_decimal("0.125"), "reported",
                         "report-document", RationalAmount.from_decimal("0.1"), RationalAmount.from_decimal("0.025")),
        ), history)
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings):
            depot = self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01")
            instrument = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01")
        for html, table in ((depot, 'id="depot-report-holdings"'), (instrument, 'id="instrument-report-holdings"')):
            report = self._section(html, table)
            self.assertIn("2026-01-31", report)
            self.assertIn("0.125 Stück", report)
            self.assertIn("Bankbestand (belegt)", report)
            self.assertIn("0.025 Stück", report)
            self.assertIn('/documents/report-document', report)
        self.assertIn('id="depot-report-deviations"', depot)
        self.assertIn('id="instrument-report-deviations"', instrument)
        self.assertIn("0.1 Stück", depot)
        self.assertIn("Laut Buchungen", depot)
        deviations = depot[depot.index('id="depot-report-deviations"'):]
        self.assertIn('/documents/report-document', deviations)
        self.assertNotIn('/documents/matching-report', deviations, "stimmige Reportpositionen gehören nicht in die Abweichungsliste")

    def test_depot_page_shows_price_and_market_value_with_core_total(self):
        """Nutzerauftrag 21.12.2026: Kontoseite zeigt Kurs, Kursdatum, Quelle und Kurswert aus der Kernbewertung
        (DepotHolding.valuation) und die Kurswertsumme des Kerns (totals_with_calculated), auf Cent gerundet."""
        from dataclasses import replace

        from portman_v10.application.contracts import DepotMetricTotal, DepotValuation
        valuation = DepotValuation(RationalAmount(50000), "USD", date(2026, 2, 1), "api", RationalAmount(40000), "EUR",
                                   RationalAmount.from_decimal("5000.123"))
        holding = DepotHolding(self.depot.account_id, self.fund.instrument_id, date(2026, 2, 1), None, None,
                               RationalAmount.from_decimal("0.125"), "bookings_only", None, None, None)
        holdings = DepotHoldings(date(2026, 2, 1), 10, (replace(holding, valuation=valuation),), (),
                                 totals_with_calculated=(DepotMetricTotal("market_value", "EUR", ExactValue("5000.123"),
                                                                          "complete", 1, 0),))
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=holdings):
            report = self._section(self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01"), 'id="depot-report-holdings"')
        self.assertIn("Kurswert am 2026-02-01", report)
        self.assertIn("50000", report)
        self.assertIn("2026-02-01 · Kurs-API · Kurs 1.25", report)
        self.assertIn("≈ 5000.12</span> EUR", report)
        self.assertIn("Kurswert gesamt", report)
        with patch.object(SQLiteStore, "get_depot_holdings", return_value=replace(holdings, items=(holding,), totals_with_calculated=())):
            unknown = self._section(self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01"), 'id="depot-report-holdings"')
        self.assertIn("kein Kurs bekannt", unknown)
        self.assertNotIn("Kurswert gesamt", unknown, "ohne Kernsumme keine selbst gerechnete Summe")

    def test_history_lists_change_days_up_to_the_as_of_date(self):
        """V10-69: Verlauf direkt aus list_balance_history, nur bis zum Stichtag."""
        html = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01")
        history = self._section(html, 'id="balance-history"')
        self.assertLess(history.index("2026-01-03"), history.index("2026-01-05"), "älteste zuerst")
        self.assertIn("Depot A", history)
        self.assertIn("0.125 Stück", history)
        self.assertIn("Depot B", history)
        early = self._section(self._get(f"/instruments/{self.fund.instrument_id}?date=2026-01-04"), 'id="balance-history"')
        self.assertNotIn("2026-01-05", early)
        depot = self._section(self._get(f"/accounts/{self.depot.account_id}?date=2026-02-01"), 'id="balance-history"')
        self.assertIn("2026-01-03", depot)
        self.assertIn("Indexfonds", depot)
        self.assertNotIn("Depot B", depot, "nur das eigene Depot")
        before = self._get(f"/accounts/{self.depot.account_id}?date=2026-01-01")
        self.assertIn('id="history-empty"', before)

    def test_history_pages_and_reports_stale_cursor(self):
        point = BalanceHistoryPoint(self.depot.account_id, date(2026, 1, 3), None, None, None, self.fund.instrument_id, "unknown")
        calls = []

        def history(_workflow, **arguments):
            calls.append(arguments)
            if arguments["cursor"] == "alt":
                raise ApplicationError(ErrorCode.STALE_REVISION, "Cursor veraltet")
            return BalanceHistoryPage((point,), "c2", 9)
        with patch.object(ImportWorkflow, "list_balance_history", history):
            html = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01")
            stale = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01&history_cursor=alt")
        self.assertEqual((calls[0]["instrument_id"], calls[0]["date_to"]), (self.fund.instrument_id, date(2026, 2, 1)))
        self.assertIn(f'href="/instruments/{self.fund.instrument_id}?date=2026-02-01&history_cursor=c2#history"', html)
        row = self._section(html, 'id="balance-history"')
        self.assertIn("Unbekannt</td>", row, "unbekannt bleibt ohne Einheit und nicht 0")
        self.assertIn("Bestandsverlauf hat sich geändert", stale)

    def test_history_shows_cause_and_basis_from_core(self):
        """Nutzerauftrag 8. Dezember 2026: Spalte „Ursache“ – Report, Vorgänge und „berechnet“/„ohne Report“ aus dem Kern."""
        points = (
            BalanceHistoryPoint(self.depot.account_id, date(2026, 1, 3), None, None, None, self.fund.instrument_id, "complete",
                                ("BUY",), basis="movements"),
            BalanceHistoryPoint(self.depot.account_id, date(2026, 1, 31), None, None, None, self.fund.instrument_id, "complete",
                                ("DIVIDEND",), report=True, basis="report"),
            BalanceHistoryPoint(self.depot.account_id, date(2026, 2, 1), None, None, None, self.fund.instrument_id, "complete",
                                ("SELL",), basis="calculated"),
        )
        with patch.object(ImportWorkflow, "list_balance_history", lambda _workflow, **_arguments: BalanceHistoryPage(points, None, 9)):
            html = self._get(f"/instruments/{self.fund.instrument_id}?date=2026-02-01")
        rows = self._section(html, 'id="balance-history"').split("<tr")
        self.assertIn("<th>Ursache</th>", rows[1])
        self.assertIn("Kauf <small>ohne Report</small>", rows[2])
        self.assertIn("Report · Ertrag/Dividende</td>", rows[3])
        self.assertIn("Verkauf <small>berechnet</small>", rows[4])

    def test_instrument_list_links_detail_and_unknown_instrument_is_404(self):
        self.assertIn(f'href="/instruments/{self.fund.instrument_id}"', self._get("/instruments"))
        self._get("/instruments/gibt-es-nicht", status=404)
        self._get("/instruments/new")


if __name__ == "__main__":
    unittest.main()
