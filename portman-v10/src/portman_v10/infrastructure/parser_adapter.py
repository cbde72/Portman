"""Einzige Grenze, an der portman-parsers-Objekte vorkommen."""
from datetime import date, timedelta
from dataclasses import replace
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from importlib.util import find_spec
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import json
import re
from typing import Any

from portman_parsers.api import API_VERSION, SCHEMA_VERSION, CashMovementType, MissingValue, TaxComponent, TaxEvent
from portman_parsers.extraction import CsvExtractionError, DamagedPdfError, PasswordProtectedPdfError, extract_csv, extract_pdf
from portman_parsers.registry import AmbiguousDetectionError, default_registry
from portman_parsers.validation import validate_parsed_document

from portman_v10.application.contracts import (
    ApplicationError, Conflict, ErrorCode, FieldEvidence, ImportDocumentResult, PreviewAccountSection, PreviewBalanceCheck, PreviewComponent,
    PreviewDate, PreviewEvidence, PreviewIssue, PreviewItem, PreviewMovement,
    PreviewReportPosition, PreviewReportSnapshot, REPORT_SNAPSHOT_HANDLERS, STATEMENT_CASH_HANDLERS,
)
from portman_v10.domain.values import ExactValue, canonical_decimal
from portman_v10.application.bank_calendar import target_closing_reason
from portman_v10.infrastructure.ecb_rates import EcbReferenceRateCache
from portman_v10.infrastructure.sqlite_store import SQLiteStore

# Belegter Stornobezug (Parser-API 0.10): nur Anzeige in der Vorschau, keine Verknüpfung oder Buchungswirkung.
REVERSAL_DETAIL_FIELDS = ("original_reference", "original_ex_date", "original_payment_date", "original_business_date",
                          "original_value_date", "original_booking_date", "quantity")


def _document_depot_references(result) -> tuple[tuple[str, str], ...]:
    """V10-121: Depotnummer des Belegs (z. B. Ertragsgutschrift ohne Stückbewegung) für die Depotzuordnung.

    Nur bei genau einem belegten Depot; die Zuordnung zu einem V10-Depot erfolgt im Store über die Depotkennung.
    """
    depots = tuple(getattr(result, "depots", ()) or ())
    if len(depots) != 1:
        return ()
    number = _value(depots[0].depot_number.value)
    if not number:
        return ()
    bank = _value(depots[0].bank_name.value)
    # V10-492: Eine Kundennummer gilt für alle Depots des Kunden; der Store ordnet dann nur bei einem einzigen Depot zu.
    by_customer = (getattr(result, "attributes", None) or {}).get("depot_number_source") == "CUSTOMER_NUMBER"
    return ((("depot_number", str(number)),) + ((("depot_bank", str(bank)),) if bank else ())
            + ((("depot_number_source", "customer_number"),) if by_customer else ()))


def _reversal_references(event) -> tuple[tuple[str, str], ...]:
    """Ursprungsbezug eines Stornos als Vorschau-Referenzen; fehlende Angaben entfallen statt geraten zu werden."""
    references = []
    source_event_id = getattr(event, "reversal_of_event_id", None)
    if isinstance(source_event_id, str) and source_event_id.strip():
        references.append(("reversal_of_source_event_id", source_event_id.strip()))
    details = getattr(event, "reversal_details", None)
    if details is not None:
        for field_name in REVERSAL_DETAIL_FIELDS:
            value = _value(getattr(details, field_name, None))
            if isinstance(value, date):
                references.append((f"reversal_{field_name}", value.isoformat()))
            elif isinstance(value, Decimal):
                references.append((f"reversal_{field_name}", canonical_decimal(format(value, "f"))))
            elif isinstance(value, str) and value.strip():
                references.append((f"reversal_{field_name}", value.strip()))
    return tuple(references)


# V10-170: FNZ-Konto-flex-Auszüge liefern gebuchte Cash-Bewegungen samt Anfangs-/Endsaldo.
# 4.60: Baader-Tagesauszug wiederholt die Buchungen des Periodenauszugs – Information, gebucht wird über den Periodenauszug.
V10_INFORMATION_HANDLERS = frozenset({("user.comdirect-ertraege", "kosteninformation_mifid_ii"),
                                      ("user.pbb-direkt", "rechnungsabschluss"), ("user.pbb-direkt", "steuerbescheinigung"),
                                      ("user.pbb-direkt", "steuerreport"), ("user.pbb-direkt", "steueroptimierung"),
                                      ("user.pbb-direkt", "archiv"),
                                      # 4.66: Festgeld-Zinsmitteilung ist Zweitinformation; gebucht wird über den Auszug.
                                      ("renault.kontoauszug", "zinsmitteilung"),
                                      ("baader.pdf", "tageskontoauszug"), ("baader.pdf", "ex_ante_kosteninformation"),
                                      # 4.55: Verlustverrechnung/Steuerausgleich – nur Steuerinformation (Geld über den Auszug).
                                      ("baader.pdf", "steuerausgleich"), ("user.ing-wertpapiere", "steuerverrechnung"),
                                      ("user.ing-wertpapiere", "verlustverrechnung_zusatzbeleg"),
                                      # Baader B6: Erträgnisaufstellung – Jahressummen laut Bank, nur Abgleich.
                                      ("baader.pdf", "ertraegnisaufstellung"),
                                      # FNZ F3: Jahressteuerbescheinigung – Jahressummen laut Bank, nur Abgleich.
                                      ("fnz.finvesto", "steuerbescheinigung"),
                                      # Parser 0.70.0: FNZ-Erträgnisaufstellung – Freistellungsstand und Einzelzeilen je
                                      # Vorgang (Zuordnung über die Referenz), keine Buchung.
                                      ("fnz.finvesto", "ertraegnisaufstellung"),
                                      # Deka D2: eigenständige Jahressteuerbescheinigung – ebenso nur Abgleich.
                                      ("user.deka-quartalsbericht", "steuerbescheinigung"),
                                      # Baader-Jahressteuerbescheinigung – ebenso nur Abgleich.
                                      ("baader.pdf", "steuerbescheinigung"),
                                      # Renault ab 2020 / Bank of Scotland (14.12.2026): Jahressteuerbescheinigung – Jahressummen
                                      # laut Bank, nur Abgleich; gilt für alle Konten des Kunden (keine Konto-/Depotnummer).
                                      ("renault.kontoauszug", "steuerbescheinigung"),
                                      ("user.bank-of-scotland-kontoauszug", "steuerbescheinigung_information"),
                                      # BoS-Anbindung (0.67.0): reine Mitteilungen ohne Buchungswirkung – gebucht wird über den
                                      # Kontoauszug (Festgeldanlage/-schließung als Umbuchung zwischen Tagesgeld- und Festgeldkonto).
                                      *(("user.bank-of-scotland-kontoauszug", handler) for handler in (
                                          "zinsinformation", "bereitstellungsmitteilung", "einlagensicherung_information",
                                          "kundeninformation")),
                                      # 4.68: Ex-post-Kostenausweis – reine Information, Kosten stecken in den Buchungen.
                                      ("user.comdirect-ertraege", "kostenreport_jahr"),
                                      ("user.ing-wertpapiere", "kostenaufstellung")})
V10_SALDO_NEUTRAL_TAX_HANDLERS = frozenset({("user.comdirect-ertraege", "investment_ausschuettung")})
# V10-142: Baader-Vorabpauschale ist Steuerinformation. Die Belastung nennt der Beleg nur als erwartet; gebucht wird
# sie über den Kontoauszug. Aus diesem Dokumenttyp entsteht daher keine Geld- oder Stückbewegung.
V10_EXPECTED_CASH_ADVANCE_TAX_HANDLERS = frozenset({("baader.pdf", "vorabpauschale")})


def _expected_cash_advance_tax(handler_key, event) -> bool:
    return (handler_key in V10_EXPECTED_CASH_ADVANCE_TAX_HANDLERS and event.kind == "ADVANCE_TAX"
            and not event.security_movements and bool(event.cash_movements)
            and all(movement.status == "EXPECTED" for movement in event.cash_movements))
# Kontoauszüge, deren Zeilen V10 einheitlich als Geldbuchung übernimmt (Vorgang im Verwendungszweck).
V10_STATEMENT_AS_CASH_HANDLERS = frozenset({
    ("user.pbb-direkt", "kontoauszug"), ("fnz.finvesto", "kontoauszug"), ("renault.kontoauszug", "kontoauszug"),
    ("chase.kontoauszug", "kontoauszug"),  # 4.76
    ("user.bank-of-scotland-kontoauszug", "kontoauszug"),  # BoS-Anbindung (0.67.0)
    ("miles-and-more.kreditkarte", "umsatzabrechnung"),  # Parser 0.68.0
})
# Bankdokumente-Ordnerprüfung P11 (14.12.2026): Steuerdetails reiner Steuer-Auszugszeilen bleiben als Erläuterung
# an der Geldbuchung erhalten. Die Geldbewegung bleibt die einzige Bestandsänderung (keine Doppelzählung).
# Renault bucht KapESt/Soli/KiSt im Rechnungsabschluss als eigene Auszugszeilen.
# Sie bleiben Geldbuchungen; die Steuerart wird als erläuternde Steuerkomponente (Betrag = Belastung, Erstattung negativ)
# übernommen, damit Steuerübersicht und Abgleich mit der Jahresbescheinigung sie kennen.
# BoS, pbb, finvesto Konto flex und Chase führen Steuerbewegungen ebenfalls als eigene Zeilen.
V10_STATEMENT_TAX_LINE_HANDLERS = frozenset({("renault.kontoauszug", "kontoauszug"), ("user.bank-of-scotland-kontoauszug", "kontoauszug"),
                                             ("user.pbb-direkt", "kontoauszug"), ("fnz.finvesto", "kontoauszug"),
                                             ("chase.kontoauszug", "kontoauszug"),
                                             ("miles-and-more.kreditkarte", "umsatzabrechnung")})
# Parser 0.68.0: Kreditkartenabrechnungen ohne IBAN; das Kartenkonto wird über die letzten vier Ziffern der Kartennummer
# (Kennung „card_number“ eines Kreditkarten-Geldkontos) im festen Bankkontext gefunden. Der Kontext ist die Kartenmarke,
# nicht die (wechselnde) kartenausgebende Bank. Der Verwendungszweck ist die Unternehmensangabe ohne Betrag und Daten.
V10_CARD_STATEMENT_HANDLERS = frozenset({("miles-and-more.kreditkarte", "umsatzabrechnung")})
V10_BOOKING_HANDLER_KINDS = {
    ("user.comdirect-ertraege", "wertpapierkauf"): frozenset({"BUY"}),
    ("user.comdirect-ertraege", "wertpapierverkauf"): frozenset({"SELL"}),
    ("user.comdirect-ertraege", "einloesung"): frozenset({"REDEMPTION"}),
    ("user.comdirect-ertraege", "dividendengutschrift"): frozenset({"DIVIDEND"}),
    ("user.comdirect-ertraege", "ertragsgutschrift"): frozenset({"DIVIDEND"}),
    ("comdirect.finanzreport", "finanzreport"): frozenset({"CASH_BOOKING"}),
    # V10-164: ING-Girokontoauszug – tatsächliche Kontobuchungen (Parser 0.14.0).
    ("user.ing-wertpapiere", "girokontoauszug"): frozenset({"CASH_BOOKING"}),
    # Parserauftrag 4.60: Baader-Perioden-Kontoauszug – tatsächliche Buchungen des Verrechnungskontos.
    ("baader.pdf", "periodenkontoauszug"): frozenset({"CASH_BOOKING"}),
    # Auszugszeilen als Geldbuchung (_statement_cash_events): pbb direkt, finvesto Konto flex (V10-170), Renault (4.66).
    ("user.pbb-direkt", "kontoauszug"): frozenset({"CASH_BOOKING"}),
    ("fnz.finvesto", "kontoauszug"): frozenset({"CASH_BOOKING"}),
    ("renault.kontoauszug", "kontoauszug"): frozenset({"CASH_BOOKING"}),
    ("chase.kontoauszug", "kontoauszug"): frozenset({"CASH_BOOKING"}),  # 4.76
    ("user.bank-of-scotland-kontoauszug", "kontoauszug"): frozenset({"CASH_BOOKING"}),  # BoS-Anbindung (0.67.0)
    ("miles-and-more.kreditkarte", "umsatzabrechnung"): frozenset({"CASH_BOOKING"}),  # Parser 0.68.0
    # V10-138: ING-Abrechnungen nur als Zweitbeleg einer Auszugsbuchung (Geldbewegung bleibt bis dahin „erwartet“).
    ("user.ing-wertpapiere", "kauf"): frozenset({"BUY"}),
    ("user.ing-wertpapiere", "verkauf"): frozenset({"SELL"}),
    ("user.ing-wertpapiere", "dividendengutschrift"): frozenset({"DIVIDEND"}),
    ("baader.pdf", "wertpapierabrechnung"): frozenset({"BUY", "SELL"}),
    # 4.70 (Nutzerentscheidung 4. Dezember 2026): Kryptokauf nur als Zweitbeleg der Auszugsbuchung („Krypto Kauf KRY …“);
    # Instrument über das Kürzel, Bestandskonto = Kryptokonto mit dem belasteten Konto als Referenzkonto.
    ("baader.pdf", "kryptoabrechnung"): frozenset({"BUY"}),
    # V10-141: Dividende nur als Zweitbeleg bzw. offener Beleg; Storno (REVERSAL) ohne Ursprungsreferenz bleibt gesperrt.
    ("baader.pdf", "dividende"): frozenset({"DIVIDEND"}),
    # V10-143 (Nutzerentscheidung 14. November 2026): belegter einseitiger Depoteingang, nur ausdrücklich übernommen.
    ("baader.pdf", "depotuebertrag"): frozenset({"TRANSFER_IN"}),
    # V10-140 (Nutzerentscheidung 12. Dezember 2026): Deka-Ausschüttung mit Wiederanlage aus dem Quartals-/Jahresbericht
    # als Ertrag mit Stückzugang ohne Geldposition; Aufbereitung in _deka_v10_events, Einstand = Wiederanlagebetrag.
    # Deka D6 (Nutzerentscheidung 19. Dezember 2026): Sparplankäufe im Jahresbericht als Kauf mit Stückzugang ohne
    # Geldposition, Einstand = gedruckter Betrag (Aufbereitung in _deka_v10_events).
    ("user.deka-quartalsbericht", "quartalsbericht"): frozenset({"DIVIDEND", "BUY"}),
    # Deka D5 (13. Dezember 2026): derselbe Vorgang aus dem Depot-Tagesauszug, zusätzlich Bruttoausschüttung, verrechnete
    # Steuern (Gesamtsteuer) und Kurs; ohne vorhandene Buchung (z. B. 2015 ohne Jahresbericht) Neuanlage wie aus dem Bericht.
    ("user.deka-quartalsbericht", "ertragsabrechnung"): frozenset({"DIVIDEND"}),
    # V10-170 (Nutzerentscheidungen 16. November 2026): FNZ-VL-Depot; Aufbereitung in _fnz_v10_events.
    ("fnz.finvesto", "umsatzabrechnung"): frozenset({"BUY", "SELL", "DIVIDEND"}),
    # Parserauftrag 4.80: Umsätze im Quartalsdepotauszug (Kauf, Fondsliquidation) gleich aufbereitet.
    ("fnz.finvesto", "depotauszug"): frozenset({"BUY", "SELL", "DIVIDEND"}),
    # Parserauftrag 4.53 (Nutzerentscheidung 23. November 2026): Bezugsrechte aus Kapitalerhöhung – Einbuchung und wertlose
    # Ausbuchung als reine Stückbewegung (keine Tranche, kein Verkauf). Übrige Bestandsveränderungen bleiben Information/Übertrag.
    ("user.ing-wertpapiere", "bestandsveraenderung"): frozenset({"RIGHTS_ALLOCATION", "RIGHTS_EXPIRY"}),
}
# V10-140 / Deka D5: Belege mit „Ausschüttung / Kauf aus Ertrag“ (Quartals-/Jahresbericht und Depot-Tagesauszug).
DEKA_REINVESTMENT_HANDLERS = frozenset({("user.deka-quartalsbericht", "quartalsbericht"),
                                        ("user.deka-quartalsbericht", "ertragsabrechnung")})


def _deka_withheld(event, currency) -> Decimal:
    """Deka D5: Summe der belegten Steuerkomponenten des Ertrags in dieser Währung (ohne Komponenten 0)."""
    return sum((component.amount for tax in event.tax_events for component in tax.components
                if component.currency == currency), Decimal(0))


V10_UNREFERENCED_CASH_INCOME_HANDLERS = frozenset({
    ("user.comdirect-ertraege", "dividendengutschrift", "DIVIDEND"),
    ("user.comdirect-ertraege", "ertragsgutschrift", "DIVIDEND"),
})
ACCOUNT_BALANCE_ISSUES = frozenset({"BALANCE_MISMATCH", "OVERVIEW_BALANCE_MISMATCH"})
V10_EXECUTABLE_COMDIRECT_PLUGINS = frozenset({"user.comdirect-ertraege", "comdirect.finanzreport", "portfolio-performance.comdirect"})
# Diese Handler dürfen in V10 eine Vorschau erzeugen. Das ist keine pauschale
# Buchungsfreigabe: Nicht explizit in V10_BOOKING_HANDLER_KINDS aufgeführte
# Ereignisarten bleiben unten in needs_review.
V10_ADDITIONAL_HANDLERS = frozenset({
    ("baader.pdf", handler_id) for handler_id in (
        "quartalsaufstellung", "jahresdepotauszug", "dividende", "vorabpauschale",
        "depotuebertrag", "wertpapierabrechnung", "periodenkontoauszug", "tageskontoauszug", "kapitalmassnahme", "steuerausgleich",
        "zero_depotuebersicht", "kryptoabrechnung", "ertraegnisaufstellung", "steuerbescheinigung", "ex_ante_kosteninformation",
    )
}) | frozenset({
    ("user.ing-wertpapiere", handler_id) for handler_id in (
        "dividendengutschrift", "kauf", "verkauf", "vorabpauschale",
        "steuerverrechnung", "verlustverrechnung_zusatzbeleg", "jahresdepotauszug", "girokontoauszug", "depotuebersicht", "bestandsveraenderung",
        "kostenaufstellung",
    )
}) | frozenset({("user.deka-quartalsbericht", "quartalsbericht"), ("user.deka-quartalsbericht", "steuerbescheinigung"),
               ("user.deka-quartalsbericht", "ertragsabrechnung")}) | frozenset({
    ("fnz.finvesto", handler_id) for handler_id in ("umsatzabrechnung", "depotauszug", "kontoauszug")
}) | frozenset({("user.pbb-direkt", handler_id) for handler_id in (
    "kontoauszug", "rechnungsabschluss", "steuerreport", "steuerbescheinigung", "steueroptimierung", "archiv",
)}) | frozenset({("fnz.finvesto", "vorabpauschale"), ("fnz.finvesto", "steuerbescheinigung"),
                                    ("fnz.finvesto", "ertraegnisaufstellung")}) | frozenset({
    ("renault.kontoauszug", handler_id) for handler_id in ("kontoauszug", "zinsmitteilung", "steuerbescheinigung")
}) | frozenset({("user.bank-of-scotland-kontoauszug", handler_id) for handler_id in (
    "steuerbescheinigung_information", "kontoauszug", "zinsinformation", "bereitstellungsmitteilung",
    "einlagensicherung_information", "kundeninformation",
)}) | frozenset({("chase.kontoauszug", "kontoauszug")}) | frozenset({("miles-and-more.kreditkarte", "umsatzabrechnung")})
# Parserauftrag 4.40/4.42 (Nutzerentscheidung 19. November 2026): Thesaurierung sowie ING-Umtausch und „Wertpapier
# Eingang“ sind reine Information ohne Bestandsbuchung.
V10_INFORMATION_TYPES = frozenset({"ADVANCE_TAX", "TAX_NOTICE", "MIFID_COST_INFORMATION", "POSITION_SNAPSHOT", "ACCOUNT_SNAPSHOT",
                                   "ACCUMULATION_NOTICE", "CORPORATE_ACTION_NOTICE"})
# Parserauftrag 4.42: belegte Übertragsseiten werden nicht einzeln gebucht, sondern gespeichert und mit der Gegenseite
# zu einem Depotübertrag gepaart (infrastructure/transfer_legs.py).
V10_TRANSFER_LEG_HANDLERS = {
    ("user.ing-wertpapiere", "bestandsveraenderung"): "ing",
    ("user.comdirect-ertraege", "depotausgang"): "comdirect",
}


_TAX_STATE_FIELDS = (
    "capital_gains_tax_before", "capital_gains_tax_after", "solidarity_surcharge_before", "solidarity_surcharge_after",
    "church_tax_before", "church_tax_after", "credited_foreign_tax_before", "credited_foreign_tax_after",
    "stock_balance_before", "stock_balance_after", "other_balance_before", "other_balance_after",
    "creditable_foreign_tax_before", "creditable_foreign_tax_after", "exemption_available_before", "exemption_available_after",
)


