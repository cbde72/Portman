"""V10-217: Teilfreistellungsquote je Fonds aus Belegen vorschlagen (Nutzerentscheidung E3 vom 21. November 2026).

Reine Regel ohne Persistenz: Belege liefern einen ausgewiesenen Satz oder – ersatzweise – Vorabpauschale vor
Teilfreistellung und Bemessungsgrundlage. Abgeleitet wird nur ein gesetzlicher Satz (§ 20 InvStG), dessen Rechnung
die Bemessungsgrundlage auf einen Cent genau trifft. Ein Vorschlag gilt erst nach Bestätigung durch den Nutzer.
"""
from datetime import date
from decimal import Decimal

from portman_v10.application.contracts import (
    LEGAL_PARTIAL_EXEMPTION_RATES, FundCharacteristic, FundCharacteristicEvidence, FundCharacteristicSuggestion,
)
from portman_v10.domain.values import ExactValue, canonical_decimal

_CENT = Decimal("0.01")


def derive_partial_exemption_rate(advance_before: str | None, assessment_basis: str | None) -> str | None:
    """Gesetzlicher Satz q mit |Vorabpauschale × (1 − q) − Bemessungsgrundlage| ≤ 0,01; sonst unbekannt."""
    if advance_before is None or assessment_basis is None:
        return None
    advance, basis = Decimal(advance_before), Decimal(assessment_basis)
    if advance <= 0 or basis < 0:
        return None
    matches = [rate for rate in LEGAL_PARTIAL_EXEMPTION_RATES
               if abs(advance * (1 - Decimal(rate)) - basis) <= _CENT]
    return matches[0] if len(matches) == 1 else None


def evidence_from_components(document_id: str, as_of: date | None, components) -> FundCharacteristicEvidence | None:
    """Ein Beleg aus seinen Steuerdetails (Folge von (kind, amount_text)); ausgewiesener Satz hat Vorrang."""
    values = {kind: amount for kind, amount in components if amount is not None}
    stated = values.get("partial_exemption_rate")
    if stated is not None:
        return FundCharacteristicEvidence(document_id, as_of, ExactValue(canonical_decimal(stated)), "stated")
    derived = derive_partial_exemption_rate(values.get("advance_before_partial_exemption"), values.get("assessment_basis"))
    if derived is None:
        return None
    return FundCharacteristicEvidence(document_id, as_of, ExactValue(derived), "derived")


def suggest(instrument_id: str, evidence, confirmed: FundCharacteristic | None, data_revision: int) -> FundCharacteristicSuggestion:
    evidence = tuple(sorted(evidence, key=lambda item: (item.as_of or date.max, item.document_id)))
    rates = {canonical_decimal(item.rate.text) for item in evidence}
    if confirmed is not None:
        status = "confirmed" if rates <= {canonical_decimal(confirmed.partial_exemption_rate.text)} else "contradicted"
        return FundCharacteristicSuggestion(instrument_id, status, confirmed.fund_type, confirmed.partial_exemption_rate,
                                            confirmed.valid_from, confirmed.source_document_id, evidence, confirmed,
                                            data_revision)
    if not rates:
        return FundCharacteristicSuggestion(instrument_id, "none", None, None, None, None, evidence, None, data_revision)
    if len(rates) > 1 or next(iter(rates)) not in LEGAL_PARTIAL_EXEMPTION_RATES:
        return FundCharacteristicSuggestion(instrument_id, "conflict", None, None, None, None, evidence, None, data_revision)
    rate = next(iter(rates))
    first = evidence[0]
    # Gültig ab Jahresbeginn des ältesten Belegs; ohne Datum ab dem Inkrafttreten der Teilfreistellung (InvStG 2018).
    valid_from = date(first.as_of.year, 1, 1) if first.as_of else date(2018, 1, 1)
    return FundCharacteristicSuggestion(instrument_id, "suggested", LEGAL_PARTIAL_EXEMPTION_RATES[rate], ExactValue(rate),
                                        valid_from, first.document_id, evidence, None, data_revision)
