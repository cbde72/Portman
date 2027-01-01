"""Parserauftrag 4.70: Baader-Kryptoabrechnung (Kauf) ergänzt die Auszugsbuchung „Krypto Kauf KRY …“ als Zweitbeleg.

Instrument nur über das Kürzel (Kennung „ticker“), Bestandskonto = Kryptokonto mit dem belasteten Konto als
Referenzkonto, Treffer nur über die Vorgangsnummer im Buchungstext. Synthetische Belege, keine echten Daten."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import (
    AccountIdentifier, AccountInput, CommitImport, DocumentUpload, ExecuteRollback, ImportStart, InstrumentIdentifier,
    InstrumentInput, OpeningBalanceInput, ReleaseDocumentAssignments, RollbackSelection,
)
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from synthetic_pdf import make_text_pdf
from test_baader_statement import assert_statement_reimport_links

STATEMENT = """Baader Bank AG Musterstraße 1 85716 Unterschleißheim
Konto-Nr.: 1234567005
IBAN: DE00 7003 3100 1234 5670 05
Perioden-Kontoauszug: EUR-Konto
Periodenauszugs-Nr. 026001
Erläuterungen
Buchungstag
Valuta
Gutschrift
100,00
Belastung
in EUR
in EUR
Kontostand in EUR am 31.05.2026
04.06.2026
04.06.2026
Krypto Kauf
25,00
-
KRY 000000012345
Muster Coin STK 0,00050000
Kurs EUR 50.000,000
Vorgangs-Nr.: KRY 000000012345
Kontostand in EUR am 30.06.2026
75,00
Seite 1/1
"""
NOTE = """Baader Bank AG Weihenstephaner Straße 4 85716 Unterschleißheim
Stammnr.: 1234567
Vorgangs-Nr.: KRY 000000012345
Abrechnung über den Kauf von Kryptowerten
Auftragsdatum 02.06.2026
Nominale Kennung: MCN Kurs
STK 0,00050000 Muster Coin EUR 50.000,000
Ausführungsplatz: außerbörslich Muster Markets BV
Kurswert EUR 25,00
Zu Lasten Konto 1234567005 Valuta: 04.06.2026 EUR 25,00
STK 0,00050000 EUR 50.000,000 Muster Markets BV 02.06.2026 10:00:00:00
"""


@patch("portman_v10.infrastructure.document_storage.os.link",
       side_effect=lambda source, destination: Path(destination).write_bytes(Path(source).read_bytes()))
class BaaderCryptoTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = SQLiteStore(root / "v10.sqlite")
        self.store.migrate()
        self.cash = self.store.save_account(AccountInput(
            "Baader Verrechnungskonto", "cash", "settlement", "Baader Bank", currency="EUR",
            identifiers=(AccountIdentifier("account_number", "baader bank", "1234567005"),)), None)
        self.crypto = self.store.save_account(AccountInput(
            "Krypto", "position", "crypto", "Baader Bank", reference_account_id=self.cash.account_id), None)
        self.store.record_opening(OpeningBalanceInput("baader-opening", self.cash.account_id, date(2026, 5, 31), "EUR", ExactValue("100")))
        self.workflow = ImportWorkflow(self.store, root)
        self.addCleanup(self.workflow.close)

    def _coin(self):
        return self.store.save_instrument(InstrumentInput(
            "Muster Coin", "crypto", identifiers=(InstrumentIdentifier("instrument", "ticker", "standard", "MCN"),)), None)

    def _import(self, name, text):
        uploaded = self.workflow.upload_document(DocumentUpload(name, make_text_pdf(text)))
        job = self.workflow.wait(self.workflow.start_import(ImportStart((uploaded.document.document_id,))).job_id, 30)
        return job, self.workflow.get_import_preview(job.import_id), self.workflow.get_import_review_state(job.import_id)

    def _query(self, sql, *args):
        connection = self.store.connect()
        try:
            return [tuple(row) for row in connection.execute(sql, args)]
        finally:
            connection.close()

    def _statement(self, text=STATEMENT):
        job, preview, review = self._import("baader-periode.pdf", text)
        self.assertTrue(review.commit_ready, [(s.blocker_code, s.blocker_message) for s in review.items])
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-periode"))
        return self._query("SELECT event_id FROM events WHERE purpose LIKE 'Krypto Kauf%'")[0][0]

    def test_crypto_note_completes_statement_booking_with_quantity_and_lot(self, _link):
        coin = self._coin()
        # Ohne Kurs im Buchungstext bleibt die Auszugsbuchung eine reine Geldbuchung (4.71 greift nicht).
        booking = self._statement(STATEMENT.replace("Kurs EUR 50.000,000\n", ""))
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", booking), [("CASH_BOOKING",)])
        job, preview, review = self._import("baader-krypto.pdf", NOTE)
        self.assertEqual(preview.documents[0].handler_id, "kryptoabrechnung")
        item = preview.items[0]
        quantity = next(value for value in item.movements if value.movement_type == "quantity")
        self.assertEqual((quantity.account_id, quantity.account_assignment, quantity.instrument_id, quantity.amount.text),
                         (self.crypto.account_id, "depot_reference", coin.instrument_id, "0.0005"))
        self.assertIsNone(quantity.instrument_isin)
        self.assertIsNone(quantity.instrument_wkn)
        self.assertEqual(dict(item.references)["security_ticker"], "MCN")
        state = review.items[0]
        self.assertEqual(state.automatic_action, "link", (state.blocker_code, state.blocker_message))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-krypto"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids), ((), (booking,)))
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", booking), [("BUY",)])
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE event_id=? AND instrument_id IS NULL", booking), [(1,)])
        self.assertEqual(self._query("SELECT account_id,instrument_id,quantity_decimal FROM positions WHERE event_id=? "
                                     "AND instrument_id IS NOT NULL", booking),
                         [(self.crypto.account_id, coin.instrument_id, "0.0005")])
        self.assertEqual(self._query("SELECT original_quantity_decimal,original_cost_decimal,fee_decimal FROM acquisition_lots "
                                     "WHERE account_id=?", self.crypto.account_id), [("0.0005", "25", "0")])
        # Kontostand bleibt der des Auszugs: keine zweite Geldbewegung.
        line = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.cash.account_id,)).lines
                    if line.instrument_id is None)
        self.assertEqual(line.value.text, "75")

        rollback = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "krypto-zurueck"))
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", booking), [("CASH_BOOKING",)])
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE event_id=?", booking), [(1,)])
        self.assertEqual(self._query("SELECT count(*) FROM acquisition_lots WHERE account_id=?", self.crypto.account_id), [(0,)])

    def test_missing_ticker_instrument_blocks_link_and_creates_no_instrument(self, _link):
        self._statement()
        _job, preview, review = self._import("baader-krypto.pdf", NOTE)
        item = preview.items[0]
        self.assertTrue(any("Kürzel MCN" in field for field in item.missing_fields), item.missing_fields)
        self.assertNotEqual(review.items[0].automatic_action, "link")
        self.assertEqual(self._query("SELECT count(*) FROM instruments"), [(0,)])

    def test_statement_with_other_reference_is_no_automatic_target(self, _link):
        self._coin()
        self._statement(STATEMENT.replace("KRY 000000012345", "KRY 000000099999"))
        _job, preview, review = self._import("baader-krypto.pdf", NOTE)
        quantity = next(value for value in preview.items[0].movements if value.movement_type == "quantity")
        self.assertTrue(quantity.account_id and quantity.instrument_id)  # nur die Vorgangsnummer fehlt im Buchungstext
        self.assertNotEqual(review.items[0].automatic_action, "link")
        self.assertFalse(self.store.purchase_instrument_targets(preview.items[0]))

    def test_crypto_account_must_be_unique_for_reference_account(self, _link):
        self._coin()
        self.store.save_account(AccountInput(
            "Krypto 2", "position", "crypto", "Baader Bank", reference_account_id=self.cash.account_id), None)
        self._statement()
        _job, preview, _review = self._import("baader-krypto.pdf", NOTE)
        quantity = next(value for value in preview.items[0].movements if value.movement_type == "quantity")
        self.assertIsNone(quantity.account_id)
        self.assertTrue(any("Mehrere Kryptokonten" in field for field in preview.items[0].missing_fields))

    # Parserauftrag 4.71: Stückzahl laut Buchungstext des Auszugs (Kursabrechnung fehlt oder ist reines Bild).

    def _holdings(self, booking):
        return (self._query("SELECT kind FROM events WHERE event_id=?", booking),
                self._query("SELECT account_id,instrument_id,quantity_decimal FROM positions WHERE event_id=? "
                            "AND instrument_id IS NOT NULL", booking),
                self._query("SELECT original_quantity_decimal,original_cost_decimal,fee_decimal FROM acquisition_lots "
                            "WHERE account_id=?", self.crypto.account_id))

    def test_statement_books_printed_quantity_and_lot_and_rollback_removes_it(self, _link):
        coin = self._coin()
        uploaded_job, preview, _review = self._import("baader-periode.pdf", STATEMENT)
        self.assertEqual(dict(preview.items[0].references)["statement_crypto_quantity"], "0.00050000")
        self.workflow.commit_import(CommitImport(uploaded_job.import_id, preview.revision, "baader-periode"))
        booking = self._query("SELECT event_id FROM events WHERE purpose LIKE 'Krypto Kauf%'")[0][0]
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        cash = next(line for line in self.workflow.get_overview(date(2026, 6, 30), (self.cash.account_id,)).lines
                    if line.instrument_id is None)
        self.assertEqual(cash.value.text, "75")
        rollback = self.workflow.preview_rollback(RollbackSelection((uploaded_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(rollback.plan_id, rollback.revision, "auszug-zurueck"))
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE account_id=?", self.crypto.account_id), [(0,)])
        self.assertEqual(self._query("SELECT count(*) FROM acquisition_lots"), [(0,)])

    def test_note_after_statement_booking_is_second_evidence_without_second_quantity(self, _link):
        coin = self._coin()
        booking = self._statement()
        job, preview, review = self._import("baader-krypto.pdf", NOTE)
        self.assertEqual(review.items[0].automatic_action, "link", (review.items[0].blocker_code, review.items[0].blocker_message))
        report = self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-krypto"))
        self.assertEqual((report.created_event_ids, report.linked_event_ids), ((), (booking,)))
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE event_id=?", booking), [(2,)])
        self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", booking), [(2,)])

    def test_statement_note_with_other_quantity_is_no_automatic_target(self, _link):
        self._coin()
        self._statement()
        _job, preview, review = self._import("baader-krypto.pdf", NOTE.replace("0,00050000", "0,00040000").replace(
            "EUR 50.000,000", "EUR 62.500,000"))
        self.assertNotEqual(review.items[0].automatic_action, "link")
        self.assertFalse(self.store.purchase_instrument_targets(preview.items[0]))

    def test_statement_books_crypto_quantity_with_two_equal_debits_on_one_day(self, _link):
        coin = self._coin()
        text = STATEMENT.replace(
            "Kontostand in EUR am 30.06.2026\n75,00",
            "04.06.2026\n04.06.2026\nKauf\n25,00\n-\nMuster ETF\n"
            "ISIN DE000BASF111\nSTK 1\nVorgangs-Nr.: WWUM 00000012346\n"
            "Kontostand in EUR am 30.06.2026\n50,00",
        )
        booking = self._statement(text)
        self.assertEqual(self._holdings(booking), (
            [("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")], [("0.0005", "25", "0")]))
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE amount_decimal='-25'"), [(2,)])

    def test_reparse_books_quantity_once_instrument_exists(self, _link):
        booking = self._statement()
        self.assertEqual(self._holdings(booking), ([("CASH_BOOKING",)], [], []))
        coin = self._coin()
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(run.counts).get("Krypto-Kauf: Stückzahl aus Kontoauszug gebucht"), 1, run.counts)
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        again = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(again.counts).get("Krypto-Kauf: Stückzahl bereits gleich"), 1, again.counts)
        self.assertEqual(self._query("SELECT count(*) FROM acquisition_lots"), [(1,)])

    def _statement_and_note(self):
        coin = self._coin()
        booking = self._statement()
        statement_import = self._query(
            "SELECT import_id FROM import_contributions WHERE event_id=? AND field_name='kind' AND action='set'", booking)[0][0]
        job, preview, _review = self._import("baader-krypto.pdf", NOTE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "baader-krypto"))
        return coin, booking, statement_import, job.import_id

    def _rollback(self, *import_ids):
        plan = self.workflow.preview_rollback(RollbackSelection(tuple(import_ids)))
        self.assertEqual(plan.unresolved_dependencies, ())
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "zurueck-" + "-".join(import_ids)))

    def test_statement_keeps_the_coins_after_rollback_of_the_settlement(self, _link):
        """V10-504: Abrechnung zuerst, dann der Auszug mit denselben Stücken."""
        self._coin()
        job, preview, _review = self._import("baader-krypto.pdf", NOTE)
        self.workflow.commit_import(CommitImport(job.import_id, preview.revision, "abrechnung"))
        statement, preview, _review = self._import("auszug.pdf", STATEMENT)
        self.workflow.commit_import(CommitImport(statement.import_id, preview.revision, "auszug"))
        self._rollback(job.import_id)
        self.assertEqual(self._query("SELECT e.kind,p.quantity_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
                                     "WHERE p.instrument_id IS NOT NULL"), [("BUY", "0.0005")])
        self._rollback(statement.import_id)
        self.assertEqual(self._query("SELECT e.kind,p.quantity_decimal FROM events e JOIN positions p ON p.event_id=e.event_id "
                                     "WHERE e.kind<>'opening_balance'"), [])

    def test_remaining_statement_keeps_the_coin_of_the_booking_in_either_order(self, _link):
        """V10-507: Zuordnung zum Coin und Buchungsart bleiben, solange ein Beleg den Kauf trägt."""
        coin = self._coin()
        imports = {}

        def book(name, text):
            job, preview, _review = self._import(name, text)
            self.workflow.commit_import(CommitImport(job.import_id, preview.revision, name))
            imports[name] = job.import_id

        def evidence():
            return (self._query("SELECT a.import_id,a.depot_account_id,a.instrument_id FROM event_instrument_attributions a"),
                    self._query("SELECT movement_type,import_id FROM position_cash_types"))
        for order in (("abrechnung", "auszug"), ("auszug", "abrechnung")):
            with self.subTest(order=order):
                for name in order:
                    book(name + "-".join(order), {"abrechnung": NOTE, "auszug": STATEMENT}[name] + "\n" * (order[0] == "auszug"))
                statement = imports["auszug" + "-".join(order)]
                self._rollback(imports["abrechnung" + "-".join(order)])
                self.assertEqual(evidence(), ([(statement, self.crypto.account_id, coin.instrument_id)], [("SECURITY_BUY", statement)]))
                self._rollback(statement)
                self.assertEqual(evidence(), ([], []))
        self.assertEqual(self.workflow.check_integrity().findings, ())

    def test_position_without_report_is_valued_at_price_of_last_trade(self, _link):
        """Nutzerauftrag 8. Dezember 2026: Kryptokonto ohne Report → letzter bekannter Kurs = gedruckter Kurs der
        letzten Abrechnung bzw. Auszugszeile; Kurswert = Bestand × Kurs, Wertentwicklung gegen den FIFO-Einstand.
        Fehlt der Kurs am letzten Kauf, bleibt die Bewertung unbekannt (kein älterer Kurs); die Nachauswertung trägt
        den gedruckten Kurs an Altbuchungen nach. Bankwerte (Kurswert/G/V laut Report) bleiben leer."""
        from portman_v10.domain.rational import RationalAmount

        def holding():
            return next(item for item in self.workflow.get_depot_holdings(date(2026, 6, 30)).items
                        if item.account_id == self.crypto.account_id)

        self._coin()
        booking = self._statement()
        valued = holding()
        self.assertEqual((valued.status, valued.current_quantity), ("bookings_only", RationalAmount.from_decimal("0.0005")))
        self.assertEqual((valued.last_trade_price, valued.last_trade_price_currency, valued.last_trade_event_id),
                         (RationalAmount(50000), "EUR", booking))
        self.assertIsNotNone(valued.last_trade_price_date)
        self.assertEqual((valued.calculated_market_value, valued.calculated_purchase_value, valued.calculated_gain_loss,
                          valued.calculated_return_ratio, valued.calculated_value_currency),
                         (RationalAmount(25), RationalAmount(25), RationalAmount(0), RationalAmount(0), "EUR"))
        self.assertEqual((valued.market_value, valued.gain_loss, valued.price), (None, None, None))
        self.assertFalse([item for item in self.workflow.get_depot_holdings(date(2026, 5, 31)).items
                          if item.account_id == self.crypto.account_id and item.calculated_market_value is not None])

        # Altstand ohne gespeicherten Kurs: unbekannt; Nachauswertung ergänzt ihn einmal.
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM event_components WHERE component_type='trade_value' AND component_subtype='price'")
            SQLiteStore._bump_metadata_revision(connection)
        self.assertEqual((holding().last_trade_price, holding().calculated_market_value), (None, None))
        run = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertEqual(dict(run.counts).get("Kurse laut Beleg ergänzt"), 1, run.counts)
        self.assertEqual(holding().calculated_market_value, RationalAmount(25))
        again = self.workflow.wait_reparse(None) if self.workflow.start_reparse() else None
        self.assertIsNone(dict(again.counts).get("Kurse laut Beleg ergänzt"), again.counts)
        self.assertEqual(self._query("SELECT count(*) FROM event_components WHERE component_subtype='price'"), [(1,)])

    def test_fetched_api_price_values_position_after_last_trade(self, _link):
        """Nutzerentscheidung 8. Dezember 2026 („Kurse abrufen“): Schlusskurs der Kurs-API, neuer als die letzte
        Abrechnung, bewertet die Position: Bestand × Kurs ÷ EZB-Kurs in EUR, G/V gegen den FIFO-Einstand; in den Summen
        als berechnet gezählt. Krypto ohne ISIN über die Namenssuche der API. Ein älterer Kurs bewertet nicht."""
        from decimal import Decimal

        from portman_v10.domain.rational import RationalAmount
        from portman_v10.infrastructure.price_api import ApiClose

        class FakeApi:
            api_url = "http://kurs-api.test/api/v1"

            def __init__(self, close):
                self.close, self.calls = close, []

            def latest_close(self, symbol, as_of, include_today=False):
                self.calls.append(symbol)
                return self.close if symbol == "MCN-USD" else None

            def crypto_symbol(self, name):
                return "MCN-USD" if name == "Muster Coin" else None

        class FakeRates:
            def latest_reference_rate(self, currency, day):
                return (Decimal("1.25"), day) if currency == "USD" else None

        def holding(day=date(2026, 6, 30)):
            return next(item for item in self.workflow.get_depot_holdings(day, include_history=False).items
                        if item.account_id == self.crypto.account_id)

        self._coin()
        self._statement()
        self.workflow.parser.ecb_rate_cache = FakeRates()
        api = FakeApi(ApiClose(date(2026, 6, 29), Decimal("62500"), "USD", "yahoo", "MCN-USD"))
        result = self.workflow.fetch_api_prices(date(2026, 6, 30), price_api=api)
        self.assertEqual((result["saved"], result["missing"], result["rates"], result["without_rate"]), (1, 0, 1, 0))
        self.assertEqual(self._query("SELECT price_decimal,currency,source FROM market_prices"), [("62500", "USD", "kurs-api:yahoo")])
        valued = holding()
        # 0,0005 × 62.500 USD ÷ 1,25 USD/EUR = 25 EUR; Einstand 25 EUR → G/V 0.
        self.assertEqual((valued.api_market_value, valued.api_purchase_value, valued.api_gain_loss, valued.api_value_currency,
                          valued.api_fx_rate, valued.api_purchase_source),
                         (RationalAmount(25), RationalAmount(25), RationalAmount(0), "EUR", RationalAmount.from_decimal("1.25"),
                          "calculated"))
        self.assertEqual((valued.market_value, valued.gain_loss), (None, None), "kein Bankwert")
        holdings = self.workflow.get_depot_holdings(date(2026, 6, 30), include_history=False)
        self.assertIn(("market_value", "EUR", 1), holdings.calculated_counts)

        # Kurs nach Kursanstieg: 75.000 USD → 30 EUR, G/V +5 EUR.
        api.close = ApiClose(date(2026, 6, 30), Decimal("75000"), "USD", "yahoo", "MCN-USD")
        self.workflow.fetch_api_prices(date(2026, 6, 30), price_api=api)
        self.assertEqual((holding().api_market_value, holding().api_gain_loss), (RationalAmount(30), RationalAmount(5)))
        # Stichtag vor dem API-Kurs: dieser Kurs gilt nicht; Kurs nicht neuer als die Abrechnung: keine Bewertung.
        self.assertIsNone(holding(date(2026, 6, 10)).api_price)
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM market_prices WHERE as_of<>'2026-06-30'")
            connection.execute("UPDATE market_prices SET as_of='2026-06-01'")
            SQLiteStore._bump_metadata_revision(connection)
        stale = holding()
        self.assertEqual((stale.api_price, stale.api_market_value), (RationalAmount(75000), None))

    def test_crypto_with_ticker_is_valued_with_todays_euro_pair_first(self, _link):
        """Nutzerauftrag 21.12.2026 (Wert „jetzt“ wie bei der Bank): gepflegtes Kürzel → zuerst das Euro-Paar mit dem
        Tageswert des laufenden Tages, ohne Umrechnung über einen Dollarkurs; USD-Paar nur, wenn kein Euro-Paar da ist."""
        from decimal import Decimal

        from portman_v10.domain.rational import RationalAmount
        from portman_v10.infrastructure.price_api import ApiClose

        class FakeApi:
            api_url = "http://kurs-api.test/api/v1"

            def __init__(self, pairs):
                self.pairs, self.calls = pairs, []

            def latest_close(self, symbol, as_of, include_today=False):
                self.calls.append((symbol, include_today))
                return self.pairs.get(symbol)

            def crypto_symbol(self, name):
                return None

        coin = self._coin()
        self.store.save_instrument(InstrumentInput(
            "Muster Coin", "crypto", instrument_id=coin.instrument_id,
            identifiers=(InstrumentIdentifier("manual", "ticker", "standard", "MCN"),)), coin.revision)
        self._statement()
        api = FakeApi({"MCN-EUR": ApiClose(date(2026, 6, 30), Decimal("50000"), "EUR", "yahoo", "MCN-EUR"),
                       "MCN-USD": ApiClose(date(2026, 6, 29), Decimal("62500"), "USD", "yahoo", "MCN-USD")})
        result = self.workflow.fetch_api_prices(date(2026, 6, 30), price_api=api)
        self.assertEqual((result["saved"], result["rates"]), (1, 0), "Euro-Kurs braucht keinen Wechselkurs")
        self.assertEqual(api.calls[-1], ("MCN-EUR", True))
        self.assertEqual(self._query("SELECT as_of,price_decimal,currency FROM market_prices"), [("2026-06-30", "50000", "EUR")])
        valued = next(item for item in self.workflow.get_depot_holdings(date(2026, 6, 30), include_history=False).items
                      if item.account_id == self.crypto.account_id)
        self.assertEqual(valued.api_market_value, RationalAmount(25))  # 0,0005 × 50.000 EUR
        api.pairs.pop("MCN-EUR")
        api.calls.clear()
        self.workflow.fetch_api_prices(date(2026, 6, 30), price_api=api)
        self.assertEqual([symbol for symbol, _ in api.calls if symbol.startswith("MCN")], ["MCN-EUR", "MCN-USD"])

    def test_statement_rollback_keeps_purchase_proven_by_note_p3(self, _link):
        """Prüfbefund P3: Auszug (4.71) zurück, Kryptoabrechnung bleibt – der Vorgang bleibt ein Kauf mit Stück und
        Tranche statt einer Geldbuchung mit Stückposition. Danach auch die Abrechnung zurück: nichts bleibt."""
        coin, booking, statement_import, note_import = self._statement_and_note()
        self._rollback(statement_import)
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        self._rollback(note_import)
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE event_id=?", booking), [(0,)])
        self.assertEqual(self._query("SELECT count(*) FROM positions WHERE account_id=?", self.crypto.account_id), [(0,)])
        self.assertEqual(self._query("SELECT count(*) FROM acquisition_lots"), [(0,)])

    def test_note_carrying_purchase_alone_cannot_be_released_n3(self, _link):
        """Nachprüfung N3: Nach der Rücknahme des Auszugs trägt nur noch die zugeordnete Abrechnung den Kauf. Lösen
        hinterließe eine Buchung ohne Beleg und Herkunft; es wird mit Grund abgelehnt, die Importrücknahme entfernt alles."""
        coin, booking, statement_import, note_import = self._statement_and_note()
        self._rollback(statement_import)
        assignment, = self.workflow.list_document_assignments("assigned").items
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        result = self.store.release_document_assignments(ReleaseDocumentAssignments(revision, (assignment.assignment_id,)))
        self.assertEqual(result.released_assignment_ids, ())
        (retained_id, reason), = result.retained
        self.assertEqual(retained_id, assignment.assignment_id)
        self.assertIn("nur noch von diesem Beleg getragen", reason)
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", booking), [(1,)])
        self._rollback(note_import)
        self.assertEqual(self._query("SELECT count(*) FROM events WHERE event_id=?", booking), [(0,)])

    def test_note_can_still_be_released_while_statement_stays_n3(self, _link):
        """Gegenprobe: Solange der Auszug aktiv ist, bleibt Lösen möglich; der Kauf bleibt aus dem Auszug belegt."""
        coin, booking, _statement_import, _note_import = self._statement_and_note()
        assignment, = self.workflow.list_document_assignments("assigned").items
        revision = self._query("SELECT data_revision FROM app_state")[0][0]
        result = self.store.release_document_assignments(ReleaseDocumentAssignments(revision, (assignment.assignment_id,)))
        self.assertEqual(result.released_assignment_ids, (assignment.assignment_id,))
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))

    def test_note_rollback_keeps_statement_purchase_p3(self, _link):
        """Gegenrichtung: Abrechnung zurück – der Auszug belegt den Kauf weiter."""
        coin, booking, _statement_import, note_import = self._statement_and_note()
        self._rollback(note_import)
        self.assertEqual(self._holdings(booking), ([("BUY",)], [(self.crypto.account_id, coin.instrument_id, "0.0005")],
                                                   [("0.0005", "25", "0")]))
        self.assertEqual(self._query("SELECT count(*) FROM event_documents WHERE event_id=?", booking), [(1,)])

    def test_reimport_after_statement_quantity_links_purchase_p7(self, _link):
        """Prüfbefund P7 (4.71): Kauf allein aus dem Auszug (keine Kryptoabrechnung); der Wiederimport des Auszugs ist
        Zweitbeleg statt Quellkonflikt."""
        self._coin()
        booking = self._statement()
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", booking), [("BUY",)])
        assert_statement_reimport_links(self, STATEMENT, (booking,))

    def test_reimport_after_statement_and_note_links_purchase_p7(self, _link):
        """P7 mit Kryptoabrechnung als weiterem Beleg."""
        _coin, booking, _statement_import, _note_import = self._statement_and_note()
        assert_statement_reimport_links(self, STATEMENT, (booking,))

    def test_reimport_of_plain_cash_row_is_linked_p7(self, _link):
        """Gegenprobe: ohne Instrument bleibt die Zeile CASH_BOOKING und wird wie bisher automatisch verknüpft."""
        booking = self._statement()
        _job, _preview, review = self._import("baader-periode-kopie.pdf", STATEMENT + "\n ")
        self.assertEqual([state.automatic_action for state in review.items], ["link"])
        self.assertEqual(self._query("SELECT kind FROM events WHERE event_id=?", booking), [("CASH_BOOKING",)])


if __name__ == "__main__":
    unittest.main()
