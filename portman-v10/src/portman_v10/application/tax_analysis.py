"""Reiter „Steuern“ der Portfolioanalyse (Nutzerregel 9./10. Dezember 2026: keine Rechnung in der Weboberfläche).

Summen der Steuerbestandteile mit Vollständigkeitsstatus, Freistellungsaufträge, Monate, Arten, Steuern je Wertpapier
und Prüfhinweise aus den vorhandenen Kernergebnissen (get_tax_year_overview, get_tax_summary, get_tax_by_instrument).
Kennzahlen nur in EUR; exakte Bruchwerte; fehlend bleibt None (nie 0). Beschriftungen ergänzt die Oberfläche."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from dataclasses import replace

from portman_v10.application.contracts import (AnnualTaxComparison, AnnualTaxSummary, TaxAmount, TaxAnalysis, TaxByInstrument,
                                               TaxComponentValue, TaxInstrumentSummary,
                                               TaxKindRow, TaxMonthRow, TaxNoticePart, TaxNoticeRow, TaxOrderRow,
                                               TaxSummary, TaxYearOverview)
from portman_v10.domain.rational import RationalAmount
from portman_v10.domain.values import ExactValue

ZERO = RationalAmount(0)
ONE = RationalAmount(1)
NONE = TaxAmount(None, None, 0)

# „Einbehaltene Steuern“ = KapESt + Soli + KiSt der Abrechnungen; Steuern auf Vorabpauschalen stehen getrennt.
WITHHELD_KEYS = (("tax", "CAPITAL_GAINS_TAX"), ("tax", "SOLIDARITY_SURCHARGE"), ("tax", "CHURCH_TAX"))
ADVANCE_KEYS = (("advance_tax", "CAPITAL_GAINS_TAX"), ("advance_tax", "SOLIDARITY_SURCHARGE"), ("advance_tax", "CHURCH_TAX"))
GROSS_KEY = ("other", "gross_income")
CREDITABLE_KEY = ("other", "creditable_foreign_tax")
# Kirchensteuer bleibt in Steuer- und Monatsgesamtsummen enthalten; die Web-Monatstabelle zeigt nur KapESt und Soli.
MONTH_COLUMN_KEYS = (GROSS_KEY, ("other", "exemption_order_used"), *WITHHELD_KEYS[:2], ADVANCE_KEYS[0])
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
                       bank_available is not None and available is not None and bank_available != available,
                       getattr(summary, "derived", False))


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
    gross = [value for value in notice.components if (value.component_type, value.subtype) == GROSS_KEY]
    if not gross:
        gross_part = TaxNoticePart(False, None, False)
    elif any(value.amount is None or (value.currency or "EUR") != "EUR" for value in gross):
        gross_part = TaxNoticePart(True, None, False)
    else:
        gross_part = TaxNoticePart(True, sum((_rational(value.amount) for value in gross), ZERO), False)
    note = None
    if not gross_part.present and not any(part.present for part in parts) and any(
            value.component_type == "other" and value.subtype == "assessment_basis" and getattr(value, "derived", False)
            and value.amount is not None and Decimal(value.amount.text) == 0 for value in notice.components):
        # Abgeleitet (siehe SQLiteStore._derive_gross_interest_basis): reine Steuerlastschrift ohne eigene Steuerangabe.
        note = "Steuerlastschrift: Steuer beim Zinsabschluss desselben Tages gezählt"
    return TaxNoticeRow(notice.event_id, notice.booking_date, notice.kind, notice.instrument_ids, tuple(parts), gross_part,
                        tuple(notice.account_ids), note)


def _component_decimal(components, component_type: str, subtype: str) -> Decimal | None:
    values = [value for value in components
              if value.component_type == component_type and value.subtype == subtype]
    if not values or any(value.amount is None or (value.currency or "EUR") != "EUR" for value in values):
        return None
    return sum((Decimal(value.amount.text) for value in values), Decimal(0))


def _single_euro_component(components, subtype: str) -> Decimal | None:
    values = [value for value in components if value.component_type == "other" and value.subtype == subtype]
    if len(values) != 1 or values[0].amount is None or (values[0].currency or "EUR") != "EUR":
        return None
    return Decimal(values[0].amount.text)


_INVALID = object()


def _known_euro_detail(components, subtype: str):
    """Belegter Steuerdetailwert: None ohne belegten Betrag (der Adapter legt jedes Detail an, auch leer), _INVALID bei
    mehreren belegten Beträgen oder fremder Währung."""
    known = [value for value in components
             if value.component_type == "other" and value.subtype == subtype and value.amount is not None]
    if not known:
        return None
    if len(known) != 1 or (known[0].currency or "EUR") != "EUR":
        return _INVALID
    return Decimal(known[0].amount.text)


def _tax_matches_full_basis(notice) -> bool:
    """True only when known KapESt and Soli match tax on the entire basis *before* exemption and loss offset.

    Baader B4 (11. Dezember 2026): Vorrang hat die Bemessungsgrundlage `assessment_basis` (vor Freistellung und
    Verlustverrechnung). Ist zusätzlich `taxable_amount` belegt (bei Baader „Steuerpflicht netto“, nach Freistellung), muss
    sie gleich sein – sonst wurde freigestellt oder verrechnet. Ohne `assessment_basis` gilt wie bisher `taxable_amount`
    (ING, comdirect: Grundlage vor Freistellung). Belegte anrechenbare Quellensteuer mindert die erwartete KapESt; Soli
    folgt der geminderten KapESt. Da Freistellung und Anrechnung die Steuer nur mindern, beweist Gleichheit den Nullverbrauch."""
    components = notice.components if hasattr(notice, "components") else notice
    assessment = _known_euro_detail(components, "assessment_basis")
    taxable = _known_euro_detail(components, "taxable_amount")
    credited = _known_euro_detail(components, "creditable_foreign_tax")
    if _INVALID in (assessment, taxable, credited):
        return False
    if assessment is not None and taxable is not None and assessment != taxable:
        return False
    basis = assessment if assessment is not None else taxable
    if basis is None or basis <= 0:
        return False
    capital_tax = _component_decimal(components, "tax", "CAPITAL_GAINS_TAX")
    solidarity = _component_decimal(components, "tax", "SOLIDARITY_SURCHARGE")
    if capital_tax is None:
        return False
    cent = Decimal("0.01")
    expected_capital_tax = basis * Decimal("0.25") - (credited or Decimal(0))
    if expected_capital_tax < 0:
        return False
    if solidarity is None:
        # Kleinstdividende: Soli rundet auf 0,00 EUR. Nur bei vollständigem, aufgegangenem Steuerabzug
        # und exakt passender Kapitalertragsteuer ersetzt der belegte Nullabzug die fehlende Soli-Zeile.
        withheld = _known_euro_detail(components, "actually_withheld_tax")
        taxes = [value for value in components if value.component_type == "tax"]
        if (withheld is None or withheld is _INVALID or any(value.amount is None or value.currency != "EUR" for value in taxes)
                or sum((Decimal(value.amount.text) for value in taxes), Decimal(0)) != withheld
                or capital_tax != expected_capital_tax.quantize(cent, rounding=ROUND_HALF_UP)
                or (expected_capital_tax * Decimal("0.055")).quantize(cent, rounding=ROUND_HALF_UP) != 0
                or any(value.subtype == "SOLIDARITY_SURCHARGE" for value in taxes)):
            return False
        solidarity = Decimal(0)
    # Der Beleg rundet Bemessungsgrundlage und Steuerbeträge auf Cent; ein Cent Toleranz deckt die Zwischenrundung ab.
    return (abs(capital_tax - expected_capital_tax.quantize(cent, rounding=ROUND_HALF_UP)) <= cent
            and abs(capital_tax + solidarity - (expected_capital_tax * Decimal("1.055")).quantize(cent, rounding=ROUND_HALF_UP)) <= cent)


def advance_component_values(items) -> tuple[TaxComponentValue, ...]:
    """Bestandteile einer gespeicherten Vorabpauschalen-Mitteilung (components_json) als Steuerwerte: Steuer → „tax“,
    Steuerdetail → „other“, wie bei Einzelbelegen; für die gemeinsame Nullableitung (Baader B4)."""
    return tuple(TaxComponentValue("tax" if item.get("category") == "tax" else "other", item.get("kind"), item.get("currency"),
                                   ExactValue(item["amount"]) if item.get("amount") is not None else None)
                 for item in items if item.get("category") in {"tax", "tax_detail"})


def infer_zero_exemption_for_advance(items: list[dict]) -> list[dict]:
    """Baader B4: dieselbe Nullableitung für gespeicherte Vorabpauschalen-Mitteilungen (components_json). Nur ein fehlender
    Verbrauch wird zu 0 mit Kennzeichen ``derived``; gespeicherte Werte bleiben unverändert."""
    inferred = infer_zero_exemption_if_full_tax(advance_component_values(items))
    if not any(value.component_type == "other" and value.subtype == "exemption_order_used" and value.derived for value in inferred):
        return items
    return [dict(item, amount="0", derived=True)
            if item.get("category") == "tax_detail" and item.get("kind") == "exemption_order_used" and item.get("amount") is None
            else item for item in items]


def _gross_before_source_tax(components: tuple[TaxComponentValue, ...]) -> tuple[TaxComponentValue, ...]:
    """V10-434: Der ING-Ertrag „brutto“ ist bereits um die ausländische Quellensteuer gekürzt (Parser 4.44), der von Baader
    nicht. Ergibt er mit der belegten Quellensteuer die Bemessungsgrundlage (Rundung bis 0,02 €), zählt für die Summen der volle
    Ertrag, also Betrag und Quellensteuer zusammen."""
    def amounts(kind, subtype):
        found = [value for value in components if (value.component_type, value.subtype) == (kind, subtype)]
        known = found and all(value.amount is not None and (value.currency or "EUR") == "EUR" for value in found)
        return [Decimal(value.amount.text) for value in found] if known else []

    gross, source_tax, basis = amounts(*GROSS_KEY), amounts("tax", "WITHHOLDING_TAX"), amounts("other", "assessment_basis")
    if len(gross) != 1 or len(source_tax) != 1 or len(basis) != 1 or not source_tax[0]:
        return components
    full = gross[0] + abs(source_tax[0])
    if abs(full - basis[0]) > Decimal("0.02") or abs(gross[0] - basis[0]) <= Decimal("0.02"):
        return components
    return tuple(replace(value, amount=ExactValue(format(full, "f")), derived=True)
                 if (value.component_type, value.subtype) == GROSS_KEY else value for value in components)


def taxable_gross_components(components: tuple[TaxComponentValue, ...]) -> tuple[TaxComponentValue, ...]:
    """Baader B7: Leistung aus dem steuerlichen Einlagekonto ist kein Kapitalertrag. Für Summen „Ertrag brutto“ wird sie vom
    belegten Bruttoertrag abgezogen (exakt, als abgeleitet gekennzeichnet); unbekannte Werte bleiben unbekannt."""
    # Der Adapter legt jedes Steuerdetail an, auch ohne Belegwert; nur ein belegter Betrag ist eine Einlagenrückgewähr.
    repayments = [value for value in components
                  if value.component_type == "other" and value.subtype == "capital_repayment" and value.amount is not None]
    if not repayments:
        return _gross_before_source_tax(components)
    gross = [value for value in components if (value.component_type, value.subtype) == GROSS_KEY]
    if (len(gross) != 1 or len(repayments) != 1 or gross[0].amount is None
            or (gross[0].currency or "EUR") != (repayments[0].currency or "EUR")):
        return tuple(replace(value, amount=None) if (value.component_type, value.subtype) == GROSS_KEY else value for value in components)
    taxable = Decimal(gross[0].amount.text) - Decimal(repayments[0].amount.text)
    return tuple(replace(value, amount=ExactValue(format(taxable, "f")), derived=True) if value is gross[0] else value
                 for value in components)


def zero_order_covers_year(order, tax_year: int, as_of) -> bool:
    """Baader B5: Ein Freistellungsauftrag über 0 € ab dem 1. Januar bis mindestens zum Stichtag lässt keine Freistellung zu."""
    from datetime import date

    return (order is not None and Decimal(order.amount.text) == 0 and order.valid_from <= date(tax_year, 1, 1)
            and (order.valid_to is None or order.valid_to >= as_of))


def infer_zero_exemption_if_full_tax(components: tuple[TaxComponentValue, ...]) -> tuple[TaxComponentValue, ...]:
    """Marks missing Freistellungsverbrauch as derived 0 only when the full KapESt and Soli match the full tax base."""
    usage = [value for value in components if value.component_type == "other" and value.subtype == "exemption_order_used"]
    if usage and any(value.amount is not None or (value.currency or "EUR") != "EUR" for value in usage):
        return components
    if not _tax_matches_full_basis(components):
        return components
    zero = ExactValue("0")
    if usage:
        return tuple(replace(value, amount=zero, derived=True) if value in usage else value for value in components)
    return (*components, TaxComponentValue("other", "exemption_order_used", "EUR", zero, derived=True))


def _monthly_exemption(month_totals, notices, truncated: bool) -> TaxAmount:
    """Ergänzt fehlenden Verbrauch um 0 nur, wenn jede betroffene Mitteilung die volle Steuer ausweist."""
    key = ("other", "exemption_order_used")
    recorded = pick(month_totals, key)
    if truncated or not notices:
        return recorded
    known = Decimal(0)
    proven_zero = 0
    relevant = 0
    for notice in notices:
        usage = [value for value in notice.components if value.component_type == "other" and value.subtype == "exemption_order_used"]
        has_tax_or_basis = any(
            value.component_type == "tax" and value.subtype in {"CAPITAL_GAINS_TAX", "SOLIDARITY_SURCHARGE"}
            or value.component_type == "other" and value.subtype in {"gross_income", "taxable_amount", "assessment_basis", "exemption_order_used"}
            for value in notice.components)
        if not usage and not has_tax_or_basis:
            continue
        relevant += 1
        if usage and all(value.amount is not None and (value.currency or "EUR") == "EUR" for value in usage):
            known += sum((Decimal(value.amount.text) for value in usage), Decimal(0))
        elif _tax_matches_full_basis(notice):
            proven_zero += 1
        else:
            return recorded
    if not proven_zero:
        return recorded
    return TaxAmount(RationalAmount.from_decimal(format(known, "f")), "complete", relevant)


# Baader B6: Jahressummen laut Bank, die Portman aus denselben Steuerbezügen nachrechnen kann (Bank-KapESt usw. enthält
# auch die Steuer auf Vorabpauschalen). Andere Summenzeilen werden nur angezeigt.
UNSPLIT_TAX_KEY = ("tax", "TOTAL_WITHHOLDING")
BANK_SUM_KEYS = {
    "capital_gains_tax": (("tax", "CAPITAL_GAINS_TAX"), ("advance_tax", "CAPITAL_GAINS_TAX")),
    "solidarity_surcharge": (("tax", "SOLIDARITY_SURCHARGE"), ("advance_tax", "SOLIDARITY_SURCHARGE")),
    "church_tax": (("tax", "CHURCH_TAX"), ("advance_tax", "CHURCH_TAX")),
}
# 18.12.2026: Zeile 7 = Bemessungsgrundlagen der Abrechnungen (Erträge, Veräußerungsergebnisse) und der Vorabpauschalen;
# ein Verlustvortrag aus dem Vorjahr ist darin nicht enthalten. Zeile 40 = angerechnete ausländische Quellensteuer.
INCOME_SUM_KEYS = {
    "income_after_loss_offset": (("other", "assessment_basis"), ("advance_detail", "assessment_basis")),
    "credited_foreign_tax": (("other", "creditable_foreign_tax"),),
}
STOCK_GAINS_KEY = "stock_gains_reported"


def stock_gains(overview: TaxYearOverview, stock_instrument_ids) -> TaxAmount | None:
    """Zeile 8: Summe der Bemessungsgrundlagen aller Aktienverkäufe (Gewinne und Verluste) des Steuerjahres. Unbekannt, wenn
    die Anlageklassen fehlen oder ein Aktienverkauf keine Bemessungsgrundlage in Euro nennt."""
    if stock_instrument_ids is None:
        return None
    total, count = ZERO, 0
    for notice in overview.notices:
        if notice.kind != "SELL" or not notice.instrument_ids or not set(notice.instrument_ids) <= set(stock_instrument_ids):
            continue
        basis = [value for value in notice.components if value.component_type == "other" and value.subtype == "assessment_basis"]
        if len(basis) != 1 or basis[0].amount is None or (basis[0].currency or "EUR") != "EUR":
            return TaxAmount(None, "incomplete", count + 1)
        total, count = total + RationalAmount.from_decimal(basis[0].amount.text), count + 1
    return TaxAmount(total, "complete" if count else None, count)


def _with_loss_rules(key: str, amount: RationalAmount | None, stock: TaxAmount | None) -> RationalAmount | None:
    """V10-431: Aktienverluste mindern nur Aktiengewinne (§ 20 Abs. 6 EStG). Ein Verlustüberhang bleibt im Topf und steht
    weder in Zeile 7 noch in Zeile 8; beide Zeilen werden nie negativ."""
    if amount is None:
        return None
    if key == "income_after_loss_offset" and stock is not None and stock.amount is not None and stock.amount < ZERO:
        amount = amount - stock.amount
    return ZERO if key in ("income_after_loss_offset", STOCK_GAINS_KEY) and amount < ZERO else amount


_STATE_KEYS = {"income_after_loss_offset": "income", "capital_gains_tax": "capital_gains_tax",
               "solidarity_surcharge": "solidarity_surcharge", "church_tax": "church_tax",
               "credited_foreign_tax": "credited_foreign_tax"}


def _euro(amount: RationalAmount) -> str:
    text = f"{Decimal(amount.display(2)):,.2f}"
    return text.replace(",", "\u202f").replace(".", ",").replace("\u202f", ".") + "\u00a0€"


def _explain(overview: TaxYearOverview, record, key: str, bank: RationalAmount, portman: RationalAmount | None):
    """Jahressummen-Abgleich (19.12.2026): belegte Ursachen, warum Portman fehlt oder abweicht – nie ein erfundener Wert.

    1. Ertrags- oder Verkaufsbuchungen ganz ohne Steuerangaben: Die Portman-Summe ist unvollständig (nicht vergleichbar).
    2. Erfassungsbeginn nach Beginn des Bescheinigungszeitraums: Vorgänge davor fehlen in Portman.
    3. Kette der Jahresstände (Verrechnungstopf laut Steuermitteilungen) endet beim Bankwert: Der Rest entstand ohne eigene
       Steuermitteilung. Erklärt ist die Abweichung, wenn Portman genau die belegten Änderungen zählt."""
    untaxed = getattr(overview, "untaxed_income_events", 0)
    if untaxed:
        return None, (f"{untaxed} Ertrags- oder Verkaufsbuchung{'en' if untaxed != 1 else ''} ohne Steuerangaben im Jahr "
                      "(Steuermitteilung fehlt) – Portman-Summe unvollständig"), False
    gap = next((item for item in getattr(overview, "state_gaps", ()) if item.key == _STATE_KEYS.get(key)), None)
    if portman is None:
        note = "Portman-Summe unvollständig: mindestens ein Vorgang des Jahres nennt diesen Wert nicht"
        if gap is not None and gap.final == bank:
            note += "; Endstand laut Steuermitteilungen = Bankwert"
        return None, note, False
    if portman == bank:
        return portman, None, False
    # 4. Abgeleitete Bemessungsgrundlagen (Bruttoertrag × (1 − Teilfreistellung), exakt): Die Bank rundet je Vorgang oder
    #    die Jahressumme. Erklärt ist eine Abweichung unter einem Cent je abgeleitetem Vorgang.
    derived = sum(1 for notice in overview.notices for value in notice.components
                  if value.subtype == "assessment_basis" and value.derived and value.amount is not None)
    if key == "income_after_loss_offset" and derived:
        tolerance = RationalAmount(derived, 100)
        if portman - bank < tolerance and bank - portman < tolerance:
            return portman, (f"Bemessungsgrundlage von {derived} Ausschüttung{'en' if derived != 1 else ''} abgeleitet "
                             "(Bruttoertrag × (1 − Teilfreistellung)); Abweichung nur durch Rundung der Bank"), True
    first = getattr(overview, "first_booking", None)
    if first is not None and record.period_start is not None and first > record.period_start:
        return portman, (f"Portman erfasst diesen Steuerbezug erst ab {first:%d.%m.%Y}; Vorgänge davor fehlen in der "
                         "Portman-Summe"), False
    if gap is None or gap.final != bank:
        return portman, None, False
    note = "Endstand des Verrechnungstopfs laut Steuermitteilungen = Bankwert"
    if gap.final != gap.documented:
        note += (f"; davon {_euro(gap.final - gap.documented)} ohne eigene Steuermitteilung ({gap.gaps} Stelle"
                 f"{'n' if gap.gaps != 1 else ''}" + (f", erste vor {gap.first_gap_before:%d.%m.%Y}" if gap.first_gap_before else "") + ")")
    unlinked = getattr(gap, "unlinked", ZERO)
    if unlinked != ZERO:
        note += f"; Portman zählt {_euro(unlinked)} aus Buchungen ohne Steuermitteilung, die die Bank in diesen Lücken führt"
    residual = portman - gap.documented - unlinked
    if residual != ZERO:
        note += f"; Portman weicht von den belegten Änderungen um {_euro(residual)} ab"
    return portman, note, residual == ZERO and gap.final != gap.documented


def _not_compared(record, key, partial, comparable, unsplit, sum_keys, stock) -> str | None:
    """Jahressummen-Abgleich (19.12.2026): Grund, warum eine Bankzeile bei gewähltem Steuerbezug keinen Portman-Wert hat."""
    if partial:
        return "Kein Abgleich: Die Bescheinigung gilt je Kunde und deckt nicht genau die Konten dieses Steuerbezugs ab"
    if not comparable:
        return "Kein Abgleich: Zum Steuerbezug gehören Jahressummen mehrerer Depots oder Kunden"
    if record.currency != "EUR":
        return "Kein Abgleich: Jahressumme nicht in Euro"
    if key == "exemption_used":
        return ("Kein Abgleich: Portman führt den genutzten Sparer-Pauschbetrag je Freistellungsauftrag, nicht als belegte "
                "Summe je Bescheinigung")
    if unsplit and key in BANK_SUM_KEYS:
        return "Kein Einzelabgleich: Belege nennen nur die Gesamtsteuer; abgeglichen wird die Summenzeile"
    if key == STOCK_GAINS_KEY:
        return ("Portman-Summe unvollständig: Anlageklassen fehlen oder ein Aktienverkauf nennt keine Bemessungsgrundlage in Euro"
                if stock is None or stock.status == "incomplete" else None)
    return None


def bank_sums(overview: TaxYearOverview, statements, refunds=None, stock_instrument_ids=None) -> tuple[AnnualTaxSummary, ...]:
    """Baader B6: Jahressummen laut Bank je Beleg; Abgleich nur, wenn ein Steuerbezug gewählt ist und genau eine
    Jahressumme zu ihm gehört (sonst mischt die Portman-Summe Depots) und die Portman-Summe vollständig belegt ist.

    B6-Folge (11.12.2026): ``refunds`` sind die Erstattungen belegter Steuerausgleichsrechnungen desselben Steuerbezugs und
    Jahres je Schlüssel (``None`` = Betrag unbekannt → nicht vergleichbar); die Bank weist ihre Jahressumme nach ihnen aus."""
    refunds = refunds or {}
    # Deka D5 (13. Dezember 2026): Belege, die nur die Gesamtsteuer nennen (Deka „Verrechnete Steuern“), machen die
    # Aufteilung in KapESt/Soli/KiSt unbekannt. Dann ist keine Einzelzeile vergleichbar (sonst zählte die fehlende
    # Aufteilung als 0); verglichen wird die Summe, wenn die Bank alle drei Steuerarten nennt.
    unsplit = bool(pick(overview.totals, UNSPLIT_TAX_KEY).count)
    # Mehrere Jahressummen (z. B. Erträgnisaufstellung und Jahressteuerbescheinigung) sind vergleichbar, solange sie
    # dasselbe Depot betreffen; jede wird für sich gegen die Portman-Summe gestellt.
    # P5 (14.12.2026): Bescheinigungen je Kunde (ohne Depot) zählen über ihre Kundennummer, aber nur, wenn alle Konten des
    # Steuerbezugs sie tragen; sonst deckt die Bescheinigung nicht genau den Steuerbezug ab.
    # Prüfbefund M3: eine nur teilweise abdeckende Bescheinigung je Kunde bleibt selbst unvergleichbar, sperrt aber den
    # Abgleich der übrigen Jahressummen nicht.
    partial = {id(record) for record in statements
               if getattr(record, "depot_account_id", None) is None and not getattr(record, "covers_subject", False)}
    depots = {record.depot_account_id or ("customer", record.customer_reference)
              for record in statements if id(record) not in partial}
    comparable = overview.tax_subject_id is not None and len(depots) == 1
    stock = stock_gains(overview, stock_instrument_ids) if comparable and not overview.truncated else None
    result = []
    for record in statements:
        rows = []
        for value in record.values:
            bank = _rational(value.amount)
            portman = None
            sum_keys = BANK_SUM_KEYS.get(value.key) or INCOME_SUM_KEYS.get(value.key)
            # Jahressummen (19.12.2026): Nur die Steuerzeilen sind bei Belegen mit bloßer Gesamtsteuer unvergleichbar; Erträge
            # (Zeile 7) und angerechnete Quellensteuer (Zeile 40) hängen nicht von der Aufteilung der Steuer ab.
            if (comparable and id(record) not in partial and record.currency == "EUR" and sum_keys
                    and (not unsplit or value.key in INCOME_SUM_KEYS)):
                total = combine(overview.totals, sum_keys)
                if value.key == "credited_foreign_tax":
                    # comdirect-Steuerabgleich (19.12.2026): Die Bank rechnet anrechenbare Quellensteuer nur auf einbehaltene
                    # Kapitalertragsteuer an. Ist im Jahr belegt keine KapESt angefallen, ist nichts angerechnet worden
                    # (die Belegsumme „anrechenbar“ bleibt im Topf „noch nicht angerechnet“).
                    withheld = combine(overview.totals, BANK_SUM_KEYS["capital_gains_tax"])
                    if withheld.status == "complete" and withheld.amount == ZERO:
                        total = TaxAmount(ZERO, "complete", total.count or 1)
                # P5: Ohne Steuerbuchung ist die Portman-Summe beim Depot 0; bei Bescheinigungen je Kunde (Geldkonten, z. B.
                # Renault) unbekannt, weil der Steuerabzug dort als eigene Kontobuchung ohne Steuerkomponente stehen kann.
                portman = (total.amount if total.status == "complete"
                           else ZERO if total.status is None and record.depot_account_id is not None else None)
                if portman is not None and value.key in refunds:
                    portman = None if refunds[value.key] is None else portman - refunds[value.key]
            elif (comparable and id(record) not in partial and record.currency == "EUR" and value.key == STOCK_GAINS_KEY
                  and stock is not None):
                # Jahressummen-Abgleich (19.12.2026): Aktienverkäufe sind immer Depotbuchungen mit Steuerangaben; ohne
                # sie ist Zeile 8 auch bei einer Bescheinigung je Kunde, die den Steuerbezug ganz abdeckt, belegt 0.
                portman = (stock.amount if stock.status == "complete" else ZERO if stock.status is None else None)
            portman = _with_loss_rules(value.key, portman, stock)
            note, explained = None, False
            if (comparable and id(record) not in partial and record.currency == "EUR" and sum_keys
                    and (not unsplit or value.key in INCOME_SUM_KEYS)):
                portman, note, explained = _explain(overview, record, value.key, bank, portman)
            elif portman is None and overview.tax_subject_id is not None:
                note = _not_compared(record, value.key, id(record) in partial, comparable, unsplit, sum_keys, stock)
            rows.append(AnnualTaxComparison(value.key, value.label, value.form_line, bank, portman,
                                            portman is not None and portman != bank, note, explained))
        by_key = {value.key: value for value in record.values}
        if unsplit and set(BANK_SUM_KEYS) <= set(by_key):
            bank = sum((_rational(by_key[key].amount) for key in BANK_SUM_KEYS), ZERO)
            portman = None
            if comparable and id(record) not in partial and record.currency == "EUR" and None not in refunds.values():
                total = combine(overview.totals, (*(part for key in BANK_SUM_KEYS for part in BANK_SUM_KEYS[key]), UNSPLIT_TAX_KEY))
                if total.status == "complete":
                    portman = total.amount - sum((refunds.get(key, ZERO) for key in BANK_SUM_KEYS), ZERO)
            rows.append(AnnualTaxComparison("withheld_total", "Einbehaltene Steuern gesamt (KapESt + Soli + KiSt)", None,
                                            bank, portman, portman is not None and portman != bank))
        result.append(AnnualTaxSummary(record, tuple(rows), overview.tax_subject_id))
    return tuple(result)


# Jahressummen je Bank und Jahr (20.12.2026): Zeilen der selbst berechneten Portman-Summe eines Steuerbezugs ohne
# Bescheinigung. Die Zeilennummer der Anlage KAP wechselt mit dem Formularjahr; ohne Beleg wird sie nicht genannt.
PORTMAN_ONLY_ROWS = (("income_after_loss_offset", "Höhe der Kapitalerträge"),
                     (STOCK_GAINS_KEY, "Gewinn aus Aktienveräußerungen"),
                     ("exemption_used", "Höhe des in Anspruch genommenen Sparer-Pauschbetrages"),
                     ("capital_gains_tax", "Kapitalertragsteuer"),
                     ("solidarity_surcharge", "Solidaritätszuschlag"),
                     ("church_tax", "Kirchensteuer zur Kapitalertragsteuer"),
                     ("credited_foreign_tax", "Summe der angerechneten ausländischen Steuer"))
INCOMPLETE_NOTE = "Portman-Summe unvollständig: mindestens ein Vorgang des Jahres nennt diesen Wert nicht"


def portman_sums(overview: TaxYearOverview, record, refunds=None, stock_instrument_ids=None,
                 exemption_used: RationalAmount | None = None) -> AnnualTaxSummary:
    """Jahressummen je Bank und Jahr (20.12.2026): selbst berechnete Summen eines Steuerbezugs, für den im Jahr keine
    Jahressumme der Bank vorliegt. Gleiche Regeln wie der Abgleich (``bank_sums``): Bemessungsgrundlagen der Abrechnungen
    und Vorabpauschalen, Erstattungen aus Steuerausgleich abgezogen; unvollständige Summen bleiben unbekannt (nie 0).
    Ohne jeden Vorgang ist eine Summe 0; nennt kein Vorgang des Jahres den Bestandteil, bleibt sie unbekannt."""
    refunds = refunds or {}
    untaxed = getattr(overview, "untaxed_income_events", 0)
    unsplit = bool(pick(overview.totals, UNSPLIT_TAX_KEY).count)

    def amount(total: TaxAmount, key: str):
        if untaxed:
            return None, (f"{untaxed} Ertrags- oder Verkaufsbuchung{'en' if untaxed != 1 else ''} ohne Steuerangaben im Jahr "
                          "(Steuermitteilung fehlt) – Portman-Summe unvollständig")
        if overview.truncated or total.status in ("incomplete", "unknown"):
            return None, INCOMPLETE_NOTE
        if total.status is None and overview.notices:
            return None, "Kein Vorgang des Jahres nennt diesen Wert"
        value = total.amount if total.status == "complete" else ZERO
        if key in refunds:
            if refunds[key] is None:
                return None, "Portman-Summe unvollständig: Erstattung einer Steuerausgleichsrechnung ohne Betrag"
            value = value - refunds[key]
        return value, None

    rows, stock_total = [], stock_gains(overview, stock_instrument_ids)
    for key, label in PORTMAN_ONLY_ROWS:
        value, note = None, None
        if key == "exemption_used":
            value = exemption_used
            if value is None:
                note = "Genutzter Sparer-Pauschbetrag des Steuerbezugs nicht belegt"
        elif key == STOCK_GAINS_KEY:
            stock = stock_total
            if stock is None or stock.status == "incomplete" or overview.truncated:
                note = "Portman-Summe unvollständig: Anlageklassen fehlen oder ein Aktienverkauf nennt keine Bemessungsgrundlage in Euro"
            else:
                value = stock.amount if stock.status == "complete" else ZERO
        elif key in BANK_SUM_KEYS and unsplit:
            note = "Belege nennen nur die Gesamtsteuer; berechnet wird die Summenzeile"
        else:
            total = combine(overview.totals, BANK_SUM_KEYS.get(key) or INCOME_SUM_KEYS[key])
            if key == "credited_foreign_tax":
                withheld = combine(overview.totals, BANK_SUM_KEYS["capital_gains_tax"])
                if withheld.status == "complete" and withheld.amount == ZERO:
                    total = TaxAmount(ZERO, "complete", total.count or 1)
            value, note = amount(total, key)
        value = _with_loss_rules(key, value, stock_total)
        rows.append(AnnualTaxComparison(key, label, None, None, value, False, note))
    if unsplit:
        total = combine(overview.totals, (*(part for key in BANK_SUM_KEYS for part in BANK_SUM_KEYS[key]), UNSPLIT_TAX_KEY))
        value, note = amount(total, "withheld_total")
        if value is not None:
            if any(refunds.get(key, ZERO) is None for key in BANK_SUM_KEYS):
                value, note = None, "Portman-Summe unvollständig: Erstattung einer Steuerausgleichsrechnung ohne Betrag"
            else:
                value = value - sum((refunds.get(key, ZERO) for key in BANK_SUM_KEYS), ZERO)
        rows.append(AnnualTaxComparison("withheld_total", "Einbehaltene Steuern gesamt (KapESt + Soli + KiSt)", None,
                                        None, value, False, note))
    return AnnualTaxSummary(record, tuple(rows), overview.tax_subject_id, True)


def tax_analysis(overview: TaxYearOverview, summaries: tuple[TaxSummary, ...],
                 by_instrument: TaxByInstrument | None, statements=(), refunds=None, stock_instrument_ids=None) -> TaxAnalysis:
    totals = overview.totals
    orders = tuple(_order(summary) for summary in summaries)
    exemption_used = (sum((order.used for order in orders), ZERO)
                      if orders and all(order.used is not None for order in orders) else None)
    exemption_order = (sum((order.order for order in orders), ZERO)
                       if orders and all(order.order is not None for order in orders) else None)
    month_totals = {entry.month: entry.totals for entry in overview.months}
    notices: dict[int, list[TaxNoticeRow]] = {}
    for notice in overview.notices:
        row = _notice(notice)
        if row.note is None:  # Nutzerwunsch 20.12.2026: reine Steuerlastschriften ohne Betrag nicht als Mitteilung zeigen
            notices.setdefault(notice.booking_date.month, []).append(row)
    notices_by_month: dict[int, list] = {}
    for notice in overview.notices:
        notices_by_month.setdefault(notice.booking_date.month, []).append(notice)
    months = tuple(TaxMonthRow(month, combine(month_totals.get(month, ()), WITHHELD_KEYS),
                               tuple(pick(month_totals.get(month, ()), key) for key in WITHHELD_KEYS),
                               tuple(_monthly_exemption(month_totals.get(month, ()), notices_by_month.get(month, ()), overview.truncated)
                                     if key == ("other", "exemption_order_used") else pick(month_totals.get(month, ()), key)
                                     for key in MONTH_COLUMN_KEYS),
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
        sum(1 for check in checks if check.kind != "explained"), overview.truncated, getattr(overview, "checked_states", 0),
        bank_sums(overview, tuple(statements), refunds, stock_instrument_ids))


REFUND_KEYS = {"CAPITAL_GAINS_TAX": "capital_gains_tax", "SOLIDARITY_SURCHARGE": "solidarity_surcharge", "CHURCH_TAX": "church_tax"}


def adjustment_refunds(loss_offsets, account_ids) -> dict:
    """B6-Folge: Erstattungen (positiv) bzw. Nachbelastungen (negativ) aus Steuerausgleichsrechnungen der Konten eines
    Steuerbezugs je Jahressummen-Schlüssel; ein unbekannter Betrag macht den Schlüssel unbekannt (``None``)."""
    accounts = set(account_ids)
    result: dict = {}
    for record in loss_offsets:
        # ING-Abgleich (19.12.2026): Die ING erstattet bzw. belastet nach jeder Verlustverrechnung; die Geldbuchung („Nachtr.
        # Verlustverrechnung“) trägt keine Aufteilung, der Beleg schon. Sie mindert wie die Baader-Steuerausgleichsrechnung.
        ing_offset = record.source == "LOSS_OFFSET" and record.bank == "ing"
        if (record.source != "TAX_ADJUSTMENT" and not ing_offset) or not ({record.account_id, record.depot_account_id} & accounts):
            continue
        for tax in record.taxes:
            key = REFUND_KEYS.get(tax.kind)
            if key is None:
                continue
            amount = _rational(tax.refund)
            result[key] = None if amount is None or (key in result and result[key] is None) else result.get(key, ZERO) + amount
    return result


LOSS_OFFSET_YEAR_LABELS = (("capital_gains_tax", "CAPITAL_GAINS_TAX", "Kapitalertragsteuer laut Verlustverrechnung"),
                           ("solidarity_surcharge", "SOLIDARITY_SURCHARGE", "Solidaritätszuschlag laut Verlustverrechnung"),
                           ("church_tax", "CHURCH_TAX", "Kirchensteuer laut Verlustverrechnung"))


def loss_offset_year_statements(loss_offsets, account_ids, tax_year) -> tuple:
    """ING-Abgleich (19.12.2026): Die ING stellt keine Jahressteuerbescheinigung in die Postbox. Die letzte Verlustverrechnung
    eines Steuerjahres nennt je Inhaber die nach Verrechnung geschuldete Steuer; deren Summe ist die Jahressumme laut Bank.
    Nur ING-Verlustverrechnungen (nicht die Stände aus Einzelmitteilungen) der Konten des Steuerbezugs; ein unbekannter Betrag
    lässt die Zeile weg (nichts raten)."""
    from datetime import date

    from portman_v10.application.contracts import AnnualTaxRecord, AnnualTaxValueRecord
    from portman_v10.domain.values import sum_decimal_text

    accounts = set(account_ids)
    offsets = [record for record in loss_offsets if record.source == "LOSS_OFFSET" and record.bank == "ing"
               and record.tax_year == tax_year and ({record.account_id, record.depot_account_id} & accounts)]
    if not offsets:
        return ()
    last = max(offsets, key=lambda record: (record.as_of, record.reference or ""))
    values = []
    for key, kind, label in LOSS_OFFSET_YEAR_LABELS:
        parts = [tax.after for tax in last.taxes if tax.kind == kind]
        if not parts or any(part is None for part in parts):
            continue
        values.append(AnnualTaxValueRecord(key, ExactValue(sum_decimal_text([part.text for part in parts])), label, None))
    if not values:
        return ()
    return (AnnualTaxRecord(f"loss-offset-year:{last.record_id}", last.import_id, last.document_id, "ING (Verlustverrechnung)",
                            tax_year, date(tax_year, 1, 1), last.as_of, last.account_id or last.depot_account_id,
                            last.reference, last.currency or "EUR", tuple(values)),)