# Baader B3: Teilfreistellungssätze für Privatanleger (§ 20 Abs. 1–3 InvStG) je belegter Fondsart (Rohtext des Belegs).
PARTIAL_EXEMPTION_RATES_BY_FUND_TYPE = {"aktienfonds": Decimal("0.3"), "mischfonds": Decimal("0.15"),
                                        "immobilienfonds": Decimal("0.6"), "auslands-immobilienfonds": Decimal("0.8")}


def _advance_row_details(tax) -> dict:
    """Baader B3 (Parser 0.52.0): aus den gedruckten Vorabpauschalenzeilen exakt summierte Vorabpauschale vor Teilfreistellung
    und der Teilfreistellungssatz der belegten Fondsart. Nur Ergänzung fehlender Parserwerte; je Wert die Fundstellen der
    Zeilen. Unbekannte Fondsart oder fehlende Zeilen ergeben nichts."""
    details = {}
    rows = tuple(getattr(tax, "advance_rows", ()) or ())
    before = [row for row in rows if row.stage == "BEFORE_PARTIAL_EXEMPTION"]
    if before:
        details["advance_before_partial_exemption"] = (sum((row.gross for row in before), Decimal(0)),
                                                       tuple(dict.fromkeys(i for row in before for i in row.evidence_ids)))
    fund_type = _value(getattr(tax, "fund_type", None))
    rate = PARTIAL_EXEMPTION_RATES_BY_FUND_TYPE.get(fund_type.strip().casefold()) if isinstance(fund_type, str) else None
    if rate is not None:
        details["partial_exemption_rate"] = (rate, tuple(getattr(tax, "fund_type_evidence_ids", ())))
    return details


def _missing_codes(messages: tuple[str, ...]) -> tuple[str, ...]:
    """Mappt bekannte Prüfgründe auf stabile V10-Codes; unbekannte Gründe bleiben markiert."""
    codes = []
    for message in messages:
        lowered = message.casefold()
        if "bankreferenz fehlt" in lowered:
            code = "BANK_REFERENCE_MISSING"
        elif "nur erwartet" in lowered:
            code = "CASH_EXPECTED_ONLY"
        elif "zahlungsstatus" in lowered and "unbekannt" in lowered:
            code = "CASH_STATUS_UNKNOWN"
        elif "vollständigkeit der depotliste" in lowered:
            code = "DEPOT_LIST_COMPLETENESS_UNKNOWN"
        elif "kontozuordnung" in lowered or "zuordnung für jede geld-/mengenposition" in lowered:
            code = "ACCOUNT_UNASSIGNED"
        elif ("instrumentzuordnung" in lowered or "instrument für isin" in lowered or "widersprüchliche isin" in lowered
              or "instrument nicht eindeutig zugeordnet" in lowered):
            code = "INSTRUMENT_UNRESOLVED"
        elif "buchungsdatum fehlt" in lowered:
            code = "BOOKING_DATE_MISSING"
        elif "verkauf benötigt genau eine negative stückbewegung" in lowered:
            code = "SALE_QUANTITY_INVALID"
        elif "storno" in lowered or "korrekturbezug" in lowered:
            code = "REVERSAL_UNSUPPORTED"
        elif "quelldepot" in lowered and "v10-depot" in lowered:
            code = "TRANSFER_SOURCE_IN_V10"
        elif "übertrag" in lowered:
            code = "TRANSFER_DETAILS_INVALID"
        elif "vorgangsart" in lowered or "handler" in lowered or "freigegeben" in lowered:
            code = "HANDLER_NOT_RELEASED"
        elif "position" in lowered or "bewegung" in lowered:
            code = "POSITION_MISSING"
        else:
            code = "UNKNOWN"
        codes.append(code)
    return tuple(codes)

def _iban_from_reference(reference: str | None) -> str | None:
    """IBAN aus der Kontoreferenz einer Geldbewegung; eine vorangestellte Beschriftung „IBAN“ (z. B. ING „IBAN DE…“)
    gehört nicht zur Kennung. Andere Referenzen (Kontonummern) bleiben unberührt."""
    text = re.sub(r"^IBAN[:\s]*", "", reference.strip(), flags=re.IGNORECASE) if reference else ""
    if text.upper().startswith(("DE", "AT", "CH", "FR", "NL", "BE", "LU", "GB")):
        return "".join(text.split())
    return None


def _split_card_statement_event(event, excerpt_by_id):
    """Parser 0.68.0: Ein Kartenumsatz mit Auslandseinsatzentgelt hat zwei Geldbewegungen; V10 bucht Auszugszeilen einzeln.

    Die Entgeltzeile hat kein eigenes Datum. Sie wird eine eigene Geldbuchung desselben Vorgangsdatums (Buchungsdatum des
    Fremdwährungsumsatzes, zu dem sie laut Beleg gehört); ihr eigenes Buchungsdatum bleibt unbekannt. Verwendungszweck:
    Entgelttext laut Fundstelle und der Umsatz, zu dem es gehört. Wechselkurse gehören nur zum Umsatz."""
    first, *others = event.cash_movements
    split = [replace(event, cash_movements=(first,),
                     evidence_ids=tuple(item for item in event.evidence_ids if item in first.evidence_ids) or event.evidence_ids[:1])]
    for index, movement in enumerate(others, 1):
        event_id = f"{event.event_id}:{index}"
        excerpt = next((excerpt_by_id[item] for item in movement.evidence_ids if item in excerpt_by_id), "")
        label = re.sub(r"^\s*[+-]?(?:\d{1,3}(?:\.\d{3})*|\d+),\d{2}\s*", "", excerpt.splitlines()[0] if excerpt else "").strip()
        parent = event.purpose if isinstance(event.purpose, str) else ""
        purpose = " – ".join(part for part in (label, parent) if part) or MissingValue.UNKNOWN
        split.append(replace(event, event_id=event_id, cash_movements=(replace(movement, event_id=event_id),),
                             evidence_ids=tuple(movement.evidence_ids), exchange_rates=(), tax_events=(), purpose=purpose,
                             purpose_evidence_ids=tuple(dict.fromkeys((*movement.evidence_ids, *event.purpose_evidence_ids)))
                             if purpose is not MissingValue.UNKNOWN else ()))
    return split


_PARSER_BANK_CONTEXT = {
    "baader.pdf": "Baader Bank",
    "user.ing-wertpapiere": "ING",
    "user.deka-quartalsbericht": "Deka",
    "fnz.finvesto": "FNZ",
    "renault.kontoauszug": "Renault Bank direkt",
    "chase.kontoauszug": "Chase",
    "user.bank-of-scotland-kontoauszug": "Bank of Scotland",
    "miles-and-more.kreditkarte": "Miles & More",
}


def _handler_support(plugin_id: str, handler_id: str) -> tuple[bool, str | None]:
    handler_key = plugin_id, handler_id
    if plugin_id not in V10_EXECUTABLE_COMDIRECT_PLUGINS and handler_key not in V10_ADDITIONAL_HANDLERS:
        return False, None
    registry = default_registry()
    metadata = next((item for item in registry.metadata() if item.plugin_id == plugin_id), None)
    handler = next((item for item in metadata.handlers if item.handler_id == handler_id), None) if metadata else None
    if handler is None:
        return False, None
    if not handler.implemented or handler.readiness != "IMPLEMENTED" or registry.handler_status(plugin_id, handler_id) != "IMPLEMENTED":
        return False, "Parser noch nicht ausführbar"
    return True, None


def _value(value: Any) -> Any:
    return None if isinstance(value, MissingValue) else value


def _comdirect_interest_tax_values(event, tax) -> dict[str, tuple[Decimal, tuple[str, ...]]]:
    """Ergänzt belegte Zins-Steuerwerte eines comdirect-Finanzreports, wenn der Parser sie getrennt liefert.

    Bemessungsgrundlage ist der ausgewiesene Bruttozins, sofern der Parser-Steuerbetrag damit übereinstimmt. Die
    abgeführte Steuer wird nur aus den einzeln ausgewiesenen Steuerarten übernommen, wenn deren Summe exakt der
    Differenz zwischen Bruttozins und einzelner Zinsgutschrift entspricht.
    """
    if event.kind != "CASH_BOOKING":
        return {}
    movements = tuple(event.cash_movements)
    if (len(movements) != 1 or getattr(movements[0].movement_type, "value", movements[0].movement_type) != "INTEREST_CREDIT"):
        return {}
    currency = _value(tax.currency)
    gross = _value(getattr(tax, "gross_income", None))
    taxable = _value(getattr(tax, "taxable_amount", None))
    net = _value(movements[0].amount)
    if (currency != "EUR" or not all(isinstance(value, Decimal) for value in (gross, taxable, net))
            or gross != taxable or gross < net):
        return {}

    result = {"assessment_basis": (gross, tuple(getattr(tax, "gross_income_evidence_ids", ())
                                                 or getattr(tax, "taxable_amount_evidence_ids", ())
                                                 or tax.evidence_ids))}
    tax_components = tuple(tax.components)
    if not tax_components:
        return result
    tax_amounts = []
    tax_evidence = []
    for component in tax_components:
        amount = _value(component.amount)
        if not isinstance(amount, Decimal) or component.currency != currency:
            return result
        tax_amounts.append(amount)
        tax_evidence.extend(component.evidence_ids)
    withheld = gross - net
    if withheld == sum(tax_amounts, Decimal("0")):
        evidence = tax_evidence or tuple(getattr(tax, "evidence_ids", ())) or tuple(movements[0].evidence_ids)
        result["actually_withheld_tax"] = (withheld, tuple(dict.fromkeys(evidence)))
    return result


# Parser-Kontoart → passende V10-Unterart für Kontovorschläge historischer Finanzreportabschnitte.
REPORT_SECTION_SUBTYPES = {"GIRO": "checking", "TAGESGELD": "savings", "OTHER": "settlement"}


def _account_type(account) -> str | None:
    value = _value(account.account_type.value)
    value = getattr(value, "value", value)
    return str(value).upper() if value else None


def _german_bban(iban: str | None) -> str | None:
    compact = "".join(str(iban or "").split()).upper()
    return compact[4:] if re.fullmatch(r"DE\d{20}", compact) else None


def _resolve_instrument(store: SQLiteStore, parsed_isin: str | None, parsed_wkn: str | None, movement_security_id: str | None):
    """Ordnet nur über eindeutige Parserkennungen zu, nie über den Namen."""
    instrument_id, issue, _code = _resolve_instrument_with_code(store, parsed_isin, parsed_wkn, movement_security_id)
    return instrument_id, issue


def _resolve_instrument_with_code(store: SQLiteStore, parsed_isin: str | None, parsed_wkn: str | None,
                                  movement_security_id: str | None):
    """Gibt den stabilen Grundcode unabhängig vom übersetzten Anzeigetext zurück."""
    isin = parsed_isin or (movement_security_id if movement_security_id and len(movement_security_id) == 12 else None)
    wkn = parsed_wkn
    if parsed_isin and movement_security_id and len(movement_security_id) == 12 and movement_security_id != parsed_isin:
        return None, "Widersprüchliche ISIN im Vorgang und in der Mengenbewegung", "INSTRUMENT_IDENTITY_CONFLICT"
    if isin:
        isin_matches = store.match_instrument_identifier("ISIN", "standard", isin)
        wkn_matches = store.match_instrument_identifier("WKN", "standard", wkn) if wkn else ()
        if len(isin_matches) > 1:
            return None, f"Mehrere V10-Instrumente für ISIN {isin} vorhanden", "INSTRUMENT_AMBIGUOUS"
        if len(isin_matches) == 0:
            if len(wkn_matches) == 1 and not store.get_instrument(wkn_matches[0]).isin:
                # V10-124: Instrument ist nur mit WKN gepflegt (keine ISIN) – kein Widerspruch, sondern fehlende Kennung.
                return wkn_matches[0], None, "INSTRUMENT_RESOLVED"
            if wkn_matches:
                return None, "Widersprüchliche ISIN/WKN: die Kennungen verweisen nicht auf dasselbe V10-Instrument", "INSTRUMENT_IDENTITY_CONFLICT"
            return None, f"Kein V10-Instrument für ISIN {isin} vorhanden", "INSTRUMENT_NOT_FOUND"
        instrument_id = isin_matches[0]
        if len(wkn_matches) > 1 or (wkn_matches and wkn_matches[0] != instrument_id):
            return None, "Widersprüchliche ISIN/WKN: die Kennungen verweisen nicht eindeutig auf dasselbe V10-Instrument", "INSTRUMENT_IDENTITY_CONFLICT"
        instrument = store.get_instrument(instrument_id)
        if wkn and instrument.wkn and instrument.wkn != wkn:
            return None, "Widersprüchliche ISIN/WKN: gespeicherte WKN passt nicht zur erkannten Kennung", "INSTRUMENT_IDENTITY_CONFLICT"
        return instrument_id, None, "INSTRUMENT_RESOLVED"
    if wkn:
        wkn_matches = store.match_instrument_identifier("WKN", "standard", wkn)
        if len(wkn_matches) > 1:
            return None, f"Mehrere V10-Instrumente für WKN {wkn} vorhanden", "INSTRUMENT_AMBIGUOUS"
        if len(wkn_matches) == 1:
            return wkn_matches[0], None, "INSTRUMENT_RESOLVED"
        return None, f"Kein V10-Instrument für WKN {wkn} vorhanden", "INSTRUMENT_NOT_FOUND"
    return None, "Parserergebnis enthält keine ISIN oder WKN für die Instrumentzuordnung", "INSTRUMENT_IDENTIFIER_MISSING"


def _resolve_ticker_instrument(store: SQLiteStore, ticker: str | None, movement_security_id: str | None):
    """4.70: Kryptowert ohne ISIN/WKN – Zuordnung nur über das belegte Kürzel (Kennung „ticker“), nie über den Namen.

    Eine Neuanlage gibt es auf diesem Weg nicht; das Instrument wird einmal unter Instrumente gepflegt."""
    if not ticker or (movement_security_id and movement_security_id != ticker):
        return None, "Kürzel des Kryptowerts fehlt oder widerspricht der Mengenbewegung", "INSTRUMENT_IDENTITY_CONFLICT"
    matches = store.match_instrument_identifier("ticker", "standard", ticker)
    if len(matches) > 1:
        return None, f"Mehrere V10-Instrumente für Kürzel {ticker} vorhanden", "INSTRUMENT_AMBIGUOUS"
    if not matches:
        return None, (f"Kein V10-Instrument für Kürzel {ticker} vorhanden; bitte unter Instrumente mit Kennung "
                      "„ticker“ (Kontext „standard“) anlegen"), "INSTRUMENT_NOT_FOUND"
    return matches[0], None, "INSTRUMENT_RESOLVED"


def _resolve_movement_instrument(store: SQLiteStore, parsed_isin: str | None, parsed_wkn: str | None,
                                 movement_security_id: str | None):
    """Löst die Kennung dieser Mengenbewegung auf und prüft sie gegen Vorgangskennungen."""
    instrument_id, issue, _code = _resolve_movement_instrument_with_code(
        store, parsed_isin, parsed_wkn, movement_security_id,
    )
    return instrument_id, issue


def _resolve_movement_instrument_with_code(store: SQLiteStore, parsed_isin: str | None, parsed_wkn: str | None,
                                           movement_security_id: str | None):
    """Liefert Auflösung und Grundcode für genau eine Mengenbewegung."""
    wkn = parsed_wkn
    if movement_security_id and len(movement_security_id) == 6:
        if parsed_wkn and parsed_wkn != movement_security_id:
            return None, "Widersprüchliche WKN im Vorgang und in der Mengenbewegung", "INSTRUMENT_IDENTITY_CONFLICT"
        wkn = movement_security_id
    return _resolve_instrument_with_code(store, parsed_isin, wkn, movement_security_id)


def _exact(value: Any) -> ExactValue | None:
    if value is None or isinstance(value, MissingValue):
        return None
    if not isinstance(value, Decimal):
        raise TypeError("Parserwert ist kein Decimal")
    return ExactValue(canonical_decimal(format(value, "f")))


def _valid_isin(value: str | None) -> bool:
    if not value or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    expanded = "".join(str(ord(char) - 55) if char.isalpha() else char for char in value)
    checksum = sum((digit := int(char)) * (2 if (len(expanded) - index) % 2 == 0 else 1) // 10 +
                   (digit * (2 if (len(expanded) - index) % 2 == 0 else 1)) % 10
                   for index, char in enumerate(expanded))
    return checksum % 10 == 0


def _tax_in_cents(exact: Decimal, printed: Decimal) -> bool:
    """Belegter Steuerbetrag passt zum exakten Satz-Betrag, kaufmännisch oder bankseitig gerundet.

    Fehlerbericht 19.12.2026 (BoS-Festgeldzins): Bei einem halben Cent (z. B. 25 % von 10,02 = 2,505) druckt die Bank
    aufgerundet 2,51; die frühere Prüfung rundete mit ROUND_HALF_EVEN auf 2,50 und ließ die Steuer am Zins fehlen."""
    cent = Decimal("0.01")
    return printed in {exact.quantize(cent, ROUND_HALF_UP), exact.quantize(cent, ROUND_HALF_EVEN)}


