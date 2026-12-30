"""Exakte, währungsgetrennte Summen für belegte Depotwerte."""
from dataclasses import replace
from datetime import date

from portman_v10.application.contracts import (CombinedDepotHolding, DepotHolding, DepotHoldings, DepotMetricTotal,
                                               DepotReturnTotal, DepotValuation)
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


def _exact_decimal_text(value: RationalAmount) -> str:
    """Dezimaltext des berechneten Werts; ein nicht abbrechender Bruch (z. B. FIFO-Einstand einer Teilmenge) wird
    kaufmännisch auf Cent gerundet, wie in der Zeilenanzeige. Der Wert ist als berechnet gekennzeichnet."""
    for scale in range(0, 31):
        if value.is_exact_at_scale(scale):
            return value.display(scale)
    return value.display(2)


def _value_at_quantity(quote: DepotValuation, holding: DepotHolding) -> DepotValuation:
    quantity = holding.current_quantity
    market = quantity * quote.unit_value if quantity is not None and quote.unit_value is not None else None
    purchase, source, report_dates = None, None, ()
    if holding.fifo_cost_basis is not None and holding.fifo_cost_currency == quote.currency and quote.currency:
        purchase, source = holding.fifo_cost_basis, "fifo"
    elif (holding.fifo_cost_basis is None and quantity is not None and quantity.numerator > 0
          and holding.status not in {"unknown", "conflict"} and holding.report_quantity == quantity
          and holding.report_as_of is not None and holding.report_as_of <= holding.as_of
          and holding.purchase_value is not None and holding.purchase_value_currency == quote.currency and quote.currency):
        reported = RationalAmount.from_decimal(holding.purchase_value.text)
        if reported.numerator >= 0:
            purchase, source, report_dates = reported, "report", (holding.report_as_of,)
    if (purchase is None and market is not None and holding.fifo_cost_basis is None and holding.covered_cost is not None
            and holding.covered_cost.numerator > 0 and holding.covered_cost_currency == quote.currency and quote.currency
            and holding.status not in {"unknown", "conflict"}):
        # V10-482: Gewinn und Rendite nur der Stücke mit belegtem Kaufpreis; der Kurswert gilt für den ganzen Bestand.
        gain = holding.covered_quantity * quote.unit_value - holding.covered_cost
        return replace(quote, market_value=market, purchase_value=holding.covered_cost, gain_loss=gain,
                       return_ratio=gain / holding.covered_cost, purchase_source="partial", purchase_report_dates=(),
                       uncovered_quantity=quantity - holding.covered_quantity)
    gain = market - purchase if market is not None and purchase is not None else None
    return replace(quote, market_value=market, purchase_value=purchase, gain_loss=gain,
                   return_ratio=gain / purchase if gain is not None and purchase.numerator else None,
                   purchase_source=source, purchase_report_dates=report_dates)


def value_current_holdings(holdings: list[DepotHolding]) -> list[DepotHolding]:
    """Ein gemeinsamer letzter Kurs je Wertpapier für die Teildepots, Gesamtsumme und Bestandszeile."""
    groups: dict[str, list[DepotHolding]] = {}
    for holding in holdings:
        groups.setdefault(holding.instrument_id, []).append(holding)
    quotes = {}
    for members in groups.values():
        quoted = [holding for holding in members if holding.valuation and holding.valuation.unit_value is not None]
        if quoted:
            # Bei gleich datierten widersprüchlichen Kursen hat der Finanzreport Vorrang; danach die größere Teilposition.
            best = max(quoted, key=lambda holding: (holding.valuation.price_date or date.min,
                       holding.valuation.source == "report", holding.current_quantity or RationalAmount(0)))
            quote = best.valuation
            tied = [holding.valuation for holding in quoted
                    if holding.valuation.price_date == quote.price_date
                    and holding.valuation.source == quote.source and holding.current_quantity == best.current_quantity]
            if len({(value.unit_value, value.currency) for value in tied}) > 1:
                quote = DepotValuation()
            quotes[best.instrument_id] = quote
    return [replace(item, valuation=_value_at_quantity(
        quotes[item.instrument_id], item))
        if item.instrument_id in quotes else item for item in holdings]


