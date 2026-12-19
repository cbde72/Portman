"""Deutsche Anzeige für technische Bestandteil-Kennungen der Parser (nur Beschriftung, keine Fachlogik).

Unbekannte Kennungen bleiben unverändert sichtbar, damit nichts verschwindet."""

SUBTYPE_LABELS = {
    "CAPITAL_GAINS_TAX": "Kapitalertragsteuer",
    "SOLIDARITY_SURCHARGE": "Solidaritätszuschlag",
    "CHURCH_TAX": "Kirchensteuer",
    "WITHHOLDING_TAX": "Ausländische Quellensteuer",
    "TOTAL_WITHHOLDING": "Einbehaltene Steuern gesamt",
    "TRANSACTION_TAX": "Finanztransaktionssteuer",
    "issuer_withheld_capital_gains_tax": "Vom Emittenten einbehaltene KapESt",
    "issuer_withheld_solidarity_surcharge": "Vom Emittenten einbehaltener Solidaritätszuschlag",
    "taxable_amount": "Steuerbemessungsgrundlage",
    "exemption_order_used": "Verbrauchter Freistellungsauftrag",
    "actually_withheld_tax": "Abgeführte Steuern laut Beleg",
    "printed_exchange_rate": "Devisenkurs laut Beleg (Fremdwährung je EUR)",
    "gross_income": "Ertrag brutto",
    "assessment_basis": "Bemessungsgrundlage",
    "advance_before_partial_exemption": "Vorabpauschale vor Teilfreistellung",
    "stated_tax_liability": "Ausgewiesene Steuerschuld",
    "distributions": "Ausschüttungen",
    "loss_offset_used": "Verlustverrechnung",
    "creditable_foreign_tax": "Anrechenbare ausländische Quellensteuer",
    "partial_exemption_rate": "Teilfreistellungssatz (Anteil, 0.3 = 30 %)",
    "taxable_basis": "Steuerpflicht netto laut Bank",
    "capital_repayment": "Leistung aus dem steuerlichen Einlagekonto (steuerfrei)",
}
CATEGORY_LABELS = {"tax": "Steuer", "fee": "Gebühr", "other": "Steuerdetail", "tax_detail": "Steuerdetail", "cost": "Kosten",
                   "gross": "Brutto"}


def component_label(value: str | None) -> str:
    """„tax/WITHHOLDING_TAX“ → „Steuer: Ausländische Quellensteuer“; einzelne Kennung → deutsche Bezeichnung."""
    if not value:
        return ""
    if "/" in value:
        category, subtype = value.split("/", 1)
        return f"{CATEGORY_LABELS.get(category, category)}: {SUBTYPE_LABELS.get(subtype, subtype)}"
    return SUBTYPE_LABELS.get(value, value)
