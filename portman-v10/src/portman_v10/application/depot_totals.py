"""Exakte, währungsgetrennte Summen für belegte Depotwerte."""
from portman_v10.application.contracts import CombinedDepotHolding, DepotHolding, DepotMetricTotal, DepotReturnTotal
from portman_v10.domain.rational import RationalAmount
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


def depot_return_totals(holdings: tuple[DepotHolding, ...]) -> tuple[DepotReturnTotal, ...]:
    """Wertentwicklung in Prozent je Währung: Summe G/V ÷ Summe Kaufwert laut Report, exakt als Bruch.

    Eine Position zählt zur Währung, wenn G/V oder Kaufwert in ihr ausgewiesen ist. Fehlt bei einer solchen Position
    einer der beiden Werte oder weicht die Währung ab, bleibt die Rendite unbekannt (None), statt ungleiche Mengen zu
    teilen. Kaufwert 0 ergibt ebenfalls None. Positionen ohne beide Werte (nicht ausgewiesen) zählen nicht."""
    groups: dict[str, list[DepotHolding]] = {}
    for holding in holdings:
        currencies = {holding.gain_loss_currency, holding.purchase_value_currency}
        for currency in sorted(value for value in currencies if value and value.strip()):
            groups.setdefault(currency, []).append(holding)
    returns = []
    for currency in sorted(groups):
        members = groups[currency]
        unavailable = [holding for holding in members
                       if holding.gain_loss is None or holding.purchase_value is None
                       or holding.gain_loss_currency != currency or holding.purchase_value_currency != currency]
        ratio = None
        if not unavailable:
            purchase = RationalAmount.from_decimal(sum_decimal_text([holding.purchase_value.text for holding in members]))
            if purchase.numerator != 0:
                gain = RationalAmount.from_decimal(sum_decimal_text([holding.gain_loss.text for holding in members]))
                ratio = gain / purchase
        returns.append(DepotReturnTotal(currency, ratio, len(members), len(unavailable)))
    return tuple(returns)


_STATUS_CAUTION = ("conflict", "unknown", "bookings_only", "calculated", "reported")


def _combined_value(members, value_field, currency_field):
    """Summe und Währung, wenn alle Teile den Wert in derselben Währung ausweisen; sonst (None, None)."""
    currencies = {getattr(holding, currency_field) for holding in members}
    values = [getattr(holding, value_field) for holding in members]
    if len(currencies) != 1 or None in currencies or any(value is None for value in values):
        return None, None
    return ExactValue(sum_decimal_text([value.text for value in values])), currencies.pop()


def _combined_entry_price(members):
    """Gewichteter Bank-Einstand je Stück über die Bezugsstückzahl der Teilkurse; unbekannt, wenn ein Teil fehlt."""
    currencies = {holding.entry_price_currency for holding in members}
    if len(currencies) != 1 or None in currencies:
        return None, None, None
    cost, quantity = RationalAmount(0, 1), RationalAmount(0, 1)
    for holding in members:
        basis = holding.entry_basis_quantity if holding.entry_basis_quantity is not None else holding.report_quantity
        if holding.entry_price is None or basis is None:
            return None, None, None
        cost, quantity = cost + holding.entry_price * basis, quantity + basis
    if quantity.numerator == 0:
        return None, None, None
    source = "reported" if all(holding.entry_price_source == "reported" for holding in members) else "calculated"
    return cost / quantity, currencies.pop(), source


def combine_holdings_by_instrument(holdings: tuple[DepotHolding, ...]) -> tuple[CombinedDepotHolding, ...]:
    """Fasst Positionen desselben Wertpapiers über Depots zusammen (Reihenfolge des ersten Auftretens bleibt)."""
    groups: dict[str, list[DepotHolding]] = {}
    for holding in holdings:
        groups.setdefault(holding.instrument_id, []).append(holding)
    combined = []
    for instrument_id, members in groups.items():
        quantities = [holding.current_quantity for holding in members]
        quantity = None
        if all(value is not None for value in quantities):
            quantity = RationalAmount(0, 1)
            for value in quantities:
                quantity = quantity + value
        report_days = {holding.report_as_of for holding in members}
        market_value, market_currency = _combined_value(members, "market_value", "market_value_currency")
        purchase_value, purchase_currency = _combined_value(members, "purchase_value", "purchase_value_currency")
        gain_loss, gain_currency = _combined_value(members, "gain_loss", "gain_loss_currency")
        entry_price, entry_currency, entry_source = _combined_entry_price(members)
        wkns = {holding.security_wkn for holding in members if holding.security_wkn}
        combined.append(CombinedDepotHolding(
            instrument_id, tuple(dict.fromkeys(holding.account_id for holding in members)), tuple(members), quantity,
            min((holding.status for holding in members), key=_STATUS_CAUTION.index),
            report_days.pop() if len(report_days) == 1 else None,
            market_value, market_currency, purchase_value, purchase_currency, gain_loss, gain_currency,
            entry_price, entry_currency, entry_source, wkns.pop() if len(wkns) == 1 else None))
    return tuple(combined)