def _combined_valuation(members) -> DepotValuation | None:
    if any(item.valuation is None for item in members):
        return None
    values = [item.valuation for item in members]
    first = values[0]
    if (not first.currency or any(value.currency != first.currency or value.market_value is None for value in values)):
        return DepotValuation()
    market = sum((value.market_value for value in values), RationalAmount(0))
    purchase = (sum((value.purchase_value for value in values), RationalAmount(0))
                if all(value.purchase_value is not None for value in values) else None)
    uncovered = [value.uncovered_quantity for value in values if value.uncovered_quantity is not None]
    gain = (sum((value.gain_loss for value in values), RationalAmount(0)) if uncovered else market - purchase) if purchase is not None else None
    sources = {value.purchase_source for value in values}
    source = (sources.pop() if len(sources) == 1 else "mixed") if purchase is not None else None
    if uncovered and source is not None:
        source = "partial"
    dates = tuple(sorted({day for value in values for day in value.purchase_report_dates})) if purchase is not None else ()
    return replace(first, market_value=market, purchase_value=purchase, gain_loss=gain,
                   return_ratio=gain / purchase if gain is not None and purchase.numerator else None,
                   purchase_source=source, purchase_report_dates=dates,
                   uncovered_quantity=sum(uncovered, RationalAmount(0)) if uncovered and purchase is not None else None)


def _with_calculated(holding: DepotHolding, calculated: dict[tuple[str, str], int]) -> DepotHolding:
    """Position mit berechneten Werten an Stelle fehlender Reportwerte (Nutzerentscheidung 8. Dezember 2026):
    Bewertung mit neuerem Kurs-API-Kurs (``api_*``) vor allem anderen; sonst Kurswert = Bestand × Kurs der letzten Abrechnung (ohne Report); Kaufwert und Wertentwicklung aus Buchungen
    (``calculated_*``, nur wenn der Report beide nicht nennt)."""
    changes = {}
    if holding.valuation is not None:
        valuation = holding.valuation
        currency = valuation.currency
        fallback = valuation.purchase_source == "report"
        valued = valuation.purchase_source in {"report", "partial"}
        purchase = valuation.purchase_value if valued else holding.fifo_cost_basis
        purchase_currency = currency if valued else holding.fifo_cost_currency
        for metric, value, value_currency in (("market_value", valuation.market_value, currency),
                ("purchase_value", purchase, purchase_currency),
                ("gain_loss", valuation.gain_loss, currency)):
            changes[metric] = ExactValue(_exact_decimal_text(value)) if value is not None else None
            changes[metric + "_currency"] = value_currency
            if value is not None and value_currency and not (metric == "purchase_value" and fallback):
                calculated[(metric, value_currency)] = calculated.get((metric, value_currency), 0) + 1
        return replace(holding, **changes)
    currency = holding.api_value_currency
    if holding.api_market_value is not None and currency:
        # Kurs-API (Nutzerentscheidung 8. Dezember 2026): ersetzt den älteren Report-Kurswert; Kaufwert laut Report zählt
        # nicht als berechnet, G/V schon.
        changes.update(market_value=ExactValue(_exact_decimal_text(holding.api_market_value)), market_value_currency=currency)
        metrics = ["market_value"]
        if holding.api_purchase_value is not None and holding.api_gain_loss is not None:
            changes.update(purchase_value=ExactValue(_exact_decimal_text(holding.api_purchase_value)),
                           purchase_value_currency=currency,
                           gain_loss=ExactValue(_exact_decimal_text(holding.api_gain_loss)), gain_loss_currency=currency)
            metrics += ["gain_loss"] + (["purchase_value"] if holding.api_purchase_source != "reported" else [])
        else:
            changes.update(purchase_value=None, purchase_value_currency=None, gain_loss=None, gain_loss_currency=None)
        for metric in metrics:
            calculated[(metric, currency)] = calculated.get((metric, currency), 0) + 1
        return replace(holding, **changes)
    market = (_exact_decimal_text(holding.calculated_market_value)
              if holding.market_value is None and holding.calculated_market_value is not None
              and holding.last_trade_price_currency else None)
    if market is not None:
        changes.update(market_value=ExactValue(market), market_value_currency=holding.last_trade_price_currency)
        calculated[("market_value", holding.last_trade_price_currency)] = calculated.get(("market_value", holding.last_trade_price_currency), 0) + 1
    currency = holding.calculated_value_currency
    if currency and holding.gain_loss is None and holding.purchase_value is None:
        purchase = _exact_decimal_text(holding.calculated_purchase_value) if holding.calculated_purchase_value is not None else None
        gain = _exact_decimal_text(holding.calculated_gain_loss) if holding.calculated_gain_loss is not None else None
        if purchase is not None and gain is not None:
            changes.update(purchase_value=ExactValue(purchase), purchase_value_currency=currency,
                           gain_loss=ExactValue(gain), gain_loss_currency=currency)
            for metric in ("purchase_value", "gain_loss"):
                calculated[(metric, currency)] = calculated.get((metric, currency), 0) + 1
    return replace(holding, **changes) if changes else holding