class PortmanParserAdapter:
    def __init__(self, store: SQLiteStore, ecb_rate_cache: EcbReferenceRateCache | None = None):
        self.store = store
        self.ecb_rate_cache = ecb_rate_cache or EcbReferenceRateCache()
        self.registry = default_registry()
        self.package_version = self._installed_version()
        self.api_version = API_VERSION
        self.schema_version = SCHEMA_VERSION

    @staticmethod
    def _installed_version() -> str | None:
        try:
            return version("portman-parsers")
        except PackageNotFoundError:
            return None

    def parse_path(self, document_id: str, path: str, name: str, account_hint: str | None = None,
                   password: str | None = None):
        if Path(path).suffix == '.bank':
            from .online_import import parse_dataset
            return parse_dataset(self.store,document_id,Path(path),name)
        try:
            # V10-183: CSV-Exporte liest der Parser als Textdokument; die Spaltenlogik liegt im Parserhandler.
            document = extract_csv(path) if Path(path).suffix.casefold() == ".csv" else extract_pdf(path, password=password)
        except CsvExtractionError as error:
            raise ApplicationError(ErrorCode.INVALID_DOCUMENT, "CSV ist weder als UTF-8- noch als Windows-1252-Text lesbar") from error
        except PasswordProtectedPdfError as error:
            raise ApplicationError(ErrorCode.ENCRYPTED_DOCUMENT, "PDF ist passwortgeschützt. Bitte ein gültiges Kennwort eingeben und den Import erneut starten.") from error
        except DamagedPdfError as error:
            hint = " Die optionale pypdfium2-Textextraktion ist nicht installiert; sie kann bei manchen beschädigten/textarmen PDFs helfen, ist aber keine OCR oder Reparatur." if find_spec("pypdfium2") is None else " Auch der optionale PDFium-Fallback konnte das PDF nicht lesbar aufbereiten."
            raise ApplicationError(ErrorCode.INVALID_DOCUMENT, "PDF ist ungültig, beschädigt oder nicht lesbar." + hint) from error
        except Exception as error:
            detail = " ".join(str(error).split())[:600]
            message = "PDF-Textextraktion ist fehlgeschlagen"
            if detail:
                message += f" ({type(error).__name__}: {detail})"
            raise ApplicationError(ErrorCode.PARSER_ERROR, message) from error

        document = replace(document, document_id=document_id)
        if document.metadata.get("source_format") == "csv":
            # Parserauftrag 4.65: Die Ablage speichert unter internem Namen; der zero-Export belegt seinen Stichtag nur im
            # ursprünglichen Dateinamen.
            document = replace(document, filename=name)
        preparation_version = document.metadata.get("text_preparation_version")

        if not document.pages:
            raise ApplicationError(ErrorCode.INVALID_DOCUMENT, "PDF enthält keine lesbaren Seiten")
        if all(not page.text.strip() for page in document.pages):
            hint = " Der optionale PDFium-Textfallback fehlt in dieser Umgebung." if find_spec("pypdfium2") is None else " PDFium hat keine Textebene gewonnen."
            raise ApplicationError(ErrorCode.INCOMPLETE_RESULT, "PDF enthält keine lesbare Textebene; OCR ist kein Bestandteil dieses V10-Schritts." + hint)
        try:
            detection = self.registry.select(document)
        except AmbiguousDetectionError as error:
            raise ApplicationError(ErrorCode.UNSUPPORTED_DOCUMENT, "Mehrere Parserhandler sind gleich plausibel; automatische Auswahl bleibt offen") from error
        if detection is None:
            return ImportDocumentResult(document_id, name, "unsupported", None, None, None, None, None, (), ErrorCode.UNSUPPORTED_DOCUMENT,
                                       self.package_version, self.api_version, preparation_version), (), ()
        handler_key = (detection.plugin_id, detection.handler_id)
        supported, hold_reason = _handler_support(*handler_key)
        if not supported:
            message = hold_reason or "Erkannter Handler liegt außerhalb des ausdrücklich freigegebenen V10-Umfangs."
            issue = PreviewIssue("PARSER_HANDLER_UNAVAILABLE", "WARNING", message)
            return ImportDocumentResult(document_id, name, "unsupported", detection.document_type, detection.plugin_id,
                                        detection.plugin_version, detection.handler_id, None, (message,), ErrorCode.UNSUPPORTED_DOCUMENT,
                                        self.package_version, self.api_version, preparation_version), (), (issue,)
        try:
            result = self.registry.parse(document, detection)
        except NotImplementedError:
            return ImportDocumentResult(document_id, name, "unsupported", detection.document_type, detection.plugin_id, detection.plugin_version, detection.handler_id, None, (), ErrorCode.UNSUPPORTED_DOCUMENT,
                                        self.package_version, self.api_version, preparation_version), (), ()
        except Exception as error:
            detail = " ".join(str(error).split())[:600]
            message = "Ausgewählter Parserhandler ist fehlgeschlagen"
            if detail:
                message += f" ({type(error).__name__}: {detail})"
            raise ApplicationError(ErrorCode.PARSER_ERROR, message) from error

        validation_issues = tuple(validate_parsed_document(result))
        issues = tuple(dict.fromkeys((*result.issues, *validation_issues)))
        fnz_reinvestment_trades: dict[str, tuple] = {}
        fnz_transactions = handler_key in {("fnz.finvesto", "umsatzabrechnung"), ("fnz.finvesto", "depotauszug")}
        deka_reinvestments: dict[str, Any] = {}
        deka_report = handler_key in DEKA_REINVESTMENT_HANDLERS
        if fnz_transactions:
            result, fnz_reinvestment_trades = self._fnz_v10_events(result, issues)
        elif deka_report:
            result, deka_reinvestments = self._deka_v10_events(result)
        elif handler_key == ("renault.kontoauszug", "kontoauszug"):
            result = self._renault_statement_cash_events(result)
        elif handler_key == ("user.bank-of-scotland-kontoauszug", "kontoauszug"):
            result = self._bank_of_scotland_statement_cash_events(result)
        elif handler_key == ("miles-and-more.kreditkarte", "umsatzabrechnung"):
            result = self._miles_and_more_statement_cash_events(result)
        elif handler_key in V10_STATEMENT_AS_CASH_HANDLERS:
            result = self._statement_cash_events(result, keep_tax_lines=handler_key in V10_STATEMENT_TAX_LINE_HANDLERS,
                                                 purpose_only=handler_key in V10_CARD_STATEMENT_HANDLERS)
        if handler_key == ("baader.pdf", "tageskontoauszug"):
            # Der Parser liest die Tageszeilen für den Saldoabgleich. V10 bucht aus dem Periodenauszug.
            result = replace(result, events=tuple(
                event for event in result.events if event.kind != "CASH_BOOKING" or event.security_movements
            ))
        evidence_by_id = {item.evidence_id: item for item in result.evidence}
        known_event_ids = {event.event_id for event in result.events}
        document_issues = tuple(issue for issue in issues if issue.event_id is None or issue.event_id not in known_event_ids)
        account_by_evidence: dict[str, set[str]] = {}
        for account in result.accounts:
            for field_name in ("iban", "account_number", "currency", "account_name"):
                field_value = getattr(account, field_name, None)
                for evidence_id in getattr(field_value, "evidence_ids", ()):
                    account_by_evidence.setdefault(evidence_id, set()).add(account.account_id)
        for balance in result.account_balances:
            for field_name in ("as_of", "amount", "currency"):
                for evidence_id in getattr(getattr(balance, field_name, None), "evidence_ids", ()):
                    account_by_evidence.setdefault(evidence_id, set()).add(balance.account_id)
        scoped_document_issues: dict[str, list] = {}
        unscoped_balance_errors = []
        for issue in document_issues:
            if issue.severity.value != "ERROR" or issue.code not in ACCOUNT_BALANCE_ISSUES:
                continue
            affected_accounts = account_by_evidence.get(issue.evidence_id, set()) if issue.evidence_id else set()
            if len(affected_accounts) == 1:
                account_id = next(iter(affected_accounts))
                scoped_document_issues.setdefault(account_id, []).append(issue)
            else:
                unscoped_balance_errors.append(issue)
        warnings = tuple(PreviewIssue(item.code, item.severity.value, item.message, item.evidence_id) for item in document_issues)
        information_handler = handler_key in V10_INFORMATION_HANDLERS or bool(result.events) and all(
            (event.kind in V10_INFORMATION_TYPES and not event.cash_movements and not (event.tax_events and event.security_movements))
            or _expected_cash_advance_tax(handler_key, event)
            for event in result.events
        )
        if handler_key in V10_INFORMATION_HANDLERS and any(event.cash_movements or event.security_movements for event in result.events):
            warning = PreviewIssue("INFORMATION_HANDLER_MOVEMENT", "ERROR", "Informationshandler lieferte unerwartet eine Geld-/Mengenbewegung; Ergebnis zurückgehalten")
            return ImportDocumentResult(document_id, name, "needs_review", detection.document_type, result.plugin_id,
                                        result.plugin_version, result.handler_id, result.schema_version,
                                        tuple(issue.message for issue in (*warnings, warning)), ErrorCode.INCOMPLETE_RESULT,
                                        self.package_version, self.api_version, preparation_version, warnings), (), (*warnings, warning)
        candidate_items = []
        candidate_parser_accounts = []
        self._report_section_memo = {}
        self._depot_suggestion_memo = {}
        for event in result.events:
            event_issues = tuple(issue for issue in issues if issue.event_id == event.event_id)
            parser_account_ids = {movement.account_id for movement in event.cash_movements if movement.account_id}
            account_issues = tuple(issue for account_id in parser_account_ids for issue in scoped_document_issues.get(account_id, ()))
            blocking_issues = tuple((*account_issues, *unscoped_balance_errors))
            scoped_issues = tuple(dict.fromkeys((*event_issues, *blocking_issues)))
            saldo_neutral_tax = handler_key in V10_SALDO_NEUTRAL_TAX_HANDLERS and not event.cash_movements
            relevant_issues = self._relevant_issues(event, scoped_issues)
            if saldo_neutral_tax:
                transaction_requirements = {"COMDIRECT_SECURITY_MISSING", "COMDIRECT_QUANTITY_MISSING", "COMDIRECT_SETTLEMENT_MISSING",
                                            "COMDIRECT_TRADE_VALUES_UNRESOLVED", "PP_SECURITY_MISSING", "PP_QUANTITY_MISSING", "PP_SETTLEMENT_MISSING"}
                relevant_issues = tuple(issue for issue in relevant_issues if issue.code not in transaction_requirements)
            event_warnings = tuple(PreviewIssue(value.code, value.severity.value, value.message, value.evidence_id) for value in relevant_issues)
            item = self._event_preview(document_id, name, detection, result, event, evidence_by_id, event_warnings, account_hint,
                                       preparation_version, check_exchange_rates=handler_key in V10_BOOKING_HANDLER_KINDS and bool(event.trades))
            # V10-170: FNZ-Ausschüttung mit Wiederanlage ist ein belegter Ertrag mit Stückzugang ohne Geldposition.
            fnz_reinvested_income = fnz_transactions and event.kind == "DIVIDEND"
            if fnz_reinvested_income and event.event_id in fnz_reinvestment_trades:
                # Wiederanlagebetrag laut Abrechnung (Kurswert und Zahlungsbetrag) als reines Belegdetail: Grundlage der
                # Anschaffungstranche der wiederangelegten Stücke, kein Buchungsbestandteil des Ertrags.
                item = replace(item, components=(*item.components, *(
                    PreviewComponent("trade_detail", field_name, _exact(_value(getattr(trade, field_name))),
                                     _value(getattr(trade, "price_currency" if field_name == "market_value" else "settlement_currency")),
                                     "printed_detail", False, source_evidence_ids=tuple(trade.evidence_ids))
                    for trade in fnz_reinvestment_trades[event.event_id] for field_name in ("market_value", "settlement_amount"))))
                item = self._fnz_reinvestment_ecb_rate(item, event, fnz_reinvestment_trades[event.event_id])
            if deka_report and event.kind == "BUY" and event.event_id in deka_reinvestments:
                # Deka D6: gedruckter Sparplanbetrag als Betrag „laut Beleg“ und Einstand der gekauften Anteile.
                amount, currency, evidence_ids = deka_reinvestments[event.event_id]
                item = replace(item, components=(*item.components, PreviewComponent(
                    "trade_detail", "settlement_amount", _exact(amount), currency, "printed_detail", False,
                    source_evidence_ids=evidence_ids)))
            if deka_report and event.kind == "DIVIDEND":
                reinvested = deka_reinvestments.get(event.event_id)
                if reinvested is None:
                    # Ausschüttung ohne belegte Wiederanlage: kein Geldkonto bekannt, keine Buchung.
                    reason = "Deka-Ausschüttung ohne passende Wiederanlage im Bericht; keine Buchung ohne Geldkonto."
                    missing_fields = tuple(dict.fromkeys((*item.missing_fields, reason)))
                    item = replace(item, review_status="needs_review", missing_fields=missing_fields,
                                   missing_codes=_missing_codes(missing_fields))
                else:
                    # Wiederangelegter Betrag laut Bericht: Einstand der neuen Stücke (Nutzerentscheidung 12.12.2026),
                    # gespeichert als Betrag „laut Beleg“, kein Kontobestand.
                    amount, currency, evidence_ids = reinvested
                    item = replace(item, components=(*item.components, PreviewComponent(
                        "trade_detail", "settlement_amount", _exact(amount), currency, "printed_detail", False,
                        source_evidence_ids=evidence_ids)))
            tax_quantity_gap = bool(event.tax_events and event.security_movements and not event.cash_movements
                                    and not saldo_neutral_tax and not fnz_reinvested_income
                                    # Deka D5: Ertrag mit Wiederanlage trägt die verrechneten Steuern (keine Geldposition).
                                    and not (deka_report and event.kind == "DIVIDEND")
                                    # 4.80: FNZ-Verkauf ohne Geldposition – Gutschrift bucht der Konto-flex-Auszug.
                                    and not (fnz_transactions and event.kind == "SELL"))
            if tax_quantity_gap:
                parser_gap = "Parserlücke: Steuerereignis enthält nur eine Parser-Mengenbewegung, aber keine tatsächliche Geldbewegung; kein Bestandszugang oder -abgang wird erzeugt."
                quantity_facts = "; ".join(f"{movement.quantity} {movement.security_id}" for movement in event.security_movements)
                references = (*item.references, ("unbooked_security_movements", quantity_facts))
                item = replace(item, kind="parserluecke_steuerereignis", suggested_kind="parserluecke_steuerereignis",
                               movements=(), account_ids=(), instrument_ids=(), missing_fields=(parser_gap,), missing_codes=("PARSER_GAP",),
                               review_status="needs_review", references=references, disposition="unclassified")
            if handler_key in V10_TRANSFER_LEG_HANDLERS and event.kind in {"TRANSFER_IN", "TRANSFER_OUT"}:
                item = self._transfer_leg_item(item, event, result, V10_TRANSFER_LEG_HANDLERS[handler_key])
                candidate_items.append(item)
                candidate_parser_accounts.append(())
                continue
            if handler_key == ("user.ing-wertpapiere", "bestandsveraenderung") and event.kind in {
                    "STOCK_SPLIT", "SPIN_OFF", "EXCHANGE_IN", "EXCHANGE_OUT"}:
                item = self._corporate_action_item(item, event, result, "ing")
                candidate_items.append(item)
                candidate_parser_accounts.append(())
                continue
            # Parserauftrag 4.61: Baader-Split bzw. Bonusaktien – gebucht nach der Übernahme wie bei ING (document_actions).
            if handler_key == ("baader.pdf", "kapitalmassnahme") and event.kind == "STOCK_SPLIT":
                item = self._corporate_action_item(item, event, result, "baader bank")
                candidate_items.append(item)
                candidate_parser_accounts.append(())
                continue
            information_event = ((event.kind in V10_INFORMATION_TYPES or saldo_neutral_tax) and not event.cash_movements
                                 or _expected_cash_advance_tax(handler_key, event))
            if not tax_quantity_gap and (information_event or handler_key in V10_INFORMATION_HANDLERS):
                # Steuerdetails behalten ihr aufgelöstes Instrument: die Zielsuche (tax_information_targets)
                # verlangt genau eine Instrumentkennung neben Steuerkonto und Stichtag.
                keeps_instrument = any(component.category == "tax_detail" for component in item.components)
                item = replace(item, kind="information", suggested_kind="information", review_status="information",
                               movements=(), account_ids=(),
                               instrument_ids=item.instrument_ids if keeps_instrument else self._information_instrument(item),
                               missing_fields=(), missing_codes=(), conflicts=(), disposition="unclassified")
            if not tax_quantity_gap and event.kind not in V10_BOOKING_HANDLER_KINDS.get(handler_key, ()) and item.review_status != "information":
                reason = "V10-Übernahme für diesen Handler/Vorgangstyp noch nicht implementiert."
                missing_fields = tuple(dict.fromkeys((*item.missing_fields, reason)))
                item = replace(item, review_status="needs_review", missing_fields=missing_fields,
                               missing_codes=_missing_codes(missing_fields))
            candidate_items.append(item)
            candidate_parser_accounts.append(tuple(dict.fromkeys(
                movement.account_id for movement in event.cash_movements if movement.account_id
            )))

        for snapshot in result.depot_snapshots:
            depot = next((value for value in result.depots if value.depot_id == snapshot.depot_id), None)
            depot_number = _value(depot.depot_number.value) if depot else None
            bank_name = _value(depot.bank_name.value) if depot else None
            matched_depot = None
            if depot_number:
                matches = self.store.match_account_identifier("depot_number", str(bank_name).casefold() if bank_name else None, str(depot_number))
                if len(matches) == 1:
                    matched_depot = matches[0]
            elif bank_name:
                # Parserauftrag 4.65: Export ohne Depotnummer (finanzen.net zero) – nur bei genau einem aktiven Depot mit
                # Depotnummer dieser Bank automatisch, sonst Auswahl über das Depot beim Import.
                matched_depot = self._single_bank_depot(str(bank_name))
            if not matched_depot and account_hint and self.store.account_kind(account_hint) == "position":
                matched_depot = account_hint
            snapshot_as_of = _value(snapshot.as_of.value)
            report_positions, identity_conflicts = [], []
            for position in snapshot.positions:
                security_id = _value(position.security_id.value)
                security_name = _value(position.security_name.value)
                identifier = str(security_id) if security_id else None
                wkn_field = getattr(position, "security_wkn", None)
                security_wkn = _value(wkn_field.value) if wkn_field is not None else None
                security_wkn = str(security_wkn) if security_wkn and identifier and len(identifier) == 12 else None
                instrument_id, instrument_issue, instrument_code = _resolve_instrument_with_code(
                    self.store, identifier if identifier and len(identifier) == 12 else None,
                    security_wkn or (identifier if identifier and len(identifier) != 12 else None), None,
                )
                if instrument_code == "INSTRUMENT_IDENTITY_CONFLICT":
                    identity_conflicts.append(f"Instrument nicht eindeutig zugeordnet: {identifier} – {instrument_issue}")
                identifier_type = "ISIN" if identifier and len(identifier) == 12 else "WKN" if identifier else None
                if instrument_id is None and identifier_type == "ISIN" and not _valid_isin(identifier):
                    identifier_type = None
                if instrument_id is None and identifier_type == "WKN" and not re.fullmatch(r"[A-Z0-9]{6}", identifier or ""):
                    identifier_type = None
                quantity = _exact(_value(position.quantity.value))
                # Letzter Kurs und Kursdatum wie belegt; der Parser gibt den Kurs nur mit eindeutiger Kurswährung aus.
                price_field = getattr(position, "price", None)
                price = _exact(_value(price_field.value)) if price_field is not None else None
                price_date_field = getattr(position, "price_date", None)
                price_date = _value(price_date_field.value) if price_date_field is not None else None
                price_currency_field = getattr(position, "price_currency", None)
                price_currency = _value(price_currency_field.value) if price_currency_field is not None else None
                entry_price_field = getattr(position, "entry_price", None)
                entry_price = _exact(_value(entry_price_field.value)) if entry_price_field is not None else None
                entry_price_currency_field = getattr(position, "entry_price_currency", None)
                entry_price_currency = (_value(entry_price_currency_field.value)
                                        if entry_price_currency_field is not None else None)
                custody_type_field = getattr(position, "custody_type", None)
                custody_type = _value(custody_type_field.value) if custody_type_field is not None else None
                market_value = _exact(_value(position.market_value.value))
                market_value_currency_field = getattr(position, "market_value_currency", None)
                market_value_currency = (_value(market_value_currency_field.value)
                                         if market_value_currency_field else None) or _value(position.currency.value)
                purchase_value = _exact(_value(position.purchase_value.value))
                purchase_value_currency = _value(position.purchase_value_currency.value)
                gain_loss = _exact(_value(position.gain_loss.value))
                accrued_interest = _exact(_value(position.accrued_interest.value))
                gain_loss_currency_field = getattr(position, "gain_loss_currency", None)
                accrued_interest_currency_field = getattr(position, "accrued_interest_currency", None)
                gain_loss_currency = _value(gain_loss_currency_field.value) if gain_loss_currency_field else None
                accrued_interest_currency = _value(accrued_interest_currency_field.value) if accrued_interest_currency_field else None
                market_currency_evidence = market_value_currency_field or position.currency
                evidence_fields = (
                    ("market_value", (position.market_value, market_currency_evidence)),
                    ("purchase_value", (position.purchase_value, position.purchase_value_currency)),
                    ("gain_loss", (position.gain_loss, gain_loss_currency_field)),
                    ("accrued_interest", (position.accrued_interest, accrued_interest_currency_field)),
                    ("price", (price_field, price_currency_field)),
                    ("price_date", (price_date_field,)),
                    ("entry_price", (entry_price_field, entry_price_currency_field)),
                    ("security_wkn", (getattr(position, "security_wkn", None),)),
                    ("custody_type", (custody_type_field,)),
                )
                financial_evidence_ids = tuple(dict.fromkeys(
                    evidence_id for _field_name, field_values in evidence_fields
                    for field_value in field_values if field_value is not None
                    for evidence_id in field_value.evidence_ids
                ))
                financial_evidence_by_field = tuple(
                    FieldEvidence(field_name, tuple(
                        PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                        for evidence_id in field_evidence_ids
                        if (item := evidence_by_id.get(evidence_id)) is not None
                    ))
                    for field_name, field_values in evidence_fields
                    if (field_evidence_ids := tuple(dict.fromkeys(
                        evidence_id for field_value in field_values if field_value is not None
                        for evidence_id in field_value.evidence_ids
                    )))
                )
                report_positions.append(PreviewReportPosition(
                    instrument_id, identifier, str(security_name) if security_name else None, quantity,
                    tuple(dict.fromkeys(tuple(position.quantity.evidence_ids) + tuple(position.security_id.evidence_ids)
                                        + tuple(price_field.evidence_ids if price_field is not None and price is not None else ())
                                        + tuple(price_date_field.evidence_ids if price_date_field is not None and price_date else ()))),
                    price=price, price_currency=str(price_currency) if price_currency else None,
                    price_date=price_date if isinstance(price_date, date) else None,
                    custody_type=str(custody_type) if custody_type else None,
                    market_value=market_value,
                    market_value_currency=str(market_value_currency) if market_value_currency else None,
                    purchase_value=purchase_value,
                    purchase_value_currency=str(purchase_value_currency) if purchase_value_currency else None,
                    gain_loss=gain_loss,
                    gain_loss_currency=str(gain_loss_currency) if gain_loss_currency else None,
                    accrued_interest=accrued_interest,
                    accrued_interest_currency=str(accrued_interest_currency) if accrued_interest_currency else None,
                    financial_evidence_ids=financial_evidence_ids,
                    financial_evidence=financial_evidence_by_field,
                    security_identifier_type=identifier_type,
                    security_wkn=security_wkn,
                    entry_price=entry_price,
                    entry_price_currency=str(entry_price_currency) if entry_price_currency else None,
                    parser_position_id=str(position.position_id),
                ))
            snapshot_evidence_ids = tuple(dict.fromkeys((
                *snapshot.total_value.evidence_ids,
                *(evidence_id for position in snapshot.positions
                for field_value in (position.security_id, position.security_name, position.quantity, position.market_value,
                                      position.currency, position.price, position.price_date, position.custody_type,
                                      position.purchase_value, position.purchase_value_currency, position.gain_loss,
                                      position.accrued_interest, getattr(position, "market_value_currency", None),
                                      getattr(position, "gain_loss_currency", None),
                                      getattr(position, "accrued_interest_currency", None),
                                      getattr(position, "security_wkn", None))
                  if field_value is not None
                  for evidence_id in field_value.evidence_ids),
            )))
            snapshot_warnings = tuple(PreviewIssue(issue.code, issue.severity.value, issue.message, issue.evidence_id)
                                      for issue in document_issues if issue.evidence_id in set(snapshot_evidence_ids))
            missing = []
            if not snapshot_as_of:
                missing.append("belegter Reportstichtag fehlt")
            if handler_key not in REPORT_SNAPSHOT_HANDLERS:
                missing.append("Stichtagsübernahme ist für diesen Belegtyp nicht freigegeben")
            if not matched_depot:
                missing.append("eindeutige Depotzuordnung fehlt")
            if not report_positions:
                missing.append("Der Parser lieferte keine Depotpositionen")
            # Parser 0.11.1 (Auftrag 4.25): Nur eine belegt vollständige Depotliste ist der belegte Bestand am Stichtag;
            # sonst wäre eine fehlende Position als Abgang fehlinterpretierbar.
            completeness = getattr(snapshot, "completeness", None)
            if completeness is None or _value(completeness.value) != "COMPLETE":
                missing.append("Vollständigkeit der Depotliste ist nicht belegt (Gesamtwert und Positionssumme)")
            missing.extend(identity_conflicts)
            for position in report_positions:
                if position.instrument_id is None and not (position.security_id and position.security_identifier_type):
                    missing.append(f"Instrument nicht eindeutig zugeordnet: {position.security_id or 'Kennung fehlt'}")
                if position.quantity is None or Decimal(position.quantity.text) < 0:
                    missing.append(f"belegte positive Stückzahl fehlt: {position.security_id or 'Position'}")
            preview_snapshot = PreviewReportSnapshot(snapshot.snapshot_id, matched_depot, str(depot_number) if depot_number else None,
                                                    snapshot_as_of if isinstance(snapshot_as_of, date) else None,
                                                    tuple(report_positions), not missing, snapshot_evidence_ids,
                                                    () if matched_depot else self._depot_suggestions(bank_name, depot_number))
            candidate_items.append(PreviewItem(
                candidate_id=f"{document_id}:depot-report:{snapshot.snapshot_id}", kind="DEPOT_REPORT_SNAPSHOT",
                disposition="unclassified", account_ids=(matched_depot,) if matched_depot else (),
                instrument_ids=tuple(dict.fromkeys(p.instrument_id for p in report_positions if p.instrument_id)),
                amounts=(), effective_dates=(preview_snapshot.as_of,), description="Depotbestand laut Finanzreport",
                document_id=document_id, document_name=name, document_type=detection.document_type,
                plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
                parser_schema_version=result.schema_version, suggested_kind="depot_report_snapshot",
                warnings=snapshot_warnings, missing_fields=tuple(missing), missing_codes=_missing_codes(tuple(missing)),
                source_evidence=tuple(PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                                      for evidence_id in snapshot_evidence_ids if (item := evidence_by_id.get(evidence_id)) is not None),
                # Parserauftrag 4.63: reine INFO-Hinweise (z. B. bereinigter Gleitkommarest im CSV-Export) bleiben in der
                # Vorschau sichtbar, machen einen belegt vollständigen Depotbestand aber nicht zum Prüffall.
                review_status=("needs_review" if missing or any(value.severity != "INFO" for value in warnings)
                               else "complete_candidate"),
                parser_package_version=self.package_version, parser_api_version=self.api_version,
                extraction_preparation_version=preparation_version, report_snapshot=preview_snapshot,
            ))

        # Parserauftrag 4.55: Verlustverrechnung bzw. Jahresstand laut Bank als Informationskandidat (Übernahme speichert ihn).
        for statement in getattr(result, "loss_offsets", ()):
            candidate_items.append(self._loss_offset_item(statement, result, detection, document_id, name, preparation_version,
                                                          evidence_by_id))
        if handler_key == ("user.ing-wertpapiere", "verlustverrechnung_zusatzbeleg"):
            from portman_v10.infrastructure.ing_loss_offset_addendum import ADDENDUM

            rows = result.attributes[ADDENDUM]
            candidate_items.append(PreviewItem(
                candidate_id=f"{document_id}:ing-loss-offset-addendum", kind="information", disposition="unclassified",
                account_ids=(), instrument_ids=(), amounts=(), effective_dates=(),
                description=f"Verlustverrechnung Zusatzbeleg · {len(json.loads(rows))} Einzelvorgänge",
                document_id=document_id, document_name=name, document_type=detection.document_type,
                plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
                parser_schema_version=result.schema_version, suggested_kind="information", references=((ADDENDUM, rows),),
                source_evidence=tuple(PreviewEvidence(ev.evidence_id, ev.page_number, ev.field, ev.excerpt, ev.source_ref)
                                      for ev in result.evidence),
                review_status="information", parser_package_version=self.package_version, parser_api_version=self.api_version,
                extraction_preparation_version=preparation_version))

        # Baader B6: Jahressummen laut Bank als Informationskandidat (Übernahme speichert sie, keine Buchung).
        for statement in getattr(result, "annual_tax_statements", ()):
            candidate_items.append(self._annual_tax_item(statement, result, detection, document_id, name, preparation_version,
                                                         evidence_by_id))

        # Parserauftrag 4.68: Ex-post-Kostenausweis als Informationskandidat (Übernahme speichert ihn, keine Buchung).
        for report in getattr(result, "cost_reports", ()):
            candidate_items.append(self._cost_report_item(report, result, detection, document_id, name, preparation_version,
                                                          evidence_by_id))

        balance_checks = ()
        if handler_key in STATEMENT_CASH_HANDLERS:
            balance_checks = self._finanzreport_balance_checks(result, evidence_by_id, account_hint)

        information = information_handler or (
            handler_key in {("user.pbb-direkt", "kontoauszug"), ("fnz.finvesto", "kontoauszug"),
                            ("renault.kontoauszug", "kontoauszug"), ("chase.kontoauszug", "kontoauszug"),
                            ("user.bank-of-scotland-kontoauszug", "kontoauszug"),
                            ("miles-and-more.kreditkarte", "umsatzabrechnung")} and not result.events
        )
        status = "information" if information else "needs_review" if document_issues or not result.events or any(item.review_status == "needs_review" for item in candidate_items) else "parsed"
        document_result = ImportDocumentResult(document_id, name, status, detection.document_type, result.plugin_id,
                                               result.plugin_version, result.handler_id, result.schema_version,
                                               tuple(dict.fromkeys(issue.message for issue in document_issues)), None, self.package_version,
                                               self.api_version, preparation_version, warnings,
                                               account_sections=self._preview_account_sections(result, result.plugin_id))
        if information and not candidate_items:
            # Snapshots and account/depot reports describe a state, never a purchase or cash booking.
            information_evidence = tuple(
                PreviewEvidence(ev.evidence_id, ev.page_number, ev.field, ev.excerpt, ev.source_ref) for ev in result.evidence
            ) if handler_key in {("baader.pdf", "tageskontoauszug"), ("baader.pdf", "ex_ante_kosteninformation")} else ()
            candidate_items.append(PreviewItem(
                candidate_id=f"{document_id}:information", kind="information_document", disposition="unclassified",
                account_ids=(), instrument_ids=(), amounts=(), effective_dates=(), description=None,
                document_id=document_id, document_name=name, document_type=detection.document_type,
                plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
                parser_schema_version=result.schema_version, suggested_kind="information",
                review_status="information", warnings=(),
                original_text="\n".join(page.text for page in document.pages)[:12000],
                source_evidence=information_evidence,
                parser_package_version=self.package_version, parser_api_version=self.api_version,
                extraction_preparation_version=preparation_version,
            ))
        elif handler_key == ("comdirect.finanzreport", "finanzreport") and not result.events and (result.accounts or result.depots):
            candidate_items.append(PreviewItem(
                candidate_id=f"{document_id}:snapshot-information", kind="information_document", disposition="unclassified",
                account_ids=(), instrument_ids=(), amounts=(), effective_dates=(), description="Finanzreport: Saldo-/Bestandsnachweis",
                document_id=document_id, document_name=name, document_type=detection.document_type,
                plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
                parser_schema_version=result.schema_version, suggested_kind="information", review_status="information",
                warnings=(), original_text="\n".join(page.text for page in document.pages)[:12000],
                parser_package_version=self.package_version, parser_api_version=self.api_version,
                extraction_preparation_version=preparation_version,
            ))
        if balance_checks and candidate_items:
            candidate_items = list(self._attach_finanzreport_balance_checks(
                tuple(candidate_items), tuple(candidate_parser_accounts), balance_checks, document_id, len(result.accounts) == 1,
            ))
        return document_result, tuple(candidate_items), tuple(warnings)

    @staticmethod
    def _attach_finanzreport_balance_checks(candidate_items, candidate_parser_accounts, checks_by_account,
                                            document_id, single_account):
        assigned: dict[int, list[PreviewBalanceCheck]] = {}
        unassigned: list[tuple[str, tuple[PreviewBalanceCheck, ...]]] = []
        for parser_account_id, checks in checks_by_account.items():
            target_index = next((index for index, account_ids in enumerate(candidate_parser_accounts)
                                 if parser_account_id in account_ids), None)
            if target_index is None and single_account:
                # Konto-Snapshot ohne Buchungszeile: der einzelne Informationskandidat
                # gehört eindeutig zu diesem Parserkonto.
                target_index = 0
            if target_index is None:
                unassigned.append((parser_account_id, checks))
            else:
                assigned.setdefault(target_index, []).extend(checks)
        result = list(candidate_items)
        for index, checks in assigned.items():
            result[index] = replace(result[index], balance_checks=tuple(checks))
        for parser_account_id, checks in unassigned:
            template = result[0]
            result.append(replace(
                template, candidate_id=f"{document_id}:balance:{len(result)}",
                kind="information", suggested_kind="information", disposition="unclassified",
                account_ids=tuple(sorted({check.account_id for check in checks if check.account_id})),
                instrument_ids=(), amounts=(), effective_dates=(), movements=(), components=(), dates=(),
                description=f"Finanzreport-Saldenprüfung ({parser_account_id})", conflicts=(), warnings=(),
                missing_fields=(), missing_codes=(), review_status="information", balance_checks=checks,
                source_evidence=tuple(dict.fromkeys(evidence for check in checks for evidence in check.source_evidence)),
                original_text=None, references=(), counterparty=None, counterparty_evidence_ids=(),
                purpose=None, purpose_evidence_ids=(),
            ))
        return tuple(result)

    def _finanzreport_balance_checks(self, result, evidence_by_id, account_hint):
        """Stellt belegte Report-Salden dem unveränderten Bestandsindex gegenüber."""
        balances = {}
        for value in result.account_balances:
            key = (value.account_id, str(_value(value.balance_type.value) or "unknown").casefold())
            balances.setdefault(key, []).append(value)
        checks = {}
        connection = self.store.connect()
        try:
            connection.execute("BEGIN")
            data_revision = int(connection.execute("SELECT data_revision FROM app_state WHERE singleton=1").fetchone()[0])
            stale_index = connection.execute(
                "SELECT 1 FROM balance_index WHERE data_revision<>? LIMIT 1", (data_revision,)
            ).fetchone() is not None
            for account in result.accounts:
                iban = _value(account.iban.value)
                number = _value(account.account_number.value)
                bank = _value(account.bank_name.value) or "comdirect"
                matched_ids = set()
                for identifier_type, identifier in (("iban", iban), ("account_number", number)):
                    if identifier:
                        matched_ids.update(row[0] for row in connection.execute(
                            "SELECT DISTINCT ai.account_id FROM account_identifiers ai "
                            "JOIN accounts a ON a.account_id=ai.account_id "
                            "WHERE lower(ai.identifier_type)=lower(?) AND lower(ai.context)=lower(?) "
                            "AND ai.value=? AND a.kind='cash'",
                            (identifier_type, str(bank).casefold(), str(identifier).strip()),
                        ))
                matched_account_id = next(iter(matched_ids)) if len(matched_ids) == 1 else None
                account_checks = []
                for balance_type in ("opening", "closing"):
                    records = balances.get((account.account_id, balance_type), ())
                    record = records[0] if len(records) == 1 else None
                    as_of = _value(record.as_of.value) if record else None
                    amount = _exact(_value(record.amount.value)) if record else None
                    currency = _value(record.currency.value) if record else _value(account.currency.value)
                    evidence_ids = set()
                    if record:
                        evidence_ids.update(record.as_of.evidence_ids)
                        evidence_ids.update(record.amount.evidence_ids)
                        evidence_ids.update(record.currency.evidence_ids)
                    source_evidence = tuple(
                        PreviewEvidence(value.evidence_id, value.page_number, value.field, value.excerpt, value.source_ref)
                        for evidence_id in sorted(evidence_ids)
                        if (value := evidence_by_id.get(evidence_id)) is not None
                    )
                    indexed_amount = None
                    status = "unknown"
                    if (not stale_index and len(records) == 1 and matched_account_id
                            and isinstance(as_of, date) and amount and currency):
                        row = connection.execute(
                            "SELECT b.value_decimal,b.completeness FROM balance_index_series s "
                            "JOIN balance_index b ON b.account_id=s.account_id AND b.asset_key=s.asset_key "
                            "WHERE s.account_id=? AND s.currency=? AND s.instrument_id IS NULL "
                            "AND b.as_of=(SELECT MAX(p.as_of) FROM balance_index p WHERE p.account_id=s.account_id "
                            "AND p.asset_key=s.asset_key AND p.as_of<=?)",
                            (matched_account_id, currency, as_of.isoformat()),
                        ).fetchone()
                        if row and row["value_decimal"] is not None and row["completeness"] == "complete":
                            indexed_amount = ExactValue(row["value_decimal"])
                            status = "matched" if amount == indexed_amount else "mismatch"

                    if status == "matched":
                        message = "Finanzreport-Saldo stimmt mit dem Bestandsindex überein."
                    elif status == "mismatch":
                        message = (f"Finanzreport-Saldo {amount.text} {currency} weicht am {as_of.isoformat()} "
                                   f"vom Bestandsindex ({indexed_amount.text} {currency}) ab.")
                    else:
                        reason = "Saldo, Stichtag, eindeutige Kontokennung oder vollständiger Indexstand fehlt"
                        message = f"Saldenprüfung entfällt: {reason}; Ergebnis bleibt unbekannt."

                    account_checks.append(PreviewBalanceCheck(balance_type, status, matched_account_id, as_of, amount,
                                                              indexed_amount, currency, message, source_evidence,
                                                              data_revision))
                checks[account.account_id] = tuple(account_checks)
            return checks
        finally:
            connection.close()

    def _report_section(self, result, source_account, bank_context):
        """Kontoabschnitt eines historischen Finanzreports ohne Konto-IBAN: gemerkte Zuordnung oder Vorschläge.

        Kennung ist „<Stammnummer>/<Abschnittsname>“ laut Beleg. Vorschläge sind V10-Geldkonten derselben Bank, deren
        IBAN dieselbe Stammnummer (und, sofern im Beleg über eine andere IBAN belegt, dieselbe BLZ) enthält und deren
        Unterart zur Kontoart des Abschnitts passt. Es wird nichts automatisch zugeordnet, nur vorgeschlagen.
        """
        memo = getattr(self, "_report_section_memo", None)
        if memo is None:
            memo = self._report_section_memo = {}
        key = (id(result), source_account.account_id)
        if key in memo:
            return memo[key]
        context = str(bank_context or "").casefold()
        if _account_type(source_account) == "CREDIT_CARD":
            section_data = next((value for value in getattr(result, "account_sections", ())
                                 if value.account_id == source_account.account_id), None)
            raw_last_four = _value(section_data.card_last_four.value) if section_data else None
            card_last_four = str(raw_last_four) if raw_last_four is not None else None
            if not context or not card_last_four or not re.fullmatch(r"\d{4}", card_last_four):
                memo[key] = (None, None, ())
                return memo[key]
            card_section = f"card/{card_last_four}"
            owners = self.store.match_account_identifier("report_section", context, card_section)
            if len(owners) == 1:
                memo[key] = (card_section, owners[0], ())
                return memo[key]
            matches = self.store.match_credit_card_accounts_by_last_four(context, card_last_four)
            memo[key] = (card_section, matches[0] if len(matches) == 1 else None,
                         matches if len(matches) > 1 else ())
            return memo[key]
        number = "".join(str(_value(source_account.account_number.value) or "").split())
        name = " ".join(str(_value(source_account.account_name.value) or "").split())
        if not re.fullmatch(r"\d{1,8}", number) or not name or not context:
            memo[key] = (None, None, ())
            return memo[key]
        section = f"{number}/{name}"
        owners = self.store.match_account_identifier("report_section", context, section)
        if len(owners) == 1:
            memo[key] = (section, owners[0], ())
            return memo[key]
        wanted_subtype = REPORT_SECTION_SUBTYPES.get(_account_type(source_account) or "")
        if wanted_subtype is None:
            # z. B. Kreditkartenabschnitt: keine IBAN-Stammnummer, kein belastbarer Vorschlag.
            memo[key] = (section, None, ())
            return memo[key]
        stem = number.zfill(8)
        report_bbans = {bban for account in result.accounts if (bban := _german_bban(_value(account.iban.value)))}
        bank_codes = {bban[:8] for bban in report_bbans if bban[8:16] == stem}
        suggestions = set()
        connection = self.store.connect()
        try:
            rows = connection.execute(
                "SELECT a.account_id,a.subtype,ai.identifier_type,ai.context,ai.value FROM accounts a "
                "JOIN account_identifiers ai ON ai.account_id=a.account_id WHERE a.kind='cash'").fetchall()
        finally:
            connection.close()
        taken = {row[0] for row in rows if str(row[2]).casefold() == "report_section"
                 and str(row[3]).casefold() == context and str(row[4]).partition("/")[0] == number}
        for account_id, subtype, identifier_type, identifier_context, value in rows:
            if str(identifier_type).casefold() != "iban" or str(identifier_context).casefold() != context:
                continue
            bban = _german_bban(value)
            if (not bban or bban[8:16] != stem or bban in report_bbans or account_id in taken
                    or (bank_codes and bban[:8] not in bank_codes) or subtype != wanted_subtype):
                continue
            suggestions.add(account_id)
        memo[key] = (section, None, tuple(sorted(suggestions)))
        return memo[key]

    def _preview_account_sections(self, result, plugin_id):
        accounts = {account.account_id: account for account in result.accounts}
        previews = []
        for section in getattr(result, "account_sections", ()):
            account = accounts.get(section.account_id or "")
            bank_context = (_value(account.bank_name.value) if account else None) or _PARSER_BANK_CONTEXT.get(plugin_id)
            if any(plugin_id == key[0] for key in V10_CARD_STATEMENT_HANDLERS):
                bank_context = _PARSER_BANK_CONTEXT[plugin_id]
            bank_context = str(bank_context).casefold() if bank_context else None
            iban = _value(section.iban.value) or (_value(account.iban.value) if account else None)
            account_id = None
            if iban and bank_context:
                matches = self.store.match_account_identifier("iban", bank_context, iban)
                if len(matches) == 1:
                    account_id = matches[0]
            report_section, section_match, suggestions = (None, None, ())
            card_last_four = None
            if account and bank_context:
                report_section, section_match, suggestions = self._report_section(result, account, bank_context)
                account_id = account_id or section_match
                if _account_type(account) == "CREDIT_CARD":
                    section_data = next((value for value in getattr(result, "account_sections", ())
                                         if value.account_id == account.account_id), None)
                    raw_last_four = _value(section_data.card_last_four.value) if section_data else None
                    card_last_four = str(raw_last_four) if raw_last_four is not None else None
            currency = (_value(account.currency.value) if account else None)
            if not currency:
                currencies = {_value(movement.currency) for event in result.events for movement in event.cash_movements
                              if movement.account_section_id == section.section_id}
                currencies.discard(None)
                currency = next(iter(currencies)) if len(currencies) == 1 else None
            connected = self._section_balance_suggestions(_value(section.opening_date.value),
                                                          _value(section.opening_balance.value), currency)
            previews.append(PreviewAccountSection(
                section.section_id, account_id, bank_context, report_section,
                tuple(sorted(set(suggestions) | set(connected))),
                _value(section.opening_date.value), _exact(_value(section.opening_balance.value)),
                _value(section.closing_date.value), _exact(_value(section.closing_balance.value)), currency,
                tuple(dict.fromkeys((*section.heading_evidence_ids, *section.evidence_ids))),
                card_last_four=card_last_four,
            ))
        return tuple(previews)

    def _section_balance_suggestions(self, opening_date, opening_amount, currency) -> tuple[str, ...]:
        """Schlägt nur Geldkonten vor, deren belegter Indexsaldo am Vortag exakt anschließt."""
        if not isinstance(opening_date, date) or not isinstance(opening_amount, Decimal) or not currency:
            return ()
        try:
            overview = self.store.get_overview(opening_date - timedelta(days=1))
        except ApplicationError:
            # Ein veralteter Bestandsindex darf die Vorschau nicht abbrechen; dann gibt es nur keinen Vorschlag.
            return ()
        return tuple(sorted({line.account_id for line in overview.lines
                             if line.completeness == "complete" and line.currency == currency and line.value is not None
                             and line.value.text == _exact(opening_amount).text
                             and self.store.account_kind(line.account_id) == "cash"}))

    def _single_bank_depot(self, bank_context: str) -> str | None:
        """Das einzige aktive Wertpapierdepot mit einer Depotnummer im Kontext dieser Bank, sonst None."""
        connection = self.store.connect()
        try:
            rows = connection.execute(
                "SELECT DISTINCT a.account_id FROM accounts a JOIN account_identifiers i ON i.account_id=a.account_id "
                "WHERE a.kind='position' AND a.subtype='depot' AND a.active=1 AND lower(i.identifier_type)='depot_number' "
                "AND lower(i.context)=lower(?)", (bank_context,)).fetchall()
        finally:
            connection.close()
        return rows[0][0] if len(rows) == 1 else None

    def _depot_suggestions(self, bank_context, depot_number) -> tuple[str, ...]:
        """Vorschläge für eine nicht eindeutig zugeordnete comdirect-Depotnummer (nur Vorschlag, keine Zuordnung).

        comdirect führt Depot und Konten unter einer Stammnummer; die Depotnummer erscheint mit oder ohne zweistellige
        Unterkontonummer (7755913 bzw. 775591300). Vorgeschlagen werden Depots mit derselben Nummer in einer dieser
        beiden Schreibweisen oder – ohne gepflegte Depotnummer – mit einem Referenzkonto, dessen IBAN die Stammnummer enthält.
        """
        context = str(bank_context or "").casefold()
        number = "".join(str(depot_number or "").split())
        if context != "comdirect" or not re.fullmatch(r"\d{6,10}", number):
            return ()
        memo = getattr(self, "_depot_suggestion_memo", None)
        if memo is None:
            memo = self._depot_suggestion_memo = {}
        if (context, number) in memo:
            return memo[(context, number)]
        stems = {number} | ({number[:-2]} if len(number) > 8 else set())
        connection = self.store.connect()
        try:
            depots = connection.execute(
                "SELECT a.account_id,a.reference_account_id FROM accounts a WHERE a.kind='position' AND a.subtype='depot'").fetchall()
            identifiers = connection.execute(
                "SELECT account_id,identifier_type,context,value FROM account_identifiers").fetchall()
        finally:
            connection.close()
        numbers, ibans = {}, {}
        for account_id, identifier_type, identifier_context, value in identifiers:
            if str(identifier_context).casefold() != context:
                continue
            kind = str(identifier_type).casefold()
            if kind == "depot_number":
                numbers.setdefault(account_id, set()).add("".join(str(value).split()))
            elif kind == "iban":
                ibans.setdefault(account_id, set()).add(_german_bban(value))
        suggestions = set()
        for account_id, reference_id in depots:
            stored = numbers.get(account_id, set())
            if stored:
                if any(value in stems or (len(value) > 8 and value[:-2] in stems) for value in stored):
                    suggestions.add(account_id)
            elif reference_id and any(bban and bban[8:16] in {stem.zfill(8) for stem in stems if len(stem) <= 8}
                                      for bban in ibans.get(reference_id, ())):
                suggestions.add(account_id)
        memo[(context, number)] = tuple(sorted(suggestions))
        return memo[(context, number)]

    @staticmethod
    def _relevant_issues(event, issues):
        codes = {"COMDIRECT_SECURITY_MISSING", "COMDIRECT_QUANTITY_MISSING", "COMDIRECT_SETTLEMENT_MISSING",
                 "COMDIRECT_TRADE_VALUES_UNRESOLVED", "PP_SECURITY_MISSING", "PP_QUANTITY_MISSING", "PP_SETTLEMENT_MISSING"}
        if not event.security_movements and (event.kind == "DIVIDEND" or event.kind in V10_INFORMATION_TYPES):
            return tuple(issue for issue in issues if issue.code not in codes)
        return issues

    def _transfer_review(self, event, parsed_depots):
        """V10-143: Belegangaben eines Depotübertrags prüfen (Parser 0.12, Auftrag 4.24).

        Liefert (Prüfgründe, Referenzen, Hinweis „einseitig“). Übernommen wird nur ein belegter Eingang; die nicht
        belegte Gegenstelle wird nicht geraten. Ist das belegte Quelldepot ein V10-Depot, ist ein einseitiger Eingang
        unzulässig, weil der Bestand sonst doppelt gezählt würde.
        """
        details = getattr(event, "transfer_details", None)
        if details is None:
            return ("Übertragsangaben fehlen im Parserergebnis (Parser ab 0.12.0 erforderlich)",), (), None
        gaps = []
        direction = _value(details.direction)
        expected = "INBOUND" if event.kind == "TRANSFER_IN" else "OUTBOUND"
        if direction != expected:
            gaps.append("Übertragsrichtung ist nicht belegt oder widerspricht dem Vorgangstyp")
        quantity = _value(details.quantity)
        movements = event.security_movements
        if (not isinstance(quantity, Decimal) or len(movements) != 1
                or abs(Decimal(str(movements[0].quantity))) != quantity):
            gaps.append("Stückzahl des Übertrags ist nicht belegt oder widerspricht der Stückbewegung")
        isin = _value(details.security_isin)
        if not isinstance(isin, str) or any(movement.security_id != isin for movement in movements):
            gaps.append("Wertpapier des Übertrags ist nicht belegt oder widerspricht der Stückbewegung")
        transfer_date = _value(details.transfer_date)
        if not isinstance(transfer_date, date) or _value(event.event_date) != transfer_date:
            gaps.append("Übertragstag ist nicht belegt oder widerspricht dem Vorgangsdatum")
        reference = _value(details.reference)
        if not isinstance(reference, str) or reference != _value(event.bank_reference):
            gaps.append("Übertragsreferenz ist nicht belegt oder widerspricht der Bankreferenz")
        own_depots = {_value(parsed_depots[movement.depot_id].depot_number.value)
                      for movement in movements if movement.depot_id in parsed_depots}
        own_ref = _value(details.target_depot_ref if expected == "INBOUND" else details.source_depot_ref)
        counterpart = _value(details.source_depot_ref if expected == "INBOUND" else details.target_depot_ref)
        if not isinstance(own_ref, str) or own_depots != {own_ref}:
            gaps.append("Eigenes Depot des Übertrags ist nicht belegt oder widerspricht der Depotnummer")
        references = (("transfer_direction", direction if isinstance(direction, str) else None),
                      ("transfer_counterpart_depot", counterpart if isinstance(counterpart, str) else None))
        if isinstance(counterpart, str) and self.store.match_account_identifier("depot_number", None, counterpart):
            gaps.append(f"Quelldepot {counterpart} ist ein V10-Depot; ein einseitiger Übertrag würde den Bestand doppelt zählen")
        if expected != "INBOUND":
            return tuple(gaps), references, None
        notice = ("Einseitiger Depoteingang (V10-143): Das abgebende Depot ist im Beleg nicht genannt"
                  if not isinstance(counterpart, str) else
                  f"Einseitiger Depoteingang (V10-143): Das abgebende Depot {counterpart} wird in V10 nicht geführt")
        notice += ("; es wird kein Abgang gebucht. Liegt der Bestand vorher in einem V10-Depot, "
                   "dort den Abgang gesondert erfassen, sonst wird er doppelt gezählt.")
        return tuple(gaps), references, notice

    def _information_instrument(self, item) -> tuple[str, ...]:
        """Nur zur Anzeige: vorhandenes V10-Instrument eines Informationsbelegs über die belegte ISIN/WKN.

        Informationsbelege buchen nichts; ohne eindeutigen Treffer bleibt die Zuordnung offen (nichts wird angelegt)."""
        references = dict(item.references)
        isin, wkn = references.get("security_isin"), references.get("security_wkn")
        if not isin and not wkn:
            return ()
        instrument_id, _issue, _code = _resolve_instrument_with_code(self.store, isin, wkn, None)
        return (instrument_id,) if instrument_id else ()

    def _transfer_leg_item(self, item, event, result, bank):
        """Parserauftrag 4.42: vollständig belegte Übertragsseite → Information mit Belegangaben für die Paarung.

        Unvollständige Angaben bleiben zur Prüfung; gebucht wird hier nichts (auch kein einseitiger Bestand)."""
        from portman_v10.infrastructure.transfer_legs import leg_references

        parsed_depots = {depot.depot_id: depot for depot in result.depots}
        gaps, _references, _notice = self._transfer_review(event, parsed_depots)
        gaps = tuple(gap for gap in gaps if "ist ein V10-Depot" not in gap)
        if gaps:
            reason = "Übertragsbeleg unvollständig; keine Paarung möglich"
            missing = tuple(dict.fromkeys((*item.missing_fields, *gaps, reason)))
            return replace(item, review_status="needs_review", movements=(), account_ids=(), missing_fields=missing,
                           missing_codes=_missing_codes(missing))
        details = event.transfer_details
        inbound = event.kind == "TRANSFER_IN"
        own = _value(details.target_depot_ref if inbound else details.source_depot_ref)
        counterpart = _value(details.source_depot_ref if inbound else details.target_depot_ref)
        quantity = _value(details.quantity)
        references = leg_references(
            "inbound" if inbound else "outbound", _value(details.security_isin), format(quantity, "f"),
            _value(details.transfer_date).isoformat(), str(own), counterpart if isinstance(counterpart, str) else None,
            _value(details.reference), bank)
        # Der Hinweis „einseitiger Depoteingang“ (V10-143) gilt hier nicht: die Seite bucht nicht einzeln, sondern wird gepaart.
        warnings = tuple(value for value in item.warnings if value.code != "TRANSFER_ONE_SIDED")
        return replace(item, kind="information", suggested_kind="information", review_status="information",
                       movements=(), account_ids=(), missing_fields=(), missing_codes=(), conflicts=(),
                       disposition="unclassified", references=(*item.references, *references), warnings=warnings)

    def _loss_offset_item(self, statement, result, detection, document_id, name, preparation_version, evidence_by_id):
        """Parserauftrag 4.55: Informationskandidat mit den Belegangaben der Verlustverrechnung (keine Buchung)."""
        from portman_v10.infrastructure.loss_offsets import LOSS_OFFSET_REFERENCE, statement_payload

        def unique(identifier_type, value):
            if not isinstance(value, str) or not value or value in {"UNKNOWN", "NOT_FOUND"}:
                return None
            matches = self.store.match_account_identifier(identifier_type, None, value)
            return matches[0] if len(matches) == 1 else None

        account_id = unique("iban", statement.account_iban) or unique("account_number", statement.account_number)
        depot_account_id = unique("depot_number", statement.depot_number)
        evidence_ids = tuple(dict.fromkeys((*statement.evidence_ids, *(value for state in statement.pots for value in state.evidence_ids),
                                            *(value for tax in statement.taxes for value in tax.evidence_ids))))
        references = [(LOSS_OFFSET_REFERENCE, statement_payload(statement, account_id, depot_account_id))]
        if result.plugin_id == "fnz.finvesto" and depot_account_id and (raw := result.attributes.get("itemized_tax_bases")):
            from portman_v10.infrastructure.loss_pot_activity import ITEMIZED_TAX_BASES

            rows = json.loads(raw)
            references.append((ITEMIZED_TAX_BASES, json.dumps({"depot": depot_account_id, "rows": rows})))
            evidence_ids = tuple(dict.fromkeys((*evidence_ids, *(key for row in rows for key in (*row["evidence_ids"], *row.get("zero_tax_evidence_ids", ()))))))
        labels = {"LOSS_OFFSET": "Verlustverrechnung", "TAX_ADJUSTMENT": "Steuerausgleichsrechnung",
                  "TAX_NOTICE_STATE": "Jahresstand laut Steuermitteilung"}
        return PreviewItem(
            candidate_id=f"{document_id}:loss-offset:{statement.statement_id}", kind="LOSS_OFFSET", disposition="unclassified",
            account_ids=tuple(value for value in (account_id, depot_account_id) if value), instrument_ids=(), amounts=(),
            effective_dates=(statement.as_of,), description=f"{labels.get(statement.source.value, 'Verlustverrechnung')} {statement.tax_year}",
            document_id=document_id, document_name=name, document_type=detection.document_type,
            plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
            parser_schema_version=result.schema_version, suggested_kind="information",
            references=tuple(references),
            source_evidence=tuple(PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                                  for evidence_id in evidence_ids if (item := evidence_by_id.get(evidence_id)) is not None),
            review_status="information", parser_package_version=self.package_version, parser_api_version=self.api_version,
            extraction_preparation_version=preparation_version)

    def _annual_tax_item(self, statement, result, detection, document_id, name, preparation_version, evidence_by_id):
        """Baader B6: Informationskandidat mit den Jahressummen laut Bank (keine Buchung). Depot nur bei eindeutiger
        Zuordnung über die belegte Depotnummer; ohne Depotnummer (Baader-Steuerbescheinigung) über die belegte
        Stammnummer, wenn genau ein Depot dieser Bank mit ihr beginnt."""
        from portman_v10.infrastructure.annual_tax import ANNUAL_TAX_REFERENCE, statement_payload

        depot_number = None if isinstance(statement.depot_number, MissingValue) else statement.depot_number
        matches = self.store.match_account_identifier("depot_number", None, depot_number) if depot_number else ()
        depot_account_id = matches[0] if len(matches) == 1 else None
        customer_number = getattr(statement, "customer_number", MissingValue.UNKNOWN)
        context = {"baader": "baader bank"}.get(statement.bank_id)
        if depot_account_id is None and not depot_number and context and not isinstance(customer_number, MissingValue):
            by_customer = self.store.match_depots_by_customer_number(context, customer_number)
            depot_account_id = by_customer[0] if len(by_customer) == 1 else None
        evidence_ids = tuple(dict.fromkeys((*statement.evidence_ids, *(i for value in statement.values for i in value.evidence_ids))))
        missing = () if depot_account_id else ("Depot nicht eindeutig zugeordnet",)
        return PreviewItem(
            candidate_id=f"{document_id}:annual-tax:{statement.statement_id}", kind="ANNUAL_TAX_STATEMENT", disposition="unclassified",
            account_ids=(depot_account_id,) if depot_account_id else (), instrument_ids=(), amounts=(),
            effective_dates=(statement.period_end,), description=f"Jahressummen laut Bank {statement.tax_year}",
            document_id=document_id, document_name=name, document_type=detection.document_type,
            plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
            parser_schema_version=result.schema_version, suggested_kind="information",
            references=((ANNUAL_TAX_REFERENCE, statement_payload(statement, depot_account_id)),),
            source_evidence=tuple(PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                                  for evidence_id in evidence_ids if (item := evidence_by_id.get(evidence_id)) is not None),
            missing_fields=missing, missing_codes=_missing_codes(missing),
            review_status="information", parser_package_version=self.package_version, parser_api_version=self.api_version,
            extraction_preparation_version=preparation_version)

    def _cost_report_item(self, report, result, detection, document_id, name, preparation_version, evidence_by_id):
        """Parserauftrag 4.68: Informationskandidat mit den Belegangaben des Kostenausweises (keine Buchung).

        Depot nur bei eindeutiger Zuordnung: belegte Depotnummer, sonst (comdirect, Ausweis nur mit Kundennummer) der
        eindeutige Depotvorschlag zur Stammnummer = Kundennummer ohne die dreistellige Filialnummer."""
        from portman_v10.infrastructure.cost_reports import COST_REPORT_REFERENCE, report_payload

        depot_account_id, depot_match = None, None
        depot_number = None if isinstance(report.depot_number, MissingValue) else report.depot_number
        customer = None if isinstance(report.customer_number, MissingValue) else report.customer_number
        if depot_number:
            matches = self.store.match_account_identifier("depot_number", None, depot_number)
            if len(matches) == 1:
                depot_account_id, depot_match = matches[0], "depot_number"
        elif customer and report.bank_id == "comdirect" and re.fullmatch(r"\d{10}", customer):
            suggestions = self._depot_suggestions("comdirect", customer[3:])
            if len(suggestions) == 1:
                depot_account_id, depot_match = suggestions[0], "customer_number"
        payload = report_payload(report, depot_account_id, depot_match)
        evidence_ids = json.loads(payload)["evidence_ids"]
        total = next((line.amount for line in report.totals if line.category.value == "TOTAL"), None)
        description = (f"Kostenausweis {report.period_start.strftime('%d.%m.%Y')}–{report.period_end.strftime('%d.%m.%Y')}"
                       + (f": Gesamtkosten {format(total, 'f')} {report.currency}" if total is not None else "")
                       + f", {len(report.positions)} Wertpapiere")
        return PreviewItem(
            candidate_id=f"{document_id}:cost-report:{report.report_id}", kind="COST_REPORT", disposition="unclassified",
            account_ids=(depot_account_id,) if depot_account_id else (), instrument_ids=(), amounts=(),
            effective_dates=(report.period_end,), description=description,
            document_id=document_id, document_name=name, document_type=detection.document_type,
            plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
            parser_schema_version=result.schema_version, suggested_kind="information",
            references=((COST_REPORT_REFERENCE, payload),),
            source_evidence=tuple(PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                                  for evidence_id in evidence_ids if (item := evidence_by_id.get(evidence_id)) is not None),
            review_status="information", parser_package_version=self.package_version, parser_api_version=self.api_version,
            extraction_preparation_version=preparation_version)

    def _corporate_action_item(self, item, event, result, bank):
        """Parserauftrag 4.54: belegter Split/Spin-off → Information mit Belegangaben; gebucht wird nach der Übernahme
        (``document_actions``), nur wenn Bestand und Verhältnis exakt zur eingebuchten Stückzahl passen."""
        from portman_v10.infrastructure.document_actions import action_references

        details = event.corporate_action_details
        movement = event.security_movements[0] if len(event.security_movements) == 1 else None
        depot = next((value for value in result.depots if movement and value.depot_id == movement.depot_id), None)
        depot_number = _value(depot.depot_number.value) if depot else None
        if details is None or movement is None or not depot_number or event.event_date is None:
            reason = "Kapitalmaßnahme-Beleg unvollständig (Verhältnis, Stückbewegung, Depot oder Datum fehlt)"
            missing = tuple(dict.fromkeys((*item.missing_fields, reason)))
            return replace(item, review_status="needs_review", movements=(), account_ids=(), missing_fields=missing,
                           missing_codes=_missing_codes(missing))

        def text(value):
            value = _value(value)
            return None if value is None else value.isoformat() if hasattr(value, "isoformat") else format(value, "f") \
                if not isinstance(value, str) else value

        # 4.59: Umtausch je Seite (Ein-/Ausgang) mit eigener WKN und Gegen-WKN; die Stückzahl ohne Vorzeichen.
        exchange = event.kind in {"EXCHANGE_IN", "EXCHANGE_OUT"}
        references = action_references(
            event.kind if exchange else details.action_type.value, movement.security_id, format(abs(movement.quantity), "f"),
            event.event_date.isoformat(), text(details.record_date), text(details.ratio_held), text(details.ratio_received),
            text(details.source_security_wkn), str(depot_number), _value(event.bank_reference), bank,
            security_wkn=text(getattr(event, "security_wkn", None)) if exchange else None,
            target_wkn=text(getattr(details, "target_security_wkn", None)) if exchange else None)
        return replace(item, kind="information", suggested_kind="information", review_status="information",
                       movements=(), account_ids=(), missing_fields=(), missing_codes=(), conflicts=(),
                       disposition="unclassified", references=(*item.references, *references))

    @staticmethod
    def _statement_cash_events(result, keep_tax_lines=False, purpose_only=False):
        """Auszugszeilen als Geldbuchung (4.66 Entscheidung c: Renault; 3. Dezember 2026 ebenso pbb und finvesto).

        Zinsgutschrift, Steuerbelastung und Überweisung werden als CASH_BOOKING übergeben, damit Kein-Treffer-,
        Dubletten- und Neuanlageprüfung der Kontoauszüge greifen. Die Art bleibt nur als Vorgangstext im
        Verwendungszweck erhalten; Steuer- und Entgeltdetails werden nicht übernommen (die Geldbewegung trägt sie).
        Ausnahme ``keep_tax_lines`` (P11): reine Steuerzeilen behalten ihre Steuerkomponente (Erstattung: negativ bei den Vorschaukomponenten),
        V10-498 ebenso eine Nettozinsgutschrift mit gedruckten Abzügen (Chase).
        ``purpose_only`` (Kreditkartenabrechnung): Betrag steht vor dem Text, der Parserzweck ist bereits die Vorgangsangabe.
        """
        excerpt_by_id = {item.evidence_id: item.excerpt for item in result.evidence}
        events = []
        for event in result.events:
            excerpt = next((excerpt_by_id[evidence_id] for evidence_id in event.evidence_ids if evidence_id in excerpt_by_id), "")
            # Führende Datums-, Wertstellungs- und Belegnummernspalten (finvesto: Valuta und Belegnummer ohne
            # Leerzeichen) sowie den Betrag am Zeilenende abtrennen.
            # Chase (4.76) druckt das Datum als „06. Nov. 2026“.
            line = "" if purpose_only else re.sub(r"^\s*(?:(?:\d{2}\.\d{2}\.(?:\d{4}\d*)?|\d{1,2}\.\s*[A-Za-zÄÖÜäöü]+\.?\s+\d{4}|Wertstellung:|\d+)\s+)+", "",
                          excerpt.splitlines()[0] if excerpt else "")
            operation = re.sub(r"\s+-?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}\s*[HS+-]?\s*(?:EUR)?\s*$", "", line).strip()
            purpose = _value(event.purpose)
            # pbb (4.77): ein über Folgezeilen fortgesetzter Zweck beginnt bereits mit dem Vorgangstext der ersten Zeile.
            parts = (purpose,) if operation and isinstance(purpose, str) and purpose.startswith(operation) else (operation, purpose)
            text = " – ".join(part for part in dict.fromkeys(parts) if part) or MissingValue.UNKNOWN
            taxes = event.tax_events if keep_tax_lines and event.kind in {"TAX_DEBIT", "TAX_REFUND", "INTEREST_CREDIT"} else ()
            booking = replace(event, kind="CASH_BOOKING", tax_events=taxes, fee_events=(), purpose=text,
                              purpose_evidence_ids=tuple(dict.fromkeys((*event.evidence_ids[:1], *event.purpose_evidence_ids))))
            if purpose_only and len(event.cash_movements) > 1:
                events.extend(_split_card_statement_event(booking, excerpt_by_id))
            else:
                events.append(booking)
        return replace(result, events=tuple(events))

    @classmethod
    def _renault_statement_cash_events(cls, result):
        """Renault: Steuerbuchungen mit belegter Bemessungsgrundlage dem passenden Zins zuordnen.

        Die Steuer bleibt als Steuerdetail am Ertrag; die separate Steuerzeile bleibt als reine Geldbewegung erhalten.
        Zuordnung nur bei gleichem Konto/Tag und eindeutiger belegter Bemessungsgrundlage. Ein niedrigerer
        KapESt-Betrag kann durch einen Freistellungsauftrag entstehen; dann muss genau ein Habenzins die Grundlage
        abdecken. Soli/KiSt werden über den belegten KapESt-Betrag zugeordnet."""
        parsed = cls._statement_cash_events(result, keep_tax_lines=True)
        events = list(parsed.events)
        interests = [event for event in events if event.kind == "CASH_BOOKING" and len(event.cash_movements) == 1
                     and event.cash_movements[0].movement_type == CashMovementType.INTEREST_CREDIT
                     and event.cash_movements[0].amount > 0]
        assigned: dict[str, list] = {}
        consumed: set[str] = set()

        def tax_amount(tax):
            return sum((component.amount for component in tax.components if component.currency == "EUR"), Decimal(0))

        capital_by_interest: dict[str, list] = {}
        for event in events:
            if len(event.cash_movements) != 1:
                continue
            tax_movement = event.cash_movements[0]
            if tax_movement.movement_type != CashMovementType.TAX_DEBIT:
                continue
            for tax in event.tax_events:
                if tax.kind != "CAPITAL_GAINS_TAX" or tax.taxable_basis is None or tax.taxable_basis <= 0:
                    continue
                possible = [interest for interest in interests
                            if interest.event_date == event.event_date and len(interest.cash_movements) == 1
                            and interest.cash_movements[0].account_id == tax_movement.account_id
                            and interest.cash_movements[0].currency == tax_movement.currency
                            and tax.taxable_basis <= interest.cash_movements[0].amount]
                exact = [interest for interest in possible if tax.taxable_basis == interest.cash_movements[0].amount]
                matched = exact if exact else possible
                if len(matched) == 1:
                    capital_by_interest.setdefault(matched[0].event_id, []).append((event, tax))

        for interest in interests:
            candidates = capital_by_interest.get(interest.event_id, ())
            if len(candidates) != 1:
                continue
            cap_event, cap_tax = candidates[0]
            movement = interest.cash_movements[0]
            related = [(cap_event, cap_tax)]
            cap_amount = tax_amount(cap_tax)
            for event in events:
                if event.event_id in {interest.event_id, cap_event.event_id} or event.event_date != interest.event_date:
                    continue
                if len(event.cash_movements) != 1:
                    continue
                tax_movement = event.cash_movements[0]
                if (tax_movement.movement_type != CashMovementType.TAX_DEBIT or tax_movement.account_id != movement.account_id
                        or tax_movement.currency != movement.currency):
                    continue
                related_tax = [tax for tax in event.tax_events
                               if tax.kind in {"SOLIDARITY_SURCHARGE", "CHURCH_TAX"} and tax.taxable_basis == cap_amount]
                if len(related_tax) == 1:
                    related.append((event, related_tax[0]))
            for source, tax in related:
                attached_tax = replace(tax, event_id=interest.event_id)
                # Die Bemessungsgrundlage des Solidaritätszuschlags bezieht sich auf die KapESt-Zeile,
                # nicht erneut auf den Zins. Auf dem Zins darf sie die dort bereits belegte Basis der
                # Kapitalertragsteuer nicht widersprechen; die Detailbasis bleibt unten an der Steuerzeile.
                if tax.kind in {"SOLIDARITY_SURCHARGE", "CHURCH_TAX"} and hasattr(tax, "taxable_basis"):
                    evidence_field = {"taxable_basis_evidence_ids": ()} if hasattr(tax, "taxable_basis_evidence_ids") else {}
                    attached_tax = replace(attached_tax, taxable_basis=None, **evidence_field)
                assigned.setdefault(interest.event_id, []).append(attached_tax)
                consumed.add(tax.tax_event_id)

        if not assigned:
            return parsed
        updated = []
        for event in events:
            attached = assigned.get(event.event_id, ())
            # Steuerart/-betrag wird an den Zins verschoben. Die übrigen Steuerdetails (z. B. die
            # Soli-Bemessungsgrundlage) bleiben als Erläuterung bei ihrer tatsächlichen Steuerbuchung.
            retained = tuple(replace(tax, components=()) if tax.tax_event_id in consumed else tax
                             for tax in event.tax_events)
            updated.append(replace(event, tax_events=(*retained, *attached)) if attached or retained != event.tax_events else event)
        return replace(parsed, events=tuple(updated))

    @classmethod
    def _bank_of_scotland_statement_cash_events(cls, result):
        """Ordnet BOS-KapSt/SolZ bei eindeutiger Cent-Rundung dem Zins zu.

        Die Steuerzeilen bleiben als negative Kontobewegungen erhalten. Ihre Steuerdetails stehen zusätzlich am
        Zinsereignis, sodass sie steuerlich zum Ertrag gehören, ohne den Kontostand doppelt zu verändern.
        """
        parsed = cls._statement_cash_events(result, keep_tax_lines=True)
        events = list(parsed.events)
        interests = [event for event in events if len(event.cash_movements) == 1
                     and event.cash_movements[0].movement_type == CashMovementType.INTEREST_CREDIT
                     and event.cash_movements[0].amount > 0]

        def tax_kind(event):
            text = str(_value(event.purpose) or "").casefold()
            if any(label in text for label in ("kapst", "kap.ertr.st", "kapitalertragsteuer", "abgeltungssteuer")):
                return "CAPITAL_GAINS_TAX"
            if any(label in text for label in ("solz", "solidaritätszuschlag", "solidaritaetszuschlag")):
                return "SOLIDARITY_SURCHARGE"
            return None

        rows = []
        for event in events:
            kind = tax_kind(event)
            if kind is None or len(event.cash_movements) != 1:
                continue
            movement = event.cash_movements[0]
            if movement.amount >= 0 or movement.currency != "EUR":
                continue
            amount = sum((component.amount for tax in event.tax_events for component in tax.components
                          if component.currency == movement.currency), Decimal(0))
            amount = amount or abs(movement.amount)
            rows.append((event, movement, kind, amount))

        tax_for_interest: dict[str, list] = {}
        source_tax_rows: set[str] = set()
        capital_rows = [row for row in rows if row[2] == "CAPITAL_GAINS_TAX"]
        for row in capital_rows:
            event, movement, _kind, amount = row
            matches = [interest for interest in interests
                       if interest.event_date == event.event_date and len(interest.cash_movements) == 1
                       and interest.cash_movements[0].account_id == movement.account_id
                       and interest.cash_movements[0].currency == movement.currency
                       and _tax_in_cents(interest.cash_movements[0].amount * Decimal("0.25"), amount)]
            if len(matches) == 1:
                tax_for_interest.setdefault(matches[0].event_id, []).append(row)

        for row in (item for item in rows if item[2] == "SOLIDARITY_SURCHARGE"):
            event, movement, _kind, amount = row
            matches = []
            for interest in interests:
                if interest.event_date != event.event_date or len(interest.cash_movements) != 1:
                    continue
                interest_movement = interest.cash_movements[0]
                if interest_movement.account_id != movement.account_id or interest_movement.currency != movement.currency:
                    continue
                linked_capital = [candidate for candidate in tax_for_interest.get(interest.event_id, ())
                                  if candidate[2] == "CAPITAL_GAINS_TAX"
                                  and _tax_in_cents(candidate[3] * Decimal("0.055"), amount)]
                if len(linked_capital) == 1:
                    matches.append(interest)
            if len(matches) == 1:
                tax_for_interest.setdefault(matches[0].event_id, []).append(row)

        assigned: dict[str, list] = {}
        for interest in interests:
            for source, movement, kind, amount in tax_for_interest.get(interest.event_id, ()):
                component = TaxComponent(kind, amount, movement.currency, tuple(movement.evidence_ids))
                attached = (TaxEvent(f"{source.event_id}:{kind}", interest.event_id, kind, (component,),
                                     cash_movement_id=movement.movement_id,
                                     evidence_ids=tuple(movement.evidence_ids),
                                     account_id=movement.account_id, bank_id="bank_of_scotland",
                                     currency=movement.currency),)
                assigned.setdefault(interest.event_id, []).extend(attached)
                source_tax_rows.add(source.event_id)

        if not assigned:
            return parsed
        updated = []
        for event in events:
            attached = assigned.get(event.event_id, ())
            if event.event_id in source_tax_rows:
                # Die Abbuchung bleibt erhalten; ihre Steuerkomponente wird nur am Zins gezählt.
                retained = tuple(replace(tax, components=()) for tax in event.tax_events)
                updated.append(replace(event, tax_events=retained))
            elif attached:
                updated.append(replace(event, tax_events=(*event.tax_events, *attached)))
            else:
                updated.append(event)
        return replace(parsed, events=tuple(updated))

    @classmethod
    def _miles_and_more_statement_cash_events(cls, result):
        """Ordnet explizite KapSt-/SolZ-Zeilen einer eindeutigen Zinsgutschrift zu.

        Die Kartenabrechnung enthält beide als eigene Geldbewegungen. Steuerdetails stehen am Zinsertrag; die negativen
        Steuerbewegungen bleiben bestehen. Die Zuordnung erfolgt nur bei gleichem Tag/Konto und genau einem Zins.
        """
        parsed = cls._statement_cash_events(result, keep_tax_lines=True, purpose_only=True)
        events = list(parsed.events)
        interests = [event for event in events if len(event.cash_movements) == 1
                     and event.cash_movements[0].amount > 0
                     and "zins" in str(_value(event.purpose) or "").casefold()]
        assigned: dict[str, list] = {}
        moved: set[str] = set()
        for source in events:
            label = str(_value(source.purpose) or "").casefold()
            kind = ("CAPITAL_GAINS_TAX" if any(value in label for value in ("kapitalertragsteuer", "kapst", "kap.ertr.st"))
                    else "SOLIDARITY_SURCHARGE" if any(value in label for value in ("solz", "solidaritätszuschlag", "solidaritaetszuschlag"))
                    else None)
            if kind is None or len(source.cash_movements) != 1:
                continue
            movement = source.cash_movements[0]
            if movement.amount >= 0 or movement.currency != "EUR":
                continue
            matches = [interest for interest in interests if interest.event_date == source.event_date
                       and len(interest.cash_movements) == 1
                       and interest.cash_movements[0].account_id == movement.account_id
                       and interest.cash_movements[0].currency == movement.currency]
            if len(matches) != 1:
                continue
            interest = matches[0]
            evidence_ids = tuple(movement.evidence_ids)
            amount = sum((component.amount for tax in source.tax_events for component in tax.components
                          if component.currency == movement.currency), Decimal(0)) or abs(movement.amount)
            component = TaxComponent(kind, amount, movement.currency, evidence_ids)
            tax = TaxEvent(f"{source.event_id}:{kind}", interest.event_id, kind, (component,),
                           cash_movement_id=movement.movement_id, evidence_ids=evidence_ids,
                           account_id=movement.account_id, bank_id="miles_and_more", currency=movement.currency)
            assigned.setdefault(interest.event_id, []).append(tax)
            moved.add(source.event_id)
        if not assigned:
            return parsed
        updated = []
        for event in events:
            if event.event_id in moved:
                retained = tuple(replace(tax, components=()) for tax in event.tax_events)
                updated.append(replace(event, tax_events=retained))
            elif event.event_id in assigned:
                updated.append(replace(event, tax_events=(*event.tax_events, *assigned[event.event_id])))
            else:
                updated.append(event)
        return replace(parsed, events=tuple(updated))

    def _fnz_reinvestment_ecb_rate(self, item, event, trades):
        """Nutzerentscheidung 7. Dezember 2026: Wiederanlage in Fremdwährung ohne gedruckten Devisenkurs der Ausschüttung
        (4.79) wird zum EZB-Referenzkurs am Kursdatum der Wiederanlage bzw. am letzten Veröffentlichungstag davor bewertet.
        Der Kurs ist ein Referenzkurs, kein Transaktionskurs; er steht als Belegdetail mit Kursdatum in der Vorschau."""
        currencies = {_value(trade.settlement_currency) for trade in trades}
        days = {_value(trade.trade_date) for trade in trades}
        if len(trades) != 1 or len(currencies) != 1 or len(days) != 1:
            return item
        (currency,), (day,) = currencies, days
        if not isinstance(currency, str) or currency == "EUR" or not isinstance(day, date):
            return item
        if any(_value(rate.base_currency) == "EUR" and _value(rate.quote_currency) == currency
               for rate in getattr(event, "exchange_rates", ())):
            return item
        found = self.ecb_rate_cache.latest_reference_rate(currency, day)
        if found is None:
            return item
        rate, rate_day = found
        return replace(item, components=(*item.components, PreviewComponent(
            "exchange_rate", "ecb_reference_rate", _exact(rate), None, "explanatory", False,
            rate_base_currency="EUR", rate_quote_currency=currency, rate_as_of=rate_day, rate_type="ECB_REFERENCE")))

    def _fnz_v10_events(self, result, issues):
        """V10-170 (Nutzerentscheidungen 16. November 2026) für das FNZ-VL-Depot, nur auf belegte Parserangaben gestützt:

        - Kauf mit Zahlungsweg „Überweisung von außen“ (Arbeitgeber-VL): nur Stückzugang, keine V10-Geldposition.
        - Ausschüttung und Wiederanlage mit wechselseitiger Gegenreferenz und gleichem Zahlungsbetrag: ein Ertrag mit
          Stückzugang am Wiederanlagetag, ohne Geldposition. Bei Parserfehler zur Verknüpfung bleibt das Paar gesperrt.
        - Verkauf (Nutzerentscheidung 8. Dezember 2026, ersetzt „Gutschrift auf dem Referenzkonto“ vom 16. November):
          nur Stückabgang, aus Umsatzabrechnung wie aus Quartalsdepotauszug. Die Gutschrift bucht der Konto-flex-Auszug,
          sonst entstünde sie doppelt. Der Anteilsverkauf zur Entgeltbelastung hat ohnehin keine Geldbewegung
          (Zahlungsbetrag 0,00). Erlös für FIFO: belegter Bruttobetrag (Parserauftrag 4.80).
        """
        link_errors = {issue.event_id for issue in issues if issue.code == "FNZ_REINVESTMENT_LINK"}
        by_reference = {_value(event.bank_reference): event for event in result.events if _value(event.bank_reference)}
        events, reinvestment_trades, merged = [], {}, set()

        def route(movement):
            return str(_value(getattr(movement, "settlement_route", None)) or "")

        for event in result.events:
            if event.event_id in merged:
                continue
            if (event.kind == "BUY" and event.security_movements and event.cash_movements
                    and all(route(movement) == "EXTERNAL_TRANSFER" for movement in event.cash_movements)):
                events.append(replace(event, cash_movements=()))
                continue
            if event.kind == "SELL" and event.security_movements:
                events.append(replace(event, cash_movements=()))
                continue
            partner = by_reference.get(_value(getattr(event, "related_bank_reference", None)))
            if (event.kind == "DIVIDEND" and partner is not None and partner.kind == "REINVESTMENT"
                    and not {event.event_id, partner.event_id} & link_errors
                    and _value(partner.related_bank_reference) == _value(event.bank_reference)
                    and len(event.cash_movements) == len(partner.cash_movements) == 1
                    and all(route(movement) == "REINVESTMENT" for movement in (*event.cash_movements, *partner.cash_movements))
                    and event.cash_movements[0].amount == -partner.cash_movements[0].amount
                    and event.cash_movements[0].currency == partner.cash_movements[0].currency
                    and partner.security_movements and not event.security_movements):
                quantities = tuple(replace(movement, event_id=event.event_id) for movement in partner.security_movements)
                events.append(replace(
                    event, event_date=partner.event_date, cash_movements=(), security_movements=quantities,
                    fee_events=(*event.fee_events, *partner.fee_events),
                    evidence_ids=tuple(dict.fromkeys((*event.evidence_ids, *partner.evidence_ids))),
                    security_identity_evidence_ids=tuple(dict.fromkeys((*event.security_identity_evidence_ids,
                                                                        *partner.security_identity_evidence_ids))),
                ))
                merged.add(partner.event_id)
                reinvestment_trades[event.event_id] = tuple(partner.trades)
                continue
            events.append(event)
        return replace(result, events=tuple(events)), reinvestment_trades

    @staticmethod
    def _deka_v10_events(result):
        """V10-140 (Nutzerentscheidung 12. Dezember 2026): „Ausschüttung / Kauf aus Ertrag“ im Deka-Bericht.

        Der Parser liefert je Wiederanlage eine Ausschüttung und direkt danach die Wiederanlage, beide mit nur erwarteter
        Geldbewegung und ohne Bankreferenz. Ein Paar (gleiche ISIN, gleicher Tag, Beträge mit umgekehrtem Vorzeichen in
        gleicher Währung, genau ein Stückzugang nur bei der Wiederanlage) wird ein Ertrag mit Stückzugang ohne
        Geldposition. Liefert das bereinigte Ergebnis und je Ertrag (Wiederanlagebetrag, Währung, Fundstellen).

        Deka D5 (13. Dezember 2026): Die Ertragsabrechnung im Depot-Tagesauszug nennt die Ausschüttung brutto; der
        Wiederanlagebetrag ist um die verrechneten Steuern kleiner. Das Paar gilt dann nur, wenn die Differenz genau der
        Summe der belegten Steuerkomponenten in derselben Währung entspricht; die Steuern bleiben am Ertrag."""
        events, reinvested, index = [], {}, 0
        source = tuple(result.events)
        while index < len(source):
            event = source[index]
            if event.kind == "BUY" and result.handler_id == "quartalsbericht":
                # Deka D6 (Nutzerentscheidung 19. Dezember 2026): Sparplankauf im Jahresbericht (2013/2014, Lastschrift
                # oder Kauf) wird ein Kauf mit Stückzugang ohne Geldposition (kein Geldkonto belegt); der gedruckte
                # Betrag ist Einstand und Betrag „laut Beleg“. Andere Formen bleiben gesperrt (erwartete Geldbewegung).
                if (len(event.cash_movements) == 1 and event.cash_movements[0].amount < 0
                        and len(event.security_movements) == 1 and event.security_movements[0].quantity > 0):
                    cash = event.cash_movements[0]
                    events.append(replace(event, cash_movements=()))
                    reinvested[event.event_id] = (-cash.amount, cash.currency, tuple(cash.evidence_ids))
                else:
                    events.append(event)
                index += 1
                continue
            partner = source[index + 1] if index + 1 < len(source) else None
            isin = _value(event.security_isin)
            if (event.kind == "DIVIDEND" and partner is not None and partner.kind == "REINVESTMENT"
                    and isin and _value(partner.security_isin) == isin and event.event_date == partner.event_date
                    and len(event.cash_movements) == len(partner.cash_movements) == 1
                    and not event.security_movements and len(partner.security_movements) == 1
                    and partner.security_movements[0].quantity > 0
                    and event.cash_movements[0].amount > 0
                    and event.cash_movements[0].amount - _deka_withheld(event, event.cash_movements[0].currency)
                    == -partner.cash_movements[0].amount
                    and event.cash_movements[0].currency == partner.cash_movements[0].currency):
                cash = partner.cash_movements[0]
                quantities = tuple(replace(movement, event_id=event.event_id) for movement in partner.security_movements)
                events.append(replace(
                    event, cash_movements=(), security_movements=quantities,
                    evidence_ids=tuple(dict.fromkeys((*event.evidence_ids, *partner.evidence_ids))),
                    security_identity_evidence_ids=tuple(dict.fromkeys((*event.security_identity_evidence_ids,
                                                                        *partner.security_identity_evidence_ids))),
                ))
                reinvested[event.event_id] = (-cash.amount, cash.currency,
                                              tuple(dict.fromkeys((*cash.evidence_ids, *event.cash_movements[0].evidence_ids))))
                index += 2
                continue
            events.append(event)
            index += 1
        return replace(result, events=tuple(events)), reinvested

    def _event_preview(self, document_id, name, detection, result, event, evidence_by_id, warnings, account_hint,
                       preparation_version, check_exchange_rates=False):
        parsed_accounts = {account.account_id: account for account in result.accounts}
        parsed_sections = {section.section_id: section for section in getattr(result, "account_sections", ())}
        exchange_rates = getattr(event, "exchange_rates", ())
        movements = []
        account_ids = set()
        for movement in event.cash_movements:
            matched = None
            source_account = parsed_accounts.get(movement.account_id or "")
            source_section = parsed_sections.get(getattr(movement, "account_section_id", None))
            bank_context = _value(source_account.bank_name.value) if source_account else _PARSER_BANK_CONTEXT.get(detection.plugin_id, "comdirect")
            card_statement = (detection.plugin_id, detection.handler_id) in V10_CARD_STATEMENT_HANDLERS
            if card_statement:
                bank_context = _PARSER_BANK_CONTEXT[detection.plugin_id]
            is_credit_card = source_account is not None and _account_type(source_account) == "CREDIT_CARD"
            raw_card_last_four = _value(source_section.card_last_four.value) if source_section else None
            card_last_four = str(raw_card_last_four) if raw_card_last_four is not None else None
            iban = _value(source_account.iban.value) if source_account else None
            if not iban:
                iban = _iban_from_reference(movement.account_ref)
            if iban:
                matches = self.store.match_account_identifier("iban", str(bank_context).casefold() if bank_context else None, iban)
                if len(matches) == 1:
                    matched = matches[0]
            account_number = _value(source_account.account_number.value) if source_account else None
            report_section, account_suggestions = None, ()
            if not matched and not iban and source_account and (detection.plugin_id == "comdirect.finanzreport" or card_statement):
                report_section, section_match, account_suggestions = self._report_section(result, source_account, bank_context)
                if section_match:
                    matched = section_match
                elif report_section and (_account_type(source_account) != "GIRO" or is_credit_card):
                    # Bei Nicht-Girokonto-Abschnitten ist die belegte Kontonummer nur die Stammnummer des Kunden.
                    account_number = None
                if report_section and source_section:
                    opening_date = _value(source_section.opening_date.value)
                    opening_amount = _value(source_section.opening_balance.value)
                    currency = _value(source_account.currency.value) or movement.currency
                    connected = self._section_balance_suggestions(opening_date, opening_amount, currency)
                    account_suggestions = tuple(sorted(set(account_suggestions) | set(connected)))
            if not account_number and not matched and movement.account_ref and not is_credit_card:
                account_number = movement.account_ref.strip()
                if detection.plugin_id == "baader.pdf":
                    baader_account = re.fullmatch(r"Baader\s+Konto\s+(.+)", account_number, re.IGNORECASE)
                    if baader_account:
                        account_number = baader_account.group(1).strip()
            if not matched and account_number:
                matches = self.store.match_account_identifier("account_number", str(bank_context).casefold() if bank_context else "comdirect", account_number)
                if len(matches) == 1:
                    matched = matches[0]
            assignment = "exact_identifier" if matched else "unresolved"
            if matched:
                account_ids.add(matched)
            if account_hint and self.store.account_kind(account_hint) == "cash":
                if matched and matched != account_hint:
                    assignment = "conflict"
                    warnings = (*warnings, PreviewIssue("ACCOUNT_HINT_CONFLICT", "WARNING", "Kontovorgabe widerspricht der exakt belegten Parserkennung"))
                elif not matched:
                    matched = account_hint
                    assignment = "user_hint"
                    account_ids.add(matched)
            account_reference = ((f"Karte ···· {card_last_four}" if card_last_four and is_credit_card else None)
                                 if is_credit_card else
                                 iban or (_value(source_account.account_number.value) if source_account else None) or movement.account_ref or None)
            movement_date = _value(event.event_date)
            movement_date = movement_date if isinstance(movement_date, date) else None
            movement_date_meaning = "event_date"
            if detection.plugin_id == "baader.pdf" and len(event.trades) == 1:
                value_date = _value(event.trades[0].value_date)
                if isinstance(value_date, date):
                    movement_date = value_date
                    movement_date_meaning = "value_date"
            movements.append(PreviewMovement("cash", _exact(movement.amount), movement.currency,
                                             account_id=matched, account_reference=account_reference,
                                             date=movement_date, date_meaning=movement_date_meaning,
                                             status=movement.status.value, direction=movement.movement_type.value,
                                             status_evidence_ids=tuple(sorted(set(movement.status_evidence_ids) & evidence_by_id.keys())),
                                             booking_date=_value(movement.booking_date),
                                             booking_date_evidence_ids=tuple(sorted(set(movement.booking_date_evidence_ids) & evidence_by_id.keys())),
                                             value_date=_value(movement.value_date),
                                             value_date_evidence_ids=tuple(sorted(set(movement.value_date_evidence_ids) & evidence_by_id.keys())),
                                             account_assignment=assignment,
                                             account_context=str(bank_context).casefold() if report_section and bank_context else None,
                                             report_section=report_section,
                                              account_suggestions=account_suggestions if assignment == "unresolved" else (),
                                              report_section_id=source_section.section_id if source_section else None,
                                              section_opening_date=_value(source_section.opening_date.value) if source_section else None,
                                              section_opening_balance=_exact(_value(source_section.opening_balance.value)) if source_section else None,
                                              section_closing_date=_value(source_section.closing_date.value) if source_section else None,
                                              section_closing_balance=_exact(_value(source_section.closing_balance.value)) if source_section else None,
                                              section_currency=_value(source_account.currency.value) if source_account else None,
                                              section_evidence_ids=tuple(dict.fromkeys((*source_section.heading_evidence_ids,
                                                                                       *source_section.evidence_ids))) if source_section else ()))
        instrument_ids = set()
        instrument_issues = []
        instrument_resolution = "not_applicable"
        parsed_depots = {depot.depot_id: depot for depot in result.depots}
        parsed_isin = _value(event.security_isin)
        parsed_wkn = _value(event.security_wkn)
        parsed_name = _value(event.security_name)
        shared_identity_evidence_ids = set(event.security_identity_evidence_ids)
        instrument_field_evidence_ids = {}
        for field_name in ("security_isin", "security_wkn", "security_name"):
            identity_field = getattr(event, field_name, None)
            field_ids = set(getattr(identity_field, "evidence_ids", ()))
            field_ids.update(getattr(event, f"{field_name}_evidence_ids", ()))
            instrument_field_evidence_ids[field_name] = field_ids or shared_identity_evidence_ids
        if not parsed_wkn:
            trade_wkns = {_value(trade.wkn) for trade in event.trades} - {None}
            trade_isins = {_value(trade.isin) for trade in event.trades} - {None}
            movement_ids = {m.security_id for m in event.security_movements if isinstance(m.security_id, str)}
            trade_isins.update(value for value in movement_ids if len(value) == 12)
            trade_wkns.update(value for value in movement_ids if len(value) == 6)
            if parsed_isin:
                trade_isins.add(parsed_isin)
            if len(trade_wkns) == 1 and len(trade_isins) <= 1:
                candidate_wkn = next(iter(trade_wkns))
                evidence = {eid for trade in event.trades if _value(trade.wkn) == candidate_wkn
                            for eid in trade.evidence_ids}
                evidence = {eid for eid in evidence if eid in evidence_by_id and re.search(
                    rf"(?<![A-Z0-9]){re.escape(candidate_wkn)}(?![A-Z0-9])", evidence_by_id[eid].excerpt, re.I)}
                if evidence and re.fullmatch(r"[A-Z0-9]{6}", candidate_wkn):
                    parsed_wkn = candidate_wkn
                    instrument_field_evidence_ids["security_wkn"] = evidence
        if not parsed_name:
            for trade in event.trades:
                trade_name = _value(trade.security_name)
                if not trade_name:
                    continue
                parsed_name = trade_name
                trade_name_ids = set(getattr(trade.security_name, "evidence_ids", ()))
                trade_name_ids.update(getattr(trade, "security_name_evidence_ids", ()))
                instrument_field_evidence_ids["security_name"].update(trade_name_ids or trade.evidence_ids)
                break
        depot_issues = []
        crypto_trade = (detection.plugin_id, detection.handler_id) == ("baader.pdf", "kryptoabrechnung")
        parsed_ticker = _value(getattr(event, "security_ticker", MissingValue.UNKNOWN))
        for movement in event.security_movements:
            movement_security_id = movement.security_id if isinstance(movement.security_id, str) else None
            if crypto_trade:
                # 4.70: Das Kürzel ist weder ISIN noch WKN (auch nicht bei 6 oder 12 Zeichen).
                instrument, instrument_issue, instrument_code = _resolve_ticker_instrument(
                    self.store, parsed_ticker, movement_security_id)
                movement_security_id = None
            else:
                instrument, instrument_issue, instrument_code = _resolve_movement_instrument_with_code(
                    self.store, parsed_isin, parsed_wkn, movement_security_id,
                )
            isin_evidence_ids = set(instrument_field_evidence_ids["security_isin"])
            wkn_evidence_ids = set(instrument_field_evidence_ids["security_wkn"])
            if movement_security_id and len(movement_security_id) == 12:
                isin_evidence_ids.update(movement.evidence_ids)
            elif movement_security_id and len(movement_security_id) == 6:
                wkn_evidence_ids.update(movement.evidence_ids)
            name_evidence_ids = instrument_field_evidence_ids["security_name"]
            movement_resolution = "unresolved"
            if instrument:
                instrument_ids.add(instrument)
                instrument_resolution = "existing"
                movement_resolution = "existing"
            elif instrument_issue:
                effective_isin = parsed_isin or (movement.security_id if movement.security_id and len(movement.security_id) == 12 else None)
                parsed_name = parsed_name or (_value(event.security_name) if getattr(event, "security_name", None) is not None else None)
                creation_handler_allowed = (event.kind in V10_BOOKING_HANDLER_KINDS.get((detection.plugin_id, detection.handler_id), ())
                                            and event.kind in {"BUY", "SELL", "REDEMPTION", "TRANSFER_IN", "RIGHTS_ALLOCATION"}
                                            and not crypto_trade)
                effective_wkn = parsed_wkn or (movement.security_id if movement.security_id and len(movement.security_id) == 6 else None)
                if (creation_handler_allowed and instrument_code == "INSTRUMENT_NOT_FOUND"
                        and (_valid_isin(effective_isin) or (effective_wkn and re.fullmatch(r"[A-Z0-9]{6}", effective_wkn)))):
                    instrument_resolution = "will_create"
                    movement_resolution = "will_create"
                    instrument_code = "INSTRUMENT_CREATION_PENDING"
                else:
                    instrument_issues.append(instrument_issue)
                    instrument_resolution = "unresolved"
            matched_account = None
            assignment = "unresolved"
            depot = parsed_depots.get(movement.depot_id or "")
            depot_number = _value(depot.depot_number.value) if depot else None
            depot_bank_context = _value(depot.bank_name.value) if depot else None
            depot_issue = None
            if depot_number:
                depot_accounts = self.store.match_account_identifier("depot_number", str(depot_bank_context).casefold() if depot_bank_context else None, depot_number)
                if len(depot_accounts) == 1:
                    matched_account = depot_accounts[0]
                    assignment = "exact_identifier"
                    account_ids.add(matched_account)
                else:
                    context_label = f" bei {depot_bank_context}" if depot_bank_context else ""
                    match_label = "mehrere V10-Depots gefunden" if depot_accounts else "kein V10-Depot gefunden"
                    depot_issue = f"Depotnummer {depot_number}{context_label}: {match_label}; bitte Depot zuordnen"
            elif crypto_trade:
                # 4.70: Die Kryptoabrechnung nennt kein Depot. Bestandskonto ist das einzige aktive Kryptokonto, dessen
                # Referenzkonto das exakt belegte belastete Konto ist.
                cash_accounts = {value.account_id for value in movements if value.movement_type == "cash" and value.account_id}
                crypto_accounts = (self.store.crypto_accounts_for_reference(next(iter(cash_accounts)))
                                   if len(cash_accounts) == 1 else ())
                if len(crypto_accounts) == 1:
                    matched_account = crypto_accounts[0]
                    assignment = "depot_reference"
                    account_ids.add(matched_account)
                else:
                    depot_issue = ("Mehrere Kryptokonten mit diesem Referenzkonto; bitte Konto zuordnen" if crypto_accounts else
                                   "Kein Kryptokonto mit dem belasteten Konto als Referenzkonto; bitte Konto zuordnen")
            if account_hint and self.store.account_kind(account_hint) == "position":
                if matched_account and matched_account != account_hint:
                    assignment = "conflict"
                    warnings = (*warnings, PreviewIssue("ACCOUNT_HINT_CONFLICT", "WARNING", "Kontovorgabe widerspricht der exakt belegten Depotkennung"))
                elif not matched_account:
                    matched_account = account_hint
                    assignment = "user_hint"
                    account_ids.add(matched_account)
            if matched_account is None and depot_issue:
                depot_issues.append(depot_issue)
            movement_date = _value(event.event_date)
            movement_date = movement_date if isinstance(movement_date, date) else None
            movement_date_meaning = "event_date"
            # Stücke zählen ab dem belegten Handelstag (so führen die Banken ihren Depotbestand und so
            # entsteht das Anschaffungsdatum der Tranche); die Valuta betrifft nur die Geldbuchung.
            if len(event.trades) == 1:
                trade_date = _value(event.trades[0].trade_date)
                if isinstance(trade_date, date):
                    movement_date = trade_date
                    movement_date_meaning = "trade_date"
            depot_booked = _value(getattr(movement, "depot_booking_date", None))
            movements.append(PreviewMovement("quantity", _exact(movement.quantity), instrument_id=instrument,
                                             instrument_name=parsed_name,
                                             instrument_isin=parsed_isin or (movement_security_id if movement_security_id and len(movement_security_id) == 12 else None),
                                             instrument_wkn=parsed_wkn or (movement_security_id if movement_security_id and len(movement_security_id) == 6 else None),
                                             instrument_isin_evidence_ids=tuple(sorted(isin_evidence_ids & evidence_by_id.keys())),
                                             instrument_wkn_evidence_ids=tuple(sorted(wkn_evidence_ids & evidence_by_id.keys())),
                                             instrument_name_evidence_ids=tuple(sorted(name_evidence_ids & evidence_by_id.keys())),
                                             instrument_resolution=movement_resolution,
                                             instrument_resolution_code=instrument_code,
                                             account_id=matched_account, account_reference=depot_number,
                                             account_context=str(depot_bank_context) if depot_bank_context else None,
                                             date=movement_date, date_meaning=movement_date_meaning, direction="security_movement",
                                             # 4.81: Buchungstag der Stücke im Depot laut Beleg (Parser ab 0.49.0, Schema 1.26.0).
                                             booking_date=depot_booked if isinstance(depot_booked, date) else None,
                                             booking_date_evidence_ids=tuple(sorted(set(getattr(movement, "depot_booking_date_evidence_ids", ()))
                                                                                    & evidence_by_id.keys())) if isinstance(depot_booked, date) else (),
                                             account_assignment=assignment,
                                             account_suggestions=self._depot_suggestions(depot_bank_context, depot_number)
                                             if assignment == "unresolved" else ()))

        if not event.security_movements and (parsed_isin or parsed_wkn):
            # Ertragsbelege können das Wertpapier belegen, obwohl sie nur eine Geldbewegung enthalten.
            instrument, instrument_issue, instrument_code = _resolve_instrument_with_code(
                self.store, parsed_isin, parsed_wkn, None)
            if instrument:
                instrument_ids.add(instrument)
                instrument_resolution = "existing"
            elif instrument_issue:
                effective_isin = parsed_isin
                valid_wkn = bool(parsed_wkn and re.fullmatch(r"[A-Z0-9]{6}", parsed_wkn))
                # 4.53: Kapitalmaßnahme-Hinweise der ING-Bestandsveränderung legen kein Wertpapier an (nur Buchungsarten).
                notice_only = ((detection.plugin_id, detection.handler_id) == ("user.ing-wertpapiere", "bestandsveraenderung")
                               and event.kind not in V10_BOOKING_HANDLER_KINDS[(detection.plugin_id, detection.handler_id)])
                if ((detection.plugin_id, detection.handler_id) in V10_BOOKING_HANDLER_KINDS and not notice_only
                        and (_valid_isin(effective_isin) or valid_wkn) and instrument_code == "INSTRUMENT_NOT_FOUND"):
                    instrument_resolution = "will_create"
                else:
                    instrument_issues.append(instrument_issue)
                    instrument_resolution = "unresolved"

        components = []
        tax_references = []
        for fee in event.fee_events:
            if fee.effect.value in {"INFORMATIONAL", "ESTIMATED"}:
                # Parser 0.15: reine Kostenangabe (z. B. Devisenkursmarge im Kurs, offene Entgeltforderung) – keine Gebühr der Buchung.
                components.append(PreviewComponent("cost", fee.subcategory, _exact(fee.amount), fee.currency, "informational", False,
                                                   source_evidence_ids=tuple(fee.evidence_ids)))
                continue
            components.append(PreviewComponent("fee", fee.subcategory, _exact(fee.amount), fee.currency, fee.effect.value, False,
                                               source_evidence_ids=tuple(fee.evidence_ids)))
        for tax in event.tax_events:
            tax_isin = _value(getattr(tax, "isin", None))
            tax_depot_ref = getattr(tax, "depot_id", None)
            if tax_isin and tax_isin != parsed_isin:
                tax_instrument, tax_issue, _tax_code = _resolve_instrument_with_code(self.store, str(tax_isin), None, None)
                if tax_instrument:
                    instrument_ids.add(tax_instrument)
                elif tax_issue:
                    instrument_issues.append(tax_issue)
            tax_references.append(("tax_event_kind", str(tax.kind)))
            if tax_isin:
                tax_references.append(("tax_security_isin", str(tax_isin)))
            if tax_depot_ref:
                tax_references.append(("tax_depot_id", str(tax_depot_ref)))
            if getattr(tax, "cash_movement_id", None):
                tax_references.append(("tax_cash_movement_id", str(tax.cash_movement_id)))
            if getattr(tax, "approval_status", None):
                tax_references.append(("tax_approval_status", str(tax.approval_status.value)))
            tax_account = parsed_accounts.get(tax.account_id or "")
            tax_bank_context = _value(tax_account.bank_name.value) if tax_account else tax.bank_id or None
            tax_identifiers = []
            tax_iban = _value(tax_account.iban.value) if tax_account else None
            tax_account_number = _value(tax_account.account_number.value) if tax_account else None
            if tax_iban:
                matches = self.store.match_account_identifier("iban", str(tax_bank_context).casefold() if tax_bank_context else None,
                                                               "".join(str(tax_iban).split()))
                if len(matches) == 1:
                    tax_identifiers.append(matches[0])
            if tax_account_number:
                matches = self.store.match_account_identifier("account_number", str(tax_bank_context).casefold() if tax_bank_context else None,
                                                               str(tax_account_number).strip())
                if len(matches) == 1:
                    tax_identifiers.append(matches[0])
            depot = parsed_depots.get(tax.depot_id or "")
            depot_number = _value(depot.depot_number.value) if depot else None
            if depot_number:
                depot_context = _value(depot.bank_name.value) if depot else None
                matches = self.store.match_account_identifier("depot_number", str(depot_context).casefold() if depot_context else None,
                                                               str(depot_number).strip())
                if len(matches) == 1:
                    tax_identifiers.append(matches[0])
            tax_account_id = tax_identifiers[0] if tax_identifiers and len(set(tax_identifiers)) == 1 else None
            tax_accrual_date = _value(tax.accrual_date)
            tax_as_of = tax_accrual_date if isinstance(tax_accrual_date, date) else None
            finanzreport_tax_values = (_comdirect_interest_tax_values(event, tax)
                                       if (detection.plugin_id, detection.handler_id) == ("comdirect.finanzreport", "finanzreport") else {})
            # P11: Steuererstattung einer Renault-Auszugszeile mindert die einbehaltene Steuer (Parserbeträge sind ohne Vorzeichen).
            refund = ((detection.plugin_id, detection.handler_id) in V10_STATEMENT_TAX_LINE_HANDLERS
                      and any(_value(movement.movement_type) == CashMovementType.TAX_REFUND for movement in event.cash_movements))
            for component in tax.components:
                issuer_tax_kinds = {
                    "ISSUER_WITHHELD_CAPITAL_GAINS_TAX": "issuer_withheld_capital_gains_tax",
                    "ISSUER_WITHHELD_SOLIDARITY_SURCHARGE": "issuer_withheld_solidarity_surcharge",
                }
                category = "tax_detail" if component.kind in issuer_tax_kinds else "tax"
                kind = issuer_tax_kinds.get(component.kind, component.kind)
                issuer_reversal = category == "tax_detail" and event.kind == "REVERSAL"
                amount = -component.amount if (refund or issuer_reversal) and isinstance(component.amount, Decimal) else component.amount
                components.append(PreviewComponent(category, kind, _exact(amount), component.currency, "explanatory", False,
                                                   source_evidence_ids=tuple(component.evidence_ids or tax.evidence_ids)))
            # 4.47: anrechenbare ausländische Quellensteuer (Parser ab 0.26.0) als Steuerdetail, nie als Zahlung.
            # V10-216: Teilfreistellungssatz als Anteil (0.3 = 30 %) ohne Währung; nie summiert (_TAX_RATE_KINDS).
            # Baader B7 (Parser 0.52.0): Leistung aus dem steuerlichen Einlagekonto als eigenes Steuerdetail.
            derived_details = _advance_row_details(tax)
            for field_name in ("assessment_basis", "advance_before_partial_exemption", "taxable_amount", "stated_tax_liability", "actually_withheld_tax", "distributions", "exemption_order_used", "loss_offset_used", "gross_income", "creditable_foreign_tax", "partial_exemption_rate", "taxable_basis", "start_value", "end_value", "capital_repayment"):
                if not hasattr(tax, field_name):
                    continue  # älterer Parser ohne dieses Feld
                value = _value(getattr(tax, field_name))
                if value is None and field_name in derived_details:
                    value, derived_evidence = derived_details[field_name]
                    components.append(PreviewComponent("tax_detail", field_name, _exact(value), None if field_name == "partial_exemption_rate" else tax.currency,
                                                       "explanatory", False, tax.tax_event_id, tax.tax_year, tax_account_id, derived_evidence, tax_as_of))
                    continue
                evidence_attribute = f"{field_name}_evidence_ids"
                has_field_evidence = hasattr(tax, evidence_attribute)
                field_evidence_ids = tuple(getattr(tax, evidence_attribute, ()))
                if field_name == "exemption_order_used" and field_evidence_ids:
                    # The persisted consumption uses amount, tax year and accrual date together.
                    field_evidence_ids += tuple(getattr(tax, "tax_year_evidence_ids", ()))
                    field_evidence_ids += tuple(getattr(tax, "accrual_date_evidence_ids", ()))
                if not has_field_evidence and not field_evidence_ids:
                    field_evidence_ids = tuple(tax.evidence_ids)
                inferred = finanzreport_tax_values.get(field_name)
                if value is None and inferred is not None:
                    value, inferred_evidence_ids = inferred
                    field_evidence_ids = tuple(inferred_evidence_ids)
                currency = None if field_name == "partial_exemption_rate" else tax.currency
                components.append(PreviewComponent("tax_detail", field_name, _exact(value), currency, "explanatory", False,
                                                   tax.tax_event_id, tax.tax_year, tax_account_id, field_evidence_ids, tax_as_of))
            state = getattr(tax, "year_state", None)
            if state is not None:
                # Parser 0.10.8: Jahresstand laut Bank (kumuliert, vor/nach). Eigene Kategorie: nie Buchungsbestandteil, nie summiert.
                state_evidence = tuple(getattr(state, "evidence_ids", ()))
                for field_name in _TAX_STATE_FIELDS:
                    components.append(PreviewComponent("tax_state", field_name, _exact(getattr(state, field_name)), state.currency,
                                                       "explanatory", False, tax.tax_event_id, state.tax_year, tax_account_id,
                                                       state_evidence, tax_as_of))
        for cost in event.cost_events:
            components.append(PreviewComponent("cost", cost.kind, _exact(cost.amount), cost.currency,
                                                "informational" if cost.informational else "explanatory", False))
        for trade in event.trades:
            for field_name in ("price", "market_value", "gross_amount", "exchange_rate", "settlement_amount"):
                value = _value(getattr(trade, field_name))
                currency = _value(getattr(trade, "price_currency" if field_name in {"price", "market_value"} else "settlement_currency"))
                components.append(PreviewComponent("trade_detail", field_name, _exact(value), currency, "printed_detail", False,
                                                   source_evidence_ids=tuple(trade.evidence_ids)))
        for exchange_rate in exchange_rates:
            rate_as_of = _value(exchange_rate.rate_date)
            rate_type = _value(exchange_rate.rate_type)
            base_currency = _value(exchange_rate.base_currency)
            quote_currency = _value(exchange_rate.quote_currency)
            printed_rate = _value(exchange_rate.rate)
            components.append(PreviewComponent(
                "exchange_rate", "printed_rate", _exact(printed_rate), None, "printed_detail", False,
                exchange_rate.exchange_rate_id,
                source_evidence_ids=tuple(exchange_rate.evidence_ids),
                rate_base_currency=base_currency,
                rate_quote_currency=quote_currency,
                rate_as_of=rate_as_of if isinstance(rate_as_of, date) else None,
                rate_type=rate_type if isinstance(rate_type, str) else None,
            ))
            # Nutzerentscheidung 19.12.2026 („Kurs vom Beleg“): Der gedruckte Kurs einer FNZ-Ausschüttung (Steuertabelle bzw.
            # Bestandsbewertung, Parser 0.70.2) wird als Steuerdetail gespeichert; die Steuerauswertung rechnet damit den
            # Bruttoertrag in der Fondswährung in EUR um (EUR = Betrag ÷ Kurs, als umgerechnet gekennzeichnet).
            if (detection.plugin_id == "fnz.finvesto" and event.kind == "DIVIDEND" and base_currency == "EUR"
                    and isinstance(quote_currency, str) and quote_currency != "EUR" and isinstance(printed_rate, Decimal)
                    and printed_rate > 0):
                components.append(PreviewComponent("tax_detail", "printed_exchange_rate", _exact(printed_rate), quote_currency,
                                                   "printed_detail", False,
                                                   source_evidence_ids=tuple(exchange_rate.evidence_ids)))
            evidence_id = exchange_rate.evidence_ids[0] if exchange_rate.evidence_ids else None
            if not check_exchange_rates:
                continue
            if not isinstance(rate_as_of, date):
                warnings = (*warnings, PreviewIssue(
                    "ECB_REFERENCE_DATE_MISSING", "WARNING",
                    "EZB-Gegenprüfung entfällt: Der Beleg enthält kein eindeutiges Kursdatum.", evidence_id,
                ))
            elif isinstance(base_currency, str) and isinstance(quote_currency, str) and isinstance(printed_rate, Decimal):
                check = self.ecb_rate_cache.compare(base_currency, quote_currency, rate_as_of, printed_rate)
                if check.status == "deviation":
                    warnings = (*warnings, PreviewIssue(
                        "EXCHANGE_RATE_DEVIATION", "WARNING",
                        "Der belegte Kurs weicht um mehr als 2 % vom EZB-Referenzkurs ab. Bitte den Beleg prüfen; der Referenzkurs ist kein Transaktionskurs.", evidence_id,
                    ))
                elif check.status == "unavailable":
                    warnings = (*warnings, PreviewIssue(
                        "ECB_REFERENCE_UNAVAILABLE", "WARNING",
                        f"EZB-Referenzkurs für {base_currency}/{quote_currency} am {rate_as_of.isoformat()} nicht verfügbar; Gegenprüfung entfällt.", evidence_id,
                    ))

        event_date = _value(event.event_date)
        dates = [PreviewDate(event_date if isinstance(event_date, date) else None, "event_date",
                             "not_found" if not isinstance(event_date, date) else None)]
        for trade in event.trades:
            for key, meaning in (("trade_date", "trade_date"), ("execution_date", "execution_date"), ("value_date", "value_date")):
                raw_value = getattr(trade, key)
                value = _value(raw_value)
                reason = raw_value.value.casefold() if isinstance(raw_value, MissingValue) else "not_found" if value is None else None
                dates.append(PreviewDate(value if isinstance(value, date) else None, meaning, reason))

        for tax in event.tax_events:
            tax_booking_date = _value(getattr(tax, "booking_date", None))
            if isinstance(tax_booking_date, date):
                dates.append(PreviewDate(tax_booking_date, "tax_booking_date", None))
            tax_value_date = _value(getattr(tax, "value_date", None))
            if isinstance(tax_value_date, date):
                dates.append(PreviewDate(tax_value_date, "tax_value_date", None))
            tax_acquisition_date = _value(getattr(tax, "acquisition_date", None))
            if isinstance(tax_acquisition_date, date):
                dates.append(PreviewDate(tax_acquisition_date, "tax_acquisition_date", None))

        calendar_warnings = []
        seen_calendar_dates = set()
        for item in dates:
            if item.meaning not in {"trade_date", "value_date"} or item.value is None or (item.meaning, item.value) in seen_calendar_dates:
                continue
            seen_calendar_dates.add((item.meaning, item.value))
            closure = target_closing_reason(item.value)
            if closure:
                label = "Handelstag" if item.meaning == "trade_date" else "Valuta"
                calendar_warnings.append(PreviewIssue(
                    "BANKING_NON_BUSINESS_DAY", "WARNING",
                    f"{label} {item.value.isoformat()} liegt auf {closure} (TARGET geschlossen); bitte Belegangabe prüfen.",
                ))
        warnings = (*warnings, *calendar_warnings)

        evidence_ids = set(event.evidence_ids)
        for field_ids in instrument_field_evidence_ids.values():
            evidence_ids.update(field_ids)
        evidence_ids.update(event.bank_reference_evidence_ids)
        evidence_ids.update(getattr(event, "order_reference_evidence_ids", ()))  # Schema 1.29.0
        for field_name in ("counterparty", "purpose"):
            field_value = getattr(event, field_name, None)
            evidence_ids.update(getattr(field_value, "evidence_ids", ()))
            evidence_ids.update(getattr(event, f"{field_name}_evidence_ids", ()))
        for movement in (*event.cash_movements, *event.security_movements):
            evidence_ids.update(movement.evidence_ids)
            for field_name in ("status", "booking_date", "value_date"):
                evidence_ids.update(getattr(movement, f"{field_name}_evidence_ids", ()))
        for fee in event.fee_events:
            evidence_ids.update(fee.evidence_ids)
        for tax in event.tax_events:
            attached_to_separate_cash_flow = (tax.cash_movement_id is not None
                                              and tax.cash_movement_id not in {movement.movement_id for movement in event.cash_movements})
            if not attached_to_separate_cash_flow:
                evidence_ids.update(tax.evidence_ids)
            for field_name in ("tax_year", "accrual_date", "exemption_order_used"):
                evidence_ids.update(getattr(tax, f"{field_name}_evidence_ids", ()))
        for cost in event.cost_events:
            evidence_ids.update(cost.evidence_ids)
        for trade in event.trades:
            evidence_ids.update(trade.evidence_ids)
        details = getattr(event, "reversal_details", None)
        if details is not None:
            for field_name in REVERSAL_DETAIL_FIELDS:
                evidence_ids.update(getattr(details, f"{field_name}_evidence_ids", ()))
        transfer = getattr(event, "transfer_details", None)
        if transfer is not None:
            for field_name in ("direction", "source_depot_ref", "target_depot_ref", "security_isin", "quantity",
                               "transfer_date", "reference"):
                evidence_ids.update(getattr(transfer, f"{field_name}_evidence_ids", ()))
        for exchange_rate in exchange_rates:
            evidence_ids.update(exchange_rate.evidence_ids)
        evidence = tuple(PreviewEvidence(item.evidence_id, item.page_number, item.field, item.excerpt, item.source_ref)
                         for key in sorted(evidence_ids) if (item := evidence_by_id.get(key)) is not None)
        def structured_text(field_name):
            field = getattr(event, field_name, None)
            value = _value(field)
            if not isinstance(value, str) or not value.strip():
                return None, ()
            field_ids = tuple(sorted({*getattr(field, "evidence_ids", ()), *getattr(event, f"{field_name}_evidence_ids", ())}
                                     & evidence_by_id.keys()))
            return (value.strip(), field_ids) if field_ids else (None, ())

        counterparty, counterparty_evidence_ids = structured_text("counterparty")
        purpose, purpose_evidence_ids = structured_text("purpose")
        # 4.61 (Nutzerentscheidung 24. November 2026): Baader-Abrechnung mit belegtem Total 0,00 (Gebühr = Kurswert) hat
        # keine Kontobuchung; gebucht wird nur die Stückbewegung, Kurswert und Gebühr bleiben Detailangaben.
        zero_total_trade = ((detection.plugin_id, detection.handler_id) == ("baader.pdf", "wertpapierabrechnung")
                            and bool(event.cash_movements) and all(value.amount == 0 for value in event.cash_movements))
        if zero_total_trade:
            movements = [movement for movement in movements if movement.movement_type != "cash"]
        missing = []
        if not movements:
            missing.append("bestandswirksame Geld- oder Mengenposition")
        if movements and not any(value.value is not None for value in dates) and not any(movement.date is not None for movement in movements):
            missing.append("belegtes Buchungsdatum fehlt")
        if (detection.plugin_id, detection.handler_id, event.kind) == (
                "user.comdirect-ertraege", "wertpapierverkauf", "SELL"):
            quantities = tuple(movement for movement in movements if movement.movement_type == "quantity")
            if (len(quantities) != 1 or quantities[0].amount is None
                    or Decimal(quantities[0].amount.text) >= 0):
                missing.append("Verkauf benötigt genau eine negative Stückbewegung")
        if movements and not account_ids:
            missing.append("eindeutige V10-Kontozuordnung")
        elif movements and any(movement.account_id is None for movement in movements):
            missing.append("eindeutige V10-Zuordnung für jede Geld-/Mengenposition")
        if event.security_movements:
            missing.extend(instrument_issues or ([] if instrument_ids or instrument_resolution == "will_create"
                                                  else ["Keine eindeutige V10-Instrumentzuordnung möglich"]))
            missing.extend(depot_issues)
        # V10-140: Die Deka-Wiederanlage hat keine Bankreferenz; Dubletten erkennt der Import über Depot, Fonds, Tag und
        # Stückzahl (_deka_reinvestment_targets).
        deka_reinvestment = ((detection.plugin_id, detection.handler_id) in DEKA_REINVESTMENT_HANDLERS
                             and event.kind in {"DIVIDEND", "BUY"} and not event.cash_movements and bool(event.security_movements))
        if movements and event.bank_reference_status != "RECOGNIZED" and not deka_reinvestment:
            missing.append("Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden")
        if any(movement.status == "UNKNOWN" for movement in event.cash_movements):
            # Parser 0.11 (Auftrag 4.23): unbekannte Zahlungssemantik ist weder Buchung noch tolerierte Erwartung.
            missing.append("Zahlungsstatus der Geldbewegung ist unbekannt; tatsächliche Kontobuchung nicht belegt")
        elif not zero_total_trade and any(movement.status != "ACTUAL" for movement in event.cash_movements):
            missing.append("Geldbewegung ist nur erwartet, noch nicht tatsächlich gebucht")
        if event.kind == "REVERSAL" or "reversal" in event.kind.casefold() or "storno" in event.kind.casefold():
            missing.append("Storno-/Korrekturbezug fachlich nicht unterstützt")
        transfer_references = ()
        if event.kind in {"TRANSFER_IN", "TRANSFER_OUT"}:
            transfer_gaps, transfer_references, one_sided = self._transfer_review(event, parsed_depots)
            missing.extend(transfer_gaps)
            if one_sided:
                warnings = (*warnings, PreviewIssue("TRANSFER_ONE_SIDED", "WARNING", one_sided))
        conflict = ()
        if any(item.code == "ACCOUNT_HINT_CONFLICT" for item in warnings):
            conflict = (Conflict(ErrorCode.SOURCE_CONFLICT, "Kontovorgabe widerspricht Belegkennung", f"{document_id}:{event.event_id}"),)
        unreferenced_cash_income_ready = (
            (detection.plugin_id, detection.handler_id, event.kind) in V10_UNREFERENCED_CASH_INCOME_HANDLERS
            and not event.security_movements and len(movements) == 1
            and movements[0].movement_type == "cash" and movements[0].status == "ACTUAL"
            and movements[0].amount is not None and Decimal(movements[0].amount.text) > 0
            and movements[0].currency and movements[0].account_id and movements[0].date
            and missing == ["Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden"]
            and not warnings and not conflict
        )
        status = "needs_review" if (missing and not unreferenced_cash_income_ready) or warnings or conflict else "complete_candidate"
        # Ereignistexte bleiben auf die Fundstelle(n) dieses Ereignisses begrenzt.
        # Insbesondere liefert Finanzreport eine eigene "booking"-Fundstelle je Zeile.
        booking_excerpts = tuple(dict.fromkeys(item.excerpt.strip() for item in evidence
                                               if item.field == "booking" and item.excerpt.strip()))
        event_excerpts = tuple(dict.fromkeys(item.excerpt.strip() for item in evidence if item.excerpt.strip()))
        original = "\n".join(booking_excerpts or event_excerpts) or None
        references = [
            ("bank_reference", _value(event.bank_reference)),
            ("bank_reference_status", event.bank_reference_status),
            ("security_name", parsed_name),
            ("security_isin", _value(event.security_isin)),
            ("security_wkn", parsed_wkn),
            *_reversal_references(event), *_document_depot_references(result), *transfer_references,
        ]
        order_reference = getattr(event, "order_reference", None)
        if isinstance(order_reference, str) and order_reference.strip():
            # Schema 1.29.0: Vorgangskennung des Belegs (Baader „Vorgangs-Nr.“), Textbeweis gegen die Auszugszeile.
            references.append(("order_reference", order_reference.strip()))
        if crypto_trade and parsed_ticker:
            references.append(("security_ticker", parsed_ticker))
        if ((detection.plugin_id, detection.handler_id) == ("baader.pdf", "periodenkontoauszug")
                and event.kind == "CASH_BOOKING" and len(event.trades) == 1 and event.trades[0].side == "BUY"):
            trade = event.trades[0]
            printed_quantity = _value(trade.quantity)
            if isinstance(printed_quantity, Decimal) and printed_quantity > 0:
                if _value(trade.isin):
                    references.append(("statement_security_quantity", format(printed_quantity, "f")))
                elif printed_name := _value(trade.security_name):
                    # Der Parser prüft Stück × Kurs gegen die Belastung beim Kryptokauf.
                    references.extend((("statement_crypto_quantity", format(printed_quantity, "f")),
                                       ("statement_crypto_name", printed_name)))
        if zero_total_trade:
            references.append(("zero_total_trade", "true"))
            # Prüfbefund P8: Belegwährung des Totals 0,00 als Erlöswährung der FIFO-Zuteilung (Erlös 0).
            zero_currencies = {_value(movement.currency) for movement in event.cash_movements}
            if len(zero_currencies) == 1 and isinstance(next(iter(zero_currencies)), str):
                references.append(("zero_total_currency", next(iter(zero_currencies))))
        if event.kind in {"TAX_NOTICE", "ADVANCE_TAX"} and event.tax_events:
            references.append(("tax_notice_kind", event.tax_events[0].kind))
        references.extend(tax_references)
        return PreviewItem(
            candidate_id=f"{document_id}:{event.event_id}", kind=event.kind, disposition="conflict" if conflict else "unclassified",
            account_ids=tuple(sorted(account_ids)), instrument_ids=tuple(sorted(instrument_ids)), amounts=(),
            effective_dates=tuple(item.value for item in dates), description=event.kind, conflicts=conflict,
            document_id=document_id, document_name=name, document_type=detection.document_type,
            plugin_id=result.plugin_id, plugin_version=result.plugin_version, handler_id=result.handler_id,
            parser_schema_version=result.schema_version, suggested_kind=event.kind, movements=tuple(movements),
            components=tuple(components), dates=tuple(dates),
            references=tuple(references),
            original_text=original, source_evidence=evidence, warnings=tuple(warnings), missing_fields=tuple(dict.fromkeys(missing)),
            missing_codes=_missing_codes(tuple(dict.fromkeys(missing))), review_status=status,
            parser_package_version=self.package_version, parser_api_version=self.api_version,
            extraction_preparation_version=preparation_version,
            instrument_resolution=instrument_resolution,
            instrument_message=(f"Neues Instrument wird angelegt: {parsed_name or 'Instrument ' + (parsed_isin or parsed_wkn or '')} ({parsed_isin or parsed_wkn})"
                                if instrument_resolution == "will_create" else None),
            counterparty=counterparty, counterparty_evidence_ids=counterparty_evidence_ids,
            purpose=purpose, purpose_evidence_ids=purpose_evidence_ids,
        )
