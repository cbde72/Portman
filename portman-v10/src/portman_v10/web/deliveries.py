"""V10-209: Ein-/Auslieferung und Depotübertrag in der Web-Testoberfläche: Formular → SecurityDeliveryInput.

Prüfung und Buchung laufen in Vertrag und Kern; hier wird nur übersetzt und angezeigt."""
from portman_v10.application.contracts import SecurityDeliveryInput
from portman_v10.web.openings import OpeningFormError, date_from_text, exact_from_text

KIND_LABELS = {"inbound": "Einlieferung von extern", "outbound": "Auslieferung nach extern",
               "transfer": "Übertrag in eigenes Depot"}
DELIVERY_FIELDS = ("delivery_id", "kind", "instrument_id", "quantity", "effective_date", "destination_account_id",
                   "acquired_on", "acquisition_cost", "cost_currency", "note", "separate_from_purchase")


def delivery_input_from_form(form, account_id: str, expected_revision: int) -> SecurityDeliveryInput:
    kind = form.get("kind", "").strip()
    if kind not in KIND_LABELS:
        raise OpeningFormError("Bitte die Art der Lieferung wählen.")
    inbound = kind == "inbound"
    cost = exact_from_text(form.get("acquisition_cost", ""), "Anschaffungskosten", required=False) if inbound else None
    try:
        return SecurityDeliveryInput(
            form.get("delivery_id", "").strip(), kind, account_id, form.get("instrument_id", "").strip(),
            exact_from_text(form.get("quantity", ""), "Stückzahl", required=True),
            date_from_text(form.get("effective_date", ""), "Datum", required=True), expected_revision,
            destination_account_id=(form.get("destination_account_id", "").strip() or None) if kind == "transfer" else None,
            acquired_on=date_from_text(form.get("acquired_on", ""), "Anschaffungsdatum", required=False) if inbound else None,
            acquisition_cost=cost,
            cost_currency=(form.get("cost_currency", "").strip().upper() or None) if cost is not None else None,
            note=form.get("note", "").strip() or None,
            separate_from_purchase=form.get("separate_from_purchase") == "1",
        )
    except ValueError as error:
        raise OpeningFormError(str(error)) from error


def delivery_rows(deliveries, account_id: str, account_names: dict, instrument_names: dict) -> list[dict]:
    rows = []
    for item in deliveries:
        incoming = item.kind == "inbound" or (item.kind == "transfer" and item.destination_account_id == account_id)
        counterpart = None
        if item.kind == "transfer":
            other = item.account_id if incoming else item.destination_account_id
            counterpart = account_names.get(other, "Konto nicht verfügbar")
        rows.append({
            "delivery_id": item.delivery_id, "date": item.effective_date.isoformat(),
            "kind": KIND_LABELS[item.kind], "direction": "Zugang" if incoming else "Abgang",
            "quantity": ("+" if incoming else "−") + item.quantity.text,
            "instrument": instrument_names.get(item.instrument_id, item.instrument_id), "counterpart": counterpart,
            "cost": {"known": "bekannt", "unknown": "unbekannt", "not_applicable": "–"}[item.cost_basis_status],
            "uncovered": item.uncovered_quantity.text if item.uncovered_quantity is not None
            and item.uncovered_quantity.text != "0" else None,
            "note": item.note,
        })
    return rows