def depot_totals_with_calculated(holdings: tuple[DepotHolding, ...]):
    """Summen wie ``depot_metric_totals`` und ``depot_return_totals``, aber mit berechneten Werten an Stelle fehlender
    Reportwerte (``_with_calculated``). Liefert zusätzlich je (Kennzahl, Währung) die Zahl der berechneten Werte, damit
    die Summe gekennzeichnet werden kann."""
    calculated: dict[tuple[str, str], int] = {}
    substituted = tuple(_with_calculated(holding, calculated) for holding in holdings)
    return depot_metric_totals(substituted), depot_return_totals(substituted), calculated


def holdings_totals(holdings: tuple[DepotHolding, ...]) -> dict:
    """Alle Summenfelder von ``DepotHoldings``: Reportsummen und Summen mit berechneten Werten."""
    totals, returns, calculated = depot_totals_with_calculated(holdings)
    return {"totals": depot_metric_totals(holdings), "returns": depot_return_totals(holdings),
            "totals_with_calculated": totals, "returns_with_calculated": returns,
            "calculated_counts": tuple((metric, currency, count) for (metric, currency), count in sorted(calculated.items()))}


def market_value_totals_with_calculated(holdings: tuple[DepotHolding, ...]) -> tuple[tuple[DepotMetricTotal, ...], dict[str, int]]:
    """Kurswert je Währung mit berechneten Werten (Bankensummen); dazu je Währung die Zahl berechneter Werte."""
    totals, _returns, calculated = depot_totals_with_calculated(holdings)
    return (tuple(total for total in totals if total.metric == "market_value"),
            {currency: count for (metric, currency), count in calculated.items() if metric == "market_value"})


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


def position_return(holdings) -> RationalAmount | None:
    """Wertentwicklung einer Position bzw. der Teilpositionen eines Wertpapiers (depot_return_totals); nur bei genau
    einer Währung, sonst unbekannt (None)."""
    returns = depot_return_totals(tuple(holdings))
    return returns[0].ratio if len(returns) == 1 else None


