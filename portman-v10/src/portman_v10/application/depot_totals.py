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
    """Summiert je Kennzahl und Währung; unvollständige Gruppen erhalten keinen Teilbetrag.

    Positionen ohne Wert und ohne Währung sind „im Beleg nicht ausgewiesen“ (not_reported), nicht „Währung unbekannt“;
    nur ein vorhandener Wert ohne Währung ist unknown (29. November 2026). Betroffene Wertpapiere werden mitgeliefert.
    """
    totals = []
    for metric, currency_field in _METRICS:
        groups: dict[str | None, list[DepotHolding]] = {}
        for holding in holdings:
            currency = getattr(holding, currency_field)
            groups.setdefault(currency if currency and currency.strip() else None, []).append(holding)
        for currency in sorted(groups, key=lambda value: (value is None, value or "")):
            members = groups[currency]
            values = [getattr(holding, metric) for holding in members]
            if currency is None:
                completeness = "not_reported" if all(value is None for value in values) else "unknown"
                amount = None
                unavailable = members
            elif any(value is None for value in values):
                completeness = "incomplete"
                amount = None
                unavailable = [holding for holding, value in zip(members, values) if value is None]
            else:
                completeness = "complete"
                amount = ExactValue(sum_decimal_text([value.text for value in values]))
                unavailable = []
            totals.append(DepotMetricTotal(metric, currency, amount, completeness, len(values), len(unavailable),
                                           tuple(dict.fromkeys(holding.instrument_id for holding in unavailable))))
    return tuple(totals)
