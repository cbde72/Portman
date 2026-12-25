"""V10-397: Haushaltsbuch mit frei erfundenen Buchungen."""
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from portman_v10.application import household as core
from portman_v10.application.contracts import AccountIdentifier, AccountInput, ApplicationError, CashFlowCategoryInput
from portman_v10.infrastructure.household import HOUSEHOLD_NAME, load_household, save_household
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.web.server import create_app

BASE_URL = "http://127.0.0.1:8765"


def entry(day, amount, category=core.OPEN, payee="Laden", text=None):
    return core.HouseholdEntry(f"{day}{amount}{payee}", day, "giro", Decimal(amount), payee, payee, text or payee, category)


def book(*entries, kinds=None, budgets=None, names=None):
    return core.HouseholdBook(entries, names or {"food": "Lebensmittel", "pay": "Gehalt", "save": "Sparen"}, core.HouseholdSettings(
        ("giro",), kinds={"pay": "income", "save": "neutral"} if kinds is None else kinds, budgets=budgets or {}), ("giro",), 1)


class HouseholdRulesTests(unittest.TestCase):
    def test_payee_from_bank_texts(self):
        for text, counterparty, expected in (
                ("05.01.2026 05.01.2026 Lastschrift / Belastung 4T2C28SP1M22 F3RQ/12345 1234 MARKT MUSTER 1234 MARKT MUSTER//STADT/DE 2026-01-02T10:00:00", None, "MARKT MUSTER"),
                ("05.01.2026 05.01.2026 Lastschrift / Belastung 4T2C28SP1M22 F3RQ/1 PayPal Europe S.a.r.l. 1040000000000/PP.1234.PP/. Muster AG, Ihr Einkauf", None, "Muster AG"),
                ("16.01.2026 Lastschrift VISA MUSTER TANKSTELLE 123456 -20,00 16.01.2026 NR XXXX 1234 STADT DE KAUFUMSATZ", None, "MUSTER TANKSTELLE"),
                ("06.05.2026 Dauerauftrag/Terminueberw. Stadtwerk -18,00 06.05.2026 1.2.3", None, "Stadtwerk"),
                ("NR XXXX 1234 STADT DE", "VISA EDK*MARKT MUSTER", "MARKT MUSTER"),
                ("Miete", "DE00123456781234567890Max Muster", "Max Muster"), ("", None, "Ohne Text")):
            self.assertEqual(core.payee_of(text, counterparty), expected)

    def test_pattern_is_part_of_text_and_shorter_than_savings_text(self):
        self.assertEqual(core.pattern_of("Muster", "Zahlung an MUSTER AG"), "Muster")
        self.assertEqual(core.pattern_of("Lastschrift Muster", "Lastschrift 12 Muster"), "Muster", "allgemeine Wörter sind keine Regel")
        self.assertLess(core.PATTERN_LENGTH, len("Kleingeld Plus - Sparen"))

    def test_month_excludes_transfers_and_nets_refunds(self):
        day = date(2026, 11, 5)
        data = book(entry(day, "2000", "pay"), entry(day, "-300", "food"), entry(day, "50", "food"), entry(day, "-500", "save"),
                    entry(day, "-900", core.TRANSFER), entry(day, "-40"), entry(day, "10"), entry(date(2026, 10, 3), "-100", "food"),
                    entry(date(2026, 9, 3), "-300", "food"), budgets={"food": Decimal(300)})
        view = core.month_view(data, date(2026, 11, 1))
        self.assertEqual((view.totals.income, view.totals.expense, view.totals.surplus), (Decimal(2010), Decimal(290), Decimal(1720)))
        food = next(row for row in view.rows if row.key == "food")
        self.assertEqual((food.amount, food.count, food.average), (Decimal(250), 2, Decimal(200)))
        self.assertEqual(view.trend[-2][1].expense, Decimal(100))
        budget = core.budget_rows(data, view)[0]
        self.assertEqual((budget.key, budget.left, budget.state), ("food", Decimal(50), "knapp"))
        self.assertIsNone(core.month_view(data, date(2026, 9, 1)).totals.rate, "ohne Einnahmen keine Sparquote")
        self.assertIsNone(core.Totals(Decimal(10), Decimal(20)).rate, "im Minus keine Sparquote")
        self.assertEqual(core.month_view(data, date(2026, 12, 1)).rows[0].key, "food", "Budget ohne Buchung bleibt sichtbar")

    def test_fixed_costs_split_contracts_and_drop_ended(self):
        months = [core.add_months(date(2026, 1, 31), index) for index in range(11)]
        self.assertEqual(months[1], date(2026, 2, 28))
        items = [entry(day, "-10", payee="Abo") for day in months[:-1]] + [entry(months[-1], "-12", payee="Abo")]
        items += [entry(day, "-50", payee="Versicherer") for day in months] + [entry(day + timedelta(days=9), "-7", payee="Versicherer") for day in months]
        items += [entry(day, "-5", payee="Alt") for day in months[:5]] + [entry(day, "-99", core.TRANSFER, "Umbuchung") for day in months]
        found = core.fixed_costs(book(*items), date(2026, 12, 10))
        self.assertEqual(sorted((item.payee, item.amount) for item in found), [("Abo", Decimal(12)), ("Versicherer", Decimal(7)), ("Versicherer", Decimal(50))])
        abo = next(item for item in found if item.payee == "Abo")
        self.assertEqual((abo.previous, abo.expected, abo.rhythm, abo.late), (Decimal(10), date(2026, 12, 30), "monatlich", False))

    def test_open_groups_use_keywords_and_start_date(self):
        data = book(entry(date(2026, 2, 1), "-10", payee="EDEKA MUSTER"), entry(date(2026, 3, 1), "-20", payee="Edeka Beispiel"),
                    entry(date(2025, 3, 1), "-20", payee="Edeka Beispiel"), entry(date(2026, 3, 1), "-5", payee="Unbekannt"), entry(date(2026, 3, 2), "5", payee="Unbekannt"))
        groups = core.open_groups(data)
        self.assertEqual([(item.pattern, item.count, item.suggestion) for item in groups], [("edeka", 2, "Lebensmittel"), ("Unbekannt", 2, None)])
        self.assertEqual((groups[1].total, groups[1].moved), (Decimal(0), Decimal(10)))

    def test_years_and_average_surplus(self):
        data = book(entry(date(2026, 10, 1), "1000", "pay"), entry(date(2026, 10, 2), "-400"), entry(date(2025, 12, 1), "-100", "food"))
        view = core.year_view(data)
        self.assertEqual((view.years, view.totals[2026].rate, view.open_share[2026], view.open_share[2025]), ((2026, 2025), Decimal(60), Decimal(100), Decimal(0)))
        self.assertEqual(core.average_surplus(data, date(2026, 12, 5)), (Decimal(500) / 12, 12))

    def test_settings_roundtrip_and_damaged_file(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            settings = core.HouseholdSettings(("a",), date(2025, 1, 1), {"x": "neutral"}, {"x": Decimal("12.50")})
            save_household(folder, settings)
            self.assertEqual(load_household(folder), settings)
            for wrong in (core.HouseholdSettings(()), core.HouseholdSettings(kinds={"x": "anders"}), core.HouseholdSettings(budgets={"x": Decimal(-1)})):
                with self.assertRaises(ApplicationError):
                    save_household(folder, wrong)
            (folder / HOUSEHOLD_NAME).write_text("{kaputt", encoding="utf-8")
            self.assertEqual(load_household(folder), core.HouseholdSettings())


class HouseholdPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.store = SQLiteStore(folder / "v10.sqlite")
        self.store.migrate()
        self.workflow = ImportWorkflow(self.store, folder)
        self.addCleanup(self.workflow.close)
        self.today = date.today()
        self.giro = self.workflow.save_account(AccountInput("Giro A", "cash", "checking", "Bank A", "EUR")).account_id
        self.savings = self.workflow.save_account(AccountInput("Tagesgeld", "cash", "savings", "Bank A", "EUR")).account_id
        self.card = self.workflow.save_account(AccountInput("Karte", "cash", "credit_card", "Miles & More", "EUR", identifiers=(
            AccountIdentifier("card_number", "Miles & More", "0000"),))).account_id
        self._book("food", self.giro, "-30", "Lastschrift\nEDEKA\nMUSTER")
        self._book("pay", self.giro, "2000", "Gutschrift Muster GmbH Lohn -\nGehalt")
        self._book("move-out", self.giro, "-500", "Übertrag")
        self._book("move-in", self.savings, "500", "Übertrag")
        self._book("bill", self.giro, "-80", "Lastschrift DEUTSCHE KREDITBANK AKTIENGESELLSCH AFT LU FTHANSA MILES")
        self.client = create_app(self.workflow, profile="test-web").test_client()

    def _book(self, event_id, account_id, amount, text, day=None):
        day = (day or self.today).isoformat()
        with closing(self.store.connect()) as connection, connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,original_text,completeness,revision) VALUES(?,'CASH_BOOKING',?,?,'complete',1)", (event_id, day, text))
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) VALUES(?,?,?,'EUR',?,?)",
                               (event_id, event_id, account_id, amount, day))

    def _get(self, url="/neu/haushalt", status=200):
        response = self.client.get(url, base_url=BASE_URL)
        self.assertEqual(response.status_code, status)
        return response.get_data(as_text=True)

    def _post(self, **data):
        self._get()
        with self.client.session_transaction(base_url=BASE_URL) as session:
            token = session["v10_csrf_token"]
        return self.client.post("/neu/haushalt/speichern", data={"_csrf_token": token, **data}, base_url=BASE_URL, headers={"Origin": BASE_URL},
                                follow_redirects=True).get_data(as_text=True)

    def _category(self, event_id):
        found = next(item for item in self.workflow.get_household_book().entries if item.event_id == event_id)
        return found.category if found.category in core.SPECIAL_NAMES else self.workflow.get_household_book().name(found.category)

    def test_setup_suggestions_and_tile(self):
        self.assertIn('id="hb-setup"', self._get())
        self.assertEqual(self._get("/neu/haushalt/kachel"), "", "nicht eingerichtet: keine Kachel")
        self.assertIn('hx-get="/neu/haushalt/kachel"', self._get("/neu"))
        self._post(section="konten", konto=[self.giro], start=f"{self.today.year - 1}-01-01")
        self.assertNotIn('id="hb-setup"', self._get())
        self.assertIn("2 Regeln gespeichert.", self._post(section="vorschlaege"))
        self.assertEqual((self._category("food"), self._category("pay")), ("Lebensmittel", "Gehalt & Lohn"), "Regel greift über Zeilenumbrüche")
        food = next(key for key, name in self.workflow.get_household_book().categories.items() if name == "Lebensmittel")
        html = self._post(section="budget", **{f"budget_{food}": "20"})
        self.assertIn("150\u00a0% · überschritten", html)
        self.assertIn("Budget überschritten", self._get("/neu/haushalt/kachel"))
        self.assertIn("keine gültige Zahl", self._post(section="budget", **{f"budget_{food}": "viel"}))
        for view in ("monat", "zuordnen", "budget", "fixkosten", "jahre", "einstellungen"):
            self.assertNotIn('role="alert"', self._get(f"/neu/haushalt?ansicht={view}"))
        self.assertIn('id="hb-entries"', self._get(f"/neu/haushalt?kategorie={food}"))
        self._get("/neu/haushalt?monat=2026-13", 400)

    def test_transfer_can_be_confirmed(self):
        self.workflow.save_household_settings(core.HouseholdSettings((self.giro,), date(self.today.year, 1, 1)))
        self.assertIn('id="hb-pairs"', self._get("/neu/haushalt?ansicht=zuordnen"))
        revision = self.workflow.get_household_book().data_revision
        self.assertIn("Als Umbuchung bestätigt.", self._post(section="umbuchung", out="move-out", revision=revision, **{"in": "move-in"}))
        self.assertEqual(self._category("move-out"), core.TRANSFER)
        self.assertNotIn('id="hb-pairs"', self._get("/neu/haushalt?ansicht=zuordnen"))

    def test_single_booking_and_own_category(self):
        self._post(section="kategorie-neu", name="Hobby", kind="neutral")
        settings = self.workflow.get_household_settings()
        (key, kind), = settings.kinds.items()
        self.assertEqual(kind, "neutral")
        self._post(section="buchung", event="food", category=key, revision=self.workflow.get_household_book().data_revision)
        self.assertEqual(self._category("food"), "Hobby")
        self.assertIn('class="alert"', self._post(section="buchung", event="food", category=key, revision=1), "alter Datenstand")

    def test_default_categories_keep_existing_ones(self):
        own = self.workflow.save_cash_flow_category(CashFlowCategoryInput("Lebensmittel", None))
        self.assertEqual(self.workflow.add_household_categories(), len(core.DEFAULT_CATEGORIES) - 1)
        self.assertEqual(self.workflow.add_household_categories(), 0)
        self.assertEqual(self.workflow.get_household_settings().kinds[own.category_id], "expense")

    def test_card_bill_is_expense_until_card_statement_exists(self):
        self.workflow.save_household_settings(core.HouseholdSettings((self.giro, self.card)))
        self.assertEqual(self._category("bill"), core.CARD)
        self.assertIn("Es ist noch keine Kartenabrechnung importiert.", self._get())
        self._book("card-buy", self.card, "-80", "Einkauf", self.today - timedelta(days=20))
        with closing(self.store.connect()) as connection, connection:
            connection.execute("UPDATE app_state SET data_revision=data_revision+1")
        self.assertEqual(self._category("bill"), core.TRANSFER, "Kartenumsätze zählen selbst, die Abbuchung nicht doppelt")
        self.assertNotIn('id="hb-card"', self._get())
        self.workflow.save_household_settings(core.HouseholdSettings((self.giro,)))
        self.assertEqual(self._category("bill"), core.CARD, "ohne Kartenkonto bleibt die Abbuchung die Ausgabe")


if __name__ == "__main__":
    unittest.main()
