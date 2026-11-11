"""Exakte, währungsgetrennte Summen für belegte Depotwerte."""
from portman_v10.application.contracts import DepotHolding, DepotMetricTotal
from portman_v10.domain.values import ExactValue, sum_decimal_text


_METRICS = (
    ("market_value", "market_value_currency"),
    ("purchase_value", "purchase_value_currency"),
    ("gain_loss", "gain_loss_currency"),
    ("accrued_interest", "accrued_interest_currency"),
)


def depot_metric_totals(holdings: tuple[DepotHolding, ...]) -> tuple[DepotMetricTotal, ...]:
    """Summiert je Kennzahl und Währung; unvollständige Gruppen erhalten keinen Teilbetrag."""
    totals = []
    for metric, currency_field in _METRICS:
        groups: dict[str | None, list[ExactValue | None]] = {}
        for holding in holdings:
            currency = getattr(holding, currency_field)
            groups.setdefault(currency if currency and currency.strip() else None, []).append(getattr(holding, metric))
        for currency in sorted(groups, key=lambda value: (value is None, value or "")):
            values = groups[currency]
            if currency is None:
                completeness = "unknown"
                amount = None
                unavailable_count = len(values)
            elif (unavailable_count := sum(value is None for value in values)):
                completeness = "incomplete"
                amount = None
            else:
                completeness = "complete"
                amount = ExactValue(sum_decimal_text([value.text for value in values if value is not None]))
                unavailable_count = 0
            totals.append(DepotMetricTotal(metric, currency, amount, completeness, len(values), unavailable_count))
    return tuple(totals)
