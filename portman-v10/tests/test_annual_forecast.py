from datetime import date
from types import SimpleNamespace as Record
from unittest import TestCase
from unittest.mock import Mock

from portman_v10.application.annual_forecast import ForecastAmount, build_annual_forecast, forecast_sum
from portman_v10.domain.rational import RationalAmount as Amount


class AnnualForecastTests(TestCase):
    def service(self):
        service = Mock()
        service.list_accounts.return_value = Record(next_cursor=None, items=(
            Record(account_id="depot", kind="position", active=True, reference_account_id="cash"),
            Record(account_id="cash", kind="cash", active=True),
        ))
        service.list_tax_subjects.return_value = Record(next_cursor=None, items=(
            Record(tax_subject_id="bank", account_ids=("depot", "cash"), no_church_tax=True,
                   bank_owner_context="Testbank"),
        ))
        service.get_dividend_calendar.return_value = Record(
            forecast=Record(total=Amount(100), completeness="complete", months=(Amount(100),)+(Amount(0),)*11,
                            month_completeness=("complete",)*12, month_announced=(True,)+(False,)*11),
            forecast_lines=(Record(instrument_id="fund", estimate=Amount(100), completeness="complete",
                                   quantity_now=Amount(2)),))
        service.get_payments.return_value = Record(total=Amount(50), total_completeness="complete", entries=(
            Record(account_id="cash", amount=Amount(50), completeness="complete", date=date(2026, 6, 1)),))
        service.forecast_advance_tax.return_value = Record(
            lines=(Record(depot_account_id="depot", instrument_id="fund", estimated_advance=Amount(40),
                          estimated_taxable=Amount(30)),),
            subjects=(Record(tax_subject_id="bank", exemption_available=Record(text="100")),), data_revision=1)
        service.get_depot_holdings.return_value = Record(items=(
            Record(instrument_id="fund", account_id="depot", current_quantity=Amount(2)),))
        service.get_instruments.return_value = (Record(instrument_id="fund", asset_type="fund"),)
        service.get_fund_characteristic.return_value = Record(partial_exemption_rate=Record(text="0.3"))
        return service

    def test_forecast_applies_partial_exemption_and_allowance_once(self):
        result = build_annual_forecast(self.service(), date(2026, 12, 23))
        self.assertEqual(result.year, 2027)
        self.assertEqual(result.income, ForecastAmount(Amount(150)))
        self.assertEqual(result.advance, ForecastAmount(Amount(40)))
        self.assertEqual(result.advance_tax, ForecastAmount(Amount(0)))
        self.assertEqual(result.taxes, ForecastAmount(Amount.from_decimal("13.1875")))
        self.assertEqual(result.net_income, ForecastAmount(Amount.from_decimal("136.8125")))
        self.assertEqual(result.months[0].advance.amount, Amount(40))
        self.assertEqual(result.months[5].interest.amount, Amount(50))

    def test_unassigned_tax_subject_cannot_produce_a_complete_estimate(self):
        service = self.service()
        service.list_tax_subjects.return_value = Record(items=(), next_cursor=None)
        result = build_annual_forecast(service, date(2026, 12, 23))
        self.assertTrue(result.taxes.incomplete)
        self.assertIsNone(result.net_income.amount)
        self.assertEqual(forecast_sum((ForecastAmount(Amount(4)), ForecastAmount(None, True))),
                         ForecastAmount(Amount(4), True))
