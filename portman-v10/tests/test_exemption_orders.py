"""V10-492: Freistellungsauftrag am Tag – unterjährig, fortgeschrieben und bei allen Verbrauchern gleich."""
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from portman_v10.application.annual_forecast import build_annual_forecast
from portman_v10.application.contracts import AccountInput, ExemptionOrderInput, TaxSubjectInput
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.rebalancing_simulation import tax_states
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from test_advance_tax import AdvanceTaxForecastTest
from test_annual_forecast import AnnualForecastTests


def enter(store, subject, year, amount, start=None, end=None):
    latest = store.get_latest_exemption_order(subject, year)
    return store.save_exemption_order(ExemptionOrderInput(subject, year, start or date(year, 1, 1), end, ExactValue(amount),
                                                          latest.revision if latest else None))


class ExemptionOrderTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteStore(Path(temporary.name) / "v10.sqlite")
        self.store.migrate()
        self.depot = self.store.save_account(AccountInput("Depot", "position", "depot", "Bank A"), None).account_id
        self.subject = self.store.save_tax_subject(TaxSubjectInput("Bank A", "Muster", (self.depot,), None, no_church_tax=True)).tax_subject_id
        self.workflow = ImportWorkflow(self.store, Path(temporary.name))
        self.addCleanup(self.workflow.close)

    def _on(self, day):
        order = self.store.get_tax_summary(self.subject, day.year, day).order
        return None if order is None else (order.amount.text, order.carried_from)

    def test_simulator_knows_the_carried_order_after_new_year(self):
        enter(self.store, self.subject, 2026, "800")
        for today in (date(2026, 12, 31), date(2027, 1, 2), date(2028, 3, 1)):
            state, = tax_states(self.workflow, today, [self.depot])[0].values()
            self.assertEqual(state.next_exemption, RationalAmount(800), today)

    def test_annual_forecast_knows_the_carried_order_after_new_year(self):
        enter(self.store, self.subject, 2026, "800")
        for today in (date(2026, 12, 31), date(2027, 1, 2)):
            service = AnnualForecastTests().service()
            service.forecast_advance_tax.return_value.lines = service.forecast_advance_tax.return_value.subjects = ()
            service.get_tax_summary.side_effect = lambda _subject, *args: self.store.get_tax_summary(self.subject, *args)
            service.get_planned_exemption_order.side_effect = lambda _subject, year: self.store.get_planned_exemption_order(self.subject, year)
            row, = build_annual_forecast(service, today).tax_subjects
            self.assertEqual(row.exemption, RationalAmount(800), today)
            self.assertIn("Freistellungsauftrag aus Vorjahr fortgeschrieben", row.reasons)

    def test_order_starting_later_keeps_the_carried_one_until_then(self):
        enter(self.store, self.subject, 2026, "800")
        enter(self.store, self.subject, 2027, "300", date(2027, 7, 1))
        self.assertEqual(self._on(date(2027, 3, 1)), ("800", 2026))
        self.assertEqual(self._on(date(2027, 7, 1)), ("300", None))
        self.assertEqual(self._on(date(2028, 1, 1)), ("300", 2027))

    def test_simulator_and_forecast_use_the_same_order(self):
        def both():
            state, = tax_states(self.workflow, date(2026, 12, 31), [self.depot])[0].values()
            service = AnnualForecastTests().service()
            service.forecast_advance_tax.return_value.lines = service.forecast_advance_tax.return_value.subjects = ()
            service.get_tax_summary.side_effect = lambda _subject, *args: self.store.get_tax_summary(self.subject, *args)
            service.get_planned_exemption_order.side_effect = lambda _subject, year: self.store.get_planned_exemption_order(self.subject, year)
            row, = build_annual_forecast(service, date(2026, 12, 31)).tax_subjects
            self.assertEqual(state.next_exemption, row.exemption)
            return row
        enter(self.store, self.subject, 2027, "300", date(2027, 7, 1))
        self.assertEqual(both().exemption, RationalAmount(300), "ohne Auftrag am Jahresbeginn zählt der spätere")
        enter(self.store, self.subject, 2026, "800")
        row = both()
        self.assertEqual(row.exemption, RationalAmount(800))
        self.assertTrue(any("ändert sich im Lauf des Jahres" in reason for reason in row.reasons))

    def test_corrected_start_ends_the_former_entry(self):
        enter(self.store, self.subject, 2026, "800")
        enter(self.store, self.subject, 2026, "500", date(2026, 2, 1), date(2026, 6, 30))
        self.assertEqual(self._on(date(2026, 1, 15)), ("800", None))
        self.assertEqual(self._on(date(2026, 3, 1)), ("500", None))
        self.assertIsNone(self._on(date(2026, 12, 31)), "der abgelöste Auftrag lebt nicht wieder auf")
        self.assertIsNone(self._on(date(2027, 1, 1)))

    def test_order_reaching_into_the_next_year_ends_there(self):
        enter(self.store, self.subject, 2026, "800", end=date(2027, 6, 30))
        self.assertEqual(self._on(date(2027, 1, 1)), ("800", 2026))
        self.assertEqual(self._on(date(2027, 6, 30)), ("800", 2026))
        self.assertIsNone(self._on(date(2027, 7, 1)))
        state, = tax_states(self.workflow, date(2026, 12, 31), [self.depot])[0].values()
        self.assertEqual(state.next_exemption, RationalAmount(800))

    def test_expired_own_order_is_not_replaced(self):
        enter(self.store, self.subject, 2026, "800")
        enter(self.store, self.subject, 2027, "300", end=date(2027, 6, 30))
        self.assertEqual(self._on(date(2027, 3, 1)), ("300", None))
        self.assertIsNone(self._on(date(2027, 12, 31)))
        self.assertIsNone(self._on(date(2028, 12, 31)))

    def test_carried_order_does_not_depend_on_the_sequence_of_entry(self):
        enter(self.store, self.subject, 2026, "400", date(2026, 7, 1))
        enter(self.store, self.subject, 2026, "600", end=date(2026, 6, 30))
        self.assertEqual(self._on(date(2026, 12, 31)), ("400", None))
        self.assertEqual(self._on(date(2027, 12, 31)), ("400", 2026))

    def test_limiting_an_order_later_ends_it(self):
        enter(self.store, self.subject, 2026, "800")
        enter(self.store, self.subject, 2026, "800", end=date(2026, 6, 30))
        self.assertIsNone(self._on(date(2026, 12, 31)), "dieselbe Angabe „Gültig ab“ ersetzt die frühere Eingabe")
        self.assertIsNone(self._on(date(2027, 12, 31)))

    def test_no_carry_from_years_before_2026(self):
        enter(self.store, self.subject, 2020, "0")
        self.assertIsNone(self._on(date(2026, 12, 31)))
        self.assertIsNone(self._on(date(2027, 12, 31)))


