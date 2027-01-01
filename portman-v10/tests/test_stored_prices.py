"""V10-501: falsche Kurse löschen; der Abruf legt sie nicht wieder an. Nur synthetische Daten."""
import re
import unittest
from datetime import date, timedelta
from decimal import Decimal
from html import unescape

import test_instrument_returns
from portman_v10.application.contracts import ApplicationError, ErrorCode, MarketPriceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.last_change import last_change
from portman_v10.infrastructure.price_api import ApiClose
from portman_v10.infrastructure.server_sync_profile import change_key
from portman_v10.web.server import create_app
from test_web_neu_analyse import BASE_URL

DAY = date(2026, 3, 31)
MAR = test_instrument_returns.MAR


class StoredPricesTests(test_instrument_returns.StoredReturnsTests):
    def setUp(self):
        super().setUp()
        self.store = self.workflow.store
        self.wrong = self.quote("7", date(2025, 11, 28))

    def quote(self, price, day=DAY, source="kurs-api:yahoo"):
        value = MarketPriceInput(self.fund, day, ExactValue(price), "EUR", source, "2026-04-01T08:00:00+02:00", "complete")
        self.store.save_market_price(value)
        return value

    def stored(self, year=2025):
        return self.workflow.list_stored_prices(self.fund, year)

    def delete_wrong(self):
        price = self.stored().prices[0]
        self.assertEqual(self.workflow.delete_stored_prices(self.fund, ((price.price_id, price.revision),)), 1)
        return price

    def revision(self):
        connection = self.store.connect()
        try:
            return connection.execute("SELECT data_revision FROM app_state").fetchone()[0]
        finally:
            connection.close()

    def test_deleted_price_stays_away_until_the_source_names_another_value(self):
        self.delete_wrong()
        self.assertEqual((self.stored().prices and self.stored().year == 2025, [item.price for item in self.stored().deleted]), (False, ["7"]))
        before = self.revision()
        self.assertEqual(self.store.save_market_price(self.wrong).revision, 0)
        self.assertEqual(self.store.save_market_prices((self.wrong,)), 0)
        self.assertEqual(self.revision(), before, "ein gesperrter Kurs erzeugt keine Datenrevision")
        self.quote("101", date(2025, 11, 28))
        self.assertEqual([item.price for item in self.stored().prices], ["101"])

    def test_manual_price_can_be_entered_again(self):
        manual = self.quote("50", date(2024, 5, 2), "manuell:test")
        price = self.stored(2024).prices[0]
        self.workflow.delete_stored_prices(self.fund, ((price.price_id, price.revision),))
        self.store.save_market_price(manual)
        self.assertEqual(len(self.stored(2024).prices), 1)

    def test_restore_brings_the_price_back_once_and_never_overwrites(self):
        price = self.delete_wrong()
        self.workflow.restore_stored_price(self.fund, price.price_id)
        self.assertEqual(([item.price for item in self.stored().prices], self.stored().deleted), (["7"], ()))
        with self.assertRaises(ApplicationError):
            self.workflow.restore_stored_price(self.fund, price.price_id)
        self.assertEqual(self.store.save_market_price(self.wrong).price_id, price.price_id, "wieder ein gewöhnlicher Kurs")
        self.delete_wrong()
        self.quote("101", date(2025, 11, 28))
        with self.assertRaises(ApplicationError) as failure:
            self.workflow.restore_stored_price(self.fund, price.price_id)
        self.assertEqual(failure.exception.code, ErrorCode.SOURCE_CONFLICT)

    def test_outdated_or_foreign_selection_deletes_nothing(self):
        self.quote("8", date(2025, 12, 30))
        first, second = self.stored().prices
        for chosen in (((first.price_id, first.revision), (second.price_id, second.revision + 1)), ((first.price_id, first.revision), ("fremd", 1)), ()):
            with self.assertRaises(ApplicationError):
                self.workflow.delete_stored_prices(self.fund, chosen)
        self.assertEqual(len(self.stored().prices), 2)

    def test_restored_price_is_an_own_change(self):
        """V10-504: Der Server-Abgleich und „letzte Änderung“ erkennen auch das Wiederherstellen."""
        price = self.delete_wrong()
        key = change_key(self.store)
        self.workflow.restore_stored_price(self.fund, price.price_id)
        self.assertNotEqual(change_key(self.store), key)
        key = change_key(self.store)
        self.quote("101", DAY + timedelta(days=1))
        self.assertEqual(change_key(self.store), key, "abgerufene Kurse zählen weiter nicht")

    def test_fetch_does_not_count_a_deleted_price_as_saved(self):
        yesterday = date.today() - timedelta(days=1)

        class Api:
            api_url, unreachable = "x", False

            def latest_close(self, symbol, as_of, **_options):
                return ApiClose(yesterday, Decimal("110"), "EUR", "yahoo", symbol) if symbol else None

        first = self.workflow.fetch_api_prices(date.today(), (self.depot,), Api())
        price, = (item for item in self.workflow.list_stored_prices(self.fund, yesterday.year).prices if item.day == yesterday)
        self.workflow.delete_stored_prices(self.fund, ((price.price_id, price.revision),))
        second = self.workflow.fetch_api_prices(date.today(), (self.depot,), Api())
        self.assertEqual((first["saved"], second["saved"]), (1, 0))

    def test_returns_are_recalculated_and_the_deletion_is_an_own_change(self):
        def value():
            return self.workflow.get_instrument_returns(MAR, (self.depot,), "EUR").line(self.fund).end_value
        self.assertEqual(value().numerator, 990)
        key = change_key(self.store)
        price = next(item for item in self.stored(2026).prices if item.day == DAY)
        self.workflow.delete_stored_prices(self.fund, ((price.price_id, price.revision),))
        self.assertNotEqual(change_key(self.store), key)
        self.assertEqual(last_change(self.store, self.store.path.parent)[1], "Kurs")
        self.assertEqual(value().numerator, 1100, "danach gilt der Kurs vom Februar")
        self.workflow.restore_stored_price(self.fund, price.price_id)
        self.assertEqual(value().numerator, 990)

    def test_page_asks_before_deleting(self):
        client = create_app(self.workflow, profile="test-web").test_client()
        path = f"/neu/wertpapier/{self.fund}/kurse"

        def get(url):
            response = client.get(url, base_url=BASE_URL)
            self.assertEqual(response.status_code, 200)
            return unescape(response.get_data(as_text=True)).replace("\u00a0", " ")

        def post(action, **fields):
            return client.post(f"{path}/{action}", base_url=BASE_URL, headers={"Origin": BASE_URL}, data={"_csrf_token": token, "jahr": "2025", **fields})

        self.assertIn(path, get(f"/neu/wertpapier/{self.fund}"))
        html = get(f"{path}?jahr=2025")
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html)
        self.assertIsNone(token, "ohne Auswahl gibt es nichts zu löschen")
        self.assertIn("7,00 €", html)
        key = re.search(r'name="kurs" value="([^"]+)"', html).group(1)
        html = get(f"{path}?jahr=2025&kurs={key}")
        self.assertIn("Diesen Kurs löschen?", html)
        self.assertEqual(len(self.stored().prices), 1, "die Rückfrage löscht noch nicht")
        token = re.search(r'name="_csrf_token" value="([^"]+)"', html).group(1)
        self.assertEqual(post("loeschen", kurs="unsinn").status_code, 400)
        self.assertEqual(post("loeschen", kurs=key).status_code, 303)
        self.assertEqual(post("loeschen", kurs=key).status_code, 409)
        html = get(path)
        self.assertIn("Gelöschte Kurse", html)
        self.assertEqual(post("wiederherstellen", kurs=key.split(":")[0]).status_code, 303)
        self.assertEqual(len(self.stored().prices), 1)
        self.assertEqual(client.get("/neu/wertpapier/unbekannt/kurse", base_url=BASE_URL).status_code, 404)


if __name__ == "__main__":
    unittest.main()
