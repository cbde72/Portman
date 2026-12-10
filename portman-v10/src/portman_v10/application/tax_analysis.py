"""Reiter „Steuern“ der Portfolioanalyse (Nutzerregel 9./10. Dezember 2026: keine Rechnung in der Weboberfläche).

Summen der Steuerbestandteile mit Vollständigkeitsstatus, Freistellungsaufträge, Monate, Arten, Steuern je Wertpapier
und Prüfhinweise aus den vorhandenen Kernergebnissen (get_tax_year_overview, get_tax_summary, get_tax_by_instrument).
Kennzahlen nur in EUR; exakte Bruchwerte; fehlend bleibt None (nie 0). Beschriftungen ergänzt die Oberfläche."""
from __future__ import annotations

from portman_v10.application.contracts import (TaxAmount, TaxAnalysis, TaxByInstrument, TaxInstrumentSummary,
                                               TaxKindRow, TaxMonthRow, TaxNoticePart, TaxNoticeRow, TaxOrderRow,
                                               TaxSummary, TaxYearOverview)
from portman_v10.domain.rational import RationalAmount

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
NONE = TaxAmount(None, None, 0)

# „Einbehaltene Steuern“ = KapESt + Soli + KiSt der Abrechnungen; Steuern auf Vorabpauschalen stehen getrennt.
WITHHELD_KEYS = (("tax", "CAPITAL_GAINS_TAX"), ("tax", "SOLIDARITY_SURCHARGE"), ("tax", "CHURCH_TAX"))
ADVANCE_KEYS = (("advance_tax", "CAPITAL_GAINS_TAX"), ("advance_tax", "SOLIDARITY_SURCHARGE"), ("advance_tax", "CHURCH_TAX"))
GROSS_KEY = ("other", "gross_income")
CREDITABLE_KEY = ("other", "creditable_foreign_tax")
MONTH_COLUMN_KEYS = (GROSS_KEY, ("other", "exemption_order_used"), *WITHHELD_KEYS, ADVANCE_KEYS[0])
KIND_KEYS = (*WITHHELD_KEYS, *ADVANCE_KEYS, ("tax", "WITHHOLDING_TAX"), CREDITABLE_KEY, ("tax", "TRANSACTION_TAX"))


def _rational(value) -> RationalAmount | None:
    return RationalAmount.from_decimal(value.text) if value is not None else None


def pick(totals, key) -> TaxAmount:
    """Ein Bestandteil in EUR; nicht vorhanden → status None."""
    found = next((total for total in totals if (total.component_type, total.subtype) == key
                  and (total.currency or "EUR") == "EUR"), None)
    if found is None:
        return NONE
    return TaxAmount(_rational(found.amount), found.completeness, found.count)


def combine(totals, keys) -> TaxAmount:
    """Summe mehrerer Bestandteile; unvollständig, sobald ein Teil unvollständig oder unbekannt ist, unbekannt ohne
    bekannten Teil."""
    present = [part for part in (pick(totals, key) for key in keys) if part.count]
    if not present:
        return NONE
    known = [part.amount for part in present if part.amount is not None]
    status = ("complete" if all(part.status == "complete" for part in present)
              else "unknown" if not known else "incomplete")
    return TaxAmount(sum(known, ZERO) if known else None, status, sum(part.count for part in present))


def _order(summary: TaxSummary) -> TaxOrderRow:
    order = _rational(summary.order.amount) if summary.order is not None else None
    used, available = _rational(summary.used), _rational(summary.available)
    ratio = min(ONE, max(ZERO, used / order)) if order is not None and used is not None and ZERO < order else None
    bank_available = _rational(summary.bank_available)
    return TaxOrderRow(summary.tax_subject_id, order, used, available, ratio, summary.completeness, summary.source_as_of,
                       bank_available, summary.bank_as_of, summary.bank_document_id,
                       bank_available is not None and available is not None and bank_available != available)


def _notice(notice) -> TaxNoticeRow:
    parts = []
    for key in WITHHELD_KEYS:
        found = [value for value in notice.components if (value.component_type, value.subtype) == key]
        if not found:
            parts.append(TaxNoticePart(False, None, False))
        elif any(value.amount is None for value in found):
            parts.append(TaxNoticePart(True, None, False))
        else:
            parts.append(TaxNoticePart(True, sum((_rational(value.amount) for value in found), ZERO),
                                       any(getattr(value, "derived", False) for value in found)))
    return TaxNoticeRow(notice.event_id, notice.booking_date, notice.kind, notice.instrument_ids, tuple(parts))


def tax_analysis(overview: TaxYearOverview, summaries: tuple[TaxSummary, ...],
                 by_instrument: TaxByInstrument | None) -> TaxAnalysis:
    totals = overview.totals
    orders = tuple(_order(summary) for summary in summaries)
    exemption_used = (sum((order.used for order in orders), ZERO)
                      if orders and all(order.used is not None for order in orders) else None)
    exemption_order = (sum((order.order for order in orders), ZERO)
                       if orders and all(order.order is not None for order in orders) else None)
    month_totals = {entry.month: entry.totals for entry in overview.months}
    notices: dict[int, list[TaxNoticeRow]] = {}
    for notice in overview.notices:
        notices.setdefault(notice.booking_date.month, []).append(_notice(notice))
    months = tuple(TaxMonthRow(month, combine(month_totals.get(month, ()), WITHHELD_KEYS),
                               tuple(pick(month_totals.get(month, ()), key) for key in WITHHELD_KEYS),
                               tuple(pick(month_totals.get(month, ()), key) for key in MONTH_COLUMN_KEYS),
                               tuple(notices.get(month, ())), bool(month_totals.get(month)) or bool(notices.get(month)))
                   for month in range(1, 13))
    extra = tuple((total.component_type, total.subtype) for total in totals
                  if total.component_type == "tax" and (total.component_type, total.subtype) not in KIND_KEYS
                  and total.subtype != "TOTAL_WITHHOLDING")
    kinds = tuple(TaxKindRow(ctype, subtype, amount) for ctype, subtype in (*KIND_KEYS, *dict.fromkeys(extra))
                  if (amount := pick(totals, (ctype, subtype))).status is not None)
    rows = []
    for row in (by_instrument.rows if by_instrument is not None else ()):
        rows.append(TaxInstrumentSummary(row.group, row.instrument_id, combine(row.totals, WITHHELD_KEYS),
                                         combine(row.totals, ADVANCE_KEYS), pick(row.totals, GROSS_KEY),
                                         row.notice_count + row.advance_count))
    # Wertpapiere absteigend nach einbehaltener Steuer (unbekannt wie 0), Sammelzeilen „mehrere“/„ohne“ zuletzt.
    rows.sort(key=lambda item: (item.group != "instrument", ZERO - (item.withheld.amount or ZERO)))
    checks = tuple(sorted(getattr(overview, "checks", ()), key=lambda check: check.kind == "explained"))
    return TaxAnalysis(
        overview.tax_year, overview.tax_subject_id, overview.data_revision, combine(totals, WITHHELD_KEYS),
        pick(totals, GROSS_KEY), pick(totals, CREDITABLE_KEY), combine(totals, ADVANCE_KEYS),
        tuple(sorted({total.currency for total in totals if total.currency and total.currency != "EUR"})),
        orders, exemption_used, exemption_order, months, kinds, tuple(rows), checks,
        sum(1 for check in checks if check.kind != "explained"), overview.truncated, getattr(overview, "checked_states", 0))