class AdvanceTaxOrderTests(AdvanceTaxForecastTest):
    def test_forecast_uses_the_order_on_the_inflow_day(self):
        self._forecast_setup(order=None)
        subject = self.store.list_tax_subjects().items[0].tax_subject_id

        def available():
            row, = self.store.forecast_advance_tax(date(2025, 11, 30)).subjects
            return row.exemption_available and row.exemption_available.text

        enter(self.store, subject, 2025, "800")
        self.assertEqual(available(), "800")
        enter(self.store, subject, 2026, "300", end=date(2026, 6, 30))
        self.assertEqual(available(), "300", "der Zufluss im Januar liegt in der Laufzeit")


for name in dir(AdvanceTaxForecastTest):
    if name.startswith("test_"):
        setattr(AdvanceTaxOrderTests, name, None)  # geerbte Prüfungen laufen in test_advance_tax

    def test_planned_order_looks_at_the_first_working_day_and_names_changes(self):
        """V10-495: Die Vorabpauschale fließt am ersten Werktag zu; ein späterer Wechsel wird genannt."""
        planned = lambda: self.store.get_planned_exemption_order(self.subject, 2027)  # noqa: E731
        enter(self.store, self.subject, 2026, "800")
        self.assertEqual((planned()[0].amount.text, len(planned()[1])), ("800", 1))
        enter(self.store, self.subject, 2027, "500", date(2027, 1, 2))
        self.assertEqual(planned()[0].amount.text, "500", "gilt ab dem 2. Januar")
        enter(self.store, self.subject, 2027, "300", date(2027, 7, 1))
        order, notes = planned()
        self.assertEqual(order.amount.text, "500")
        self.assertTrue(any("im Lauf des Jahres" in note for note in notes), notes)

    def test_planned_order_starting_in_july_is_marked(self):
        enter(self.store, self.subject, 2027, "300", date(2027, 7, 1))
        order, notes = self.store.get_planned_exemption_order(self.subject, 2027)
        self.assertEqual(order.amount.text, "300")
        self.assertTrue(any("beginnt erst am 01.07.2027" in note for note in notes), notes)


if __name__ == "__main__":
    unittest.main()