def combined_price(members) -> tuple[ExactValue | None, str | None, date | None, str | None]:
    """Bewertungskurs eines zusammengefassten Wertpapiers: (Kurs, Währung, Kursdatum, Quelldepot) – reine Auswahl.

    Nutzerentscheidung 3. Dezember 2026: der Kurs mit dem neuesten belegten Kursdatum. Nennen mehrere Depots an diesem
    Tag abweichende Kurse, gilt das Depot mit mehr Stücken; bei gleicher Stückzahl bleibt der Kurs unbekannt. Quelldepot
    nur, wenn nicht alle Depots denselben Kurs mit demselben Datum nennen (auch wenn eines keinen Kurs nennt). Ohne
    Kursdatum nur ein Kurs, den alle Teilpositionen gemeinsam nennen."""
    priced = [item for item in members if item.price is not None and item.price_currency]
    dated = [item for item in priced if item.price_date is not None]
    if not dated:
        prices = {(item.price.text if item.price is not None else None, item.price_currency) for item in members}
        if len(prices) != 1 or not priced:
            return None, None, None, None
        return priced[0].price, priced[0].price_currency, None, None
    newest = max(item.price_date for item in dated)
    candidates = [item for item in dated if item.price_date == newest]
    if len({(item.price.text, item.price_currency) for item in candidates}) > 1:
        known = [item for item in candidates if item.current_quantity is not None]
        largest = max((item.current_quantity for item in known), default=None)
        candidates = [item for item in known if item.current_quantity == largest]
        if len(candidates) != 1:
            return None, None, None, None
    chosen = candidates[0]
    differs = len({(item.price.text if item.price is not None else None, item.price_currency, item.price_date)
                   for item in members}) > 1
    return chosen.price, chosen.price_currency, newest, chosen.account_id if differs else None


def with_position_values(holdings: DepotHoldings, include_combined: bool = False) -> DepotHoldings:
    """Ergänzt die Wertentwicklung je Position und auf Wunsch die Zusammenfassung „Alle Depots“ (Anwendungsschnittstelle)."""
    items = tuple(replace(item, report_return_ratio=position_return((item,))) for item in holdings.items)
    return replace(holdings, items=items, combined=combine_holdings_by_instrument(items) if include_combined else ())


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
        fifo_currencies = {holding.fifo_cost_currency for holding in members}
        fifo_cost = fifo_currency = None
        if (quantity is not None and len(fifo_currencies) == 1 and None not in fifo_currencies
                and all(holding.fifo_cost_basis is not None for holding in members)):
            fifo_cost = sum((holding.fifo_cost_basis for holding in members), RationalAmount(0))
            fifo_currency = fifo_currencies.pop()
        combined.append(replace(CombinedDepotHolding(
            instrument_id, tuple(dict.fromkeys(holding.account_id for holding in members)), tuple(members), quantity,
            min((holding.status for holding in members), key=_STATUS_CAUTION.index),
            report_days.pop() if len(report_days) == 1 else None,
            market_value, market_currency, purchase_value, purchase_currency, gain_loss, gain_currency,
            entry_price, entry_currency, entry_source, wkns.pop() if len(wkns) == 1 else None), **_combined_api(members),
            **dict(zip(("price", "price_currency", "price_date", "price_account_id"), combined_price(members))),
            return_ratio=position_return(members), fifo_cost_basis=fifo_cost, fifo_cost_currency=fifo_currency,
            valuation=_combined_valuation(members)))
    return tuple(combined)


def _combined_api(members) -> dict:
    """Kurs-API-Bewertung über Depots: Kurs der ersten Teilposition; Summen nur, wenn jede Teilposition bewertet ist."""
    first = members[0]
    if first.api_price is None:
        return {}
    result = {"api_price": first.api_price, "api_price_currency": first.api_price_currency,
              "api_price_date": first.api_price_date, "api_price_source": first.api_price_source,
              "api_price_timestamp": first.api_price_timestamp,
              "api_fx_rate": first.api_fx_rate}
    if all(holding.api_market_value is not None and holding.api_value_currency == first.api_value_currency
           for holding in members):
        result.update(api_market_value=sum((holding.api_market_value for holding in members), RationalAmount(0)),
                      api_value_currency=first.api_value_currency)
        if all(holding.api_purchase_value is not None for holding in members):
            purchase = sum((holding.api_purchase_value for holding in members), RationalAmount(0))
            gain = result["api_market_value"] - purchase
            result.update(api_purchase_value=purchase, api_gain_loss=gain,
                          api_return_ratio=gain / purchase if purchase.numerator else None,
                          api_purchase_source="reported" if all(holding.api_purchase_source == "reported"
                                                                for holding in members) else "calculated")
    return result
